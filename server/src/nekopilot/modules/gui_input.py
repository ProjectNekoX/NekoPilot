"""Desktop GUI background (UIA / Win32 PostMessage) and foreground (SendInput / clipboard) input helpers."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import logging
import os
import threading
import time
from typing import Any, Iterator, Literal

from nekopilot.security.gui_guard import WindowInfo, ensure_dpi_aware
from nekopilot.security.path_guard import SandboxViolationError

logger = logging.getLogger("nekopilot.gui")


_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_MOUSEWHEEL = 0x020A
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_CHAR = 0x0102
_MK_LBUTTON = 0x0001
_MK_RBUTTON = 0x0002
_CWP_SKIPINVISIBLE = 0x0001
_CWP_SKIPDISABLED = 0x0002

_VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
}
for _i in range(1, 13):
    _VK_MAP[f"f{_i}"] = 0x6F + _i


def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _map_key_to_vk(key: str) -> int:
    k = key.strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        ch = k.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    raise ValueError(f"Unsupported background key '{key}'.")


def _resolve_child_window_at(hwnd: int, abs_x: int, abs_y: int) -> tuple[int, int, int]:
    """Walk visible child controls under screen point (abs_x, abs_y) without focusing or moving the cursor."""
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Background GUI input requires Windows.")
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    screen_to_client = user32.ScreenToClient
    screen_to_client.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    screen_to_client.restype = wintypes.BOOL

    child_from_pt = user32.ChildWindowFromPointEx
    child_from_pt.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    child_from_pt.restype = wintypes.HWND

    cur = int(hwnd)
    flags = _CWP_SKIPINVISIBLE | _CWP_SKIPDISABLED
    for _ in range(8):
        pt = wintypes.POINT(int(abs_x), int(abs_y))
        if not screen_to_client(cur, ctypes.byref(pt)):
            break
        nxt = int(child_from_pt(cur, pt, flags) or 0)
        if not nxt or nxt == cur:
            return cur, int(pt.x), int(pt.y)
        cur = nxt

    pt = wintypes.POINT(int(abs_x), int(abs_y))
    screen_to_client(cur, ctypes.byref(pt))
    return cur, int(pt.x), int(pt.y)


_GWL_STYLE = -16
_ES_READONLY = 0x0800
_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E})

_NATIVE_EDIT_CLASSES = frozenset(
    {
        "edit",
        "richedit",
        "richedit20w",
        "richedit20a",
        "richedit50w",
        "richeditd2dpt",
        "scintilla",
        "txguifoundation",
    }
)
_FRAMEWORK_INPUT_CLASSES = frozenset(
    {
        "chrome_renderwidgethosthwnd",
        "windows.ui.core.corewindow",
        "internet explorer_server",
        "directuihwnd",
    }
)
_WINDOWLESS_UIA_CLASS_PREFIXES = (
    "hwndwrapper",
    "applicationframewindow",
    "windows.ui.core.corewindow",
    "desktopwindowxamlsource",
    "qt5",
    "qt6",
)
_UIA_EDITABLE_CONTROL_TYPE_IDS = frozenset({50003, 50004, 50030})  # ComboBox, Edit, Document
_UIA_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50007: "ListItem",
    50008: "List",
    50011: "MenuItem",
    50013: "RadioButton",
    50019: "TabItem",
    50020: "Text",
    50024: "TreeItem",
    50026: "Group",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
}

_BG_TARGET_LOCK = threading.Lock()
_LAST_BG_TARGET_BY_WINDOW: dict[int, int] = {}
_LAST_BG_UIA_POINT_BY_WINDOW: dict[int, tuple[int, int]] = {}
_LAST_POST_ERROR_TLS = threading.local()
_UIA_TLS = threading.local()


def _remember_bg_target(top_hwnd: int, child_hwnd: int) -> None:
    if not top_hwnd or not child_hwnd or int(top_hwnd) == int(child_hwnd):
        return
    with _BG_TARGET_LOCK:
        if len(_LAST_BG_TARGET_BY_WINDOW) >= 256:
            _LAST_BG_TARGET_BY_WINDOW.clear()
        _LAST_BG_TARGET_BY_WINDOW[int(top_hwnd)] = int(child_hwnd)


def _get_remembered_bg_target(top_hwnd: int) -> int:
    with _BG_TARGET_LOCK:
        return int(_LAST_BG_TARGET_BY_WINDOW.get(int(top_hwnd), 0))


def _remember_bg_uia_point(top_hwnd: int, abs_x: int, abs_y: int) -> None:
    if not top_hwnd:
        return
    with _BG_TARGET_LOCK:
        if len(_LAST_BG_UIA_POINT_BY_WINDOW) >= 256:
            _LAST_BG_UIA_POINT_BY_WINDOW.clear()
        _LAST_BG_UIA_POINT_BY_WINDOW[int(top_hwnd)] = (int(abs_x), int(abs_y))


def _get_remembered_bg_uia_point(top_hwnd: int) -> tuple[int, int] | None:
    with _BG_TARGET_LOCK:
        return _LAST_BG_UIA_POINT_BY_WINDOW.get(int(top_hwnd))


def _is_windowless_uia_class(cls_name: str) -> bool:
    lower = (cls_name or "").strip().lower()
    return any(lower.startswith(prefix) for prefix in _WINDOWLESS_UIA_CLASS_PREFIXES)


def _is_real_window(hwnd: int) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    try:
        from ctypes import wintypes

        fn = ctypes.windll.user32.IsWindow
        fn.argtypes = [wintypes.HWND]
        fn.restype = wintypes.BOOL
        return bool(fn(int(hwnd)))
    except Exception:
        return False


def _get_foreground_hwnd() -> int:
    if os.name != "nt":
        return 0
    try:
        from ctypes import wintypes

        fn = ctypes.windll.user32.GetForegroundWindow
        fn.restype = wintypes.HWND
        return int(fn() or 0)
    except Exception:
        return 0


def _restore_foreground_if_stolen(prev_fg: int, target_hwnd: int) -> bool:
    """Restore previous foreground window if target_hwnd grabbed focus during a background UIA action.

    Returns True when foreground focus did NOT end up changed away from prev_fg.
    """
    if os.name != "nt" or not prev_fg or prev_fg == target_hwnd:
        return True
    cur_fg = _get_foreground_hwnd()
    if cur_fg != target_hwnd:
        # WPF ButtonAutomationPeer.Invoke dispatches asynchronously; wait briefly to catch deferred activation
        time.sleep(0.03)
        cur_fg = _get_foreground_hwnd()
        if cur_fg != target_hwnd:
            return cur_fg == prev_fg

    if not _is_real_window(prev_fg):
        return False
    try:
        from ctypes import wintypes
        import win32gui  # type: ignore
        import win32process  # type: ignore

        if win32gui.IsIconic(prev_fg):
            return False
        try:
            win32gui.SetForegroundWindow(prev_fg)
            if _get_foreground_hwnd() == prev_fg:
                return True
        except Exception:
            pass

        get_tid = ctypes.windll.kernel32.GetCurrentThreadId
        get_tid.restype = wintypes.DWORD
        cur_tid = int(get_tid())
        attach = ctypes.windll.user32.AttachThreadInput
        attach.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        attach.restype = wintypes.BOOL

        # Share the input queue with both the window that stole focus and the
        # original foreground window. Attaching only to the current foreground
        # thread can still leave SetForegroundWindow blocked for another app.
        attached_tids: list[int] = []
        for hwnd in (cur_fg, prev_fg):
            try:
                thread_id = int(win32process.GetWindowThreadProcessId(hwnd)[0]) if hwnd else 0
                if thread_id and thread_id != cur_tid and thread_id not in attached_tids:
                    if bool(attach(cur_tid, thread_id, True)):
                        attached_tids.append(thread_id)
            except Exception:
                continue

        try:
            win32gui.BringWindowToTop(prev_fg)
            win32gui.SetForegroundWindow(prev_fg)
            if _get_foreground_hwnd() != prev_fg:
                win32gui.SetActiveWindow(prev_fg)
                win32gui.SetFocus(prev_fg)
        except Exception:
            pass
        finally:
            for thread_id in reversed(attached_tids):
                try:
                    attach(cur_tid, thread_id, False)
                except Exception:
                    pass
    except Exception:
        pass
    return _get_foreground_hwnd() == prev_fg


_UIA_META_LOCK = threading.Lock()
_UIA_META_CACHE: tuple[Any, dict[str, tuple[int, Any]]] | None = None


def _load_uia_metadata() -> tuple[Any, dict[str, tuple[int, Any]]]:
    """Load UIAutomationClient typelib & pattern table once inside an active MTA COM scope."""
    global _UIA_META_CACHE
    if _UIA_META_CACHE is not None:
        return _UIA_META_CACHE
    with _UIA_META_LOCK:
        if _UIA_META_CACHE is None:
            from pywinauto import uia_defines  # type: ignore

            iuia_helper = uia_defines.IUIA()
            _UIA_META_CACHE = (iuia_helper.UIA_dll, uia_defines.pattern_ids)
        return _UIA_META_CACHE


@contextmanager
def _uia_input_scope() -> Iterator[tuple[Any, Any, dict[str, tuple[int, Any]]] | None]:
    """Enter a unified MTA COM scope, yield (IUIAutomation, UIA_dll, pattern_ids), and release on exit."""
    if os.name != "nt":
        yield None
        return
    from nekopilot.modules.gui_com import _bootstrap_com_libraries_in_mta, com_mta_scope

    try:
        with com_mta_scope():
            _bootstrap_com_libraries_in_mta()
            import comtypes.client  # type: ignore

            dll, pattern_ids = _load_uia_metadata()
            uia_obj = comtypes.client.CreateObject(
                dll.CUIAutomation,
                interface=dll.IUIAutomation,
            )
            try:
                yield (uia_obj, dll, pattern_ids)
            finally:
                uia_obj = None
    except Exception as exc:
        logger.debug("Scoped MTA UIA initialization unavailable: %s", exc)
        yield None


def _get_thread_uia() -> tuple[Any, Any, dict[str, tuple[int, Any]]] | None:
    """Backward-compatible helper returning a (IUIAutomation, UIA_dll, pattern_ids) tuple in MTA mode."""
    if os.name != "nt":
        return None
    cached = getattr(_UIA_TLS, "bundle", None)
    if cached is not None:
        return cached
    try:
        import comtypes.client  # type: ignore
        from nekopilot.modules.gui_com import COINIT_MULTITHREADED, _get_ole32

        _get_ole32().CoInitializeEx(None, COINIT_MULTITHREADED)
        dll, pattern_ids = _load_uia_metadata()
        uia_obj = comtypes.client.CreateObject(
            dll.CUIAutomation,
            interface=dll.IUIAutomation,
        )
        bundle = (uia_obj, dll, pattern_ids)
        _UIA_TLS.bundle = bundle
        return bundle
    except Exception as exc:
        logger.debug("Thread-local UIA initialization unavailable: %s", exc)
        return None


def _rect_contains_point(rect: Any, abs_x: int, abs_y: int) -> tuple[bool, int]:
    """Check if a UIA tagRECT contains (abs_x, abs_y) and return (hit, area)."""
    try:
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
    except Exception:
        return False, 0
    w = right - left
    h = bottom - top
    if w <= 0 or h <= 0:
        return False, 0
    if left <= abs_x <= right and top <= abs_y <= bottom:
        return True, w * h
    return False, 0


def _try_bg_uia_click_at(
    win: WindowInfo,
    abs_x: int,
    abs_y: int,
    *,
    rel_x: int,
    rel_y: int,
    target_hwnd: int,
    target_class: str,
    client_x: int,
    client_y: int,
) -> dict[str, Any] | None:
    """Silently activate a UIA interactive control at (abs_x, abs_y) inside win.hwnd without focusing or moving the cursor.

    Works on WPF (HwndWrapper), WinUI/UWP, Qt, WebView2/Electron, and standard Win32 buttons/checkboxes/tabs,
    even when the target window is occluded behind other windows.
    """
    if os.name != "nt" or not _is_real_window(win.hwnd):
        return None
    with _uia_input_scope() as bundle:
        if bundle is None:
            return None
        uia, dll, pattern_ids = bundle
        try:
            root = uia.ElementFromHandle(int(win.hwnd))
            if not root:
                return None

            include_editable = _is_windowless_uia_class(target_class)
            cr = uia.CreateCacheRequest()
            cr.AddProperty(dll.UIA_BoundingRectanglePropertyId)
            cr.AddProperty(dll.UIA_NamePropertyId)
            cr.AddProperty(dll.UIA_ControlTypePropertyId)
            cr.AddProperty(dll.UIA_AutomationIdPropertyId)
            cr.AddProperty(dll.UIA_IsInvokePatternAvailablePropertyId)
            cr.AddProperty(dll.UIA_IsTogglePatternAvailablePropertyId)
            cr.AddProperty(dll.UIA_IsSelectionItemPatternAvailablePropertyId)
            cr.AddProperty(dll.UIA_IsExpandCollapsePatternAvailablePropertyId)
            if include_editable:
                cr.AddProperty(dll.UIA_IsValuePatternAvailablePropertyId)

            c_inv = uia.CreatePropertyCondition(dll.UIA_IsInvokePatternAvailablePropertyId, True)
            c_tog = uia.CreatePropertyCondition(dll.UIA_IsTogglePatternAvailablePropertyId, True)
            c_sel = uia.CreatePropertyCondition(dll.UIA_IsSelectionItemPatternAvailablePropertyId, True)
            c_exp = uia.CreatePropertyCondition(dll.UIA_IsExpandCollapsePatternAvailablePropertyId, True)
            any_pat = uia.CreateOrCondition(
                uia.CreateOrCondition(c_inv, c_tog),
                uia.CreateOrCondition(c_sel, c_exp),
            )
            if include_editable:
                c_val = uia.CreatePropertyCondition(dll.UIA_IsValuePatternAvailablePropertyId, True)
                any_pat = uia.CreateOrCondition(any_pat, c_val)
            enabled = uia.CreatePropertyCondition(dll.UIA_IsEnabledPropertyId, True)
            onscreen = uia.CreatePropertyCondition(dll.UIA_IsOffscreenPropertyId, False)
            cond = uia.CreateAndCondition(any_pat, uia.CreateAndCondition(enabled, onscreen))

            arr = root.FindAllBuildCache(dll.TreeScope_Descendants, cond, cr)
            if not arr or int(arr.Length) <= 0:
                return None

            best_el = None
            best_area = 1 << 60
            best_meta: tuple[int, str, str, bool, bool, bool, bool, bool] | None = None
            scan_cap = min(int(arr.Length), 1000)
            for idx in range(scan_cap):
                el = arr.GetElement(idx)
                hit, area = _rect_contains_point(el.CachedBoundingRectangle, abs_x, abs_y)
                if not hit or area >= best_area:
                    continue
                ctrl_type_id = int(el.CachedControlType or 0)
                can_inv = bool(el.GetCachedPropertyValue(dll.UIA_IsInvokePatternAvailablePropertyId))
                can_tog = bool(el.GetCachedPropertyValue(dll.UIA_IsTogglePatternAvailablePropertyId))
                can_sel = bool(el.GetCachedPropertyValue(dll.UIA_IsSelectionItemPatternAvailablePropertyId))
                can_exp = bool(el.GetCachedPropertyValue(dll.UIA_IsExpandCollapsePatternAvailablePropertyId))
                can_val = (
                    include_editable
                    and ctrl_type_id in _UIA_EDITABLE_CONTROL_TYPE_IDS
                    and bool(el.GetCachedPropertyValue(dll.UIA_IsValuePatternAvailablePropertyId))
                )
                if not (can_inv or can_tog or can_sel or can_exp or can_val):
                    continue
                best_area = area
                best_el = el
                best_meta = (
                    ctrl_type_id,
                    str(el.CachedName or "")[:120],
                    str(el.CachedAutomationId or "")[:80],
                    can_inv,
                    can_tog,
                    can_sel,
                    can_exp,
                    can_val,
                )

            if best_el is None or best_meta is None:
                return None

            ctrl_type_id, name, auto_id, can_inv, can_tog, can_sel, can_exp, can_val = best_meta
            fg_before = _get_foreground_hwnd()
            method = ""
            if can_inv:
                pid_val, iface = pattern_ids["Invoke"]
                raw_pat = best_el.GetCurrentPattern(pid_val)
                if raw_pat:
                    raw_pat.QueryInterface(iface).Invoke()
                    method = "uia_invoke"
            if not method and can_tog:
                pid_val, iface = pattern_ids["Toggle"]
                raw_pat = best_el.GetCurrentPattern(pid_val)
                if raw_pat:
                    raw_pat.QueryInterface(iface).Toggle()
                    method = "uia_toggle"
            if not method and can_sel:
                pid_val, iface = pattern_ids["SelectionItem"]
                raw_pat = best_el.GetCurrentPattern(pid_val)
                if raw_pat:
                    raw_pat.QueryInterface(iface).Select()
                    method = "uia_select"
            if not method and can_exp:
                pid_val, iface = pattern_ids["ExpandCollapse"]
                raw_pat = best_el.GetCurrentPattern(pid_val)
                if raw_pat:
                    exp_pat = raw_pat.QueryInterface(iface)
                    if int(exp_pat.CurrentExpandCollapseState) == 0:
                        exp_pat.Expand()
                    else:
                        exp_pat.Collapse()
                    method = "uia_expand_collapse"
            if not method and can_val:
                # Lock editable control target silently via remembered UIA coordinates without sending WM_LBUTTONDOWN
                method = "uia_focus_target"

            if not method:
                return None

            focus_preserved = (
                True
                if method == "uia_focus_target"
                else _restore_foreground_if_stolen(fg_before, win.hwnd)
            )
            return {
                "window_id": win.hwnd,
                "target_hwnd": target_hwnd,
                "target_class": target_class,
                "action": "click",
                "method": method,
                "uia_control_type": _UIA_CONTROL_TYPE_NAMES.get(ctrl_type_id, str(ctrl_type_id)),
                "uia_name": name,
                "uia_automation_id": auto_id,
                "rel_x": rel_x,
                "rel_y": rel_y,
                "client_x": client_x,
                "client_y": client_y,
                "background": True,
                "cursor_moved": False,
                "focus_changed": not focus_preserved,
            }
        except Exception as exc:
            logger.debug("Background UIA click fallback triggered on hwnd=%s: %s", win.hwnd, exc)
            return None


def _try_bg_uia_text_input(
    win: WindowInfo,
    text: str,
    *,
    target_hwnd: int,
    target_class: str,
) -> dict[str, Any] | None:
    """Silently append text into a windowless framework (WPF/WinUI/Qt) editable control via UIA ValuePattern."""
    if os.name != "nt" or not text or not _is_real_window(win.hwnd):
        return None
    with _uia_input_scope() as bundle:
        if bundle is None:
            return None
        uia, dll, pattern_ids = bundle
        try:
            root = uia.ElementFromHandle(int(win.hwnd))
            if not root:
                return None

            cr = uia.CreateCacheRequest()
            cr.AddProperty(dll.UIA_BoundingRectanglePropertyId)
            cr.AddProperty(dll.UIA_NamePropertyId)
            cr.AddProperty(dll.UIA_ControlTypePropertyId)
            cr.AddProperty(dll.UIA_AutomationIdPropertyId)
            cr.AddProperty(dll.UIA_HasKeyboardFocusPropertyId)

            c_val = uia.CreatePropertyCondition(dll.UIA_IsValuePatternAvailablePropertyId, True)
            enabled = uia.CreatePropertyCondition(dll.UIA_IsEnabledPropertyId, True)
            onscreen = uia.CreatePropertyCondition(dll.UIA_IsOffscreenPropertyId, False)
            cond = uia.CreateAndCondition(c_val, uia.CreateAndCondition(enabled, onscreen))

            arr = root.FindAllBuildCache(dll.TreeScope_Descendants, cond, cr)
            if not arr or int(arr.Length) <= 0:
                return None

            last_pt = _get_remembered_bg_uia_point(win.hwnd)
            pid_val, iface = pattern_ids["Value"]

            clicked_cand: tuple[int, Any, Any, int, str, str] | None = None
            focused_cand: tuple[Any, Any, int, str, str] | None = None
            first_cand: tuple[Any, Any, int, str, str] | None = None

            scan_cap = min(int(arr.Length), 500)
            for idx in range(scan_cap):
                el = arr.GetElement(idx)
                ctrl_type_id = int(el.CachedControlType or 0)
                if ctrl_type_id not in _UIA_EDITABLE_CONTROL_TYPE_IDS:
                    continue
                raw_pat = el.GetCurrentPattern(pid_val)
                if not raw_pat:
                    continue
                vp = raw_pat.QueryInterface(iface)
                if bool(vp.CurrentIsReadOnly):
                    continue

                name = str(el.CachedName or "")[:120]
                auto_id = str(el.CachedAutomationId or "")[:80]
                if first_cand is None:
                    first_cand = (el, vp, ctrl_type_id, name, auto_id)
                if focused_cand is None and bool(el.CachedHasKeyboardFocus):
                    focused_cand = (el, vp, ctrl_type_id, name, auto_id)
                if last_pt is not None:
                    hit, area = _rect_contains_point(el.CachedBoundingRectangle, last_pt[0], last_pt[1])
                    if hit and (clicked_cand is None or area < clicked_cand[0]):
                        clicked_cand = (area, el, vp, ctrl_type_id, name, auto_id)

            if clicked_cand is not None:
                _, _, vp, ctrl_type_id, name, auto_id = clicked_cand
                resolution = "uia_last_clicked"
            elif focused_cand is not None:
                _, vp, ctrl_type_id, name, auto_id = focused_cand
                resolution = "uia_focused"
            elif first_cand is not None:
                _, vp, ctrl_type_id, name, auto_id = first_cand
                resolution = "uia_editable_fallback"
            else:
                return None

            fg_before = _get_foreground_hwnd()
            existing = str(vp.CurrentValue or "")
            vp.SetValue(existing + text)
            focus_preserved = _restore_foreground_if_stolen(fg_before, win.hwnd)
            return {
                "window_id": win.hwnd,
                "target_hwnd": target_hwnd,
                "target_class": target_class,
                "target_resolution": resolution,
                "method": "uia_value_pattern",
                "uia_control_type": _UIA_CONTROL_TYPE_NAMES.get(ctrl_type_id, str(ctrl_type_id)),
                "uia_name": name,
                "uia_automation_id": auto_id,
                "chars_typed": len(text),
                "background": True,
                "focus_changed": not focus_preserved,
            }
        except Exception as exc:
            logger.debug("Background UIA text input fallback triggered on hwnd=%s: %s", win.hwnd, exc)
            return None


def _get_user32_with_last_error() -> Any:
    return ctypes.WinDLL("user32", use_last_error=True)


def _get_hwnd_class_name(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(256)
        fn = ctypes.windll.user32.GetClassNameW
        fn.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        fn.restype = ctypes.c_int
        length = int(fn(int(hwnd), buf, 256))
        return buf.value[:length] if length > 0 else ""
    except Exception:
        return ""


def _is_valid_child_of(top_hwnd: int, candidate_hwnd: int) -> bool:
    if os.name != "nt" or not top_hwnd or not candidate_hwnd:
        return False
    if int(candidate_hwnd) == int(top_hwnd):
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        for name in ("IsWindow", "IsWindowVisible", "IsWindowEnabled"):
            fn = getattr(user32, name)
            fn.argtypes = [wintypes.HWND]
            fn.restype = wintypes.BOOL
            if not fn(int(candidate_hwnd)):
                return False
        is_child = user32.IsChild
        is_child.argtypes = [wintypes.HWND, wintypes.HWND]
        is_child.restype = wintypes.BOOL
        return bool(is_child(int(top_hwnd), int(candidate_hwnd)))
    except Exception:
        return False


def _get_gui_thread_focus_targets(top_hwnd: int) -> tuple[int, int]:
    """Query GetGUIThreadInfo on the target window's thread and return (hwndFocus, hwndCaret)."""
    if os.name != "nt" or not top_hwnd:
        return 0, 0
    try:
        from ctypes import wintypes

        class _GUITHREADINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_tid = user32.GetWindowThreadProcessId
        get_tid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        get_tid.restype = wintypes.DWORD
        tid = int(get_tid(int(top_hwnd), None))
        if not tid:
            return 0, 0

        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(_GUITHREADINFO)
        get_gui = user32.GetGUIThreadInfo
        get_gui.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
        get_gui.restype = wintypes.BOOL
        if not get_gui(tid, ctypes.byref(info)):
            return 0, 0
        return int(info.hwndFocus or 0), int(info.hwndCaret or 0)
    except Exception:
        return 0, 0


