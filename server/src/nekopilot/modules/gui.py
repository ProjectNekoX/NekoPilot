"""Strictly sandboxed Windows Desktop GUI MCP module (modular facade over capture/input/batch/tray)."""

from __future__ import annotations

import io
import logging
import time
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import ImageContent, TextContent, ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.modules.gui_batch import execute_gui_action_batch
from nekopilot.modules.gui_capture import (
    _capture_desktop_via_win32_dc,
    _capture_fullscreen_image,
    _capture_via_print_window,
    _capture_window_image,
    _compute_visual_diff,
    _dump_uia_tree,
    _encode_pil_image,
    _find_uia_matches,
    _focus_hwnd,
    _grab_fullscreen_pil,
    _grab_window_pil,
    _is_all_black,
    _is_window_foreground,
    _manage_hwnd,
    _run_winrt_ocr,
    _save_cache_screenshot,
)
from nekopilot.modules.gui_indicator import notify_gui_control_activity
from nekopilot.modules.gui_input import (
    _BG_TARGET_LOCK,
    _CWP_SKIPDISABLED,
    _CWP_SKIPINVISIBLE,
    _ES_READONLY,
    _EXTENDED_VKS,
    _FRAMEWORK_INPUT_CLASSES,
    _GWL_STYLE,
    _LAST_BG_TARGET_BY_WINDOW,
    _LAST_BG_UIA_POINT_BY_WINDOW,
    _LAST_POST_ERROR_TLS,
    _MK_LBUTTON,
    _MK_RBUTTON,
    _NATIVE_EDIT_CLASSES,
    _UIA_CONTROL_TYPE_NAMES,
    _UIA_EDITABLE_CONTROL_TYPE_IDS,
    _UIA_TLS,
    _VK_MAP,
    _WINDOWLESS_UIA_CLASS_PREFIXES,
    _WM_CHAR,
    _WM_KEYDOWN,
    _WM_KEYUP,
    _WM_LBUTTONDBLCLK,
    _WM_LBUTTONDOWN,
    _WM_LBUTTONUP,
    _WM_MOUSEMOVE,
    _WM_MOUSEWHEEL,
    _WM_RBUTTONDOWN,
    _WM_RBUTTONUP,
    _bg_keyboard_input,
    _bg_mouse_action,
    _build_key_lparam,
    _find_editable_child_hwnd,
    _get_foreground_hwnd,
    _get_gui_thread_focus_targets,
    _get_hwnd_class_name,
    _get_remembered_bg_target,
    _get_remembered_bg_uia_point,
    _get_thread_uia,
    _get_user32_with_last_error,
    _is_real_window,
    _is_valid_child_of,
    _is_windowless_uia_class,
    _make_lparam,
    _map_key_to_vk,
    _paste_text_foreground,
    _post_win_msg,
    _rect_contains_point,
    _remember_bg_target,
    _remember_bg_uia_point,
    _require_post_win_msg,
    _resolve_bg_keyboard_target,
    _resolve_child_window_at,
    _restore_foreground_if_stolen,
    _send_unicode_text_foreground,
    _try_bg_uia_click_at,
    _try_bg_uia_text_input,
)
from nekopilot.modules.gui_tray import activate_tray_icon, list_tray_icons
from nekopilot.modules.image_utils import (
    SUPPORTED_IMAGE_EXTS,
    analyze_image_via_vision_bridge,
    copy_pil_image_to_clipboard,
    encode_pil_image,
    run_winrt_ocr,
)
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import (
    GuiGuard,
    WindowInfo,
    ensure_dpi_aware,
    get_desktop_lock_status,
    require_desktop_unlocked,
)
from nekopilot.security.path_guard import PathGuard, SandboxViolationError

logger = logging.getLogger("nekopilot.gui")


