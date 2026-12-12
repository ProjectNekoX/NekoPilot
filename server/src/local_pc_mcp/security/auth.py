"""Authentication helpers for Bearer Token (MCP data plane) and Admin Secret."""

from __future__ import annotations

import hmac
import os
from contextvars import ContextVar
from dataclasses import dataclass

from local_pc_mcp.config import AuthConfig


@dataclass(frozen=True)
class TokenPrincipal:
    token_id: str
    allowed_modules: frozenset[str]


_current_principal: ContextVar[TokenPrincipal | None] = ContextVar(
    "local_pc_mcp_principal", default=None
)


def set_current_principal(principal: TokenPrincipal | None):
    return _current_principal.set(principal)


def reset_current_principal(token) -> None:
    _current_principal.reset(token)


def get_current_principal() -> TokenPrincipal | None:
    return _current_principal.get()


def verify_bearer_token(auth_header: str | None, auth_cfg: AuthConfig) -> TokenPrincipal | None:
    """Validate Authorization: Bearer <token> in constant time."""
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    presented = parts[1].strip()
    if not presented:
        return None

    for entry in auth_cfg.tokens:
        expected = entry.resolve_secret()
        if expected and hmac.compare_digest(presented, expected):
            return TokenPrincipal(
                token_id=entry.id,
                allowed_modules=frozenset(entry.allowed_modules),
            )
    return None


def verify_admin_secret(header_value: str | None) -> bool:
    """Validate ephemeral per-launch admin secret injected by Wails (or local env)."""
    expected = os.environ.get("LOCAL_PC_MCP_ADMIN_SECRET", "").strip()
    if not expected:
        # Standalone CLI mode without Wails: allow loopback-only admin if no secret set
        # ONLY when explicitly enabled via LOCAL_PC_MCP_ADMIN_NO_AUTH=1
        return os.environ.get("LOCAL_PC_MCP_ADMIN_NO_AUTH", "") == "1"
    if not header_value:
        return False
    return hmac.compare_digest(header_value.strip(), expected)
