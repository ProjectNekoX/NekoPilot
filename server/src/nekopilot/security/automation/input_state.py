"""Tracks held keyboard keys and mouse buttons across automation runs and safely releases them on error or Panic."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("nekopilot.automation.input_state")

_VALID_MOUSE_BUTTONS = frozenset({"left", "right", "middle"})

_WIN32_MOUSE_UP_FLAGS: dict[str, int] = {
    "left": 0x0004,    # MOUSEEVENTF_LEFTUP
    "right": 0x0010,   # MOUSEEVENTF_RIGHTUP
    "middle": 0x0040,  # MOUSEEVENTF_MIDDLEUP
}

_WIN32_VK_FALLBACK: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "ctrlleft": 0xA2,
    "ctrlright": 0xA3,
    "shift": 0x10,
    "shiftleft": 0xA0,
    "shiftright": 0xA1,
    "alt": 0x12,
    "altleft": 0xA4,
    "altright": 0xA5,
    "win": 0x5B,
    "winleft": 0x5B,
    "winright": 0x5C,
    "space": 0x20,
    "enter": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
}


def _normalize_key(key: str) -> str:
    return (key or "").strip().lower()


def _normalize_mouse_button(button: str) -> str:
    btn = (button or "left").strip().lower()
    return btn if btn in _VALID_MOUSE_BUTTONS else "left"


def _win32_release_key(key: str) -> bool:
    if os.name != "nt":
        return False
    vk = _WIN32_VK_FALLBACK.get(key)
    if vk is None and len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    if vk is None:
        return False
    try:
        import ctypes

        KEYEVENTF_KEYUP = 0x0002
        ctypes.windll.user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False


def _win32_release_mouse(button: str) -> bool:
    if os.name != "nt":
        return False
    flag = _WIN32_MOUSE_UP_FLAGS.get(button)
    if flag is None:
        return False
    try:
        import ctypes

        ctypes.windll.user32.mouse_event(flag, 0, 0, 0, 0)
        return True
    except Exception:
        return False


class InputStateTracker:
    """Thread-safe tracker for held keys and mouse buttons with guaranteed panic/cleanup release."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Preserve press order so release happens cleanly in reverse (LIFO) order
        self._held_keys: list[str] = []
        self._held_mouse_buttons: list[str] = []
        self._last_release_report: dict[str, Any] | None = None

    def mark_key_down(self, key: str) -> None:
        norm = _normalize_key(key)
        if not norm:
            return
        with self._lock:
            if norm not in self._held_keys:
                self._held_keys.append(norm)

    def mark_key_up(self, key: str) -> None:
        norm = _normalize_key(key)
        if not norm:
            return
        with self._lock:
            try:
                self._held_keys.remove(norm)
            except ValueError:
                pass

    def mark_mouse_down(self, button: str = "left") -> None:
        btn = _normalize_mouse_button(button)
        with self._lock:
            if btn not in self._held_mouse_buttons:
                self._held_mouse_buttons.append(btn)

    def mark_mouse_up(self, button: str = "left") -> None:
        btn = _normalize_mouse_button(button)
        with self._lock:
            try:
                self._held_mouse_buttons.remove(btn)
            except ValueError:
                pass

    def has_held_inputs(self) -> bool:
        with self._lock:
            return bool(self._held_keys or self._held_mouse_buttons)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {
                "held_keys": list(self._held_keys),
                "held_mouse_buttons": list(self._held_mouse_buttons),
            }
            if self._last_release_report is not None:
                out["last_release"] = dict(self._last_release_report)
            return out

    def release_all(
        self,
        reason: str = "safety_cleanup",
        *,
        key_up_fn: Callable[[str], None] | None = None,
        mouse_up_fn: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Release all tracked held mouse buttons and keyboard keys in LIFO order."""
        with self._lock:
            keys_to_release = list(reversed(self._held_keys))
            buttons_to_release = list(reversed(self._held_mouse_buttons))
            self._held_keys.clear()
            self._held_mouse_buttons.clear()

        released_keys: list[str] = []
        released_buttons: list[str] = []
        errors: list[str] = []

        if not keys_to_release and not buttons_to_release:
            return {
                "reason": reason,
                "released_keys": released_keys,
                "released_mouse_buttons": released_buttons,
                "errors": errors,
            }

        pyautogui_mod: Any = None
        if key_up_fn is None or mouse_up_fn is None:
            try:
                import pyautogui as _pg  # type: ignore

                pyautogui_mod = _pg
            except Exception:
                pyautogui_mod = None

        for btn in buttons_to_release:
            ok = False
            if mouse_up_fn is not None:
                try:
                    mouse_up_fn(btn)
                    ok = True
                except Exception as exc:
                    errors.append(f"mouse_up({btn}): {exc}")
            elif pyautogui_mod is not None:
                try:
                    pyautogui_mod.mouseUp(button=btn)
                    ok = True
                except Exception as exc:
                    if _win32_release_mouse(btn):
                        ok = True
                    else:
                        errors.append(f"mouse_up({btn}): {exc}")
            elif _win32_release_mouse(btn):
                ok = True
            else:
                errors.append(f"mouse_up({btn}): no backend available")
            if ok:
                released_buttons.append(btn)

        for key in keys_to_release:
            ok = False
            if key_up_fn is not None:
                try:
                    key_up_fn(key)
                    ok = True
                except Exception as exc:
                    errors.append(f"key_up({key}): {exc}")
            elif pyautogui_mod is not None:
                try:
                    pyautogui_mod.keyUp(key)
                    ok = True
                except Exception as exc:
                    if _win32_release_key(key):
                        ok = True
                    else:
                        errors.append(f"key_up({key}): {exc}")
            elif _win32_release_key(key):
                ok = True
            else:
                errors.append(f"key_up({key}): no backend available")
            if ok:
                released_keys.append(key)

        report = {
            "reason": reason,
            "timestamp": time.time(),
            "released_keys": released_keys,
            "released_mouse_buttons": released_buttons,
            "errors": errors,
        }
        with self._lock:
            self._last_release_report = report

        if released_keys or released_buttons:
            logger.info(
                "Released held inputs (%s): keys=%s, mouse=%s",
                reason,
                released_keys,
                released_buttons,
            )
        return report
