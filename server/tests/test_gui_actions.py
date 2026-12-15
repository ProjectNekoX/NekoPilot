"""Unit tests for GUI interaction tools (focus, mouse, keyboard, clipboard, OCR) with mocked OS drivers."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

_RUN_LIVE_GUI_TESTS = os.environ.get("NEKOPILOT_LIVE_GUI_TESTS", "").strip().lower() in {
    "1",
    "true",
    "yes",
}

from nekopilot.config import (
    AppConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_capture as gui_cap_mod
from nekopilot.modules import gui_input as gui_inp_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.server import build_mcp_server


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

    # 4. Clipboard write & read (unlimited length)
    await mcp.call_tool("gui_clipboard", {"action": "write", "text": "short text"})
    assert clip_state["value"] == "short text"

    clip_state["value"] = "A" * 10000
    res_clip_read = await mcp.call_tool("gui_clipboard", {"action": "read"})
    clip_data = json.loads(res_clip_read.content[0].text)
    assert clip_data["truncated"] is False
    assert len(clip_data["text"]) == 10000

    await mcp.call_tool("gui_clipboard", {"action": "write", "text": "B" * 10000})
    assert clip_state["value"] == "B" * 10000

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
    monkeypatch.setattr(gui_cap_mod, "_capture_desktop_via_win32_dc", lambda: (_ for _ in ()).throw(OSError("BitBlt failed")))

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
    monkeypatch.setattr(gui_inp_mod, "_resolve_child_window_at", lambda hwnd, ax, ay: (556677, ax - 100, ay - 200))
    monkeypatch.setattr(gui_inp_mod, "_get_hwnd_class_name", lambda hwnd: "Edit" if hwnd == 556677 else "Notepad")
    monkeypatch.setattr(
        gui_inp_mod,
        "_resolve_bg_keyboard_target",
        lambda hwnd: (556677, "Edit", "gui_thread_focus"),
    )
    monkeypatch.setattr(
        gui_inp_mod,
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
        gui_inp_mod, "_is_valid_child_of", lambda top, ch: top == top_hwnd and ch in valid_children
    )
    monkeypatch.setattr(
        gui_inp_mod, "_get_hwnd_class_name", lambda h: "Edit" if h in valid_children else "TopCls"
    )
    monkeypatch.setattr(gui_inp_mod, "_find_editable_child_hwnd", lambda top: (fallback_child, "Edit"))
    gui_mod._remember_bg_target(top_hwnd, clicked_child)

    # 1. gui_thread_focus takes highest priority
    monkeypatch.setattr(gui_inp_mod, "_get_gui_thread_focus_targets", lambda top: (focus_child, caret_child))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (focus_child, "Edit", "gui_thread_focus")

    # 2. gui_thread_caret used when hwndFocus is absent
    monkeypatch.setattr(gui_inp_mod, "_get_gui_thread_focus_targets", lambda top: (0, caret_child))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (caret_child, "Edit", "gui_thread_caret")

    # 3. last_clicked_child used when thread has no focus/caret (background window)
    monkeypatch.setattr(gui_inp_mod, "_get_gui_thread_focus_targets", lambda top: (0, 0))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (clicked_child, "Edit", "last_clicked_child")

    # 4. editable_child_fallback used when no remembered child is valid
    valid_children.discard(clicked_child)
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (fallback_child, "Edit", "editable_child_fallback")

    # 5. top_window fallback when no child controls exist
    monkeypatch.setattr(gui_inp_mod, "_find_editable_child_hwnd", lambda top: (0, ""))
    assert gui_mod._resolve_bg_keyboard_target(top_hwnd) == (top_hwnd, "TopCls", "top_window")

    # 6. PostMessageW failure must raise GUI_BG_POST_FAILED instead of false success
    def _fail_uipi(hwnd: int, msg: int, wp: int, lp: int) -> bool:
        gui_mod._LAST_POST_ERROR_TLS.code = 5
        return False

    monkeypatch.setattr(gui_inp_mod, "_post_win_msg", _fail_uipi)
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

    monkeypatch.setattr(gui_inp_mod, "_resolve_child_window_at", lambda h, x, y: (focus_child, 10, 10))
    with pytest.raises(gui_mod.SandboxViolationError) as exc_ms:
        gui_mod._bg_mouse_action(win, "click", 10, 10, 10, 10)
    assert exc_ms.value.code == "GUI_BG_POST_FAILED"


@pytest.mark.skipif(
    sys.platform != "win32" or not _RUN_LIVE_GUI_TESTS,
    reason="Interactive Win32 EDIT window test is opt-in (set NEKOPILOT_LIVE_GUI_TESTS=1 to run)",
)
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


def test_bg_mouse_and_keyboard_uia_dispatch_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    win = WindowInfo(
        hwnd=889900,
        title="WPF App",
        process_name="wpfapp.exe",
        pid=4321,
        left=100,
        top=100,
        width=800,
        height=600,
    )
    posted: list[tuple[int, int]] = []
    monkeypatch.setattr(gui_inp_mod, "_resolve_child_window_at", lambda h, x, y: (h, x - 100, y - 100))
    monkeypatch.setattr(gui_inp_mod, "_get_hwnd_class_name", lambda h: "HwndWrapper[WPFApp;;demo]")
    monkeypatch.setattr(
        gui_inp_mod, "_post_win_msg", lambda h, m, wp, lp: posted.append((h, m)) or True
    )

    # 1. Background click uses UIA invoke when available and skips PostMessageW
    uia_click_result = {
        "window_id": win.hwnd,
        "target_hwnd": win.hwnd,
        "target_class": "HwndWrapper[WPFApp;;demo]",
        "action": "click",
        "method": "uia_invoke",
        "uia_control_type": "Button",
        "uia_name": "启动",
        "uia_automation_id": "StartBtn",
        "rel_x": 200,
        "rel_y": 150,
        "client_x": 200,
        "client_y": 150,
        "background": True,
        "cursor_moved": False,
        "focus_changed": False,
    }
    monkeypatch.setattr(gui_inp_mod, "_try_bg_uia_click_at", lambda *a, **kw: uia_click_result)
    res_uia = gui_mod._bg_mouse_action(win, "click", 300, 250, 200, 150)
    assert res_uia["method"] == "uia_invoke"
    assert res_uia["uia_name"] == "启动"
    assert posted == []
    assert gui_mod._get_remembered_bg_uia_point(win.hwnd) == (300, 250)

    # 2. When UIA click returns None, falls back cleanly to Win32 PostMessageW
    monkeypatch.setattr(gui_inp_mod, "_try_bg_uia_click_at", lambda *a, **kw: None)
    res_fb = gui_mod._bg_mouse_action(win, "click", 310, 260, 210, 160)
    assert res_fb["method"] == "win32_post_message"
    assert len(posted) == 3

    # 3. Windowless WPF class uses UIA ValuePattern for text input
    posted.clear()
    monkeypatch.setattr(
        gui_inp_mod,
        "_resolve_bg_keyboard_target",
        lambda h: (win.hwnd, "HwndWrapper[WPFApp;;demo]", "top_window"),
    )
    uia_text_calls: list[str] = []
    monkeypatch.setattr(
        gui_inp_mod,
        "_try_bg_uia_text_input",
        lambda w, txt, **kw: uia_text_calls.append(txt)
        or {
            "window_id": w.hwnd,
            "target_hwnd": w.hwnd,
            "target_class": kw["target_class"],
            "target_resolution": "uia_last_clicked",
            "method": "uia_value_pattern",
            "chars_typed": len(txt),
            "background": True,
            "focus_changed": False,
        },
    )
    res_txt = gui_mod._bg_keyboard_input(win, text="HelloWPF")
    assert res_txt["method"] == "uia_value_pattern"
    assert uia_text_calls == ["HelloWPF"]
    assert posted == []

    # 4. Native Edit class skips UIA text input and uses Win32 WM_CHAR directly
    uia_text_calls.clear()
    monkeypatch.setattr(
        gui_inp_mod,
        "_resolve_bg_keyboard_target",
        lambda h: (556677, "Edit", "gui_thread_focus"),
    )
    res_native = gui_mod._bg_keyboard_input(win, text="Hi")
    assert res_native["method"] == "win32_post_message"
    assert uia_text_calls == []
    assert len(posted) == 2


@pytest.mark.skipif(
    sys.platform != "win32" or not _RUN_LIVE_GUI_TESTS,
    reason="Interactive WPF UIA window test is opt-in (set NEKOPILOT_LIVE_GUI_TESTS=1 to run)",
)
def test_bg_uia_real_wpf_window_button_checkbox_and_textbox(tmp_path: Path) -> None:
    import subprocess
    import time
    import win32gui

    state_file = tmp_path / "wpf_state.json"
    ready_file = tmp_path / "wpf_ready.json"
    ps_script = tmp_path / "wpf_host.ps1"
    ps_script.write_text(
        f"""
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
$statePath = {json.dumps(str(state_file))}
$readyPath = {json.dumps(str(ready_file))}

