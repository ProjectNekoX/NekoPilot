"""Unified Windows COM (MTA) initialization and deterministic release for GUI automation threads.

All UI Automation (UIA) & pywinauto operations across gui_capture, gui_input, gui_tray, and gui
share this single MTA lifecycle policy so worker threads never mix STA/MTA apartments, never leak
unreleased COM apartments, and never trigger pywinauto's 'Revert to STA COM threading mode' warning.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import logging
import os
import sys
import threading
from typing import Any, Iterator

logger = logging.getLogger("nekopilot.gui")

COINIT_MULTITHREADED = 0x0
COINIT_APARTMENTTHREADED = 0x2
_S_OK = 0x00000000
_S_FALSE = 0x00000001
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106 signed 32-bit HRESULT

_CLSID_CUIAutomation = "{ff48dba4-60ef-4201-aa87-54103eef594e}"

_OLE32_LOCK = threading.Lock()
_OLE32_CACHE: Any = None
_COM_BOOTSTRAP_LOCK = threading.Lock()
_COM_BOOTSTRAPPED = False


def _get_ole32() -> Any:
    global _OLE32_CACHE
    if _OLE32_CACHE is not None:
        return _OLE32_CACHE
    with _OLE32_LOCK:
        if _OLE32_CACHE is None:
            ole32 = ctypes.WinDLL("ole32", use_last_error=False)
            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            ole32.CoInitializeEx.restype = ctypes.c_long
            ole32.CoUninitialize.argtypes = []
            ole32.CoUninitialize.restype = None
            _OLE32_CACHE = ole32
        return _OLE32_CACHE


def _bootstrap_com_libraries_in_mta() -> None:
    """Import pywinauto & comtypes once while the thread is in MTA so neither defaults to STA.

    Why order matters:
    - `comtypes.__init__` reads `getattr(sys, "coinit_flags", STA)` and calls `CoInitializeEx()` at import time;
      if imported inside an MTA thread without `sys.coinit_flags = 0`, it raises RPC_E_CHANGED_MODE.
    - `pywinauto.__init__` probes MTA (`0`), sets `sys.coinit_flags = 0`, and imports `comtypes` cleanly
      with ZERO warnings as long as `sys.coinit_flags` was not pre-set and the thread is not STA.
    """
    global _COM_BOOTSTRAPPED
    if _COM_BOOTSTRAPPED or os.name != "nt":
        return
    with _COM_BOOTSTRAP_LOCK:
        if _COM_BOOTSTRAPPED:
            return
        if "pywinauto" not in sys.modules:
            try:
                import pywinauto  # type: ignore  # noqa: F401
            except ImportError:
                pass
        if "comtypes" not in sys.modules:
            had_flag = hasattr(sys, "coinit_flags")
            if not had_flag:
                sys.coinit_flags = COINIT_MULTITHREADED  # type: ignore[attr-defined]
            try:
                import comtypes  # type: ignore  # noqa: F401
            finally:
                if not had_flag and "pywinauto" not in sys.modules:
                    try:
                        delattr(sys, "coinit_flags")
                    except AttributeError:
                        pass
        _COM_BOOTSTRAPPED = True


@contextmanager
def com_mta_scope() -> Iterator[int]:
    """Initialize COM in MTA mode for the current worker thread and deterministically uninitialize on exit.

    Yields the active COM threading mode (COINIT_MULTITHREADED or COINIT_APARTMENTTHREADED).
    If the thread was already externally initialized in STA (RPC_E_CHANGED_MODE), proceeds cleanly
    without calling CoUninitialize for an apartment we do not own.
    """
    if os.name != "nt":
        yield COINIT_MULTITHREADED
        return

    ole32 = _get_ole32()
    hr = int(ole32.CoInitializeEx(None, COINIT_MULTITHREADED))
    need_uninit = hr in (_S_OK, _S_FALSE)
    if hr == _RPC_E_CHANGED_MODE:
        active_mode = COINIT_APARTMENTTHREADED
        logger.debug("COM thread already initialized in STA (RPC_E_CHANGED_MODE); reusing existing apartment.")
    elif need_uninit:
        active_mode = COINIT_MULTITHREADED
    else:
        raise OSError(f"CoInitializeEx(COINIT_MULTITHREADED) failed with HRESULT=0x{hr & 0xFFFFFFFF:08X}")

    try:
        yield active_mode
    finally:
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


@contextmanager
def uia_client_scope() -> Iterator[tuple[Any, Any]]:
    """Enter an MTA COM scope, yield (IUIAutomation, UIAutomationCore_module), and release COM refs before exit."""
    with com_mta_scope():
        _bootstrap_com_libraries_in_mta()
        import comtypes.client  # type: ignore

        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(
            _CLSID_CUIAutomation,
            interface=uia_mod.IUIAutomation,
        )
        try:
            yield uia, uia_mod
        finally:
            uia = None
