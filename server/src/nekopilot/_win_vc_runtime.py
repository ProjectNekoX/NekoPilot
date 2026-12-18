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

        ver_dll = ctypes.WinDLL("version", use_last_error=True)
        get_size = ver_dll.GetFileVersionInfoSizeW
        get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        get_size.restype = wintypes.DWORD

        get_info = ver_dll.GetFileVersionInfoW
        get_info.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        get_info.restype = wintypes.BOOL

        ver_query = ver_dll.VerQueryValueW
        ver_query.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        ver_query.restype = wintypes.BOOL

        dummy = wintypes.DWORD(0)
        size = int(get_size(str(dll_path), ctypes.byref(dummy)) or 0)
        if size <= 0:
            return (0, 0, 0, 0)
        buf = ctypes.create_string_buffer(size)
        if not get_info(str(dll_path), 0, size, buf):
            return (0, 0, 0, 0)
        lptr = ctypes.c_void_p()
        ulen = wintypes.UINT(0)
        if not ver_query(buf, "\\", ctypes.byref(lptr), ctypes.byref(ulen)):
            return (0, 0, 0, 0)

        class _VSFixedFileInfo(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
            ]

        if not lptr.value or int(ulen.value) < ctypes.sizeof(_VSFixedFileInfo):
            return (0, 0, 0, 0)

        info = ctypes.cast(lptr, ctypes.POINTER(_VSFixedFileInfo)).contents
        if int(info.dwSignature) != 0xFEEF04BD:
            return (0, 0, 0, 0)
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