$win = New-Object System.Windows.Window
$win.Title = "NekoPilot WPF BG Test"
$win.Width = 360
$win.Height = 280
$win.Left = 60
$win.Top = 60
$win.ShowActivated = $false
$win.WindowStyle = [System.Windows.WindowStyle]::ToolWindow

$panel = New-Object System.Windows.Controls.StackPanel
$panel.Margin = New-Object System.Windows.Thickness(16)

$btn = New-Object System.Windows.Controls.Button
$btn.Name = "LaunchBtn"
$btn.Content = "启动测试"
$btn.Height = 36
$btn.Margin = New-Object System.Windows.Thickness(0, 0, 0, 10)

$chk = New-Object System.Windows.Controls.CheckBox
$chk.Name = "SilentOpt"
$chk.Content = "静默开关"
$chk.Height = 26
$chk.Margin = New-Object System.Windows.Thickness(0, 0, 0, 10)

$box1 = New-Object System.Windows.Controls.TextBox
$box1.Name = "Box1"
$box1.Height = 32
$box1.Margin = New-Object System.Windows.Thickness(0, 0, 0, 10)

$box2 = New-Object System.Windows.Controls.TextBox
$box2.Name = "Box2"
$box2.Height = 32

$panel.Children.Add($btn) | Out-Null
$panel.Children.Add($chk) | Out-Null
$panel.Children.Add($box1) | Out-Null
$panel.Children.Add($box2) | Out-Null
$win.Content = $panel