def _find_editable_child_hwnd(top_hwnd: int) -> tuple[int, str]:
    """Enumerate visible enabled child controls and pick the best standard editable input fallback."""
    if os.name != "nt" or not top_hwnd:
        return 0, ""
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        enum_children = user32.EnumChildWindows
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_children.argtypes = [wintypes.HWND, enum_proc_type, wintypes.LPARAM]
        enum_children.restype = wintypes.BOOL

        is_visible = user32.IsWindowVisible
        is_visible.argtypes = [wintypes.HWND]
        is_visible.restype = wintypes.BOOL

        is_enabled = user32.IsWindowEnabled
        is_enabled.argtypes = [wintypes.HWND]
        is_enabled.restype = wintypes.BOOL

        get_style = user32.GetWindowLongW
        get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        get_style.restype = wintypes.LONG

        tier1: list[tuple[int, str]] = []
        tier2: list[tuple[int, str]] = []

        @enum_proc_type
        def _callback(child_hwnd: int, _lparam: int) -> bool:
            ch = int(child_hwnd or 0)
            if not ch or not is_visible(ch) or not is_enabled(ch):
                return True
            cls = _get_hwnd_class_name(ch)
            cls_lower = cls.lower()
            if cls_lower in _NATIVE_EDIT_CLASSES or "richedit" in cls_lower:
                style = int(get_style(ch, _GWL_STYLE))
                if (style & _ES_READONLY) == 0:
                    tier1.append((ch, cls))
            elif cls_lower in _FRAMEWORK_INPUT_CLASSES:
                tier2.append((ch, cls))
            return True

        enum_children(int(top_hwnd), _callback, 0)
        if tier1:
            return tier1[0]
        if tier2:
            return tier2[0]
        return 0, ""
    except Exception:
        return 0, ""