def register_gui_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.gui
    if not cfg.enabled:
        return

    turbo = runtime.config.server.turbo_mode
    guard = GuiGuard(runtime.config)
    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    panic_hk = runtime.config.server.panic_hotkey or "Ctrl+Alt+Shift+K"

    def _notify_gui(
        action_label: str,
        *,
        target_hwnd: int = 0,
        fullscreen: bool = False,
        click_point: tuple[int, int] | None = None,
    ) -> None:
        notify_gui_control_activity(
            enabled=bool(cfg.show_control_indicator),
            action_label=action_label,
            panic_hotkey=panic_hk,
            target_hwnd=target_hwnd,
            fullscreen=fullscreen,
            click_point=click_point,
        )

    if _enabled("gui_list_windows"):

        @mcp.tool(
            name="gui_list_windows",
            description=(
                "List visible desktop windows matching the GUI sandbox allowlist (all windows in Turbo Mode). "
                "Includes window bounds, is_minimized, is_foreground, and is_elevated status. "
                "Set include_untitled=true in Turbo Mode to also discover untitled popups, menus, or toolbars."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_list_windows")
        def gui_list_windows(include_untitled: bool = False) -> dict[str, Any]:
            allow_untitled = bool(include_untitled and turbo)
            wins = [w.to_dict() for w in guard.list_allowed_windows(include_untitled=allow_untitled)]
            lock_status = get_desktop_lock_status()
            out: dict[str, Any] = {
                "count": len(wins),
                "windows": wins,
                "desktop_locked": bool(lock_status.get("locked")),
            }
            if lock_status.get("locked") and lock_status.get("reason"):
                out["lock_reason"] = str(lock_status["reason"])
            return out

    if _enabled("gui_focus_window"):

        @mcp.tool(
            name="gui_focus_window",
            description="Restore and focus an allowlisted window by window_id.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_focus_window")
        def gui_focus_window(window_id: int) -> dict[str, Any]:
            require_desktop_unlocked("focus window")
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"切换焦点 · {win.process_name}", target_hwnd=win.hwnd)
            _focus_hwnd(win.hwnd)
            is_fg_after = _is_window_foreground(win.hwnd)
            focused_dict = win.to_dict()
            focused_dict["is_foreground"] = is_fg_after
            res_focus: dict[str, Any] = {"focused": focused_dict, "is_foreground_after": is_fg_after}
            if not is_fg_after:
                res_focus["warning"] = (
                    "Window did not become foreground after focus attempt; it may be elevated (UIPI), "
                    "minimized to system tray, or blocked by OS foreground lock."
                )
            return res_focus

    if _enabled("gui_screenshot"):

        @mcp.tool(
            name="gui_screenshot",
            description=(
                "Capture a screenshot of a window by window_id (pass window_id=0 for fullscreen capture when enabled / in Turbo Mode). "
                "Set include_ocr=true to also attach local OCR text lines with window-relative click coordinates in the text metadata. "
                "Set background=true to capture via PrintWindow without focusing or disturbing the active window. "
                "Set copy_to_clipboard=true to also place the screenshot bitmap on the Windows clipboard for direct Ctrl+V paste. "
                "Note: some web MCP hosts filter binary image blocks; in those environments prefer gui_analyze_image, gui_ocr_window, or gui_inspect_ui_tree."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_screenshot")
        def gui_screenshot(
            window_id: int = 0,
            format: Literal["jpeg", "png"] = "jpeg",
            quality: int = 75,
            max_width: int = 1280,
            include_ocr: bool = False,
            background: bool | None = None,
            copy_to_clipboard: bool = False,
        ) -> list[ImageContent | TextContent]:
            if copy_to_clipboard and not (cfg.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy screenshots.",
                )
            if copy_to_clipboard:
                require_desktop_unlocked("clipboard screenshot copy")
            if window_id == 0:
                if not turbo and not cfg.allow_fullscreen_capture:
                    raise SandboxViolationError(
                        "FULLSCREEN_CAPTURE_BLOCKED",
                        "Fullscreen screenshot is blocked in strict sandbox mode; pass an allowlisted window_id.",
                    )
                _notify_gui("全屏截图", fullscreen=True)
                return _capture_fullscreen_image(
                    runtime,
                    format,
                    quality,
                    max_width,
                    include_ocr=include_ocr,
                    copy_to_clipboard=copy_to_clipboard,
                )
            use_bg = cfg.default_background_mode if background is None else bool(background)
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'}截屏 · {win.process_name}", target_hwnd=win.hwnd)
            if not use_bg:
                _focus_hwnd(win.hwnd)
                # Refresh geometry after restoring/focusing
                win = guard.verify_window_allowed(window_id)
            return _capture_window_image(
                runtime,
                win,
                format,
                quality,
                max_width,
                include_ocr=include_ocr,
                prefer_background=use_bg,
                copy_to_clipboard=copy_to_clipboard,
            )

    if _enabled("gui_analyze_image"):

        @mcp.tool(
            name="gui_analyze_image",
            description=(
                "Analyze a local image file (via path) or a live window/fullscreen screenshot (via window_id) and return "
                "pure-text visual understanding plus optional Windows OCR. Designed for Web MCP hosts that strip binary "
                "ImageContent blocks: routes the image through the configured Vision Bridge (.env GEMINI_API_KEY, "
                "OpenAI-compatible Vision API, or local Ollama VLM) and falls back cleanly to local OCR when unconfigured."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "gui", "gui_analyze_image")
        def gui_analyze_image(
            prompt: str = "请详细描述这张图片的内容、关键文字、界面布局和重要细节。",
            path: str = "",
            window_id: int | None = None,
            background: bool | None = None,
            include_ocr: bool = True,
            ocr_language: str = "",
            model: str = "",
            copy_to_clipboard: bool = False,
        ) -> dict[str, Any]:
            if not path and window_id is None:
                raise ValueError("Provide either 'path' (local image file) or 'window_id' (0 for fullscreen or window ID).")
            if copy_to_clipboard and not (cfg.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy images.",
                )
            if copy_to_clipboard:
                require_desktop_unlocked("clipboard image copy")

            result_meta: dict[str, Any] = {}
            ocr_target_path = ""
            pil_img: Any = None

            if path:
                path_guard = PathGuard(runtime.config)
                alias, target = path_guard.resolve_and_validate(path, allow_root=False)
                if not target.exists() or not target.is_file():
                    raise FileNotFoundError(f"Image file not found: {path}")
                ext = target.suffix.lower()
                if ext not in SUPPORTED_IMAGE_EXTS:
                    raise SandboxViolationError(
                        "UNSUPPORTED_IMAGE_FORMAT",
                        f"Unsupported image extension '{ext or '(none)'}'.",
                    )
                max_image_bytes = max(runtime.config.modules.filesystem.max_file_size_bytes, 30_000_000)
                if target.stat().st_size > max_image_bytes:
                    raise SandboxViolationError(
                        "FILE_TOO_LARGE",
                        f"Image file size exceeds limit ({max_image_bytes} bytes).",
                    )
                from PIL import Image as PILImage  # type: ignore

                with PILImage.open(target) as opened:
                    opened.load()
                    pil_img = opened.copy()
                ocr_target_path = str(target)
                result_meta["source"] = "file"
                result_meta["path"] = path_guard.format_sandbox_path(alias, target)
            else:
                wid = int(window_id or 0)
                if wid == 0:
                    if not turbo and not cfg.allow_fullscreen_capture:
                        raise SandboxViolationError(
                            "FULLSCREEN_CAPTURE_BLOCKED",
                            "Fullscreen capture is blocked in strict sandbox mode; pass an allowlisted window_id.",
                        )
                    _notify_gui("全屏视觉分析", fullscreen=True)
                    pil_img, capture_method = _grab_fullscreen_pil()
                    result_meta["source"] = "fullscreen"
                    result_meta["window_id"] = 0
                    result_meta["capture_method"] = capture_method
                else:
                    use_bg = cfg.default_background_mode if background is None else bool(background)
                    win = guard.verify_window_allowed(wid)
                    _notify_gui(f"{'后台' if use_bg else '前台'}视觉分析 · {win.process_name}", target_hwnd=win.hwnd)
                    if not use_bg:
                        _focus_hwnd(win.hwnd)
                        win = guard.verify_window_allowed(wid)
                        pil_img, capture_method, is_fg = _grab_window_pil(win)
                    else:
                        pil_img, capture_method, is_fg = _grab_window_pil(win, prefer_background=True)
                    result_meta["source"] = "window"
                    result_meta["window_id"] = win.hwnd
                    result_meta["title"] = win.title
                    result_meta["process_name"] = win.process_name
                    result_meta["is_foreground"] = is_fg
                    result_meta["background"] = use_bg
                    result_meta["capture_method"] = capture_method
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                ocr_target_path = _save_cache_screenshot(runtime, wid, buf.getvalue(), "png")
                result_meta["saved_path"] = ocr_target_path

            orig_w, orig_h = pil_img.width, pil_img.height
            raw, actual_fmt, out_w, out_h = _encode_pil_image(pil_img, "jpeg", 80, 1280, max_bytes=350_000)
            mime_type = "image/png" if actual_fmt == "png" else "image/jpeg"

            result_meta["original_size"] = {"width": orig_w, "height": orig_h}
            result_meta["image_size"] = {"width": out_w, "height": out_h}
            result_meta["bytes"] = len(raw)

            if copy_to_clipboard:
                result_meta["copied_to_clipboard"] = copy_pil_image_to_clipboard(pil_img)

            vision = analyze_image_via_vision_bridge(raw, mime_type, prompt, model=model)
            result_meta["vision"] = vision

            if include_ocr and ocr_target_path:
                result_meta["ocr"] = _run_winrt_ocr(
                    ocr_target_path, scale_x=1.0, scale_y=1.0, language=ocr_language
                )

            return result_meta

    if _enabled("gui_ocr_window"):

        @mcp.tool(
            name="gui_ocr_window",
            description=(
                "Capture a window (or fullscreen when window_id=0 in Turbo Mode) and extract visible text lines "
                "with window-relative center coordinates (rel_x, rel_y) via local Windows OCR "
                "(automatically applies 2x upscaling + color inversion + contrast boost on dark-themed UIs). "
                "Set background=true to capture silently without focusing the window."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_ocr_window")
        def gui_ocr_window(
            window_id: int = 0,
            language: str = "",
            background: bool | None = None,
        ) -> dict[str, Any]:
            if window_id == 0:
                if not turbo and not cfg.allow_fullscreen_capture:
                    raise SandboxViolationError(
                        "FULLSCREEN_CAPTURE_BLOCKED",
                        "Fullscreen OCR is blocked in strict sandbox mode; pass an allowlisted window_id.",
                    )
                _notify_gui("全屏 OCR 识别", fullscreen=True)
                pil_img, capture_method = _grab_fullscreen_pil()
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                saved_path = _save_cache_screenshot(runtime, 0, buf.getvalue(), "png")
                ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=language)
                return {
                    "window_id": 0,
                    "title": "Primary Monitor Fullscreen",
                    "is_foreground": True,
                    "original_size": {"width": pil_img.width, "height": pil_img.height},
                    "capture_method": capture_method,
                    "saved_path": saved_path,
                    **ocr,
                }

            use_bg = cfg.default_background_mode if background is None else bool(background)
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'} OCR · {win.process_name}", target_hwnd=win.hwnd)
            if not use_bg:
                _focus_hwnd(win.hwnd)
                win = guard.verify_window_allowed(window_id)
                pil_img, capture_method, is_fg = _grab_window_pil(win)
            else:
                pil_img, capture_method, is_fg = _grab_window_pil(win, prefer_background=True)
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            saved_path = _save_cache_screenshot(runtime, win.hwnd, buf.getvalue(), "png")
            ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=language)
            return {
                "window_id": win.hwnd,
                "title": win.title,
                "process_name": win.process_name,
                "is_foreground": is_fg,
                "background": use_bg,
                "window_bounds": {
                    "left": win.left,
                    "top": win.top,
                    "width": win.width,
                    "height": win.height,
                },
                "original_size": {"width": pil_img.width, "height": pil_img.height},
                "capture_method": capture_method,
                "saved_path": saved_path,
                **ocr,
            }

    if _enabled("gui_inspect_ui_tree"):

        @mcp.tool(
            name="gui_inspect_ui_tree",
            description="Inspect the Windows UI Automation control tree of an allowlisted window with window-relative coordinates.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_inspect_ui_tree")
        def gui_inspect_ui_tree(window_id: int, max_depth: int = 4) -> dict[str, Any]:
            win = guard.verify_window_allowed(window_id)
            return _dump_uia_tree(win, max_depth=max_depth)

    if _enabled("gui_mouse_action"):

        @mcp.tool(
            name="gui_mouse_action",
            description=(
                "Perform a mouse action (click, double_click, right_click, middle_click, move, scroll, hscroll, drag, "
                "mouse_down, mouse_up) using window-relative coordinates on an allowlisted window, OR pass window_id=0 "
                "in Turbo Mode to act at virtual desktop absolute screen coordinates (e.g. taskbar, context menus, "
                "tray icons, multi-monitor layouts). Supports optional modifiers (e.g. ['ctrl']) and drag endpoints "
                "(end_rel_x, end_rel_y). Defaults to background=true for standard single-window actions (click/double_click/"
                "right_click/move/scroll) without stealing focus; window_id=0 or advanced actions (drag/middle_click/"
                "hscroll/modifiers) automatically run in foreground."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_mouse_action")
        def gui_mouse_action(
            window_id: int,
            action: Literal[
                "click",
                "double_click",
                "right_click",
                "middle_click",
                "move",
                "scroll",
                "hscroll",
                "drag",
                "mouse_down",
                "mouse_up",
            ],
            rel_x: int,
            rel_y: int,
            scroll_delta: int = 0,
            background: bool | None = None,
            end_rel_x: int | None = None,
            end_rel_y: int | None = None,
            modifiers: list[str] | None = None,
            duration: float = 0.15,
        ) -> dict[str, Any]:
            ensure_dpi_aware()
            clean_mods = guard.validate_hotkey(modifiers) if modifiers else []
            bg_capable_action = action in ("click", "double_click", "right_click", "move", "scroll") and not clean_mods
            use_bg = (cfg.default_background_mode if background is None else bool(background)) and bg_capable_action and window_id != 0

            if window_id == 0:
                require_desktop_unlocked(f"global mouse {action}")
                abs_x, abs_y = guard.clamp_virtual_screen_coords(rel_x, rel_y)
                end_abs: tuple[int, int] | None = None
                if action == "drag":
                    if end_rel_x is None or end_rel_y is None:
                        raise ValueError("drag action requires end_rel_x and end_rel_y.")
                    end_abs = guard.clamp_virtual_screen_coords(end_rel_x, end_rel_y)
                _notify_gui(
                    f"全局桌面鼠标 {action}",
                    fullscreen=True,
                    click_point=(abs_x, abs_y),
                )
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                held: list[str] = []
                try:
                    for mod in clean_mods:
                        pyautogui.keyDown(mod)
                        held.append(mod)
                    if action == "click":
                        pyautogui.click(abs_x, abs_y)
                    elif action == "double_click":
                        pyautogui.doubleClick(abs_x, abs_y)
                    elif action == "right_click":
                        pyautogui.rightClick(abs_x, abs_y)
                    elif action == "middle_click":
                        pyautogui.middleClick(abs_x, abs_y)
                    elif action == "move":
                        pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(duration, 2.0)))
                    elif action == "scroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.scroll(scroll_delta)
                    elif action == "hscroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.hscroll(scroll_delta)
                    elif action == "drag" and end_abs is not None:
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.dragTo(end_abs[0], end_abs[1], duration=max(0.05, min(duration, 3.0)), button="left")
                    elif action == "mouse_down":
                        pyautogui.mouseDown(abs_x, abs_y, button="left")
                    elif action == "mouse_up":
                        pyautogui.mouseUp(abs_x, abs_y, button="left")
                finally:
                    for mod in reversed(held):
                        try:
                            pyautogui.keyUp(mod)
                        except Exception:
                            pass

                res_global: dict[str, Any] = {
                    "window_id": 0,
                    "scope": "virtual_screen",
                    "action": action,
                    "abs_x": abs_x,
                    "abs_y": abs_y,
                    "background": False,
                    "cursor_moved": True,
                }
                if end_abs is not None:
                    res_global["end_abs_x"] = end_abs[0]
                    res_global["end_abs_y"] = end_abs[1]
                if clean_mods:
                    res_global["modifiers"] = clean_mods
                return res_global

            win = guard.verify_window_allowed(window_id)
            if use_bg:
                abs_x, abs_y = guard.clamp_and_convert_coords(win, rel_x, rel_y)
                _notify_gui(
                    f"后台鼠标 {action} · {win.process_name}",
                    target_hwnd=win.hwnd,
                    click_point=(abs_x, abs_y),
                )
                return _bg_mouse_action(
                    win, action, abs_x, abs_y, rel_x, rel_y, scroll_delta=scroll_delta
                )

            require_desktop_unlocked(f"foreground mouse {action}")
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = not turbo
            _focus_hwnd(win.hwnd)
            win = guard.verify_window_allowed(window_id)
            abs_x, abs_y = guard.clamp_and_convert_coords(win, rel_x, rel_y)
            end_abs_win: tuple[int, int] | None = None
            if action == "drag":
                if end_rel_x is None or end_rel_y is None:
                    raise ValueError("drag action requires end_rel_x and end_rel_y.")
                end_abs_win = guard.clamp_and_convert_coords(win, end_rel_x, end_rel_y)

            _notify_gui(
                f"前台鼠标 {action} · {win.process_name}",
                target_hwnd=win.hwnd,
                click_point=(abs_x, abs_y),
            )

            held_mods: list[str] = []
            try:
                for mod in clean_mods:
                    pyautogui.keyDown(mod)
                    held_mods.append(mod)
                if action == "click":
                    pyautogui.click(abs_x, abs_y)
                elif action == "double_click":
                    pyautogui.doubleClick(abs_x, abs_y)
                elif action == "right_click":
                    pyautogui.rightClick(abs_x, abs_y)
                elif action == "middle_click":
                    pyautogui.middleClick(abs_x, abs_y)
                elif action == "move":
                    pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(duration, 2.0)))
                elif action == "scroll":
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.scroll(scroll_delta)
                elif action == "hscroll":
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.hscroll(scroll_delta)
                elif action == "drag" and end_abs_win is not None:
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.dragTo(end_abs_win[0], end_abs_win[1], duration=max(0.05, min(duration, 3.0)), button="left")
                elif action == "mouse_down":
                    pyautogui.mouseDown(abs_x, abs_y, button="left")
                elif action == "mouse_up":
                    pyautogui.mouseUp(abs_x, abs_y, button="left")
            finally:
                for mod in reversed(held_mods):
                    try:
                        pyautogui.keyUp(mod)
                    except Exception:
                        pass

            out: dict[str, Any] = {
                "window_id": win.hwnd,
                "action": action,
                "rel_x": rel_x,
                "rel_y": rel_y,
                "background": False,
                "cursor_moved": True,
            }
            if end_abs_win is not None:
                out["end_rel_x"] = end_rel_x
                out["end_rel_y"] = end_rel_y
            if clean_mods:
                out["modifiers"] = clean_mods
            return out

    if _enabled("gui_keyboard_input"):

        @mcp.tool(
            name="gui_keyboard_input",
            description=(
                "Type text or press an allowed key combination into an allowlisted window, OR pass window_id=0 in Turbo Mode "
                "to send global hotkeys/text to the currently focused desktop window (e.g. Win+S, Alt+Tab). "
                "Set background=true to input silently without stealing focus (uses UIA ValuePattern / Win32 WM_CHAR). "
                "Foreground non-ASCII text uses Win32 SendInput(KEYEVENTF_UNICODE); set paste_via_clipboard=true for "
                "instant bulk text paste with automatic clipboard restoration."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_keyboard_input")
        def gui_keyboard_input(
            window_id: int,
            text: str = "",
            keys: list[str] | None = None,
            background: bool | None = None,
            paste_via_clipboard: bool = False,
        ) -> dict[str, Any]:
            if not text and not keys:
                raise ValueError("Provide either 'text' or 'keys'.")
            max_chars = 20_000 if turbo else 2_000
            if text and len(text) > max_chars:
                raise SandboxViolationError(
                    "TEXT_TOO_LONG", f"Text input exceeds {max_chars} character limit."
                )

            if window_id == 0:
                if not turbo:
                    raise SandboxViolationError(
                        "FULLSCREEN_INPUT_BLOCKED",
                        "Global keyboard input (window_id=0) requires Turbo Mode.",
                    )
                require_desktop_unlocked("global keyboard input")
                _notify_gui("全局键盘输入", fullscreen=True)
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                if keys:
                    validated = guard.validate_hotkey(keys)
                    if len(validated) == 1:
                        pyautogui.press(validated[0])
                    else:
                        pyautogui.hotkey(*validated)
                    return {
                        "window_id": 0,
                        "scope": "global_foreground",
                        "keys_sent": validated,
                        "background": False,
                    }
                if paste_via_clipboard:
                    _paste_text_foreground(text, restore_clipboard=True)
                    return {
                        "window_id": 0,
                        "scope": "global_foreground",
                        "chars_typed": len(text),
                        "method": "clipboard_paste",
                        "background": False,
                    }
                if all(ord(ch) < 128 for ch in text):
                    pyautogui.write(text, interval=0.005)
                    method = "pyautogui_write"
                elif _send_unicode_text_foreground(text):
                    method = "win32_sendinput_unicode"
                else:
                    _paste_text_foreground(text, restore_clipboard=True)
                    method = "clipboard_paste"
                return {
                    "window_id": 0,
                    "scope": "global_foreground",
                    "chars_typed": len(text),
                    "method": method,
                    "background": False,
                }

            use_bg = (cfg.default_background_mode if background is None else bool(background)) and not paste_via_clipboard
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'}键盘输入 · {win.process_name}", target_hwnd=win.hwnd)

            if use_bg:
                if keys:
                    validated = guard.validate_hotkey(keys)
                    return _bg_keyboard_input(win, keys=validated)
                return _bg_keyboard_input(win, text=text)

            require_desktop_unlocked("foreground keyboard input")
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = not turbo
            _focus_hwnd(win.hwnd)
            guard.verify_window_allowed(window_id)

            if keys:
                validated = guard.validate_hotkey(keys)
                if len(validated) == 1:
                    pyautogui.press(validated[0])
                else:
                    pyautogui.hotkey(*validated)
                return {"window_id": win.hwnd, "keys_sent": validated, "background": False}

            if paste_via_clipboard:
                if not (cfg.allow_clipboard or turbo):
                    raise SandboxViolationError(
                        "CLIPBOARD_DISABLED",
                        "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to paste text.",
                    )
                _paste_text_foreground(text, restore_clipboard=True)
                return {
                    "window_id": win.hwnd,
                    "chars_typed": len(text),
                    "method": "clipboard_paste",
                    "background": False,
                }

            if all(ord(ch) < 128 for ch in text):
                pyautogui.write(text, interval=0.01)
                return {"window_id": win.hwnd, "chars_typed": len(text), "background": False}
            if _send_unicode_text_foreground(text):
                return {
                    "window_id": win.hwnd,
                    "chars_typed": len(text),
                    "method": "win32_sendinput_unicode",
                    "background": False,
                }
            from nekopilot.modules.gui_com import com_mta_scope

            escaped = (
                text.replace("{", "{{}")
                .replace("}", "{}}")
                .replace("+", "{+}")
                .replace("^", "{^}")
                .replace("%", "{%}")
                .replace("~", "{~}")
            )
            with com_mta_scope():
                from pywinauto.keyboard import send_keys  # type: ignore

                send_keys(escaped, with_spaces=True)
            return {"window_id": win.hwnd, "chars_typed": len(text), "background": False}

    if _enabled("gui_action_batch"):

        @mcp.tool(
            name="gui_action_batch",
            description=(
                "Execute a short sequence (1-15) of GUI micro-steps in a single tool call to avoid multi-turn latency "
                "(e.g. click input box -> sleep -> type/paste -> press Enter). Each step dict needs 'type' (or 'action'): "
                "'click' | 'double_click' | 'right_click' | 'middle_click' | 'move' | 'scroll' | 'hscroll' | 'drag' | "
                "'type' (text, optional paste_via_clipboard) | 'keys' / 'hotkey' (keys list) | 'sleep' / 'wait' (ms) | 'focus'. "
                "When window_id != 0 and verify_visual_change=true, compares before/after window pixels and warns if the "
                "window did not visually respond (e.g. stale tray-restored Electron frame). Set ocr_after=true to also "
                "return adaptive WinRT OCR of the final window state."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_action_batch")
        def gui_action_batch(
            window_id: int,
            steps: list[dict[str, Any]],
            background: bool | None = None,
            verify_visual_change: bool = True,
            ocr_after: bool = False,
            ocr_language: str = "",
            step_delay_ms: int = 80,
        ) -> dict[str, Any]:
            return execute_gui_action_batch(
                runtime=runtime,
                guard=guard,
                cfg=cfg,
                turbo=turbo,
                notify_gui=_notify_gui,
                window_id=window_id,
                steps=steps,
                background=background,
                verify_visual_change=verify_visual_change,
                ocr_after=ocr_after,
                ocr_language=ocr_language,
                step_delay_ms=step_delay_ms,
                focus_hwnd_fn=_focus_hwnd,
                grab_window_pil_fn=_grab_window_pil,
                grab_fullscreen_pil_fn=_grab_fullscreen_pil,
                run_winrt_ocr_fn=_run_winrt_ocr,
                bg_mouse_action_fn=_bg_mouse_action,
                bg_keyboard_input_fn=_bg_keyboard_input,
            )

    if _enabled("gui_manage_window"):

        @mcp.tool(
            name="gui_manage_window",
            description=(
                "Manage a desktop window's state or geometry: minimize, maximize, restore, close, move, resize, "
                "set_topmost, or unset_topmost. Protected system and NekoPilot windows can never be closed."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_manage_window")
        def gui_manage_window(
            window_id: int,
            action: Literal[
                "minimize",
                "maximize",
                "restore",
                "close",
                "move",
                "resize",
                "set_topmost",
                "unset_topmost",
            ],
            x: int | None = None,
            y: int | None = None,
            width: int | None = None,
            height: int | None = None,
        ) -> dict[str, Any]:
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"窗口管理 {action} · {win.process_name}", target_hwnd=win.hwnd)
            return _manage_hwnd(win, action, x=x, y=y, width=width, height=height)

    if _enabled("gui_wait_for"):

        @mcp.tool(
            name="gui_wait_for",
            description=(
                "Poll and wait up to timeout_sec (max 30s) until a matching window (by title/process substring), "
                "visible OCR text line, or UIA control appears. Reduces redundant screenshots and polling turns."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_wait_for")
        def gui_wait_for(
            target_type: Literal["window", "ocr_text", "ui_element"],
            query: str,
            window_id: int = 0,
            timeout_sec: float = 10.0,
            poll_interval_sec: float = 0.5,
            background: bool | None = None,
        ) -> dict[str, Any]:
            q_clean = (query or "").strip()
            if not q_clean:
                raise ValueError("query must be non-empty.")
            q_low = q_clean.lower()
            max_wait = max(0.5, min(float(timeout_sec), 30.0))
            interval = max(0.2, min(float(poll_interval_sec), 3.0))
            started = time.monotonic()
            deadline = started + max_wait
            attempts = 0

            while True:
                attempts += 1
                if target_type == "window":
                    wins = guard.list_allowed_windows(include_untitled=False)
                    for w in wins:
                        if q_low in w.title.lower() or q_low in w.process_name.lower():
                            return {
                                "found": True,
                                "target_type": target_type,
                                "query": q_clean,
                                "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                                "attempts": attempts,
                                "window": w.to_dict(),
                            }
                elif target_type == "ui_element":
                    if window_id == 0:
                        raise ValueError("ui_element wait requires a specific non-zero window_id.")
                    win = guard.verify_window_allowed(window_id)
                    tree_res = _dump_uia_tree(win, max_depth=4)
                    matches: list[dict[str, Any]] = []
                    root_tree = tree_res.get("tree")
                    if isinstance(root_tree, dict):
                        _find_uia_matches(root_tree, q_low, matches)
                    if matches:
                        return {
                            "found": True,
                            "target_type": target_type,
                            "query": q_clean,
                            "window_id": win.hwnd,
                            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                            "attempts": attempts,
                            "matches": matches[:10],
                        }
                elif target_type == "ocr_text":
                    if window_id == 0:
                        if not turbo and not cfg.allow_fullscreen_capture:
                            raise SandboxViolationError(
                                "FULLSCREEN_CAPTURE_BLOCKED",
                                "Fullscreen OCR wait requires allow_fullscreen_capture or Turbo Mode.",
                            )
                        pil_img, _ = _grab_fullscreen_pil()
                        buf = io.BytesIO()
                        pil_img.save(buf, format="PNG")
                        saved_path = _save_cache_screenshot(runtime, 0, buf.getvalue(), "png")
                    else:
                        use_bg = cfg.default_background_mode if background is None else bool(background)
                        win = guard.verify_window_allowed(window_id)
                        if not use_bg:
                            _focus_hwnd(win.hwnd)
                            win = guard.verify_window_allowed(window_id)
                            pil_img, _, _ = _grab_window_pil(win)
                        else:
                            pil_img, _, _ = _grab_window_pil(win, prefer_background=True)
                        buf = io.BytesIO()
                        pil_img.save(buf, format="PNG")
                        saved_path = _save_cache_screenshot(runtime, win.hwnd, buf.getvalue(), "png")
                    ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0)
                    matched_lines = [
                        ln
                        for ln in (ocr.get("lines") or [])
                        if q_low in str(ln.get("text") or "").lower()
                    ]
                    if matched_lines:
                        return {
                            "found": True,
                            "target_type": target_type,
                            "query": q_clean,
                            "window_id": window_id,
                            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                            "attempts": attempts,
                            "matches": matched_lines[:10],
                        }

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "found": False,
                        "timed_out": True,
                        "target_type": target_type,
                        "query": q_clean,
                        "window_id": window_id,
                        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                        "attempts": attempts,
                    }
                time.sleep(min(interval, remaining))

    if (cfg.allow_clipboard or turbo) and _enabled("gui_clipboard"):

        @mcp.tool(
            name="gui_clipboard",
            description="Read or write plain text on the local clipboard (opt-in only, no length limit).",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_clipboard")
        def gui_clipboard(
            action: Literal["read", "write"],
            text: str = "",
        ) -> dict[str, Any]:
            require_desktop_unlocked(f"clipboard {action}")
            import pyperclip  # type: ignore

            _notify_gui(f"剪贴板 {'读取' if action == 'read' else '写入'}")
            if action == "read":
                content = pyperclip.paste() or ""
                return {
                    "action": "read",
                    "text": content,
                    "truncated": False,
                    "chars_read": len(content),
                }
            pyperclip.copy(text)
            return {"action": "write", "chars_written": len(text)}

    if _enabled("gui_list_tray_icons"):

        @mcp.tool(
            name="gui_list_tray_icons",
            description=(
                "List Windows system tray icons (both pinned visible icons and hidden overflow tray icons) via native "
                "UI Automation without stealing focus. Set include_taskbar_apps=true to also include running taskbar app "
                "buttons. Useful for discovering tray-resident Electron apps (QQ, WeChat, etc.) before calling gui_tray_action."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_list_tray_icons")
        def gui_list_tray_icons(include_taskbar_apps: bool = False) -> dict[str, Any]:
            if not turbo and not cfg.allow_fullscreen_capture:
                raise SandboxViolationError(
                    "TRAY_ACCESS_BLOCKED",
                    "Listing system tray icons requires Turbo Mode or allow_fullscreen_capture.",
                )
            icons = list_tray_icons(include_taskbar_apps=bool(include_taskbar_apps))
            lock_status = get_desktop_lock_status()
            return {
                "count": len(icons),
                "icons": icons,
                "desktop_locked": bool(lock_status.get("locked")),
            }

    if _enabled("gui_tray_action"):

        @mcp.tool(
            name="gui_tray_action",
            description=(
                "Natively wake or interact with a Windows system tray / overflow tray / taskbar icon by name substring "
                "(e.g. 'QQ', '微信', 'NekoPilot'). Automatically expands the hidden overflow tray when needed, performs "
                "click / double_click / right_click / invoke, and returns the newly woken or focused window_id so "
                "tray-resident Electron apps wake properly instead of leaving stale frames. Requires Turbo Mode."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_tray_action")
        def gui_tray_action(
            query: str,
            action: Literal["click", "double_click", "right_click", "invoke"] = "click",
            include_taskbar_apps: bool = True,
            wait_window_sec: float = 2.0,
        ) -> dict[str, Any]:
            if not turbo:
                raise SandboxViolationError(
                    "TRAY_ACCESS_BLOCKED",
                    "System tray activation (gui_tray_action) requires Turbo Mode.",
                )
            _notify_gui(f"托盘唤醒 · {query.strip()}", fullscreen=True)
            return activate_tray_icon(
                query,
                action=action,
                include_taskbar_apps=bool(include_taskbar_apps),
                wait_window_sec=float(wait_window_sec),
                guard=guard,
            )