$script:clicks = 0
$saveState = {{
    $payload = @{{
        clicks = $script:clicks
        checked = [bool]$chk.IsChecked
        box1 = [string]$box1.Text
        box2 = [string]$box2.Text
    }} | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($statePath, $payload, [System.Text.Encoding]::UTF8)
}}

$btn.Add_Click({{ $script:clicks++; & $saveState }})
$chk.Add_Checked({{ & $saveState }})
$chk.Add_Unchecked({{ & $saveState }})
$box1.Add_TextChanged({{ & $saveState }})
$box2.Add_TextChanged({{ & $saveState }})

$win.Add_ContentRendered({{
    & $saveState
    $helper = New-Object System.Windows.Interop.WindowInteropHelper($win)
    $hwnd = [int64]$helper.Handle
    $info = @{{ hwnd = $hwnd }} | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($readyPath, $info, [System.Text.Encoding]::UTF8)
}})

$app = New-Object System.Windows.Application
$app.Run($win) | Out-Null
""",
        encoding="utf-8-sig",
    )

    proc = subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-STA",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps_script),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    try:
        deadline = time.monotonic() + 12.0
        while not ready_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"WPF host exited early: {proc.stderr.read().decode(errors='ignore')}")
            time.sleep(0.05)
        assert ready_file.exists(), "WPF test window did not become ready in time"

        hwnd = int(json.loads(ready_file.read_text(encoding="utf-8-sig"))["hwnd"])
        gui_mod.ensure_dpi_aware()
        rect = win32gui.GetWindowRect(hwnd)
        win = WindowInfo(
            hwnd=hwnd,
            title="NekoPilot WPF BG Test",
            process_name="powershell.exe",
            pid=proc.pid,
            left=rect[0],
            top=rect[1],
            width=rect[2] - rect[0],
            height=rect[3] - rect[1],
        )

        # Locate real WPF control coordinates via UIA tree
        tree = gui_mod._dump_uia_tree(win, max_depth=5)
        coords: dict[str, tuple[int, int]] = {}

        def _walk(node: dict[str, object]) -> None:
            aid = str(node.get("automation_id") or "")
            rr = node.get("rel_rect")
            if aid and isinstance(rr, dict):
                coords[aid] = (int(rr["center_x"]), int(rr["center_y"]))
            for ch in node.get("children") or []:
                if isinstance(ch, dict):
                    _walk(ch)

        _walk(tree["tree"])
        assert {"LaunchBtn", "SilentOpt", "Box2"}.issubset(coords.keys()), f"Missing controls: {coords}"

        fg_before = win32gui.GetForegroundWindow()

        # 1. Background click on WPF Button -> invokes via UIA InvokePattern without focusing
        bx, by = coords["LaunchBtn"]
        res_btn = gui_mod._bg_mouse_action(win, "click", win.left + bx, win.top + by, bx, by)
        assert res_btn["method"] == "uia_invoke"
        assert res_btn["uia_control_type"] == "Button"
        assert res_btn["focus_changed"] is False
        assert res_btn["cursor_moved"] is False
        if fg_before and win32gui.IsWindow(fg_before) and not win32gui.IsIconic(fg_before):
            assert win32gui.GetForegroundWindow() == fg_before

        # 2. Background click on WPF CheckBox -> toggles via UIA TogglePattern without focusing
        cx, cy = coords["SilentOpt"]
        res_chk = gui_mod._bg_mouse_action(win, "click", win.left + cx, win.top + cy, cx, cy)
        assert res_chk["method"] == "uia_toggle"
        assert res_chk["uia_control_type"] == "CheckBox"
        assert res_chk["focus_changed"] is False
        if fg_before and win32gui.IsWindow(fg_before) and not win32gui.IsIconic(fg_before):
            assert win32gui.GetForegroundWindow() == fg_before

        # 3. Background click on Box2 (locks UIA focus target without WM_LBUTTONDOWN) + text input via ValuePattern
        tx, ty = coords["Box2"]
        res_box_click = gui_mod._bg_mouse_action(win, "click", win.left + tx, win.top + ty, tx, ty)
        assert res_box_click["method"] == "uia_focus_target"
        assert res_box_click["uia_automation_id"] == "Box2"
        assert res_box_click["focus_changed"] is False
        res_txt = gui_mod._bg_keyboard_input(win, text="WPF-BG-OK")
        assert res_txt["method"] == "uia_value_pattern"
        assert res_txt["target_resolution"] == "uia_last_clicked"
        assert res_txt["uia_automation_id"] == "Box2"
        assert res_txt["focus_changed"] is False
        if fg_before and win32gui.IsWindow(fg_before) and not win32gui.IsIconic(fg_before):
            assert win32gui.GetForegroundWindow() == fg_before

        time.sleep(0.15)
        st = json.loads(state_file.read_text(encoding="utf-8-sig"))
        assert st["clicks"] == 1
        assert st["checked"] is True
        assert st["box1"] == ""
        assert st["box2"] == "WPF-BG-OK"
        # The WPF target must not remain foreground. A separate desktop app
        # may legitimately receive focus asynchronously during this wait;
        # exact previous-focus restoration is asserted synchronously per action above.
        assert win32gui.GetForegroundWindow() != hwnd
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()


@pytest.mark.asyncio
async def test_gui_control_indicator_switch_on_and_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopilot.modules import gui_indicator as ind_mod

    shown: list[str] = []
    contexts: list[dict[str, object]] = []
    monkeypatch.setattr(ind_mod._INDICATOR, "show", lambda msg, hold_sec=3.2: shown.append(msg))
    monkeypatch.setattr(
        ind_mod._INDICATOR,
        "configure_context",
        lambda **kw: contexts.append(dict(kw)),
    )
    monkeypatch.setattr(gui_mod, "_bg_mouse_action", lambda *a, **kw: {"ok": True, "background": True})

    fake_win = WindowInfo(
        hwnd=334455,
        title="Demo Window",
        process_name="notepad.exe",
        pid=1234,
        left=0,
        top=0,
        width=800,
        height=600,
    )
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid: fake_win)

    # 1. Default show_control_indicator=True triggers top-banner notification + window & click-ripple context
    cfg_on = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                default_background_mode=True,
                show_control_indicator=True,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            )
        ),
        base_dir=tmp_path,
    )
    mcp_on = build_mcp_server(RuntimeState(cfg_on))
    await mcp_on.call_tool(
        "gui_mouse_action",
        {"window_id": 334455, "action": "click", "rel_x": 100, "rel_y": 100},
    )
    assert len(shown) == 1
    assert "NekoPilot AI" in shown[0]
    assert "notepad.exe" in shown[0]
    assert len(contexts) == 1
    assert contexts[0]["target_hwnd"] == 334455
    assert contexts[0]["click_point"] == (100, 100)

    # 2. show_control_indicator=False suppresses top-banner notification
    shown.clear()
    contexts.clear()
    cfg_off = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                default_background_mode=True,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            )
        ),
        base_dir=tmp_path,
    )
    mcp_off = build_mcp_server(RuntimeState(cfg_off))
    await mcp_off.call_tool(
        "gui_mouse_action",
        {"window_id": 334455, "action": "click", "rel_x": 100, "rel_y": 100},
    )
    assert shown == []
    assert contexts == []


def test_gui_indicator_theme_sync_and_glass_renderer(tmp_path: Path) -> None:
    from nekopilot.modules import gui_indicator as ind_mod

    prev_theme = ind_mod.get_gui_indicator_theme()
    try:
        assert ind_mod.set_gui_indicator_theme("dark", cache_dir=tmp_path) == "dark"
        assert ind_mod.get_gui_indicator_theme() == "dark"
        assert (tmp_path / "ui_theme.txt").read_text(encoding="utf-8").strip() == "dark"

        assert ind_mod.set_gui_indicator_theme("light", cache_dir=tmp_path) == "light"
        assert ind_mod.get_gui_indicator_theme() == "light"
        assert (tmp_path / "ui_theme.txt").read_text(encoding="utf-8").strip() == "light"

        renderer = ind_mod._GlassRenderer()
        for theme in ("light", "dark"):
            img, cw, ch = renderer.render_banner_frame(
                "后台鼠标 click · Notepad.exe",
                "Ctrl+Alt+Shift+K",
                theme,
                1.25,
                1920,
                elapsed_sec=0.4,
                progress_remaining=0.75,
            )
            assert img.mode == "RGBA"
            assert cw >= 320 and ch >= 50
            # Verify AI tag and panic hotkey capsules stay opaque (no RGBA punch-through hole)
            for box_key in ("tag_box", "chip_box"):
                box = renderer._banner_metrics[box_key]
                assert box is not None
                bx0, by0, bx1, by1 = box
                cx_px, cy_px = (bx0 + bx1) // 2, (by0 + by1) // 2
                assert img.getpixel((cx_px, cy_px))[3] >= 230, f"{theme} {box_key} punched transparent hole"

            strips, edge_t = renderer.build_screen_edge_strips(1920, 1080, theme, 1.25)
            assert set(strips.keys()) == {"top", "bottom", "left", "right"}
            assert edge_t >= 18
            assert strips["top"].size == (1920, edge_t)
            assert strips["bottom"].size == (1920, edge_t)
            assert strips["left"].size == (edge_t, 1080 - edge_t * 2)
            assert strips["right"].size == (edge_t, 1080 - edge_t * 2)

            top_wave = renderer.render_top_edge_wave(strips["top"], theme, 1.25, elapsed_sec=0.6)
            assert top_wave.mode == "RGBA"
            assert top_wave.size == (1920, edge_t)

            perim_frames = renderer.render_perimeter_frame(strips, theme, 1.25, elapsed_sec=1.1)
            assert set(perim_frames.keys()) == {"top", "bottom", "left", "right"}
            assert perim_frames["top"].size == (1920, edge_t)
            assert perim_frames["right"].size == (edge_t, 1080 - edge_t * 2)

            ripple_img = renderer.render_ripple_frame(0.35, theme, 1.25)
            assert ripple_img.mode == "RGBA"
            assert ripple_img.size[0] == ripple_img.size[1] and ripple_img.size[0] >= 84
    finally:
        ind_mod.set_gui_indicator_theme(prev_theme, cache_dir=tmp_path)


def test_server_startup_banner_alignment_and_fields(tmp_path: Path) -> None:
    from nekopilot.server import build_startup_banner

    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=8765,
            admin_port=8766,
            public_base_url="https://example.test",
            turbo_mode=True,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        base_dir=tmp_path,
    )
    banner = build_startup_banner(cfg)
    lines = banner.splitlines()
    assert len(lines) >= 10
    # Every box line must have identical character width for pixel-perfect monospace alignment
    widths = {len(line) for line in lines}
    assert len(widths) == 1, f"Inconsistent banner line widths: {widths}"
    assert "( ^.^ )" in banner
    assert "NekoPilot MCP Engine" in banner
    assert "TURBO UNRESTRICTED" in banner
    assert "example.test/mcp" in banner


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 ctypes check")
def test_gui_indicator_win32_apis_use_64bit_safe_handles() -> None:
    from ctypes import wintypes
    from nekopilot.modules import gui_indicator as ind_mod

    user32, gdi32 = ind_mod._load_win32_apis()
    # Second argument of SetWindowPos (hWndInsertAfter = HWND_TOPMOST/-1) MUST be HWND (64-bit on amd64)
    assert user32.SetWindowPos.argtypes[0] is wintypes.HWND
    assert user32.SetWindowPos.argtypes[1] is wintypes.HWND
    assert user32.PostMessageW.argtypes[0] is wintypes.HWND
    assert user32.UpdateLayeredWindow.argtypes[0] is wintypes.HWND
    assert user32.GetDC.restype is wintypes.HDC
    # GDI handle creators must return 64-bit handle types instead of signed 32-bit c_int
    assert gdi32.CreateFontW.restype is wintypes.HFONT
    assert gdi32.CreateSolidBrush.restype is wintypes.HBRUSH
    assert gdi32.CreatePen.restype is wintypes.HPEN
    assert gdi32.CreateRoundRectRgn.restype is wintypes.HRGN
    assert gdi32.CreateCompatibleDC.restype is wintypes.HDC
    assert gdi32.CreateDIBSection.restype is wintypes.HBITMAP
    assert gdi32.SelectObject.restype is wintypes.HGDIOBJ


@pytest.mark.asyncio
async def test_turbo_gui_global_desktop_drag_modifiers_and_window_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nekopilot.security import gui_guard as gg_mod

    _, mcp = _make_gui_server(tmp_path, turbo=True, allow_clipboard=True)
    mock_win = WindowInfo(
        hwnd=222333,
        title="Target App",
        process_name="demo.exe",
        pid=54321,
        left=100,
        top=100,
        width=800,
        height=600,
        is_minimized=False,
        is_foreground=True,
        is_elevated=False,
    )
    monkeypatch.setattr(gg_mod, "get_virtual_screen_bounds", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: mock_win)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [mock_win])
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    events: list[tuple] = []
    fake_pyautogui = SimpleNamespace(
        FAILSAFE=True,
        click=lambda x, y: events.append(("click", x, y)),
        doubleClick=lambda x, y: events.append(("double_click", x, y)),
        rightClick=lambda x, y: events.append(("right_click", x, y)),
        middleClick=lambda x, y: events.append(("middle_click", x, y)),
        moveTo=lambda x, y, duration=0: events.append(("move", x, y)),
        dragTo=lambda x, y, duration=0, button="left": events.append(("drag", x, y, button)),
        scroll=lambda d: events.append(("scroll", d)),
        hscroll=lambda d: events.append(("hscroll", d)),
        mouseDown=lambda x, y, button="left": events.append(("mouse_down", x, y)),
        mouseUp=lambda x, y, button="left": events.append(("mouse_up", x, y)),
        keyDown=lambda k: events.append(("key_down", k)),
        keyUp=lambda k: events.append(("key_up", k)),
        press=lambda k: events.append(("press", k)),
        hotkey=lambda *ks: events.append(("hotkey", ks)),
        write=lambda txt, interval=0: events.append(("write", txt)),
    )
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pyautogui)

    clip_state = {"val": "original_clip"}
    fake_pyperclip = SimpleNamespace(
        paste=lambda: clip_state["val"],
        copy=lambda v: clip_state.__setitem__("val", v),
    )
    monkeypatch.setitem(sys.modules, "pyperclip", fake_pyperclip)

    # 1. Global virtual screen drag with modifier in Turbo mode (window_id=0)
    res_drag = await mcp.call_tool(
        "gui_mouse_action",
        {
            "window_id": 0,
            "action": "drag",
            "rel_x": 50,
            "rel_y": 60,
            "end_rel_x": 300,
            "end_rel_y": 400,
            "modifiers": ["ctrl"],
        },
    )
    drag_data = json.loads(res_drag.content[0].text)
    assert drag_data["scope"] == "virtual_screen"
    assert drag_data["end_abs_x"] == 300 and drag_data["end_abs_y"] == 400
    assert fake_pyautogui.FAILSAFE is False
    assert ("key_down", "ctrl") in events
    assert ("drag", 300, 400, "left") in events
    assert ("key_up", "ctrl") in events

    # 2. Global keyboard hotkey (window_id=0) & bulk paste with clipboard restoration
    res_hk = await mcp.call_tool("gui_keyboard_input", {"window_id": 0, "keys": ["win", "s"]})
    assert json.loads(res_hk.content[0].text)["keys_sent"] == ["win", "s"]
    assert ("hotkey", ("win", "s")) in events

    long_text = "A" * 3500  # > 2000 strict cap, allowed up to 20000 in Turbo
    res_paste = await mcp.call_tool(
        "gui_keyboard_input",
        {"window_id": 0, "text": long_text, "paste_via_clipboard": True},
    )
    assert json.loads(res_paste.content[0].text)["method"] == "clipboard_paste"
    assert clip_state["val"] == "original_clip"

    # 3. gui_manage_window delegates cleanly and protects system/NekoPilot windows
    managed_calls: list[tuple] = []
    monkeypatch.setattr(
        gui_mod,
        "_manage_hwnd",
        lambda win, action, **kw: managed_calls.append((win.hwnd, action, kw))
        or {"window_id": win.hwnd, "action": action, "ok": True},
    )
    res_mgr = await mcp.call_tool(
        "gui_manage_window", {"window_id": 222333, "action": "resize", "width": 1000, "height": 700}
    )
    assert json.loads(res_mgr.content[0].text)["ok"] is True
    assert managed_calls[0][1] == "resize"

    # 4. gui_wait_for finds matching window immediately
    res_wait = await mcp.call_tool(
        "gui_wait_for", {"target_type": "window", "query": "Target App", "timeout_sec": 1.0}
    )
    wait_data = json.loads(res_wait.content[0].text)
    assert wait_data["found"] is True
    assert wait_data["window"]["window_id"] == 222333
