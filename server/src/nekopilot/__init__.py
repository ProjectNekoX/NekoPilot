"""NekoPilot: Strict-sandboxed Local PC Control MCP Server."""

from __future__ import annotations

__version__ = "0.9.5"


from nekopilot._win_vc_runtime import ensure_windows_vc_runtime_loaded

ensure_windows_vc_runtime_loaded()
