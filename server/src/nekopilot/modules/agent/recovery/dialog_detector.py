"""Unexpected modal/popup dialog detector and risk classifier (M1.4)."""

from __future__ import annotations

from typing import Any, Callable

from nekopilot.modules.agent.recovery.models import DialogInfo
from nekopilot.security.gui_guard import GuiGuard, WindowInfo

_DIALOG_TITLE_HINTS: tuple[str, ...] = (
    "confirm",
    "warning",
    "error",
    "alert",
    "notice",
    "prompt",
    "save as",
    "save changes",
    "replace",
    "overwrite",
    "delete",
    "update",
    "permission",
    "确认",
    "警告",
    "错误",
    "提示",
    "提醒",
    "保存",
    "覆盖",
    "替换",
    "删除",
    "更新",
    "权限",
)

_HIGH_RISK_DIALOG_HINTS: tuple[str, ...] = (
    "delete",
    "remove",
    "overwrite",
    "replace",
    "format",
    "pay",
    "payment",
    "purchase",
    "submit",
    "send",
    "permission",
    "administrator",
    "uac",
    "discard",
    "erase",
    "删除",
    "清空",
    "覆盖",
    "替换",
    "格式化",
    "支付",
    "付款",
    "下单",
    "提交",
    "发送",
    "权限",
    "管理员",
    "放弃更改",
)

_SAFE_INFO_DIALOG_HINTS: tuple[str, ...] = (
    "update available",
    "what's new",
    "tip",
    "notice",
    "info",
    "welcome",
    "新版本",
    "更新提示",
    "功能介绍",
    "温馨提示",
    "欢迎",
    "通知",
)

_DEFAULT_DISMISS_LABELS: list[str] = [
    "知道了",
    "稍后",
    "以后再说",
    "关闭",
    "确定",
    "Got it",
    "Later",
    "Remind me later",
    "Close",
    "Dismiss",
    "OK",
]


def classify_dialog_window(win: WindowInfo) -> DialogInfo:
    """Classify a candidate popup/dialog window as high-risk vs informational."""
    title_low = (win.title or "").strip().lower()
    for kw in _HIGH_RISK_DIALOG_HINTS:
        if kw in title_low:
            return DialogInfo(
                window_id=win.hwnd,
                title=win.title,
                process_name=win.process_name,
                pid=win.pid,
                width=win.width,
                height=win.height,
                is_high_risk=True,
                risk_reason=f"Dialog title contains high-risk keyword '{kw}'.",
                suggested_dismiss_labels=[],
            )

    for kw in _SAFE_INFO_DIALOG_HINTS:
        if kw in title_low:
            return DialogInfo(
                window_id=win.hwnd,
                title=win.title,
                process_name=win.process_name,
                pid=win.pid,
                width=win.width,
                height=win.height,
                is_high_risk=False,
                risk_reason="Informational notice/update dialog.",
                suggested_dismiss_labels=list(_DEFAULT_DISMISS_LABELS),
            )

    # Default conservatively: unknown modal dialogs require human confirmation unless clearly benign
    is_modal_unknown = any(k in title_low for k in ("confirm", "warning", "error", "save", "确认", "警告", "错误", "保存"))
    return DialogInfo(
        window_id=win.hwnd,
        title=win.title,
        process_name=win.process_name,
        pid=win.pid,
        width=win.width,
        height=win.height,
        is_high_risk=bool(is_modal_unknown),
        risk_reason=(
            "Modal confirmation/warning/error dialog requires user review."
            if is_modal_unknown
            else "Non-destructive popup dialog."
        ),
        suggested_dismiss_labels=[] if is_modal_unknown else list(_DEFAULT_DISMISS_LABELS),
    )


def detect_unexpected_dialog(
    runtime: Any,
    *,
    expected_window_id: int = 0,
    expected_pid: int = 0,
    expected_process: str = "",
    known_window_ids: set[int] | None = None,
    list_windows_fn: Callable[..., list[WindowInfo]] | None = None,
) -> DialogInfo | None:
    """Inspect allowed windows to detect an unexpected modal/popup dialog blocking the active flow."""
    try:
        if list_windows_fn is not None:
            windows = list_windows_fn(include_untitled=False)
        else:
            guard = GuiGuard(runtime.config)
            windows = guard.list_allowed_windows(include_untitled=False)
    except Exception:
        return None

    known = set(known_window_ids or set())
    if expected_window_id > 0:
        known.add(expected_window_id)
    exp_proc_low = (expected_process or "").strip().lower()

    candidates: list[WindowInfo] = []
    for w in windows:
        if w.hwnd == expected_window_id or w.hwnd in known:
            continue
        if w.width <= 0 or w.height <= 0:
            continue

        same_proc = (
            (expected_pid > 0 and w.pid == expected_pid)
            or (exp_proc_low and w.process_name.lower() == exp_proc_low)
        )
        small_popup = w.width <= 920 and w.height <= 680
        title_low = (w.title or "").strip().lower()
        has_dialog_hint = any(h in title_low for h in _DIALOG_TITLE_HINTS)

        if (same_proc and (small_popup or has_dialog_hint)) or (has_dialog_hint and small_popup):
            candidates.append(w)

    if not candidates:
        return None

    # Prioritize same-process dialogs first, then smaller modal dialogs
    candidates.sort(
        key=lambda w: (
            0 if ((expected_pid > 0 and w.pid == expected_pid) or (exp_proc_low and w.process_name.lower() == exp_proc_low)) else 1,
            w.width * w.height,
        )
    )
    return classify_dialog_window(candidates[0])
