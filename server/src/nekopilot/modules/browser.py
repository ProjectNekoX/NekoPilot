"""Zero-dependency native Chrome DevTools Protocol (CDP) browser automation MCP module.

Supports both an isolated NekoPilot-managed Edge/Chrome instance ('managed' mode) and attaching to
an existing local Chromium debugging port ('attach' mode), with semantic @eN interactive snapshots,
silent background screenshots, Vision Bridge/OCR fallback, and strict URL/Admin-Plane protection.
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from datetime import datetime
import io
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.types import ImageContent, TextContent, ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.modules.gui_indicator import notify_gui_control_activity
from nekopilot.modules.image_utils import (
    analyze_image_via_vision_bridge,
    copy_pil_image_to_clipboard,
    encode_pil_image,
    run_winrt_ocr,
)
from nekopilot.runtime import RuntimeState
from nekopilot.security.audit import redact_secrets_in_text
from nekopilot.security.browser_guard import BrowserGuard
from nekopilot.security.path_guard import PathGuard, SandboxViolationError

logger = logging.getLogger("nekopilot.browser")

_LOOPBACK_HOST = "127.0.0.1"
_HTTP_SCHEME = "http"

_KEY_DEFINITIONS: dict[str, dict[str, Any]] = {
    "enter": {"key": "Enter", "code": "Enter", "keyCode": 13, "text": "\r"},
    "return": {"key": "Enter", "code": "Enter", "keyCode": 13, "text": "\r"},
    "tab": {"key": "Tab", "code": "Tab", "keyCode": 9},
    "escape": {"key": "Escape", "code": "Escape", "keyCode": 27},
    "esc": {"key": "Escape", "code": "Escape", "keyCode": 27},
    "backspace": {"key": "Backspace", "code": "Backspace", "keyCode": 8},
    "delete": {"key": "Delete", "code": "Delete", "keyCode": 46},
    "del": {"key": "Delete", "code": "Delete", "keyCode": 46},
    "space": {"key": " ", "code": "Space", "keyCode": 32, "text": " "},
    "arrowup": {"key": "ArrowUp", "code": "ArrowUp", "keyCode": 38},
    "up": {"key": "ArrowUp", "code": "ArrowUp", "keyCode": 38},
    "arrowdown": {"key": "ArrowDown", "code": "ArrowDown", "keyCode": 40},
    "down": {"key": "ArrowDown", "code": "ArrowDown", "keyCode": 40},
    "arrowleft": {"key": "ArrowLeft", "code": "ArrowLeft", "keyCode": 37},
    "left": {"key": "ArrowLeft", "code": "ArrowLeft", "keyCode": 37},
    "arrowright": {"key": "ArrowRight", "code": "ArrowRight", "keyCode": 39},
    "right": {"key": "ArrowRight", "code": "ArrowRight", "keyCode": 39},
    "home": {"key": "Home", "code": "Home", "keyCode": 36},
    "end": {"key": "End", "code": "End", "keyCode": 35},
    "pageup": {"key": "PageUp", "code": "PageUp", "keyCode": 33},
    "pagedown": {"key": "PageDown", "code": "PageDown", "keyCode": 34},
}
_MODIFIER_BITS: dict[str, int] = {
    "alt": 1,
    "ctrl": 2,
    "control": 2,
    "meta": 4,
    "cmd": 4,
    "shift": 8,
}


def discover_local_chromium_executable(preferred: str = "") -> str:
    """Locate an installed Chromium-based browser (Edge / Chrome / Brave) on the local machine."""
    pref = (preferred or "").strip()
    if pref:
        p = Path(pref).expanduser()
        if p.is_file():
            return str(p)
        which = shutil.which(pref)
        if which:
            return which
        raise SandboxViolationError(
            "BROWSER_NOT_FOUND",
            f"Configured browser executable was not found: '{pref}'.",
        )

    candidates: list[str] = []
    if os.name == "nt":
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                str(Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe") if local_app else "",
                str(Path(pf) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                str(Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe")
                if local_app
                else "",
            ]
        )
    else:
        for bin_name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser", "brave-browser"):
            found = shutil.which(bin_name)
            if found:
                candidates.append(found)

    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand

    raise SandboxViolationError(
        "BROWSER_NOT_FOUND",
        "No supported Chromium browser (Edge / Chrome / Brave) was found. "
        "Install Microsoft Edge or Google Chrome, or set modules.browser.executable_path.",
    )


def _normalize_ref(ref: str) -> str:
    cleaned = (ref or "").strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:]
    return cleaned


def _resolve_target_selector(ref: str, selector: str) -> str:
    ref_id = _normalize_ref(ref)
    if ref_id:
        safe_id = ref_id.replace('"', "")
        return f'[data-nekopilot-ref="{safe_id}"]'
    sel = (selector or "").strip()
    if not sel:
        raise ValueError("Provide either 'ref' (from browser_snapshot, e.g. '@e5') or 'selector' (CSS selector).")
    return sel


def _build_snapshot_js(mode: str, max_chars: int, include_iframes: bool) -> str:
    return f"""(() => {{
  const MODE = {json.dumps(mode)};
  const MAX_CHARS = {int(max_chars)};
  const INCLUDE_IFRAMES = {json.dumps(bool(include_iframes))};
  const INTERACTIVE_SEL = [
    'a[href]', 'button', 'input', 'textarea', 'select', 'option',
    '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="searchbox"]',
    '[role="tab"]', '[role="menuitem"]', '[role="checkbox"]', '[role="radio"]',
    '[role="switch"]', '[role="combobox"]', '[contenteditable="true"]', '[onclick]'
  ].join(',');

  const isVisible = (el) => {{
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) {{
      return false;
    }}
    const rect = el.getBoundingClientRect();
    return rect.width >= 2 && rect.height >= 2;
  }};

  const cleanText = (s, lim = 120) => {{
    const t = String(s || '').replace(/\\s+/g, ' ').trim();
    return t.length > lim ? t.slice(0, lim - 1) + '…' : t;
  }};

  const elements = [];
  let counter = 0;

  const scanRoot = (root, framePrefix = '') => {{
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('[data-nekopilot-ref]').forEach((n) => n.removeAttribute('data-nekopilot-ref'));
    const nodes = root.querySelectorAll(INTERACTIVE_SEL);
    for (const el of nodes) {{
      if (elements.length >= 220) break;
      if (!isVisible(el)) continue;
      counter += 1;
      const refId = 'e' + counter;
      el.setAttribute('data-nekopilot-ref', refId);
      const tag = (el.tagName || '').toLowerCase();
      const role = el.getAttribute('role') || tag;
      const type = (el.getAttribute('type') || '').toLowerCase();
      const isPwd = tag === 'input' && type === 'password';
      const rect = el.getBoundingClientRect();
      let label = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder') || '';
      if (!label && el.id && root.querySelector) {{
        try {{
          const lbl = root.querySelector('label[for="' + CSS.escape(el.id) + '"]');
          if (lbl) label = lbl.innerText || lbl.textContent || '';
        }} catch (_) {{}}
      }}
      const text = cleanText(el.innerText || el.textContent || label || el.getAttribute('value') || '', 100);
      const item = {{
        ref: '@' + refId,
        tag,
        role,
        text: isPwd ? '***' : text,
        rect: {{
          x: Math.round(rect.left),
          y: Math.round(rect.top),
          w: Math.round(rect.width),
          h: Math.round(rect.height),
        }},
      }};
      if (framePrefix) item.frame = framePrefix;
      if (type) item.type = type;
      if (label && label !== text) item.label = cleanText(label, 80);
      if (tag === 'a' && el.href) item.href = cleanText(el.href, 140);
      if (tag === 'input' || tag === 'textarea' || tag === 'select') {{
        if (type === 'checkbox' || type === 'radio') {{
          item.checked = Boolean(el.checked);
        }} else if (isPwd) {{
          item.value = el.value ? '***' : '';
        }} else {{
          const val = cleanText(el.value || '', 80);
          if (val) item.value = val;
        }}
        if (el.disabled) item.disabled = true;
      }}
      elements.push(item);
    }}
    if (INCLUDE_IFRAMES) {{
      const iframes = root.querySelectorAll('iframe');
      let fIdx = 0;
      for (const fr of iframes) {{
        fIdx += 1;
        try {{
          if (fr.contentDocument) scanRoot(fr.contentDocument, framePrefix + 'iframe#' + fIdx);
        }} catch (_) {{}}
      }}
    }}
  }};

  if (MODE !== 'text') {{
    scanRoot(document);
  }}

  let pageText = '';
  let textTruncated = false;
  if (MODE !== 'interactive' || elements.length === 0) {{
    const raw = (document.body && document.body.innerText) ? document.body.innerText : '';
    const normalized = raw.replace(/\\n{{3,}}/g, '\\n\\n').trim();
    if (normalized.length > MAX_CHARS) {{
      pageText = normalized.slice(0, MAX_CHARS);
      textTruncated = true;
    }} else {{
      pageText = normalized;
    }}
  }} else {{
    const raw = (document.body && document.body.innerText) ? document.body.innerText : '';
    const normalized = raw.replace(/\\n{{3,}}/g, '\\n\\n').trim();
    const previewLim = Math.min(MAX_CHARS, 3000);
    if (normalized.length > previewLim) {{
      pageText = normalized.slice(0, previewLim);
      textTruncated = true;
    }} else {{
      pageText = normalized;
    }}
  }}

  return {{
    url: window.location.href,
    title: document.title || '',
    viewport: {{
      width: window.innerWidth,
      height: window.innerHeight,
      scroll_x: Math.round(window.scrollX),
      scroll_y: Math.round(window.scrollY),
      scroll_height: document.documentElement ? document.documentElement.scrollHeight : 0,
    }},
    element_count: elements.length,
    elements,
    text: pageText,
    text_truncated: textTruncated,
  }};
}})()"""


class _CdpConnection:
    """Async CDP WebSocket client bound to a single browser tab with console/network log capture."""

    def __init__(self, ws_url: str, tab_id: str) -> None:
        self.ws_url = ws_url
        self.tab_id = tab_id
        self._ws: Any = None
        self._reader_task: asyncio.Task[None] | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._logs: deque[dict[str, Any]] = deque(maxlen=200)
        self._lock = asyncio.Lock()

    @property
    def is_open(self) -> bool:
        if self._ws is None:
            return False
        state = getattr(self._ws, "state", None)
        if state is not None:
            return str(state).endswith("OPEN") or getattr(state, "name", "") == "OPEN"
        return not bool(getattr(self._ws, "closed", False))

    async def connect(self) -> None:
        import websockets  # type: ignore

        async with self._lock:
            if self.is_open:
                return
            await self.close_unlocked()
            self._ws = await websockets.connect(
                self.ws_url,
                max_size=24 * 1024 * 1024,
                open_timeout=8.0,
                ping_interval=20.0,
                ping_timeout=20.0,
            )
            self._reader_task = asyncio.create_task(self._read_loop())

        for method in ("Page.enable", "Runtime.enable", "DOM.enable", "Network.enable", "Log.enable"):
            try:
                await self.send(method, {}, timeout=5.0)
            except Exception:
                pass

    async def close_unlocked(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except BaseException:
                pass
            self._reader_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("CDP connection closed."))
        self._pending.clear()

    async def close(self) -> None:
        async with self._lock:
            await self.close_unlocked()

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if "id" in msg:
                    cmd_id = int(msg["id"])
                    fut = self._pending.pop(cmd_id, None)
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            err = msg["error"]
                            fut.set_exception(
                                RuntimeError(f"CDP error {err.get('code')}: {err.get('message')}")
                            )
                        else:
                            fut.set_result(msg.get("result") or {})
                elif "method" in msg:
                    self._handle_event(str(msg["method"]), msg.get("params") or {})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(ConnectionError(f"CDP websocket disconnected: {exc}"))
            self._pending.clear()

    def _handle_event(self, method: str, params: dict[str, Any]) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        if method == "Runtime.consoleAPICalled":
            level = str(params.get("type") or "log").lower()
            parts: list[str] = []
            for arg in params.get("args") or []:
                if "value" in arg:
                    parts.append(str(arg["value"]))
                elif "description" in arg:
                    parts.append(str(arg["description"]))
                else:
                    parts.append(str(arg.get("type", "")))
            text = redact_secrets_in_text(" ".join(parts))[:500]
            self._logs.append({"ts": ts, "kind": "console", "level": level, "text": text})
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc_obj = details.get("exception") or {}
            text = str(exc_obj.get("description") or details.get("text") or "Uncaught exception")
            self._logs.append(
                {"ts": ts, "kind": "console", "level": "error", "text": redact_secrets_in_text(text)[:500]}
            )
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            level = str(entry.get("level") or "info").lower()
            text = redact_secrets_in_text(str(entry.get("text") or ""))[:500]
            url = redact_secrets_in_text(str(entry.get("url") or ""))[:200]
            self._logs.append({"ts": ts, "kind": "console", "level": level, "text": text, "url": url})
        elif method == "Network.responseReceived":
            resp = params.get("response") or {}
            status = int(resp.get("status") or 0)
            if status >= 400:
                url = redact_secrets_in_text(str(resp.get("url") or ""))[:260]
                self._logs.append(
                    {
                        "ts": ts,
                        "kind": "network",
                        "level": "error" if status >= 500 else "warning",
                        "status": status,
                        "url": url,
                        "text": f"HTTP {status} {resp.get('statusText', '')}".strip(),
                    }
                )
        elif method == "Network.loadingFailed":
            err_text = str(params.get("errorText") or "Network loading failed")
            self._logs.append(
                {
                    "ts": ts,
                    "kind": "network",
                    "level": "error",
                    "text": redact_secrets_in_text(err_text)[:300],
                    "resource_type": str(params.get("type") or ""),
                }
            )

    async def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 20.0) -> dict[str, Any]:
        if not self.is_open:
            await self.connect()
        self._next_id += 1
        cmd_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[cmd_id] = fut
        payload = json.dumps({"id": cmd_id, "method": method, "params": params or {}})
        try:
            await self._ws.send(payload)
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(cmd_id, None)
            raise

    def get_logs(self, *, kind: str = "all", only_errors: bool = False, limit: int = 50, clear: bool = False) -> list[dict[str, Any]]:
        entries = list(self._logs)
        if clear:
            self._logs.clear()
        out: list[dict[str, Any]] = []
        for item in entries:
            if kind != "all" and item.get("kind") != kind:
                continue
            if only_errors and item.get("level") not in ("error", "warning", "warn"):
                continue
            out.append(item)
        return out[-max(1, min(limit, 200)) :]


class BrowserSessionManager:
    """Manages local Chromium lifecycle (managed or attach), active tab selection, and CDP connections."""

    def __init__(self, runtime: RuntimeState) -> None:
        self._runtime = runtime
        self._cfg = runtime.config.modules.browser
        self._guard = BrowserGuard(runtime.config)
        self._proc: subprocess.Popen[Any] | None = None
        self._active_tab_id: str = ""
        self._conns: dict[str, _CdpConnection] = {}
        self._download_configured = False
        self._init_lock = asyncio.Lock()

    @property
    def guard(self) -> BrowserGuard:
        return self._guard

    @property
    def base_url(self) -> str:
        return f"{_HTTP_SCHEME}://{_LOOPBACK_HOST}:{int(self._cfg.debug_port)}"

    def _resolve_download_dir(self) -> Path:
        raw = (self._cfg.download_dir or "").strip()
        if raw:
            p = Path(raw).expanduser()
            if not p.is_absolute():
                p = (self._runtime.config.base_dir / p).resolve()
            p.mkdir(parents=True, exist_ok=True)
            return p
        today = datetime.now().strftime("%Y-%m-%d")
        roots = self._runtime.config.resolved_allowed_roots()
        if roots:
            first_root = next(iter(roots.values()))
            dl = first_root / today / "downloads"
        else:
            dl = self._runtime.config.resolved_cache_dir() / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        return dl

    async def _probe_cdp_version(self) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{self.base_url}/json/version")
                if resp.status_code == 200:
                    return resp.json()
        except Exception:
            return None
        return None

    async def ensure_browser_ready(self) -> dict[str, Any]:
        """Ensure the local Chromium CDP endpoint is reachable (auto-launches in 'managed' mode)."""
        async with self._init_lock:
            ver = await self._probe_cdp_version()
            if ver is not None:
                return ver

            if self._cfg.mode == "attach":
                raise SandboxViolationError(
                    "BROWSER_SESSION_ERROR",
                    f"Cannot connect to existing browser debugging port at {self.base_url}. "
                    f"Start Edge/Chrome with '--remote-debugging-port={self._cfg.debug_port}' "
                    "or switch modules.browser.mode to 'managed'.",
                )

            exe = discover_local_chromium_executable(self._cfg.executable_path)
            profile_dir = self._runtime.config.resolved_cache_dir() / "browser_profile"
            profile_dir.mkdir(parents=True, exist_ok=True)

            from nekopilot.security.auth import scrub_internal_secrets_env

            args = [
                exe,
                f"--remote-debugging-port={int(self._cfg.debug_port)}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--window-size=1280,860",
            ]
            if self._cfg.headless:
                args.append("--headless=new")
            args.append("about:blank")

            popen_kwargs: dict[str, Any] = {
                "shell": False,
                "close_fds": True,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "env": scrub_internal_secrets_env(self._runtime.config.auth),
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

            self._proc = subprocess.Popen(args, **popen_kwargs)
            self._runtime.track_managed_process(self._proc.pid, "browser", exe)
            self._download_configured = False

            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                ver = await self._probe_cdp_version()
                if ver is not None:
                    return ver
                await asyncio.sleep(0.25)

            raise SandboxViolationError(
                "BROWSER_SESSION_ERROR",
                f"Launched browser ({exe}) but CDP endpoint {self.base_url} did not respond within 12s.",
            )

    async def list_page_tabs(self) -> list[dict[str, Any]]:
        await self.ensure_browser_ready()
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{self.base_url}/json/list")
            resp.raise_for_status()
            raw_targets = resp.json()

        tabs: list[dict[str, Any]] = []
        for t in raw_targets:
            if t.get("type") != "page":
                continue
            ws_url = str(t.get("webSocketDebuggerUrl") or "")
            if not ws_url:
                continue
            tabs.append(
                {
                    "tab_id": str(t.get("id") or ""),
                    "title": str(t.get("title") or ""),
                    "url": str(t.get("url") or ""),
                    "ws_url": ws_url,
                }
            )
        return tabs

    async def create_tab(self, url: str = "about:blank") -> dict[str, Any]:
        safe_url = self._guard.validate_url(url) if url else "about:blank"
        await self.ensure_browser_ready()
        encoded = quote(safe_url, safe="")
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.put(f"{self.base_url}/json/new?{encoded}")
            if resp.status_code == 405:
                resp = await client.get(f"{self.base_url}/json/new?{encoded}")
            resp.raise_for_status()
            t = resp.json()
        tab_id = str(t.get("id") or "")
        if tab_id:
            self._active_tab_id = tab_id
        return {
            "tab_id": tab_id,
            "title": str(t.get("title") or ""),
            "url": str(t.get("url") or safe_url),
            "ws_url": str(t.get("webSocketDebuggerUrl") or ""),
        }

    async def activate_tab(self, tab_id: str) -> dict[str, Any]:
        tabs = await self.list_page_tabs()
        matched = next((t for t in tabs if t["tab_id"] == tab_id), None)
        if matched is None:
            raise ValueError(f"Tab '{tab_id}' not found. Call browser_tabs(action='list') first.")
        async with httpx.AsyncClient(timeout=4.0) as client:
            try:
                await client.get(f"{self.base_url}/json/activate/{tab_id}")
            except Exception:
                pass
        self._active_tab_id = tab_id
        return matched

    async def close_tab(self, tab_id: str) -> None:
        conn = self._conns.pop(tab_id, None)
        if conn is not None:
            await conn.close()
        async with httpx.AsyncClient(timeout=4.0) as client:
            await client.get(f"{self.base_url}/json/close/{tab_id}")
        if self._active_tab_id == tab_id:
            self._active_tab_id = ""

    async def get_active_conn(self, tab_id: str = "") -> tuple[dict[str, Any], _CdpConnection]:
        tabs = await self.list_page_tabs()
        if not tabs:
            created = await self.create_tab("about:blank")
            tabs = [created]

        target_id = (tab_id or "").strip() or self._active_tab_id
        target = next((t for t in tabs if t["tab_id"] == target_id), None)
        if target is None:
            target = tabs[0]
        self._active_tab_id = target["tab_id"]

        conn = self._conns.get(target["tab_id"])
        if conn is None or conn.ws_url != target["ws_url"]:
            if conn is not None:
                await conn.close()
            conn = _CdpConnection(target["ws_url"], target["tab_id"])
            self._conns[target["tab_id"]] = conn
        await conn.connect()

        if not self._download_configured:
            try:
                dl_dir = str(self._resolve_download_dir())
                await conn.send(
                    "Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": dl_dir, "eventsEnabled": False},
                    timeout=4.0,
                )
                self._download_configured = True
            except Exception:
                pass

        return target, conn

    async def eval_json(self, conn: _CdpConnection, expression: str, *, await_promise: bool = True) -> Any:
        timeout = float(self._cfg.action_timeout_sec)
        res = await conn.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            exc_obj = details.get("exception") or {}
            msg = str(exc_obj.get("description") or details.get("text") or "JavaScript evaluation error")
            raise RuntimeError(redact_secrets_in_text(msg))
        remote = res.get("result") or {}
        if "value" in remote:
            return remote["value"]
        return remote.get("description")


_ACTIVE_BROWSER_MANAGERS: set[BrowserSessionManager] = set()


async def shutdown_managed_browsers() -> None:
    """Cleanly terminate all NekoPilot-managed Chromium sessions during server shutdown."""
    managers = list(_ACTIVE_BROWSER_MANAGERS)
    _ACTIVE_BROWSER_MANAGERS.clear()
    for mgr in managers:
        try:
            await mgr.close()
        except Exception:
            pass


def register_browser_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.browser
    if not cfg.enabled:
        return

    turbo = runtime.config.server.turbo_mode
    mgr = BrowserSessionManager(runtime)
    _ACTIVE_BROWSER_MANAGERS.add(mgr)
    path_guard = PathGuard(runtime.config)
    disabled = set(cfg.disabled_tools)
    panic_hk = runtime.config.server.panic_hotkey or "Ctrl+Alt+Shift+K"

    def _enabled(name: str) -> bool:
        return name not in disabled

    def _notify_browser(label: str) -> None:
        if cfg.headless:
            return
        notify_gui_control_activity(
            enabled=bool(runtime.config.modules.gui.show_control_indicator),
            action_label=f"浏览器 · {label}",
            panic_hotkey=panic_hk,
            fullscreen=False,
        )

    if _enabled("browser_tabs"):

        @mcp.tool(
            name="browser_tabs",
            description=(
                "Manage local Chromium browser session and tabs via native CDP: "
                "action='list' | 'new' | 'switch' | 'close' | 'status'. "
                "Automatically launches the isolated NekoPilot-managed Edge/Chrome profile in 'managed' mode."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_tabs")
        async def browser_tabs(
            action: Literal["list", "new", "switch", "close", "status"] = "list",
            tab_id: str = "",
            url: str = "",
        ) -> dict[str, Any]:
            if action == "status":
                ver = await mgr.ensure_browser_ready()
                tabs = await mgr.list_page_tabs()
                return {
                    "mode": cfg.mode,
                    "debug_port": cfg.debug_port,
                    "headless": cfg.headless,
                    "browser": ver.get("Browser", ""),
                    "active_tab_id": mgr._active_tab_id or (tabs[0]["tab_id"] if tabs else ""),
                    "tab_count": len(tabs),
                }
            if action == "list":
                tabs = await mgr.list_page_tabs()
                active_id = mgr._active_tab_id or (tabs[0]["tab_id"] if tabs else "")
                return {
                    "count": len(tabs),
                    "active_tab_id": active_id,
                    "tabs": [
                        {
                            "tab_id": t["tab_id"],
                            "title": t["title"],
                            "url": t["url"],
                            "active": t["tab_id"] == active_id,
                        }
                        for t in tabs
                    ],
                }
            if action == "new":
                _notify_browser("新建标签页")
                created = await mgr.create_tab(url or "about:blank")
                return {
                    "action": "new",
                    "tab": {"tab_id": created["tab_id"], "title": created["title"], "url": created["url"]},
                }
            if action == "switch":
                if not tab_id.strip():
                    raise ValueError("tab_id is required for action='switch'.")
                switched = await mgr.activate_tab(tab_id.strip())
                return {
                    "action": "switch",
                    "tab": {"tab_id": switched["tab_id"], "title": switched["title"], "url": switched["url"]},
                }
            if action == "close":
                target_id = tab_id.strip() or mgr._active_tab_id
                if not target_id:
                    raise ValueError("tab_id is required when no active tab is selected.")
                await mgr.close_tab(target_id)
                return {"action": "close", "closed_tab_id": target_id}
            raise ValueError(f"Unsupported browser_tabs action: {action}")

    if _enabled("browser_navigate"):

        @mcp.tool(
            name="browser_navigate",
            description=(
                "Navigate the active browser tab to a validated URL, or perform history actions "
                "(action='back' | 'forward' | 'reload'). Enforces domain allowlist/denylist and always blocks "
                "NekoPilot's local Admin Plane port."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_navigate")
        async def browser_navigate(
            url: str = "",
            action: Literal["goto", "back", "forward", "reload"] = "goto",
            wait_sec: float = 1.2,
            tab_id: str = "",
        ) -> dict[str, Any]:
            tab, conn = await mgr.get_active_conn(tab_id)
            if action == "goto":
                safe_url = mgr.guard.validate_url(url)
                _notify_browser("打开页面")
                nav = await conn.send("Page.navigate", {"url": safe_url}, timeout=float(cfg.action_timeout_sec))
                if nav.get("errorText"):
                    raise RuntimeError(f"Navigation failed: {nav['errorText']}")
            elif action == "reload":
                _notify_browser("刷新页面")
                await conn.send("Page.reload", {"ignoreCache": False}, timeout=float(cfg.action_timeout_sec))
            elif action in ("back", "forward"):
                _notify_browser("后退" if action == "back" else "前进")
                hist = await conn.send("Page.getNavigationHistory", {}, timeout=6.0)
                idx = int(hist.get("currentIndex") or 0)
                entries = hist.get("entries") or []
                target_idx = idx - 1 if action == "back" else idx + 1
                if target_idx < 0 or target_idx >= len(entries):
                    return {"tab_id": tab["tab_id"], "action": action, "moved": False, "url": tab["url"]}
                entry_url = str(entries[target_idx].get("url") or "")
                if entry_url:
                    mgr.guard.validate_url(entry_url)
                await conn.send("Page.navigateToHistoryEntry", {"entryId": entries[target_idx]["id"]})

            await asyncio.sleep(max(0.1, min(float(wait_sec), 10.0)))
            info = await mgr.eval_json(
                conn, "({url: window.location.href, title: document.title || '', readyState: document.readyState})"
            )
            return {
                "tab_id": tab["tab_id"],
                "action": action,
                "url": str((info or {}).get("url") or ""),
                "title": str((info or {}).get("title") or ""),
                "ready_state": str((info or {}).get("readyState") or ""),
            }

    if _enabled("browser_snapshot"):

        @mcp.tool(
            name="browser_snapshot",
            description=(
                "Extract a pure-text semantic snapshot of the active browser tab: page URL, title, viewport scroll info, "
                "condensed visible text, and an indexed list of interactive elements (@e1, @e2, ...) for use with "
                "browser_click / browser_type / browser_select. Password fields are automatically masked. "
                "Preferred first step for Web MCP hosts."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "browser", "browser_snapshot")
        async def browser_snapshot(
            mode: Literal["interactive", "text", "full"] = "interactive",
            max_chars: int = 12000,
            include_iframes: bool = False,
            tab_id: str = "",
        ) -> dict[str, Any]:
            tab, conn = await mgr.get_active_conn(tab_id)
            clamped_chars = max(500, min(int(max_chars), 40000))
            data = await mgr.eval_json(conn, _build_snapshot_js(mode, clamped_chars, include_iframes))
            if not isinstance(data, dict):
                raise RuntimeError("Failed to collect page snapshot.")
            data["tab_id"] = tab["tab_id"]
            if "text" in data and isinstance(data["text"], str):
                data["text"] = redact_secrets_in_text(data["text"])
            return data

    if _enabled("browser_screenshot"):

        @mcp.tool(
            name="browser_screenshot",
            description=(
                "Capture a silent background screenshot of the active browser page (or a specific @eN / CSS element) via CDP "
                "without focusing the window. Supports full_page=true, copy_to_clipboard=true, and analyze_prompt "
                "(routes through Vision Bridge or local Windows OCR to return pure text on Web MCP hosts that strip images)."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_screenshot")
        async def browser_screenshot(
            full_page: bool = False,
            ref: str = "",
            selector: str = "",
            format: Literal["jpeg", "png"] = "jpeg",
            quality: int = 75,
            max_width: int = 1280,
            copy_to_clipboard: bool = False,
            analyze_prompt: str = "",
            tab_id: str = "",
        ) -> list[ImageContent | TextContent] | dict[str, Any]:
            if copy_to_clipboard and not (runtime.config.modules.gui.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy screenshots.",
                )
            tab, conn = await mgr.get_active_conn(tab_id)
            params: dict[str, Any] = {"format": "png", "fromSurface": True}
            if ref.strip() or selector.strip():
                css_sel = _resolve_target_selector(ref, selector)
                box = await mgr.eval_json(
                    conn,
                    f"""(() => {{
                      const el = document.querySelector({json.dumps(css_sel)});
                      if (!el) return null;
                      el.scrollIntoView({{block: 'center', inline: 'center'}});
                      const r = el.getBoundingClientRect();
                      return {{x: r.left + window.scrollX, y: r.top + window.scrollY, width: r.width, height: r.height}};
                    }})()""",
                )
                if not box or box.get("width", 0) <= 0 or box.get("height", 0) <= 0:
                    raise SandboxViolationError(
                        "BROWSER_ELEMENT_NOT_FOUND",
                        f"Element not found or invisible for target '{ref or selector}'.",
                    )
                params["clip"] = {
                    "x": float(box["x"]),
                    "y": float(box["y"]),
                    "width": float(box["width"]),
                    "height": float(box["height"]),
                    "scale": 1,
                }
            elif full_page:
                params["captureBeyondViewport"] = True

            shot = await conn.send("Page.captureScreenshot", params, timeout=float(cfg.action_timeout_sec))

            def _process_browser_screenshot() -> tuple[bytes, str, dict[str, Any], bool]:
                raw_png = base64.b64decode(shot["data"])
                from PIL import Image as PILImage  # type: ignore

                with PILImage.open(io.BytesIO(raw_png)) as opened:
                    opened.load()
                    pil_img = opened.copy()

                orig_w, orig_h = pil_img.width, pil_img.height
                out_dir = runtime.config.resolved_cache_dir() / "tmp" / "screenshots"
                out_dir.mkdir(parents=True, exist_ok=True)
                saved_png = out_dir / f"latest_browser_{tab['tab_id'][:8]}.png"
                saved_png.write_bytes(raw_png)

                copied = copy_pil_image_to_clipboard(pil_img) if copy_to_clipboard else False
                raw_enc, actual_fmt, out_w, out_h = encode_pil_image(
                    pil_img, format, quality, max_width, max_bytes=300_000
                )
                meta_out: dict[str, Any] = {
                    "tab_id": tab["tab_id"],
                    "url": tab["url"],
                    "title": tab["title"],
                    "full_page": full_page,
                    "original_size": {"width": orig_w, "height": orig_h},
                    "image_size": {"width": out_w, "height": out_h},
                    "format": actual_fmt,
                    "bytes": len(raw_enc),
                    "saved_path": str(saved_png),
                }
                if copy_to_clipboard:
                    meta_out["copied_to_clipboard"] = copied

                if analyze_prompt.strip():
                    mime = "image/png" if actual_fmt == "png" else "image/jpeg"
                    meta_out["vision"] = analyze_image_via_vision_bridge(raw_enc, mime, analyze_prompt.strip())
                    meta_out["ocr"] = run_winrt_ocr(str(saved_png), scale_x=1.0, scale_y=1.0)
                    return raw_enc, actual_fmt, meta_out, True
                return raw_enc, actual_fmt, meta_out, False

            raw_enc, actual_fmt, meta, return_meta_only = await asyncio.to_thread(_process_browser_screenshot)
            if return_meta_only:
                return meta

            img_content = Image(data=raw_enc, format=actual_fmt).to_image_content()
            return [img_content, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]

    if _enabled("browser_click"):

        @mcp.tool(
            name="browser_click",
            description=(
                "Click, double-click, or right-click an element in the active browser tab by @eN ref "
                "(from browser_snapshot) or CSS selector. Automatically scrolls element into view and dispatches "
                "real CDP mouse events."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_click")
        async def browser_click(
            ref: str = "",
            selector: str = "",
            double_click: bool = False,
            right_click: bool = False,
            tab_id: str = "",
        ) -> dict[str, Any]:
            css_sel = _resolve_target_selector(ref, selector)
            tab, conn = await mgr.get_active_conn(tab_id)
            _notify_browser(f"点击 {ref or selector}")
            pt = await mgr.eval_json(
                conn,
                f"""(() => {{
                  const el = document.querySelector({json.dumps(css_sel)});
                  if (!el) return null;
                  el.scrollIntoView({{block: 'center', inline: 'center'}});
                  const r = el.getBoundingClientRect();
                  return {{
                    x: Math.round(r.left + r.width / 2),
                    y: Math.round(r.top + r.height / 2),
                    tag: (el.tagName || '').toLowerCase(),
                    text: String(el.innerText || el.textContent || '').trim().slice(0, 80),
                  }};
                }})()""",
            )
            if not pt:
                raise SandboxViolationError(
                    "BROWSER_ELEMENT_NOT_FOUND",
                    f"Element not found for '{ref or selector}'. Call browser_snapshot to refresh refs.",
                )

            button = "right" if right_click else "left"
            clicks = 2 if double_click else 1
            x, y = float(pt["x"]), float(pt["y"])
            await conn.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            for idx in range(1, clicks + 1):
                await conn.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": idx},
                )
                await conn.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": idx},
                )
            await asyncio.sleep(0.2)
            info = await mgr.eval_json(conn, "({url: window.location.href, title: document.title || ''})")
            return {
                "tab_id": tab["tab_id"],
                "clicked": ref or selector,
                "tag": pt.get("tag", ""),
                "text": pt.get("text", ""),
                "x": pt["x"],
                "y": pt["y"],
                "url": str((info or {}).get("url") or ""),
                "title": str((info or {}).get("title") or ""),
            }

    if _enabled("browser_type"):

        @mcp.tool(
            name="browser_type",
            description=(
                "Focus an input/textarea/contenteditable element by @eN ref or CSS selector and type text "
                "(supports Unicode, React/Vue controlled inputs, optional clear before typing, and press_enter=true)."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_type")
        async def browser_type(
            text: str,
            ref: str = "",
            selector: str = "",
            clear: bool = True,
            press_enter: bool = False,
            tab_id: str = "",
        ) -> dict[str, Any]:
            if len(text) > 20_000:
                raise SandboxViolationError("TEXT_TOO_LONG", "Input text exceeds 20,000 characters.")
            css_sel = _resolve_target_selector(ref, selector)
            tab, conn = await mgr.get_active_conn(tab_id)
            _notify_browser(f"输入文本 {ref or selector}")
            focused = await mgr.eval_json(
                conn,
                f"""(() => {{
                  const el = document.querySelector({json.dumps(css_sel)});
                  if (!el) return null;
                  el.scrollIntoView({{block: 'center', inline: 'center'}});
                  el.focus();
                  if ({json.dumps(bool(clear))}) {{
                    if (el.isContentEditable) {{
                      el.textContent = '';
                    }} else if ('value' in el) {{
                      const proto = el.tagName === 'TEXTAREA'
                        ? window.HTMLTextAreaElement.prototype
                        : window.HTMLInputElement.prototype;
                      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                      if (setter) setter.call(el, ''); else el.value = '';
                      el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    }}
                  }}
                  return {{ tag: (el.tagName || '').toLowerCase(), type: (el.type || '').toLowerCase() }};
                }})()""",
            )
            if not focused:
                raise SandboxViolationError(
                    "BROWSER_ELEMENT_NOT_FOUND",
                    f"Input element not found for '{ref or selector}'. Call browser_snapshot to refresh refs.",
                )

            if text:
                await conn.send("Input.insertText", {"text": text}, timeout=float(cfg.action_timeout_sec))
                await mgr.eval_json(
                    conn,
                    f"""(() => {{
                      const el = document.querySelector({json.dumps(css_sel)});
                      if (el) {{
                        el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                      }}
                    }})()""",
                )
            if press_enter:
                kdef = _KEY_DEFINITIONS["enter"]
                await conn.send(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "rawKeyDown",
                        "key": kdef["key"],
                        "code": kdef["code"],
                        "windowsVirtualKeyCode": kdef["keyCode"],
                        "nativeVirtualKeyCode": kdef["keyCode"],
                    },
                )
                await conn.send(
                    "Input.dispatchKeyEvent",
                    {"type": "char", "text": "\r", "unmodifiedText": "\r"},
                )
                await conn.send(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": kdef["key"],
                        "code": kdef["code"],
                        "windowsVirtualKeyCode": kdef["keyCode"],
                        "nativeVirtualKeyCode": kdef["keyCode"],
                    },
                )
                await asyncio.sleep(0.2)

            return {
                "tab_id": tab["tab_id"],
                "target": ref or selector,
                "chars_typed": len(text),
                "cleared": clear,
                "enter_pressed": press_enter,
            }

    if _enabled("browser_select"):

        @mcp.tool(
            name="browser_select",
            description=(
                "Select an option in a <select> dropdown (by value or visible label) or set a checkbox/radio "
                "checked state by @eN ref or CSS selector."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_select")
        async def browser_select(
            ref: str = "",
            selector: str = "",
            value: str = "",
            label: str = "",
            checked: bool | None = None,
            tab_id: str = "",
        ) -> dict[str, Any]:
            css_sel = _resolve_target_selector(ref, selector)
            tab, conn = await mgr.get_active_conn(tab_id)
            _notify_browser(f"选择控件 {ref or selector}")
            res = await mgr.eval_json(
                conn,
                f"""(() => {{
                  const el = document.querySelector({json.dumps(css_sel)});
                  if (!el) return {{ found: false }};
                  el.scrollIntoView({{block: 'center', inline: 'center'}});
                  const tag = (el.tagName || '').toLowerCase();
                  if (tag === 'select') {{
                    const wantVal = {json.dumps(value)};
                    const wantLbl = {json.dumps(label)};
                    let matched = null;
                    for (const opt of el.options) {{
                      if ((wantVal && opt.value === wantVal) || (wantLbl && opt.text.trim() === wantLbl)) {{
                        matched = opt;
                        break;
                      }}
                    }}
                    if (!matched) return {{ found: true, ok: false, error: 'Option not found' }};
                    el.value = matched.value;
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    return {{ found: true, ok: true, value: matched.value, label: matched.text.trim() }};
                  }}
                  if (tag === 'input' && (el.type === 'checkbox' || el.type === 'radio')) {{
                    const wantChecked = {json.dumps(checked)};
                    el.checked = wantChecked === null ? !el.checked : Boolean(wantChecked);
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    return {{ found: true, ok: true, checked: el.checked }};
                  }}
                  return {{ found: true, ok: false, error: 'Element is not a select, checkbox, or radio input' }};
                }})()""",
            )
            if not res or not res.get("found"):
                raise SandboxViolationError(
                    "BROWSER_ELEMENT_NOT_FOUND", f"Element not found for '{ref or selector}'."
                )
            if not res.get("ok"):
                raise ValueError(str(res.get("error") or "Select action failed."))
            res["tab_id"] = tab["tab_id"]
            return res

    if _enabled("browser_scroll_and_key"):

        @mcp.tool(
            name="browser_scroll_and_key",
            description=(
                "Scroll the active browser page (or a target container by @eN/selector) by scroll_y/scroll_x pixels, "
                "and/or press a key combination (e.g. ['Enter'], ['Escape'], ['Control', 'a'], ['PageDown'])."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_scroll_and_key")
        async def browser_scroll_and_key(
            scroll_y: int = 0,
            scroll_x: int = 0,
            ref: str = "",
            selector: str = "",
            keys: list[str] | None = None,
            tab_id: str = "",
        ) -> dict[str, Any]:
            if scroll_y == 0 and scroll_x == 0 and not keys:
                raise ValueError("Provide non-zero scroll_y/scroll_x or non-empty keys.")
            tab, conn = await mgr.get_active_conn(tab_id)
            out: dict[str, Any] = {"tab_id": tab["tab_id"]}

            if scroll_y != 0 or scroll_x != 0:
                if ref.strip() or selector.strip():
                    css_sel = _resolve_target_selector(ref, selector)
                    pos = await mgr.eval_json(
                        conn,
                        f"""(() => {{
                          const el = document.querySelector({json.dumps(css_sel)});
                          if (!el) return null;
                          el.scrollBy({int(scroll_x)}, {int(scroll_y)});
                          return {{ scroll_left: Math.round(el.scrollLeft), scroll_top: Math.round(el.scrollTop) }};
                        }})()""",
                    )
                    if not pos:
                        raise SandboxViolationError(
                            "BROWSER_ELEMENT_NOT_FOUND", f"Scroll container not found for '{ref or selector}'."
                        )
                    out["scrolled"] = pos
                else:
                    pos = await mgr.eval_json(
                        conn,
                        f"""(() => {{
                          window.scrollBy({int(scroll_x)}, {int(scroll_y)});
                          return {{
                            scroll_x: Math.round(window.scrollX),
                            scroll_y: Math.round(window.scrollY),
                            scroll_height: document.documentElement ? document.documentElement.scrollHeight : 0,
                          }};
                        }})()""",
                    )
                    out["scrolled"] = pos

            if keys:
                mod_mask = 0
                main_keys: list[str] = []
                for k in keys:
                    low = k.strip().lower()
                    if low in _MODIFIER_BITS:
                        mod_mask |= _MODIFIER_BITS[low]
                    elif low:
                        main_keys.append(k.strip())
                for k in main_keys:
                    low = k.lower()
                    kdef = _KEY_DEFINITIONS.get(low)
                    if kdef:
                        key_name, code_name, vk = kdef["key"], kdef["code"], kdef["keyCode"]
                        ch_text = kdef.get("text", "")
                    elif len(k) == 1:
                        key_name = k
                        code_name = f"Key{k.upper()}" if k.isalpha() else f"Digit{k}" if k.isdigit() else ""
                        vk = ord(k.upper())
                        ch_text = k if mod_mask in (0, 8) else ""
                    else:
                        key_name, code_name, vk, ch_text = k, k, 0, ""
                    await conn.send(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "rawKeyDown",
                            "key": key_name,
                            "code": code_name,
                            "modifiers": mod_mask,
                            "windowsVirtualKeyCode": vk,
                            "nativeVirtualKeyCode": vk,
                        },
                    )
                    if ch_text:
                        await conn.send(
                            "Input.dispatchKeyEvent",
                            {"type": "char", "text": ch_text, "unmodifiedText": ch_text, "modifiers": mod_mask},
                        )
                    await conn.send(
                        "Input.dispatchKeyEvent",
                        {
                            "type": "keyUp",
                            "key": key_name,
                            "code": code_name,
                            "modifiers": mod_mask,
                            "windowsVirtualKeyCode": vk,
                            "nativeVirtualKeyCode": vk,
                        },
                    )
                out["keys_sent"] = keys
            return out

    if _enabled("browser_wait"):

        @mcp.tool(
            name="browser_wait",
            description=(
                "Wait up to timeout_sec (max 30s) for a @eN/CSS selector, visible text substring, or URL substring "
                "to appear in the active browser tab."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "browser", "browser_wait")
        async def browser_wait(
            ref: str = "",
            selector: str = "",
            text: str = "",
            url_contains: str = "",
            timeout_sec: float = 10.0,
            tab_id: str = "",
        ) -> dict[str, Any]:
            if not any(x.strip() for x in (ref, selector, text, url_contains)):
                raise ValueError("Provide at least one of 'ref', 'selector', 'text', or 'url_contains'.")
            tab, conn = await mgr.get_active_conn(tab_id)
            css_sel = _resolve_target_selector(ref, selector) if (ref.strip() or selector.strip()) else ""
            max_wait = max(0.5, min(float(timeout_sec), 30.0))
            started = time.monotonic()
            deadline = started + max_wait

            while True:
                check = await mgr.eval_json(
                    conn,
                    f"""(() => {{
                      const sel = {json.dumps(css_sel)};
                      const txt = {json.dumps(text.strip().lower())};
                      const urlSub = {json.dumps(url_contains.strip().lower())};
                      const curUrl = window.location.href || '';
                      if (urlSub && !curUrl.toLowerCase().includes(urlSub)) return {{ ok: false, url: curUrl }};
                      if (sel) {{
                        const el = document.querySelector(sel);
                        if (!el) return {{ ok: false, url: curUrl }};
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 && r.height <= 0) return {{ ok: false, url: curUrl }};
                      }}
                      if (txt) {{
                        const bodyTxt = (document.body && document.body.innerText ? document.body.innerText : '').toLowerCase();
                        if (!bodyTxt.includes(txt)) return {{ ok: false, url: curUrl }};
                      }}
                      return {{ ok: true, url: curUrl, title: document.title || '' }};
                    }})()""",
                )
                if isinstance(check, dict) and check.get("ok"):
                    return {
                        "found": True,
                        "tab_id": tab["tab_id"],
                        "url": check.get("url", ""),
                        "title": check.get("title", ""),
                        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                    }
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return {
                        "found": False,
                        "timed_out": True,
                        "tab_id": tab["tab_id"],
                        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                    }
                await asyncio.sleep(min(0.35, rem))

    if _enabled("browser_upload_file"):

        @mcp.tool(
            name="browser_upload_file",
            description=(
                "Upload a local file (validated by NekoPilot filesystem PathGuard) directly into an <input type='file'> "
                "element via CDP DOM.setFileInputFiles without opening a native OS file picker dialog."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_upload_file")
        async def browser_upload_file(
            path: str,
            ref: str = "",
            selector: str = "",
            tab_id: str = "",
        ) -> dict[str, Any]:
            from nekopilot.modules.base import require_filesystem_read_access

            require_filesystem_read_access(runtime, "browser_upload_file")
            alias, resolved = path_guard.resolve_and_validate(path, allow_root=False)
            if not resolved.exists() or not resolved.is_file():
                raise FileNotFoundError(f"Upload file not found: {path}")
            css_sel = _resolve_target_selector(ref, selector)
            tab, conn = await mgr.get_active_conn(tab_id)
            _notify_browser(f"上传文件 {resolved.name}")

            doc = await conn.send("DOM.getDocument", {"depth": 1})
            root_node_id = int(doc["root"]["nodeId"])
            queried = await conn.send(
                "DOM.querySelector", {"nodeId": root_node_id, "selector": css_sel}
            )
            node_id = int(queried.get("nodeId") or 0)
            if node_id <= 0:
                raise SandboxViolationError(
                    "BROWSER_ELEMENT_NOT_FOUND",
                    f"File input element not found for '{ref or selector}'.",
                )
            await conn.send("DOM.setFileInputFiles", {"nodeId": node_id, "files": [str(resolved)]})
            return {
                "tab_id": tab["tab_id"],
                "uploaded": True,
                "path": path_guard.format_sandbox_path(alias, resolved),
                "target": ref or selector,
            }

    if _enabled("browser_eval_js"):

        @mcp.tool(
            name="browser_eval_js",
            description=(
                "Evaluate a JavaScript expression in the active browser tab and return the JSON-serializable result "
                "(secrets redacted). Requires modules.browser.allow_eval_js=true or Turbo Mode."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "browser", "browser_eval_js")
        async def browser_eval_js(expression: str, tab_id: str = "") -> dict[str, Any]:
            mgr.guard.check_eval_js_allowed()
            expr = (expression or "").strip()
            if not expr:
                raise ValueError("expression must be non-empty.")
            tab, conn = await mgr.get_active_conn(tab_id)
            value = await mgr.eval_json(conn, expr, await_promise=True)
            serialized = json.dumps(value, ensure_ascii=False, default=str)
            redacted = redact_secrets_in_text(serialized)
            truncated = len(redacted) > 20_000
            if truncated:
                redacted = redacted[:20_000] + "... (truncated)"
            return {
                "tab_id": tab["tab_id"],
                "result": redacted,
                "truncated": truncated,
            }

    if _enabled("browser_inspect_logs"):

        @mcp.tool(
            name="browser_inspect_logs",
            description=(
                "Inspect recent browser console messages, uncaught JS exceptions, and failed HTTP network responses "
                "(>=400) captured on the active tab (all sensitive tokens/headers redacted)."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "browser", "browser_inspect_logs")
        async def browser_inspect_logs(
            kind: Literal["all", "console", "network"] = "all",
            only_errors: bool = False,
            limit: int = 50,
            clear: bool = False,
            tab_id: str = "",
        ) -> dict[str, Any]:
            tab, conn = await mgr.get_active_conn(tab_id)
            logs = conn.get_logs(kind=kind, only_errors=only_errors, limit=limit, clear=clear)
            return {
                "tab_id": tab["tab_id"],
                "count": len(logs),
                "logs": logs,
            }
