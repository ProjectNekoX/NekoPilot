"""Zero-dependency Windows VC++ runtime preloader.

Prevents 0xC0000005 access violations when loading modern native C++ wheels (such as
onnxruntime 1.25+/1.32+) inside virtual environments derived from Anaconda/Miniconda whose
base_prefix bundles an outdated msvcp140.dll (14.29) that shadows System32's newer VC++
2022 redistributable (14.40+).
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

_VC_RUNTIME_PRELOADED = False
_VC_RUNTIME_LOCK = threading.Lock()


def _win_file_version(dll_path: Path) -> tuple[int, int, int, int]:
    """Read a Windows PE binary FileVersion tuple via version.dll (best-effort)."""
    if os.name != "nt" or not dll_path.is_file():
        return (0, 0, 0, 0)
    try:
        import ctypes
        from ctypes import wintypes

        ver_dll = ctypes.windll.version
        size = ver_dll.GetFileVersionInfoSizeW(str(dll_path), None)
        if not size:
            return (0, 0, 0, 0)
        buf = ctypes.create_string_buffer(size)
        if not ver_dll.GetFileVersionInfoW(str(dll_path), 0, size, buf):
            return (0, 0, 0, 0)
        lptr = ctypes.c_void_p()
        ulen = wintypes.UINT()
        if not ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(lptr), ctypes.byref(ulen)):
            return (0, 0, 0, 0)

        class _VSFixedFileInfo(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
            ]

        info = ctypes.cast(lptr, ctypes.POINTER(_VSFixedFileInfo)).contents
        return (
            (info.dwFileVersionMS >> 16) & 0xFFFF,
            info.dwFileVersionMS & 0xFFFF,
            (info.dwFileVersionLS >> 16) & 0xFFFF,
            info.dwFileVersionLS & 0xFFFF,
        )
    except Exception:
        return (0, 0, 0, 0)


def ensure_windows_vc_runtime_loaded() -> bool:
    """Preload System32 VC++ runtime DLLs when they are newer than sys.base_prefix copies."""
    global _VC_RUNTIME_PRELOADED
    if os.name != "nt":
        return False
    if _VC_RUNTIME_PRELOADED:
        return True
    with _VC_RUNTIME_LOCK:
        if _VC_RUNTIME_PRELOADED:
            return True
        loaded_any = False
        try:
            import ctypes

            sys32 = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"
            base_prefix = Path(getattr(sys, "base_prefix", sys.prefix))
            for dll_name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll"):
                sys_dll = sys32 / dll_name
                if not sys_dll.is_file():
                    continue
                base_dll = base_prefix / dll_name
                if base_dll.is_file():
                    sys_ver = _win_file_version(sys_dll)
                    base_ver = _win_file_version(base_dll)
                    if base_ver > sys_ver:
                        continue
                try:
                    ctypes.WinDLL(str(sys_dll))
                    loaded_any = True
                except OSError:
                    pass
        except Exception:
            pass
        _VC_RUNTIME_PRELOADED = True
        return loaded_any
