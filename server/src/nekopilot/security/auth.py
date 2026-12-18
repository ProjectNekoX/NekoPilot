"""Authentication helpers for Bearer Token (MCP data plane) and Admin Secret."""

from __future__ import annotations

import hmac
import os
from contextvars import ContextVar
from dataclasses import dataclass

from nekopilot.config import AuthConfig


@dataclass(frozen=True)
class TokenPrincipal:
    token_id: str
    allowed_modules: frozenset[str]


_current_principal: ContextVar[TokenPrincipal | None] = ContextVar(
    "nekopilot_principal", default=None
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
    expected = os.environ.get("NEKOPILOT_ADMIN_SECRET", "").strip()
    if not expected:
        # Standalone CLI mode without Wails: allow loopback-only admin if no secret set
        # ONLY when explicitly enabled via NEKOPILOT_ADMIN_NO_AUTH=1
        return os.environ.get("NEKOPILOT_ADMIN_NO_AUTH", "") == "1"
    if not header_value:
        return False
    return hmac.compare_digest(header_value.strip(), expected)


_INTERNAL_SECRET_ENV_KEYS: frozenset[str] = frozenset(
    {
        "NEKOPILOT_ADMIN_SECRET",
        "NEKOPILOT_ADMIN_NO_AUTH",
        "NEKOPILOT_DEVICE_SIGNING_KEY",
        "NEKOPILOT_TOKEN",
        "NEKOPILOT_OAUTH_PASSCODE",
        "NEKOPILOT_OAUTH_CLIENT_SECRET",
        "NEKOPILOT_VISION_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    }
)
_INTERNAL_SECRET_PREFIXES: tuple[str, ...] = (
    "NEKOPILOT_TOKEN_",
    "NEKOPILOT_ADMIN_",
    "NEKOPILOT_OAUTH_",
    "LOCAL_PC_MCP_",
)

_ACTIVE_AUTH_CFG: AuthConfig | None = None


def register_active_auth_config(auth_cfg: AuthConfig | None) -> None:
    """Register the live AuthConfig so helpers without a direct config handle still scrub custom env keys."""
    global _ACTIVE_AUTH_CFG
    _ACTIVE_AUTH_CFG = auth_cfg


def scrub_internal_secrets_env(
    auth_cfg: AuthConfig | None = None,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a child-process environment dict with all NekoPilot internal secrets stripped (P0-2).

    Prevents shell commands, launched desktop apps, managed browsers, and OCR/capture workers from
    inheriting NEKOPILOT_ADMIN_SECRET (127.0.0.1:8766 admin plane key) or MCP/OAuth/Vision credentials.
    """
    env = dict(os.environ if base_env is None else base_env)
    effective_auth = auth_cfg if auth_cfg is not None else _ACTIVE_AUTH_CFG
    blocked: set[str] = {k.upper() for k in _INTERNAL_SECRET_ENV_KEYS}
    if effective_auth is not None:
        for tok in getattr(effective_auth, "tokens", ()) or ():
            env_name = str(getattr(tok, "token_env", "") or "").strip()
            if env_name:
                blocked.add(env_name.upper())
        oauth_cfg = getattr(effective_auth, "oauth", None)
        if oauth_cfg is not None:
            for attr in ("approval_passcode_env", "static_client_secret_env"):
                env_name = str(getattr(oauth_cfg, attr, "") or "").strip()
                if env_name:
                    blocked.add(env_name.upper())

    for key in list(env.keys()):
        up = key.upper()
        if up in blocked or any(up.startswith(pref) for pref in _INTERNAL_SECRET_PREFIXES):
            env.pop(key, None)
    return env
