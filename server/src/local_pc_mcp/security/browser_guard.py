"""Strict Browser sandbox guard: URL protocol/domain validation and Admin Plane protection."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from local_pc_mcp.config import AppConfig
from local_pc_mcp.security.path_guard import SandboxViolationError

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})
_CLOUD_METADATA_HOSTS = frozenset({"169.254.169.254", "metadata.google.internal", "metadata"})


def _normalize_domain_pattern(raw: str) -> str:
    p = (raw or "").strip().lower()
    if "://" in p:
        parsed = urlparse(p)
        p = (parsed.hostname or "").lower()
    p = p.strip().rstrip("/")
    if p.startswith("*."):
        p = p[2:]
    return p.lstrip(".")


def _host_matches_domain(host: str, pattern: str) -> bool:
    h = host.strip().lower().rstrip(".")
    p = _normalize_domain_pattern(pattern)
    if not h or not p:
        return False
    return h == p or h.endswith("." + p)


class BrowserGuard:
    """Enforces browser URL/protocol/domain boundaries and always blocks the local Admin Plane."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._cfg = config.modules.browser
        self._turbo = config.server.turbo_mode
        self._admin_port = int(config.server.admin_port)
        self._admin_host = (config.server.admin_host or "127.0.0.1").strip().lower()
        self._allowed_domains = [
            d for d in (_normalize_domain_pattern(x) for x in self._cfg.allowed_domains) if d
        ]
        self._denied_domains = [
            d for d in (_normalize_domain_pattern(x) for x in self._cfg.denied_domains) if d
        ]

    def validate_url(self, raw_url: str) -> str:
        """Validate and normalize a navigation URL; raises SandboxViolationError if forbidden."""
        url = (raw_url or "").strip()
        if not url:
            raise SandboxViolationError("BROWSER_URL_BLOCKED", "URL must be non-empty.")

        if url.lower() == "about:blank":
            return "about:blank"

        # Auto-prepend https:// for bare domains like "example.com/path"
        if "://" not in url and not url.lower().startswith(
            ("about:", "chrome:", "edge:", "file:", "javascript:", "vbscript:", "data:")
        ):
            url = "https://" + url

        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        port = parsed.port

        # Hard protection (NEVER bypassed, even in Turbo Mode): forbid accessing NekoPilot Admin Plane
        if host in _LOOPBACK_HOSTS or host == self._admin_host:
            effective_port = port or (443 if scheme == "https" else 80)
            if effective_port == self._admin_port:
                raise SandboxViolationError(
                    "BROWSER_URL_BLOCKED",
                    f"Access to NekoPilot local Admin Plane ({host}:{self._admin_port}) is permanently forbidden.",
                )

        # Scheme validation
        if scheme not in ("http", "https"):
            if not self._turbo:
                raise SandboxViolationError(
                    "BROWSER_URL_BLOCKED",
                    f"Protocol '{scheme or '(none)'}' is forbidden in strict browser sandbox mode; only http/https are allowed.",
                )
            # Even in Turbo Mode, block javascript: / vbscript: navigation injections
            if scheme in ("javascript", "vbscript"):
                raise SandboxViolationError(
                    "BROWSER_URL_BLOCKED",
                    f"Executable URL scheme '{scheme}:' is forbidden; use browser_eval_js if JavaScript execution is enabled.",
                )
            return url

        if not host:
            raise SandboxViolationError("BROWSER_URL_BLOCKED", f"Invalid URL host: '{raw_url}'.")

        # Cloud metadata SSRF protection (strict mode)
        if not self._turbo and host in _CLOUD_METADATA_HOSTS:
            raise SandboxViolationError(
                "BROWSER_URL_BLOCKED",
                f"Access to cloud metadata endpoint '{host}' is blocked in strict browser sandbox mode.",
            )

        # Denied domains ALWAYS apply (both Strict and Turbo modes)
        for denied in self._denied_domains:
            if _host_matches_domain(host, denied):
                raise SandboxViolationError(
                    "BROWSER_URL_BLOCKED",
                    f"Domain '{host}' is blocked by modules.browser.denied_domains ('{denied}').",
                )

        # Allowed domains apply in strict mode when configured
        if not self._turbo and self._allowed_domains:
            if not any(_host_matches_domain(host, pat) for pat in self._allowed_domains):
                raise SandboxViolationError(
                    "BROWSER_URL_BLOCKED",
                    f"Domain '{host}' is not in modules.browser.allowed_domains.",
                )

        # In strict mode, block link-local raw IPs unless explicitly allowlisted
        if not self._turbo and not self._allowed_domains:
            try:
                ip = ipaddress.ip_address(host)
                if ip.is_link_local:
                    raise SandboxViolationError(
                        "BROWSER_URL_BLOCKED",
                        f"Link-local address '{host}' is forbidden in strict browser sandbox mode.",
                    )
            except ValueError:
                pass

        return url

    def check_eval_js_allowed(self) -> None:
        if not (self._cfg.allow_eval_js or self._turbo):
            raise SandboxViolationError(
                "BROWSER_JS_DISABLED",
                "JavaScript execution (browser_eval_js) is disabled; enable modules.browser.allow_eval_js or Turbo Mode.",
            )