def _resolve_bg_keyboard_target(top_hwnd: int) -> tuple[int, str, str]:
    """Resolve the best child control HWND to receive background keyboard messages.

    Returns (target_hwnd, target_class, resolution_source).
    """
    hwnd_focus, hwnd_caret = _get_gui_thread_focus_targets(top_hwnd)
    if hwnd_focus and _is_valid_child_of(top_hwnd, hwnd_focus):
        return hwnd_focus, _get_hwnd_class_name(hwnd_focus), "gui_thread_focus"
    if hwnd_caret and _is_valid_child_of(top_hwnd, hwnd_caret):
        return hwnd_caret, _get_hwnd_class_name(hwnd_caret), "gui_thread_caret"

    remembered = _get_remembered_bg_target(top_hwnd)
    if remembered and _is_valid_child_of(top_hwnd, remembered):
        return remembered, _get_hwnd_class_name(remembered), "last_clicked_child"

    editable_hwnd, editable_cls = _find_editable_child_hwnd(top_hwnd)
    if editable_hwnd:
        return editable_hwnd, editable_cls, "editable_child_fallback"

    return int(top_hwnd), _get_hwnd_class_name(top_hwnd), "top_window"


def _build_key_lparam(vk: int, *, key_up: bool = False) -> int:
    scan = 0
    if os.name == "nt" and vk:
        try:
            from ctypes import wintypes

            map_vk = ctypes.windll.user32.MapVirtualKeyW
            map_vk.argtypes = [wintypes.UINT, wintypes.UINT]
            map_vk.restype = wintypes.UINT
            scan = int(map_vk(int(vk), 0)) & 0xFF
        except Exception:
            scan = 0
    lparam = 1 | (scan << 16)
    if vk in _EXTENDED_VKS:
        lparam |= 1 << 24
    if key_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def _post_win_msg(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    from ctypes import wintypes

    user32 = _get_user32_with_last_error()
    post = user32.PostMessageW
    post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    post.restype = wintypes.BOOL
    ctypes.set_last_error(0)
    ok = bool(post(int(hwnd), int(msg), int(wparam), int(lparam)))
    _LAST_POST_ERROR_TLS.code = 0 if ok else int(ctypes.get_last_error())
    return ok


def _require_post_win_msg(
    hwnd: int,
    msg: int,
    wparam: int,
    lparam: int,
    *,
    action_desc: str,
) -> None:
    _LAST_POST_ERROR_TLS.code = 0
    ok = _post_win_msg(hwnd, msg, wparam, lparam)
    if ok:
        return
    err_code = int(getattr(_LAST_POST_ERROR_TLS, "code", 0))
    if err_code == 5:
        hint = "Win32 error 5 (ERROR_ACCESS_DENIED): blocked by Windows UIPI; run NekoPilot as Administrator or use background=False."
    elif err_code == 1400:
        hint = "Win32 error 1400 (ERROR_INVALID_WINDOW_HANDLE): target window/control handle is no longer valid."
    elif err_code == 1816:
        hint = "Win32 error 1816 (ERROR_NOT_ENOUGH_QUOTA): target window message queue is full."
    elif err_code:
        hint = f"Win32 PostMessageW failed with error code {err_code}."
    else:
        hint = "PostMessageW returned False (message was rejected or target handle is invalid)."
    raise SandboxViolationError(
        "GUI_BG_POST_FAILED",
        f"Background {action_desc} failed on hwnd={hwnd} (msg=0x{msg:04X}): {hint}",
    )


def _bg_mouse_action(
    win: WindowInfo,
    action: Literal["click", "double_click", "right_click", "move", "scroll"],
    abs_x: int,
    abs_y: int,
    rel_x: int,
    rel_y: int,
    scroll_delta: int = 0,
) -> dict[str, Any]:
    """Send silent background mouse action (UIA pattern first on click, falling back to Win32 PostMessageW)."""
    target_hwnd, client_x, client_y = _resolve_child_window_at(win.hwnd, abs_x, abs_y)
    target_class = _get_hwnd_class_name(target_hwnd)

    if action == "click":
        _remember_bg_uia_point(win.hwnd, abs_x, abs_y)
        uia_res = _try_bg_uia_click_at(
            win,
            abs_x,
            abs_y,
            rel_x=rel_x,
            rel_y=rel_y,
            target_hwnd=target_hwnd,
            target_class=target_class,
            client_x=client_x,
            client_y=client_y,
        )
        if uia_res is not None:
            _remember_bg_target(win.hwnd, target_hwnd)
            return uia_res

    lparam = _make_lparam(client_x, client_y)
    posted = 0

    def _send(msg: int, wp: int, lp: int) -> None:
        nonlocal posted
        _require_post_win_msg(target_hwnd, msg, wp, lp, action_desc=f"mouse '{action}'")
        posted += 1

    if action == "move":
        _send(_WM_MOUSEMOVE, 0, lparam)
    elif action == "click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_LBUTTONDOWN, _MK_LBUTTON, lparam)
        time.sleep(0.02)
        _send(_WM_LBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
    elif action == "double_click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_LBUTTONDOWN, _MK_LBUTTON, lparam)
        time.sleep(0.015)
        _send(_WM_LBUTTONUP, 0, lparam)
        time.sleep(0.02)
        _send(_WM_LBUTTONDBLCLK, _MK_LBUTTON, lparam)
        time.sleep(0.015)
        _send(_WM_LBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
        _remember_bg_uia_point(win.hwnd, abs_x, abs_y)
    elif action == "right_click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_RBUTTONDOWN, _MK_RBUTTON, lparam)
        time.sleep(0.02)
        _send(_WM_RBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
    elif action == "scroll":
        # WM_MOUSEWHEEL expects screen coordinates in lParam and signed wheel delta in high word of wParam
        delta_units = int(scroll_delta) if abs(int(scroll_delta)) >= 120 else int(scroll_delta) * 120
        wparam = (delta_units & 0xFFFF) << 16
        screen_lparam = _make_lparam(abs_x, abs_y)
        _send(_WM_MOUSEWHEEL, wparam, screen_lparam)

    return {
        "window_id": win.hwnd,
        "target_hwnd": target_hwnd,
        "target_class": target_class,
        "action": action,
        "method": "win32_post_message",
        "rel_x": rel_x,
        "rel_y": rel_y,
        "client_x": client_x,
        "client_y": client_y,
        "messages_posted": posted,
        "background": True,
        "cursor_moved": False,
    }


def _bg_keyboard_input(
    win: WindowInfo,
    *,
    text: str = "",
    keys: list[str] | None = None,
) -> dict[str, Any]:
    """Send silent background keyboard input (UIA ValuePattern for windowless frameworks, Win32 PostMessageW otherwise)."""
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Background GUI input requires Windows.")
    target_hwnd, target_class, resolution = _resolve_bg_keyboard_target(win.hwnd)

    if not keys and text and _is_windowless_uia_class(target_class):
        uia_res = _try_bg_uia_text_input(
            win,
            text,
            target_hwnd=target_hwnd,
            target_class=target_class,
        )
        if uia_res is not None:
            return uia_res

    posted = 0

    def _send(msg: int, wp: int, lp: int, desc: str) -> None:
        nonlocal posted
        _require_post_win_msg(target_hwnd, msg, wp, lp, action_desc=desc)
        posted += 1

    if keys:
        vks = [_map_key_to_vk(k) for k in keys]
        for vk in vks:
            _send(_WM_KEYDOWN, vk, _build_key_lparam(vk, key_up=False), "keyboard keydown")
        time.sleep(0.02)
        for vk in reversed(vks):
            _send(_WM_KEYUP, vk, _build_key_lparam(vk, key_up=True), "keyboard keyup")
        return {
            "window_id": win.hwnd,
            "target_hwnd": target_hwnd,
            "target_class": target_class,
            "target_resolution": resolution,
            "method": "win32_post_message",
            "keys_sent": list(keys),
            "messages_posted": posted,
            "background": True,
            "focus_changed": False,
        }

    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            _send(_WM_CHAR, 0x0D, 1, "keyboard newline")
        else:
            _send(_WM_CHAR, ord(ch), 1, "keyboard char")
    return {
        "window_id": win.hwnd,
        "target_hwnd": target_hwnd,
        "target_class": target_class,
        "target_resolution": resolution,
        "method": "win32_post_message",
        "chars_typed": len(text),
        "messages_posted": posted,
        "background": True,
        "focus_changed": False,
    }


def _send_unicode_text_foreground(text: str) -> bool:
    """Send arbitrary Unicode text to the active foreground window via Win32 SendInput(KEYEVENTF_UNICODE).

    Bypasses IME interference and pywinauto.send_keys special-character escaping issues.
    Returns True if dispatched via SendInput, False if caller should fall back.
    """
    if os.name != "nt" or not text:
        return False
    try:
        from ctypes import wintypes

        INPUT_KEYBOARD = 1
        KEYEVENTF_KEYUP = 0x0002
        KEYEVENTF_UNICODE = 0x0004
        VK_RETURN = 0x0D
        VK_TAB = 0x09

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", _MOUSEINPUT),
                ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT),
            ]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        # Use a private WinDLL handle so SendInput.argtypes never collides with global ctypes.windll.user32
        user32_local = ctypes.WinDLL("user32", use_last_error=True)
        send_input = user32_local.SendInput
        send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        send_input.restype = wintypes.UINT

        events: list[_INPUT] = []
        for ch in text:
            if ch == "\r":
                continue
            if ch == "\n":
                for flg in (0, KEYEVENTF_KEYUP):
                    ev = _INPUT()
                    ev.type = INPUT_KEYBOARD
                    ev.union.ki = _KEYBDINPUT(VK_RETURN, 0, flg, 0, 0)
                    events.append(ev)
                continue
            if ch == "\t":
                for flg in (0, KEYEVENTF_KEYUP):
                    ev = _INPUT()
                    ev.type = INPUT_KEYBOARD
                    ev.union.ki = _KEYBDINPUT(VK_TAB, 0, flg, 0, 0)
                    events.append(ev)
                continue
            # Encode as UTF-16 code units so supplementary-plane characters (emoji) work properly
            raw_u16 = ch.encode("utf-16-le")
            for idx in range(0, len(raw_u16), 2):
                code_unit = int.from_bytes(raw_u16[idx : idx + 2], "little")
                ev_down = _INPUT()
                ev_down.type = INPUT_KEYBOARD
                ev_down.union.ki = _KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE, 0, 0)
                ev_up = _INPUT()
                ev_up.type = INPUT_KEYBOARD
                ev_up.union.ki = _KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
                events.append(ev_down)
                events.append(ev_up)

        if not events:
            return True
        # Dispatch in batches of 200 INPUT structs to keep message queues responsive
        batch_size = 200
        cb_size = ctypes.sizeof(_INPUT)
        for start in range(0, len(events), batch_size):
            chunk = events[start : start + batch_size]
            arr = (_INPUT * len(chunk))(*chunk)
            sent = int(send_input(len(chunk), arr, cb_size))
            if sent == 0:
                return False
            if start + batch_size < len(events):
                time.sleep(0.01)
        return True
    except Exception as exc:
        logger.debug("SendInput Unicode fallback triggered: %s", exc)
        return False


def _paste_text_foreground(text: str, *, restore_clipboard: bool = True) -> None:
    """Paste text into the currently focused window via Ctrl+V and restore the previous clipboard text."""
    import pyautogui  # type: ignore
    import pyperclip  # type: ignore

    prev_clip: str | None = None
    if restore_clipboard:
        try:
            prev_clip = pyperclip.paste()
        except Exception:
            prev_clip = None
    pyperclip.copy(text)
    time.sleep(0.04)
    try:
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.08)
    finally:
        if restore_clipboard and prev_clip is not None:
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass
