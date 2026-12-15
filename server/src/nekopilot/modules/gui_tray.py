"""Native Windows 10/11 System Tray & Taskbar icon discovery and wake/activation engine."""

from __future__ import annotations

from contextlib import contextmanager
import logging
import os
import time
from typing import Any, Iterator, Literal

from nekopilot.security.gui_guard import (
    GuiGuard,
    ensure_dpi_aware,
    get_virtual_screen_bounds,
    require_desktop_unlocked,
)
from nekopilot.security.path_guard import SandboxViolationError

logger = logging.getLogger("nekopilot.gui")

_UIA_BUTTON_CONTROL_TYPE = 50000
_UIA_INVOKE_PATTERN_ID = 10000

_OVERFLOW_CHEVRON_KEYWORDS = (
    "显示隐藏的图标",
    "show hidden icons",
    "notification chevron",
    "通知 v 形",
)

_SYSTEM_TRAY_UTILITY_NAMES = frozenset({"显示桌面", "show desktop"})


@contextmanager
def _uia_session() -> Iterator[tuple[Any, Any]]:
    """Manage COM initialization and yield (uia_client, raw_walker)."""
    import comtypes  # type: ignore
    import comtypes.client  # type: ignore

    com_inited = False
    try:
        comtypes.CoInitialize()
        com_inited = True
    except OSError:
        com_inited = False

    try:
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=uia_mod.IUIAutomation,
        )
        yield uia, uia.RawViewWalker
    finally:
        if com_inited:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _rect_to_dict(rect: Any) -> dict[str, int]:
    left = int(getattr(rect, "left", 0) or 0)
    top = int(getattr(rect, "top", 0) or 0)
    right = int(getattr(rect, "right", 0) or 0)
    bottom = int(getattr(rect, "bottom", 0) or 0)
    return {
        "left": left,
        "top": top,
        "right": right,
        "bottom": bottom,
        "width": max(0, right - left),
        "height": max(0, bottom - top),
    }


def _walk_uia_buttons(
    walker: Any,
    root_elem: Any,
    *,
    max_depth: int = 8,
    max_nodes: int = 400,
) -> list[tuple[Any, dict[str, Any]]]:
    """Depth-first walk of a UIA subtree returning (element, metadata) for Button nodes."""
    results: list[tuple[Any, dict[str, Any]]] = []
    visited = 0

    def _visit(elem: Any, depth: int) -> None:
        nonlocal visited
        if elem is None or depth > max_depth or visited >= max_nodes:
            return
        visited += 1
        try:
            ct = int(elem.CurrentControlType)
            if ct == _UIA_BUTTON_CONTROL_TYPE:
                results.append(
                    (
                        elem,
                        {
                            "name": str(elem.CurrentName or "").strip(),
                            "class_name": str(elem.CurrentClassName or "").strip(),
                            "automation_id": str(elem.CurrentAutomationId or "").strip(),
                            "rect": _rect_to_dict(elem.CurrentBoundingRectangle),
                        },
                    )
                )
        except Exception:
            return
        try:
            ch = walker.GetFirstChildElement(elem)
            while ch is not None and visited < max_nodes:
                _visit(ch, depth + 1)
                ch = walker.GetNextSiblingElement(ch)
        except Exception:
            pass

    _visit(root_elem, 0)
    return results


def _is_chevron_button(meta: dict[str, Any]) -> bool:
    name_low = str(meta.get("name") or "").lower()
    aid_low = str(meta.get("automation_id") or "").lower()
    return any(kw in name_low for kw in _OVERFLOW_CHEVRON_KEYWORDS) or ("chevron" in aid_low)


def _find_child_hwnd_by_class(parent_hwnd: int, target_substr: str) -> int:
    import win32gui  # type: ignore

    found = 0

    def _cb(hwnd: int, _extra: Any) -> bool:
        nonlocal found
        try:
            if target_substr in (win32gui.GetClassName(hwnd) or ""):
                found = int(hwnd)
                return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(parent_hwnd, _cb, None)
    except Exception:
        pass
    return found


def _collect_tray_entries_with_uia(
    uia: Any,
    walker: Any,
    *,
    include_taskbar_apps: bool = False,
) -> tuple[list[tuple[Any | None, dict[str, Any]]], Any | None, dict[str, Any] | None]:
    """Enumerate Windows 10/11 tray icons, overflow icons, and optional taskbar app buttons."""
    import win32gui  # type: ignore

    entries: list[tuple[Any | None, dict[str, Any]]] = []
    chevron_elem: Any | None = None
    chevron_meta: dict[str, Any] | None = None
    seen_keys: set[tuple[str, str, str]] = set()

    def _add_entry(elem: Any | None, meta: dict[str, Any], location: str, visible: bool) -> None:
        name = str(meta.get("name") or "").strip()
        aid = str(meta.get("automation_id") or "").strip()
        if not name and (not aid or aid in ("NotifyItemIcon", "SystemTrayIcon")):
            return
        if name.lower() in _SYSTEM_TRAY_UTILITY_NAMES:
            return
        dedup_key = (location, name.lower(), aid.lower())
        if dedup_key in seen_keys:
            return
        seen_keys.add(dedup_key)
        r = meta["rect"]
        cx = r["left"] + r["width"] // 2 if r["width"] > 0 else 0
        cy = r["top"] + r["height"] // 2 if r["height"] > 0 else 0
        entries.append(
            (
                elem,
                {
                    "name": name,
                    "location": location,
                    "automation_id": aid,
                    "class_name": meta.get("class_name", ""),
                    "rect": r,
                    "center_x": cx,
                    "center_y": cy,
                    "visible": bool(visible and r["width"] > 0 and r["height"] > 0),
                },
            )
        )

    shell_hwnd = int(win32gui.FindWindow("Shell_TrayWnd", None) or 0)
    if shell_hwnd:
        buttons = _walk_uia_buttons(walker, uia.ElementFromHandle(shell_hwnd), max_depth=8)
        shell_bridge = _find_child_hwnd_by_class(shell_hwnd, "DesktopWindowContentBridge")
        if shell_bridge:
            buttons.extend(_walk_uia_buttons(walker, uia.ElementFromHandle(shell_bridge), max_depth=8))
        found_win11_notify = False
        for elem, meta in buttons:
            cls = meta["class_name"]
            aid = meta["automation_id"]
            if _is_chevron_button(meta):
                chevron_elem, chevron_meta = elem, meta
                continue
            if aid == "NotifyItemIcon":
                found_win11_notify = True
                _add_entry(elem, meta, "tray", True)
                continue
            if include_taskbar_apps and (
                cls == "Taskbar.TaskListButtonAutomationPeer" or aid.startswith("Appid:")
            ):
                _add_entry(elem, meta, "taskbar", True)
                continue

        if not found_win11_notify:
            tray_notify = _find_child_hwnd_by_class(shell_hwnd, "TrayNotifyWnd")
            tb = _find_child_hwnd_by_class(tray_notify, "ToolbarWindow32") if tray_notify else 0
            if tb:
                for elem, meta in _walk_uia_buttons(walker, uia.ElementFromHandle(tb), max_depth=4):
                    if _is_chevron_button(meta):
                        chevron_elem, chevron_meta = elem, meta
                    else:
                        _add_entry(elem, meta, "tray", True)

    win11_overflow = int(win32gui.FindWindow("TopLevelWindowForOverflowXamlIsland", None) or 0)
    if win11_overflow:
        ov_vis = bool(win32gui.IsWindowVisible(win11_overflow))
        bridge = _find_child_hwnd_by_class(win11_overflow, "DesktopWindowContentBridge")
        for elem, meta in _walk_uia_buttons(walker, uia.ElementFromHandle(bridge or win11_overflow), max_depth=6):
            if meta["automation_id"] == "NotifyItemIcon" or meta["class_name"].startswith("SystemTray."):
                _add_entry(elem, meta, "overflow", ov_vis)
    else:
        win10_overflow = int(win32gui.FindWindow("NotifyIconOverflowWindow", None) or 0)
        if win10_overflow:
            ov_vis = bool(win32gui.IsWindowVisible(win10_overflow))
            tb_ov = _find_child_hwnd_by_class(win10_overflow, "ToolbarWindow32") or win10_overflow
            for elem, meta in _walk_uia_buttons(walker, uia.ElementFromHandle(tb_ov), max_depth=4):
                _add_entry(elem, meta, "overflow", ov_vis)

    return entries, chevron_elem, chevron_meta


def list_tray_icons(*, include_taskbar_apps: bool = False) -> list[dict[str, Any]]:
    """Return structured metadata for visible and hidden overflow system tray icons (and optional taskbar apps)."""
    if os.name != "nt":
        return []
    ensure_dpi_aware()
    with _uia_session() as (uia, walker):
        entries, _, _ = _collect_tray_entries_with_uia(
            uia, walker, include_taskbar_apps=include_taskbar_apps
        )
        return [{"index": idx, **meta} for idx, (_, meta) in enumerate(entries)]


def _try_uia_invoke(elem: Any) -> bool:
    if elem is None:
        return False
    try:
        import comtypes.client  # type: ignore

        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        pat = elem.GetCurrentPattern(_UIA_INVOKE_PATTERN_ID)
        if not pat:
            return False
        pat.QueryInterface(uia_mod.IUIAutomationInvokePattern).Invoke()
        return True
    except Exception:
        return False


def _match_tray_entry(
    entries: list[tuple[Any | None, dict[str, Any]]], query: str
) -> tuple[Any | None, dict[str, Any]] | None:
    q = (query or "").strip().lower()
    if not q:
        return None
    loc_rank = {"tray": 0, "overflow": 1, "taskbar": 2}
    scored: list[tuple[int, int, tuple[Any | None, dict[str, Any]]]] = []
    for item in entries:
        meta = item[1]
        name_low = str(meta.get("name") or "").lower()
        aid_low = str(meta.get("automation_id") or "").lower()
        if q == name_low:
            match_rank = 0
        elif q in name_low:
            match_rank = 1
        elif q in aid_low:
            match_rank = 2
        else:
            continue
        scored.append((match_rank, loc_rank.get(str(meta.get("location")), 9), item))
    if not scored:
        return None
    scored.sort(key=lambda x: (x[0], x[1]))
    return scored[0][2]


def _get_foreground_hwnd_safe() -> int:
    if os.name != "nt":
        return 0
    try:
        import win32gui  # type: ignore

        return int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _is_taskbar_or_overflow_hwnd(hwnd: int) -> bool:
    if not hwnd or os.name != "nt":
        return False
    try:
        import win32gui  # type: ignore

        cls = win32gui.GetClassName(hwnd) or ""
        return cls in {
            "Shell_TrayWnd",
            "TopLevelWindowForOverflowXamlIsland",
            "NotifyIconOverflowWindow",
            "TrayNotifyWnd",
        }
    except Exception:
        return False


def _is_ignored_overlay_window(win: Any) -> bool:
    """Exclude taskbar/overflow popups and NekoPilot's own indicator/aura overlays from wake detection."""
    hwnd = int(getattr(win, "hwnd", 0) or 0)
    if _is_taskbar_or_overflow_hwnd(hwnd):
        return True
    title = str(getattr(win, "title", "") or "")
    if title.startswith("NekoPilot GUI Control Indicator") or title.startswith("NekoPilot Screen Aura"):
        return True
    if title in {"系统托盘溢出窗口。", "Notification Overflow"}:
        return True
    return False


def activate_tray_icon(
    query: str,
    *,
    action: Literal["click", "double_click", "right_click", "invoke"] = "click",
    include_taskbar_apps: bool = True,
    wait_window_sec: float = 2.0,
    guard: GuiGuard | None = None,
) -> dict[str, Any]:
    """Locate a Windows system tray (or overflow/taskbar) icon by substring and natively activate it."""
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "System tray control requires Windows.")
    q_clean = (query or "").strip()
    if not q_clean:
        raise ValueError("query must be a non-empty tray icon name substring.")

    require_desktop_unlocked("tray icon activation")
    ensure_dpi_aware()

    before_wins = {w.hwnd: w for w in guard.list_allowed_windows(include_untitled=False)} if guard else {}
    before_fg = _get_foreground_hwnd_safe()

    def _reveal_taskbar_if_hidden(target_rect: dict[str, int]) -> None:
        v_left, v_top, v_w, v_h = get_virtual_screen_bounds()
        bottom_edge = v_top + v_h
        if target_rect["width"] == 0 or target_rect["top"] >= bottom_edge - 4:
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = False
            pyautogui.moveTo(v_left + v_w // 2, bottom_edge - 1, duration=0.05)
            time.sleep(0.35)

    overflow_opened = False
    method = ""
    matched_meta: dict[str, Any] = {}

    with _uia_session() as (uia, walker):
        entries, chevron_elem, chevron_meta = _collect_tray_entries_with_uia(
            uia, walker, include_taskbar_apps=include_taskbar_apps
        )
        matched = _match_tray_entry(entries, q_clean)
        if matched is None:
            avail = [m["name"] for _, m in entries if m.get("name")][:15]
            raise SandboxViolationError(
                "TRAY_ICON_NOT_FOUND",
                f"No tray icon matching '{q_clean}' was found. Available icons: {avail}",
            )

        elem, meta = matched
        need_open_overflow = meta["location"] == "overflow" and (
            not meta["visible"] or action in ("click", "double_click", "right_click")
        )
        if need_open_overflow:
            opened = _try_uia_invoke(chevron_elem) if chevron_elem is not None else False
            if not opened and chevron_meta is not None:
                _reveal_taskbar_if_hidden(chevron_meta["rect"])
                _, _, refreshed_chev = _collect_tray_entries_with_uia(uia, walker, include_taskbar_apps=False)
                c_rect = (refreshed_chev or chevron_meta)["rect"]
                if c_rect["width"] > 0 and c_rect["height"] > 0:
                    import pyautogui  # type: ignore

                    pyautogui.FAILSAFE = False
                    pyautogui.click(c_rect["left"] + c_rect["width"] // 2, c_rect["top"] + c_rect["height"] // 2)
                    opened = True
            if opened:
                overflow_opened = True
                time.sleep(0.35)
                entries_after, _, _ = _collect_tray_entries_with_uia(
                    uia, walker, include_taskbar_apps=include_taskbar_apps
                )
                refreshed = _match_tray_entry(entries_after, q_clean)
                if refreshed is not None:
                    elem, meta = refreshed

        if meta["location"] in ("tray", "taskbar") and action != "invoke":
            _reveal_taskbar_if_hidden(meta["rect"])
            if meta["rect"]["width"] == 0 or meta["rect"]["height"] == 0:
                entries_ref, _, _ = _collect_tray_entries_with_uia(
                    uia, walker, include_taskbar_apps=include_taskbar_apps
                )
                refreshed = _match_tray_entry(entries_ref, q_clean)
                if refreshed is not None:
                    elem, meta = refreshed

        matched_meta = dict(meta)

        if action == "invoke":
            if _try_uia_invoke(elem):
                method = "uia_invoke"
            elif meta["rect"]["width"] > 0 and meta["rect"]["height"] > 0:
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                pyautogui.click(meta["center_x"], meta["center_y"])
                method = "mouse_click_fallback"
            else:
                raise RuntimeError(f"Failed to invoke tray icon '{meta['name']}' (no InvokePattern and no screen rect).")
        else:
            cx, cy = int(meta["center_x"]), int(meta["center_y"])
            has_rect = meta["rect"]["width"] > 0 and meta["rect"]["height"] > 0
            if not has_rect:
                if action == "click" and _try_uia_invoke(elem):
                    method = "uia_invoke_fallback"
                else:
                    raise RuntimeError(
                        f"Tray icon '{meta['name']}' has zero screen bounds after opening tray; cannot {action}."
                    )
            else:
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                if action == "click":
                    pyautogui.click(cx, cy)
                    method = "mouse_click"
                elif action == "double_click":
                    pyautogui.doubleClick(cx, cy)
                    method = "mouse_double_click"
                elif action == "right_click":
                    pyautogui.rightClick(cx, cy)
                    method = "mouse_right_click"

    max_wait = max(0.0, min(float(wait_window_sec), 8.0))
    deadline = time.monotonic() + max_wait
    activated_window: dict[str, Any] | None = None
    newly_visible: list[dict[str, Any]] = []
    after_fg = before_fg

    while True:
        time.sleep(0.2)
        after_fg = _get_foreground_hwnd_safe()
        if guard is not None:
            after_wins = [
                w
                for w in guard.list_allowed_windows(include_untitled=False)
                if not _is_ignored_overlay_window(w)
            ]
            newly_visible = [w.to_dict() for w in after_wins if w.hwnd not in before_wins]
            restored_wins = [
                w.to_dict()
                for w in after_wins
                if w.hwnd in before_wins
                and getattr(before_wins[w.hwnd], "is_minimized", False)
                and not getattr(w, "is_minimized", False)
            ]
            if after_fg and after_fg != before_fg and not _is_taskbar_or_overflow_hwnd(after_fg):
                for w in after_wins:
                    if w.hwnd == after_fg:
                        activated_window = w.to_dict()
                        break
                if activated_window is not None:
                    break
            if newly_visible:
                activated_window = newly_visible[0]
                break
            if restored_wins:
                activated_window = restored_wins[0]
                break
        if time.monotonic() >= deadline:
            break

    return {
        "query": q_clean,
        "action": action,
        "method": method,
        "overflow_opened": overflow_opened,
        "matched_icon": matched_meta,
        "foreground_changed": bool(
            after_fg and after_fg != before_fg and not _is_taskbar_or_overflow_hwnd(after_fg)
        ),
        "newly_visible_windows": newly_visible,
        "activated_window": activated_window,
    }
