"""Unit tests for GUI interaction tools (focus, mouse, keyboard, clipboard, OCR) with mocked OS drivers."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

from local_pc_mcp.config import (
    AppConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from local_pc_mcp.modules import gui as gui_mod
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.gui_guard import GuiGuard, WindowInfo
from local_pc_mcp.server import build_mcp_server


def _make_gui_server(tmp_path: Path, *, turbo: bool = False, allow_clipboard: bool = True):
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                allow_fullscreen_capture=False,
                allow_clipboard=allow_clipboard,
                max_clipboard_chars=64,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            )
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


@pytest.mark.asyncio
async def test_gui_mouse_keyboard_clipboard_and_ocr_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp = _make_gui_server(tmp_path, turbo=False, allow_clipboard=True)
    mock_win = WindowInfo(
        hwnd=123456,
        title="Untitled - Notepad",
        process_name="notepad.exe",
        pid=9876,
        left=100,
        top=200,
        width=800,
        height=600,
    )
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid: mock_win)
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    # Fake pyautogui module
    mouse_calls: list[tuple] = []
    key_calls: list[tuple] = []
    fake_pyautogui = SimpleNamespace(
        FAILSAFE=False,
        click=lambda x, y: mouse_calls.append(("click", x, y)),
        doubleClick=lambda x, y: mouse_calls.append(("double_click", x, y)),
        rightClick=lambda x, y: mouse_calls.append(("right_click", x, y)),
        moveTo=lambda x, y, duration=0: mouse_calls.append(("move", x, y)),
        scroll=lambda d: mouse_calls.append(("scroll", d)),
        press=lambda k: key_calls.append(("press", k)),
        hotkey=lambda *ks: key_calls.append(("hotkey", ks)),
        write=lambda txt, interval=0: key_calls.append(("write", txt)),
    )
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pyautogui)

    # Fake pyperclip module
    clip_state = {"value": ""}
    fake_pyperclip = SimpleNamespace(
        paste=lambda: clip_state["value"],
        copy=lambda v: clip_state.__setitem__("value", v),
    )
    monkeypatch.setitem(sys.modules, "pyperclip", fake_pyperclip)

    # 1. Focus window
    res_focus = await mcp.call_tool("gui_focus_window", {"window_id": 123456})
    assert json.loads(res_focus.content[0].text)["focused"]["window_id"] == 123456

    # 2. Mouse click & scroll (relative coords converted to absolute screen coords)
    await mcp.call_tool(
        "gui_mouse_action",
        {"window_id": 123456, "action": "click", "rel_x": 50, "rel_y": 60},
    )
    await mcp.call_tool(
        "gui_mouse_action",
        {"window_id": 123456, "action": "scroll", "rel_x": 10, "rel_y": 20, "scroll_delta": -120},
    )
    assert ("click", 150, 260) in mouse_calls
    assert ("scroll", -120) in mouse_calls

    # 3. Keyboard typing, allowed hotkey, and blocked dangerous hotkey
    await mcp.call_tool("gui_keyboard_input", {"window_id": 123456, "text": "hello"})
    await mcp.call_tool("gui_keyboard_input", {"window_id": 123456, "keys": ["ctrl", "c"]})
    assert ("write", "hello") in key_calls
    assert ("hotkey", ("ctrl", "c")) in key_calls

    with pytest.raises(Exception) as exc_key:
        await mcp.call_tool("gui_keyboard_input", {"window_id": 123456, "keys": ["alt", "f4"]})
    assert "HOTKEY_BLOCKED" in str(exc_key.value.__cause__)

    # 4. Clipboard write, read truncation, and oversized write rejection
    await mcp.call_tool("gui_clipboard", {"action": "write", "text": "short text"})
    assert clip_state["value"] == "short text"

    clip_state["value"] = "A" * 100
    res_clip_read = await mcp.call_tool("gui_clipboard", {"action": "read"})
    clip_data = json.loads(res_clip_read.content[0].text)
    assert clip_data["truncated"] is True
    assert len(clip_data["text"]) == 64

    with pytest.raises(Exception) as exc_clip:
        await mcp.call_tool("gui_clipboard", {"action": "write", "text": "B" * 100})
    assert "CLIPBOARD_LIMIT_EXCEEDED" in str(exc_clip.value.__cause__)

    # 5. OCR window: fullscreen blocked in strict mode, allowlisted window succeeds
    with pytest.raises(Exception) as exc_ocr:
        await mcp.call_tool("gui_ocr_window", {"window_id": 0})
    assert "FULLSCREEN_CAPTURE_BLOCKED" in str(exc_ocr.value.__cause__)

    fake_img = PILImage.new("RGB", (800, 600), color=(20, 30, 40))
    monkeypatch.setattr(gui_mod, "_grab_window_pil", lambda w: (fake_img, "print_window", False))
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "zh-Hans-CN",
            "line_count": 1,
            "lines": [{"text": "确认", "rel_x": 400, "rel_y": 300, "x": 380, "y": 290, "w": 40, "h": 20}],
            "full_text": "确认",
        },
    )
    res_ocr = await mcp.call_tool("gui_ocr_window", {"window_id": 123456})
    ocr_data = json.loads(res_ocr.content[0].text)
    assert ocr_data["ok"] is True
    assert ocr_data["capture_method"] == "print_window"
    assert ocr_data["is_foreground"] is False
    assert ocr_data["lines"][0]["text"] == "确认"


@pytest.mark.asyncio
async def test_fullscreen_capture_falls_back_when_mss_bitblt_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp = _make_gui_server(tmp_path, turbo=True)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    class _FailingMSS:
        monitors = [{"left": 0, "top": 0, "width": 1920, "height": 1080}]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, monitor):
            raise RuntimeError("Windows graphics function failed: BitBlt")

    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(MSS=_FailingMSS, mss=_FailingMSS))

    # 1. mss BitBlt fails -> falls back to PIL.ImageGrab cleanly
    from PIL import ImageGrab

    fallback_img = PILImage.new("RGB", (640, 360), color=(40, 50, 60))
    monkeypatch.setattr(ImageGrab, "grab", lambda *a, **kw: fallback_img)

    res = await mcp.call_tool("gui_screenshot", {"window_id": 0, "format": "png"})
    meta = json.loads(res.content[1].text)
    assert meta["capture_method"] == "imagegrab"
    assert meta["original_size"] == {"width": 640, "height": 360}

    # 2. All fullscreen capture backends fail -> surfaces actionable diagnostic error
    monkeypatch.setattr(ImageGrab, "grab", lambda *a, **kw: (_ for _ in ()).throw(OSError("screen grab failed")))
    monkeypatch.setattr(gui_mod, "_capture_desktop_via_win32_dc", lambda: (_ for _ in ()).throw(OSError("BitBlt failed")))

    with pytest.raises(Exception) as exc_all:
        await mcp.call_tool("gui_screenshot", {"window_id": 0})
    cause_text = str(exc_all.value.__cause__)
    assert "BitBlt" in cause_text
    assert "gui_inspect_ui_tree" in cause_text


@pytest.mark.asyncio
async def test_gui_background_mode_does_not_focus_or_move_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                default_background_mode=True,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)

    fake_win = WindowInfo(
        hwnd=223344,
        title="BG Notepad",
        process_name="notepad.exe",
        pid=9001,
        left=100,
        top=200,
        width=800,
        height=600,
    )
    monkeypatch.setattr(gui_mod.GuiGuard, "verify_window_allowed", lambda self, wid: fake_win)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    focus_calls: list[int] = []
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: focus_calls.append(hwnd))

    # Fail test if foreground pyautogui is accidentally touched in background mode
    monkeypatch.setitem(
        sys.modules,
        "pyautogui",
        SimpleNamespace(
            FAILSAFE=True,
            click=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("host cursor moved!")),
            write=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("foreground keyboard used!")),
        ),
    )

    posted_msgs: list[tuple[int, int, int, int]] = []
    monkeypatch.setattr(gui_mod, "_resolve_child_window_at", lambda hwnd, ax, ay: (556677, ax - 100, ay - 200))
    monkeypatch.setattr(gui_mod, "_get_hwnd_class_name", lambda hwnd: "Edit" if hwnd == 556677 else "Notepad")
    monkeypatch.setattr(
        gui_mod,
        "_resolve_bg_keyboard_target",
        lambda hwnd: (556677, "Edit", "gui_thread_focus"),
    )
    monkeypatch.setattr(
        gui_mod,
        "_post_win_msg",
        lambda hwnd, msg, wp, lp: posted_msgs.append((hwnd, msg, wp, lp)) or True,
    )

    # 1. Background mouse click sends WM_MOUSEMOVE + WM_LBUTTONDOWN + WM_LBUTTONUP without focusing
    res_click = await mcp.call_tool(
        "gui_mouse_action",
        {"window_id": 223344, "action": "click", "rel_x": 120, "rel_y": 80},
    )
    click_data = json.loads(res_click.content[0].text)
    assert click_data["background"] is True
    assert click_data["cursor_moved"] is False
    assert click_data["target_hwnd"] == 556677
    assert click_data["target_class"] == "Edit"
    assert click_data["messages_posted"] == 3
    assert focus_calls == []
    assert [m[1] for m in posted_msgs] == [
        gui_mod._WM_MOUSEMOVE,
        gui_mod._WM_LBUTTONDOWN,
        gui_mod._WM_LBUTTONUP,
    ]

    # 2. Background keyboard text & keys send WM_CHAR / WM_KEYDOWN+KEYUP to resolved child without focusing
    posted_msgs.clear()
    res_type = await mcp.call_tool("gui_keyboard_input", {"window_id": 223344, "text": "Hi"})
    type_data = json.loads(res_type.content[0].text)
    assert type_data["background"] is True
    assert type_data["focus_changed"] is False
    assert type_data["target_hwnd"] == 556677
    assert type_data["target_class"] == "Edit"
    assert type_data["target_resolution"] == "gui_thread_focus"
    assert type_data["messages_posted"] == 2
    assert all(m[0] == 556677 for m in posted_msgs)
    assert [m[1] for m in posted_msgs] == [gui_mod._WM_CHAR, gui_mod._WM_CHAR]
    assert [m[2] for m in posted_msgs] == [ord("H"), ord("i")]

    posted_msgs.clear()
    res_keys = await mcp.call_tool("gui_keyboard_input", {"window_id": 223344, "keys": ["ctrl", "a"]})
    keys_data = json.loads(res_keys.content[0].text)
    assert keys_data["background"] is True
    assert keys_data["keys_sent"] == ["ctrl", "a"]
    assert keys_data["target_hwnd"] == 556677
    assert keys_data["messages_posted"] == 4
    assert all(m[0] == 556677 for m in posted_msgs)
    assert [m[1] for m in posted_msgs] == [
        gui_mod._WM_KEYDOWN,
        gui_mod._WM_KEYDOWN,
        gui_mod._WM_KEYUP,
        gui_mod._WM_KEYUP,
    ]
    assert focus_calls == []

    # 3. Background OCR skips _focus_hwnd and passes prefer_background=True
    grab_flags: list[bool] = []
    fake_img = PILImage.new("RGB", (800, 600), color=(20, 30, 40))
    monkeypatch.setattr(
        gui_mod,
        "_grab_window_pil",
        lambda w, prefer_background=False: grab_flags.append(prefer_background) or (fake_img, "print_window", False),
    )
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0, language="": {"ok": True, "lines": [], "full_text": ""},
    )
    res_ocr = await mcp.call_tool("gui_ocr_window", {"window_id": 223344})
    ocr_data = json.loads(res_ocr.content[0].text)
    assert ocr_data["background"] is True
    assert grab_flags == [True]
    assert focus_calls == []


def test_bg_keyboard_target_resolution_priority_and_post_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    top_hwnd = 1000
    focus_child = 1001
    caret_child = 1002
    clicked_child = 1003
    fallback_child = 1004

    valid_children = {focus_child, caret_child, clicked_child, fallback_child}
    monkeypatch.setattr(
        gui_mod, "_is_valid_child_of", lambda top, ch: top == top_hwnd and ch in valid_children
    )
    monkeypatch.setattr(
        gui_mod, "_get_hwnd_class_name", lambda h: "Edit" if h in valid_children else "TopCls"
    )
    monkeypatch.setattr(gui_mod, "_find_editable_child_hwnd", lambda top: (fallback_child, "Edit"))
    gui_mod._remember_bg_target(top_hwnd, clicked_child)

    # 1. gui_thread_focus takes highest priority
    monkeypatch.setattr(gui_mod, "_get_gui_thread_focus_targets", lambda top: (focus_child, caret_child))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (focus_child, "Edit", "gui_thread_focus")

    # 2. gui_thread_caret used when hwndFocus is absent
    monkeypatch.setattr(gui_mod, "_get_gui_thread_focus_targets", lambda top: (0, caret_child))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (caret_child, "Edit", "gui_thread_caret")

    # 3. last_clicked_child used when thread has no focus/caret (background window)
    monkeypatch.setattr(gui_mod, "_get_gui_thread_focus_targets", lambda top: (0, 0))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (clicked_child, "Edit", "last_clicked_child")

    # 4. editable_child_fallback used when no remembered child is valid
    valid_children.discard(clicked_child)
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (fallback_child, "Edit", "editable_child_fallback")

    # 5. top_window fallback when no child controls exist
    monkeypatch.setattr(gui_mod, "_find_editable_child_hwnd", lambda top: (0, ""))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (top_hwnd, "TopCls", "top_window")

    # 6. PostMessageW failure must raise GUI_BG_POST_FAILED instead of false success
    def _fail_uipi(hwnd: int, msg: int, wp: int, lp: int) -> bool:
        gui_mod._LAST_POST_ERROR_TLS.code = 5
        return False

    monkeypatch.setattr(gui_mod, "_post_win_msg", _fail_uipi)
    win = WindowInfo(
        hwnd=top_hwnd,
        title="Elevated Window",
        process_name="app.exe",
        pid=1234,
        left=0,
        top=0,
        width=600,
        height=400,
    )
    with pytest.raises(gui_mod.SandboxViolationError) as exc_kb:
        gui_mod._bg_keyboard_input(win, text="NP-BG-TEST")
    assert exc_kb.value.code == "GUI_BG_POST_FAILED"
    assert "UIPI" in str(exc_kb.value)

    monkeypatch.setattr(gui_mod, "_resolve_child_window_at", lambda h, x, y: (focus_child, 10, 10))
    with pytest.raises(gui_mod.SandboxViolationError) as exc_ms:
        gui_mod._bg_mouse_action(win, "click", 10, 10, 10, 10)
    assert exc_ms.value.code == "GUI_BG_POST_FAILED"


@pytest.mark.skipif(sys.platform != "win32", reason="Real Win32 EDIT test requires Windows")
def test_bg_keyboard_input_real_win32_edit_controls() -> None:
    import threading
    import time
    import win32con
    import win32gui

    ready = threading.Event()
    stop = threading.Event()
    state: dict[str, int] = {}
    cls_name = f"NekoPilotBgEditTest_{int(time.time() * 1000)}"

    def _wnd_thread() -> None:
        wc = win32gui.WNDCLASS()
        hinst = win32gui.GetModuleHandle(None)
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        wc.lpfnWndProc = win32gui.DefWindowProc
        cls_atom = win32gui.RegisterClass(wc)
        top = win32gui.CreateWindowEx(
            win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW,
            cls_atom,
            "NekoPilot Real Edit Test",
            win32con.WS_POPUP | win32con.WS_VISIBLE,
            40,
            40,
            340,
            240,
            0,
            0,
            hinst,
            None,
        )
        # First child is read-only EDIT: must be skipped in favor of editable EDIT
        ro_edit = win32gui.CreateWindowEx(
            0,
            "EDIT",
            "READONLY",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_READONLY,
            10,
            10,
            300,
            30,
            top,
            100,
            hinst,
            None,
        )
        edit1 = win32gui.CreateWindowEx(
            0,
            "EDIT",
            "",
            win32con.WS_CHILD
            | win32con.WS_VISIBLE
            | win32con.WS_BORDER
            | win32con.ES_MULTILINE
            | win32con.ES_WANTRETURN,
            10,
            50,
            300,
            80,
            top,
            101,
            hinst,
            None,
        )
        edit2 = win32gui.CreateWindowEx(
            0,
            "EDIT",
            "",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER,
            10,
            145,
            300,
            40,
            top,
            102,
            hinst,
            None,
        )
        state["top"] = top
        state["ro"] = ro_edit
        state["edit1"] = edit1
        state["edit2"] = edit2
        ready.set()
        while not stop.is_set():
            win32gui.PumpWaitingMessages()
            time.sleep(0.01)
        win32gui.DestroyWindow(top)
        win32gui.UnregisterClass(cls_atom, hinst)

    t = threading.Thread(target=_wnd_thread, daemon=True)
    t.start()
    assert ready.wait(5), "Test Win32 window failed to initialize"
    try:
        fg_before = win32gui.GetForegroundWindow()
        rect = win32gui.GetWindowRect(state["top"])
        win = WindowInfo(
            hwnd=state["top"],
            title="NekoPilot Real Edit Test",
            process_name="python.exe",
            pid=0,
            left=rect[0],
            top=rect[1],
            width=rect[2] - rect[0],
            height=rect[3] - rect[1],
        )

        # 1. Direct background typing targets editable edit1 (skips read-only EDIT) without stealing focus
        res1 = gui_mod._bg_keyboard_input(win, text="NP-BG-TEST\nLINE2")
        time.sleep(0.12)
        assert res1["target_hwnd"] == state["edit1"]
        assert res1["target_class"].lower() == "edit"
        assert res1["focus_changed"] is False
        assert win32gui.GetWindowText(state["ro"]) == "READONLY"
        assert win32gui.GetWindowText(state["edit1"]) == "NP-BG-TEST\r\nLINE2"
        assert win32gui.GetForegroundWindow() == fg_before

        # 2. Background click on edit2 then background typing routes cleanly to edit2
        res_click = gui_mod._bg_mouse_action(win, "click", rect[0] + 60, rect[1] + 165, 60, 165)
        assert res_click["target_hwnd"] == state["edit2"]
        res2 = gui_mod._bg_keyboard_input(win, text="EDIT2-OK")
        time.sleep(0.12)
        assert res2["target_hwnd"] == state["edit2"]
        assert win32gui.GetWindowText(state["edit2"]) == "EDIT2-OK"
        assert win32gui.GetWindowText(state["edit1"]) == "NP-BG-TEST\r\nLINE2"
        assert win32gui.GetForegroundWindow() == fg_before
    finally:
        stop.set()
        t.join(5)

    # 3. Posting to destroyed HWND fails with GUI_BG_POST_FAILED instead of false success
    with pytest.raises(gui_mod.SandboxViolationError) as exc_dead:
        gui_mod._bg_keyboard_input(win, text="DEAD")
    assert exc_dead.value.code == "GUI_BG_POST_FAILED"
