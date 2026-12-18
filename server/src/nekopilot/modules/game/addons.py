"""Optional Game Automation acceleration add-on manager (DXGI / OpenCV / ONNX Runtime).

Provides:
- Runtime feature-switch gating (`is_addon_enabled`) synchronized with `config.yaml` (`modules.gui.game_acceleration`)
- Environment inspection (`get_status`) using `importlib.util.find_spec` & `importlib.metadata`
- One-click background `pip install` into the active Python runtime (`server/.venv`), strictly keeping
  pip cache & temp directories under the project `.cache/` directory (never C: drive)
- Live progress/log streaming and automatic config persistence upon enable/install completion
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import inspect
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Protocol, runtime_checkable

import yaml

AddonId = Literal["dxgi", "opencv", "onnxruntime"]


@runtime_checkable
class AddonRunnerProtocol(Protocol):
    """Explicit contract for custom/test installation runners injected into GameAddonManager.

    Production installs always execute `pip` in a managed subprocess (`Popen`) terminated via
    process-tree kill on timeout/cancel. Custom injected runners MUST implement cooperative
    cancellation by periodically checking or waiting on `cancel_event` and returning promptly
    once `cancel_event.is_set()` becomes True.
    """

    def __call__(
        self,
        cmd: list[str],
        env: dict[str, str],
        *,
        cancel_event: threading.Event,
    ) -> tuple[int, list[str]]: ...

CHINA_PYPI_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
CHINA_PYPI_HOST = "pypi.tuna.tsinghua.edu.cn"


@dataclass(frozen=True)
class AddonSpec:
    id: AddonId
    name: str
    badge: str
    category: Literal["capture", "perception"]
    description: str
    packages: tuple[str, ...]
    probe_modules: tuple[str, ...]
    version_dists: tuple[str, ...]
    config_field: str
    approx_size_hint: str


ADDON_SPECS: dict[AddonId, AddonSpec] = {
    "dxgi": AddonSpec(
        id="dxgi",
        name="DXGI 高速桌面捕获",
        badge="DXGI · dxcam",
        category="capture",
        description="基于 Windows Desktop Duplication API 的低延迟 GPU 帧捕获，适合高帧率游戏画面采集；关闭或未安装时自动回退 PrintWindow / MSS。",
        packages=("numpy", "dxcam"),
        probe_modules=("dxcam", "numpy"),
        version_dists=("dxcam",),
        config_field="enable_dxgi",
        approx_size_hint="约 15-35 MB",
    ),
    "opencv": AddonSpec(
        id="opencv",
        name="OpenCV 视觉加速",
        badge="OpenCV · cv2",
        category="perception",
        description="启用 OpenCV TM_CCOEFF_NORMED 毫秒级模板匹配与本地图像加速；关闭或未安装时自动回退纯 Pillow 积分图匹配。",
        packages=("numpy", "opencv-python-headless"),
        probe_modules=("cv2", "numpy"),
        version_dists=("opencv-python-headless", "opencv-python", "opencv-contrib-python-headless"),
        config_field="enable_opencv",
        approx_size_hint="约 40-65 MB",
    ),
    "onnxruntime": AddonSpec(
        id="onnxruntime",
        name="ONNX Runtime 推理引擎",
        badge="ONNX Runtime",
        category="perception",
        description="启用本地 ONNX 目标检测模型推理能力（角色/图标/游戏对象检测接口）；关闭或未安装时保持轻量模式。",
        packages=("numpy", "onnxruntime"),
        probe_modules=("onnxruntime", "numpy"),
        version_dists=("onnxruntime", "onnxruntime-directml", "onnxruntime-gpu"),
        config_field="enable_onnxruntime",
        approx_size_hint="约 25-45 MB",
    ),
}

ADDON_ORDER: tuple[AddonId, ...] = ("dxgi", "opencv", "onnxruntime")

# Process-wide mirror of active config toggles.
# None means "no RuntimeState has synced config yet" (e.g. standalone unit tests -> allow if installed).
_FLAG_LOCK = threading.RLock()
_ACTIVE_FLAGS: dict[AddonId, bool | None] = {
    "dxgi": None,
    "opencv": None,
    "onnxruntime": None,
}


def sync_addon_flags_from_config(config: Any) -> None:
    """Sync live process-wide acceleration flags from AppConfig.modules.gui.game_acceleration."""
    gacc = getattr(getattr(getattr(config, "modules", None), "gui", None), "game_acceleration", None)
    if gacc is None:
        return
    with _FLAG_LOCK:
        _ACTIVE_FLAGS["dxgi"] = bool(getattr(gacc, "enable_dxgi", False))
        _ACTIVE_FLAGS["opencv"] = bool(getattr(gacc, "enable_opencv", False))
        _ACTIVE_FLAGS["onnxruntime"] = bool(getattr(gacc, "enable_onnxruntime", False))


def set_active_addon_flag(addon_id: AddonId, enabled: bool | None) -> None:
    """Set (or reset to None in tests) the active runtime toggle for a specific add-on."""
    with _FLAG_LOCK:
        _ACTIVE_FLAGS[addon_id] = None if enabled is None else bool(enabled)


def is_addon_enabled(addon_id: AddonId, *, config: Any | None = None) -> bool:
    """Return True if the add-on feature switch is enabled in config / active runtime."""
    if config is not None:
        gacc = getattr(getattr(getattr(config, "modules", None), "gui", None), "game_acceleration", None)
        if gacc is not None:
            return bool(getattr(gacc, ADDON_SPECS[addon_id].config_field, False))
    with _FLAG_LOCK:
        val = _ACTIVE_FLAGS.get(addon_id)
        if val is not None:
            return bool(val)
    return True


from nekopilot._win_vc_runtime import ensure_windows_vc_runtime_loaded

# Ensure System32's newer VC++ runtime is loaded before any C++ add-on (cv2 / onnxruntime) imports
ensure_windows_vc_runtime_loaded()


def probe_addon_installed(addon_id: AddonId) -> tuple[bool, str]:
    """Check whether required Python modules for addon_id are importable and return (installed, version)."""
    spec = ADDON_SPECS[addon_id]
    try:
        for mod in spec.probe_modules:
            if importlib.util.find_spec(mod) is None:
                return False, ""
    except Exception:
        return False, ""

    ver = ""
    for dist_name in spec.version_dists:
        try:
            ver = str(importlib.metadata.version(dist_name))
            if ver:
                break
        except importlib.metadata.PackageNotFoundError:
            continue
        except Exception:
            continue
    return True, ver


@dataclass
class _AddonInstallState:
    status: str = "idle"  # idle | queued | installing | installed | cancelled | error
    progress_message: str = ""
    last_error: str = ""
    logs: list[str] = field(default_factory=list)
    updated_at: float = 0.0
    started_at: float = 0.0
    timeout_sec: float = 300.0
    timed_out: bool = False
    proc: subprocess.Popen[str] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    worker_thread: threading.Thread | None = None


class GameAddonManager:
    """Manages status inspection, feature toggling, and one-click pip installation for optional game add-ons."""

    def __init__(
        self,
        runtime: Any,
        *,
        probe_fn: Callable[[AddonId], tuple[bool, str]] | None = None,
        runner_fn: AddonRunnerProtocol | Callable[..., tuple[int, list[str]]] | None = None,
        install_timeout_sec: float = 300.0,
    ) -> None:
        self.runtime = runtime
        self._probe_fn = probe_fn or probe_addon_installed
        self._runner_fn = runner_fn
        self.install_timeout_sec = max(1.0, float(install_timeout_sec))
        self._runner_join_timeout_sec = 2.0
        self._state_lock = threading.RLock()
        self._pip_lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._install_states: dict[AddonId, _AddonInstallState] = {
            aid: _AddonInstallState(timeout_sec=self.install_timeout_sec) for aid in ADDON_ORDER
        }
        sync_addon_flags_from_config(runtime.config)

    @staticmethod
    def _normalize_id(addon_id: str) -> AddonId:
        key = str(addon_id or "").strip().lower()
        if key not in ADDON_SPECS:
            raise ValueError(f"Unknown game addon '{addon_id}'. Supported: {', '.join(ADDON_ORDER)}")
        return key  # type: ignore[return-value]

    def _get_config_enabled(self, addon_id: AddonId) -> bool:
        gacc = self.runtime.config.modules.gui.game_acceleration
        return bool(getattr(gacc, ADDON_SPECS[addon_id].config_field, False))

    def _persist_enabled_flag(self, addon_id: AddonId, enabled: bool) -> None:
        """Atomically persist toggle to config.yaml FIRST; only update in-memory state if disk write succeeds."""
        with self._config_lock:
            field_name = ADDON_SPECS[addon_id].config_field
            gacc = self.runtime.config.modules.gui.game_acceleration
            desired = {
                "enable_dxgi": bool(gacc.enable_dxgi),
                "enable_opencv": bool(gacc.enable_opencv),
                "enable_onnxruntime": bool(gacc.enable_onnxruntime),
            }
            desired[field_name] = bool(enabled)

            cfg_path: Path | None = getattr(self.runtime, "config_path", None)
            if cfg_path is not None:
                if not cfg_path.exists():
                    raise RuntimeError(f"配置持久化失败：配置文件不存在（{cfg_path}），已拒绝写入不完整配置。")
                tmp_path = cfg_path.with_suffix(
                    f"{cfg_path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp"
                )
                try:
                    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict) or not raw:
                        raise ValueError(f"配置文件内容为空或非合法 YAML 映射（{cfg_path.name}），已拒绝覆盖写入。")
                    if "modules" not in raw:
                        raw["modules"] = {}
                    modules = raw["modules"]
                    if not isinstance(modules, dict):
                        raise ValueError("配置节点 'modules' 类型异常（期望映射对象），已拒绝覆盖写入。")

                    if "gui" not in modules:
                        modules["gui"] = {}
                    gui_cfg = modules["gui"]
                    if not isinstance(gui_cfg, dict):
                        raise ValueError("配置节点 'modules.gui' 类型异常（期望映射对象），已拒绝覆盖写入。")

                    if "game_acceleration" not in gui_cfg:
                        gui_cfg["game_acceleration"] = {}
                    gacc_raw = gui_cfg["game_acceleration"]
                    if not isinstance(gacc_raw, dict):
                        raise ValueError("配置节点 'modules.gui.game_acceleration' 类型异常（期望映射对象），已拒绝覆盖写入。")
                    gacc_raw.update(desired)

                    tmp_path.write_text(
                        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                        encoding="utf-8",
                    )
                    os.replace(tmp_path, cfg_path)
                except Exception as exc:
                    try:
                        if tmp_path.exists():
                            tmp_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    raise RuntimeError(f"配置持久化失败（无法写入 {cfg_path.name}）：{exc}") from exc

            setattr(gacc, field_name, bool(enabled))
            set_active_addon_flag(addon_id, bool(enabled))

    def _snapshot_item(self, addon_id: AddonId) -> dict[str, Any]:
        spec = ADDON_SPECS[addon_id]
        installed, version = self._probe_fn(addon_id)
        enabled = self._get_config_enabled(addon_id)
        with self._state_lock:
            st = self._install_states[addon_id]
            status = st.status
            installing = status in ("queued", "installing")
            progress_message = st.progress_message
            last_error = st.last_error
            logs = list(st.logs[-60:])
            updated_at = st.updated_at

        return {
            "id": spec.id,
            "name": spec.name,
            "badge": spec.badge,
            "category": spec.category,
            "description": spec.description,
            "packages": list(spec.packages),
            "approx_size_hint": spec.approx_size_hint,
            "installed": bool(installed),
            "enabled": bool(enabled),
            "active": bool(installed and enabled),
            "version": version,
            "status": status,
            "installing": installing,
            "can_cancel": installing,
            "progress_message": progress_message,
            "last_error": last_error,
            "logs": logs,
            "updated_at": updated_at,
        }

    def get_status(self) -> dict[str, Any]:
        """Return full status snapshot for DXGI, OpenCV, and ONNX Runtime add-ons."""
        items = [self._snapshot_item(aid) for aid in ADDON_ORDER]
        any_installing = any(item["installing"] for item in items)
        pip_cache = self.runtime.cache_dir / "pip"
        return {
            "addons": items,
            "any_installing": any_installing,
            "python_exe": sys.executable,
            "pip_cache_dir": str(pip_cache),
        }

    def toggle_addon(self, addon_id: str, enabled: bool) -> dict[str, Any]:
        """Enable or disable an add-on feature switch and strictly persist to config.yaml."""
        aid = self._normalize_id(addon_id)
        installed, _ = self._probe_fn(aid)
        if enabled and not installed:
            return {
                "ok": False,
                "needs_install": True,
                "addon_id": aid,
                "message": f"{ADDON_SPECS[aid].name} 尚未安装，请先一键下载并启用。",
                "addon": self._snapshot_item(aid),
                "status": self.get_status(),
            }

        try:
            self._persist_enabled_flag(aid, bool(enabled))
        except Exception as exc:
            err_msg = str(exc)
            self.runtime.audit.record_sync(
                client_id="admin",
                module="gui",
                tool="game_addon_toggle",
                args={"addon_id": aid, "enabled": bool(enabled)},
                decision="ALLOW",
                status="ERROR",
                duration_ms=0.0,
                message=f"Failed to persist toggle for '{aid}': {err_msg}",
            )
            return {
                "ok": False,
                "error": "CONFIG_PERSIST_FAILED",
                "needs_install": False,
                "addon_id": aid,
                "message": err_msg,
                "addon": self._snapshot_item(aid),
                "status": self.get_status(),
            }

        self.runtime.audit.record_sync(
            client_id="admin",
            module="gui",
            tool="game_addon_toggle",
            args={"addon_id": aid, "enabled": bool(enabled)},
            decision="ALLOW",
            status="OK",
            duration_ms=0.0,
            message=f"{'Enabled' if enabled else 'Disabled'} game acceleration add-on '{aid}'.",
        )
        return {
            "ok": True,
            "needs_install": False,
            "addon_id": aid,
            "message": f"{ADDON_SPECS[aid].name} 已{'启用' if enabled else '关闭'}（立即生效）",
            "addon": self._snapshot_item(aid),
            "status": self.get_status(),
        }

    @staticmethod
    def _terminate_process_tree(proc: subprocess.Popen[Any] | None) -> None:
        """Terminate and reap a pip subprocess (and any child build processes on Windows)."""
        if proc is None:
            return
        try:
            if proc.poll() is not None:
                return
            if os.name == "nt":
                try:
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True,
                        timeout=5.0,
                        creationflags=creationflags,
                    )
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        except Exception:
            pass

    def cancel_install(self, addon_id: str) -> dict[str, Any]:
        """Cancel a queued or running pip installation and terminate/reap its subprocess cleanly."""
        aid = self._normalize_id(addon_id)
        proc_to_kill: subprocess.Popen[str] | None = None
        was_active = False
        with self._state_lock:
            st = self._install_states[aid]
            if st.status in ("queued", "installing"):
                was_active = True
                st.cancel_event.set()
                proc_to_kill = st.proc
                if st.status == "queued":
                    st.status = "cancelled"
                    st.progress_message = "已取消安装"
                    st.last_error = ""
                    st.updated_at = time.time()
                else:
                    st.progress_message = "正在取消安装并终止子进程..."
                    st.updated_at = time.time()

        if not was_active:
            return {
                "ok": True,
                "cancelled": False,
                "addon_id": aid,
                "message": f"{ADDON_SPECS[aid].name} 当前没有进行中的安装任务。",
                "addon": self._snapshot_item(aid),
                "status": self.get_status(),
            }

        self._append_log(aid, "[NekoPilot] 收到取消请求，正在终止 pip 子进程...")
        if proc_to_kill is not None:
            self._terminate_process_tree(proc_to_kill)

        self.runtime.audit.record_sync(
            client_id="admin",
            module="gui",
            tool="game_addon_cancel",
            args={"addon_id": aid},
            decision="ALLOW",
            status="CANCELLED",
            duration_ms=0.0,
            message=f"Cancelled installation of game acceleration add-on '{aid}'.",
        )
        return {
            "ok": True,
            "cancelled": True,
            "addon_id": aid,
            "message": f"已取消 {ADDON_SPECS[aid].name} 安装任务",
            "addon": self._snapshot_item(aid),
            "status": self.get_status(),
        }

    def _build_pip_command_and_env(
        self,
        spec: AddonSpec,
        *,
        use_china_mirror: bool = False,
    ) -> tuple[list[str], dict[str, str]]:
        pip_cache_dir = self.runtime.cache_dir / "pip"
        tmp_dir = self.runtime.cache_dir / "tmp"
        pip_cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-input",
            "--disable-pip-version-check",
            "--cache-dir",
            str(pip_cache_dir),
        ]
        if use_china_mirror:
            cmd.extend(["-i", CHINA_PYPI_INDEX, "--trusted-host", CHINA_PYPI_HOST])
        cmd.extend(spec.packages)

        from nekopilot.security.auth import scrub_internal_secrets_env

        env = scrub_internal_secrets_env(self.runtime.config.auth)
        env["PIP_CACHE_DIR"] = str(pip_cache_dir)
        env["TEMP"] = str(tmp_dir)
        env["TMP"] = str(tmp_dir)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return cmd, env

    def _append_log(self, addon_id: AddonId, line: str, *, progress: str | None = None) -> None:
        cleaned = (line or "").rstrip()
        with self._state_lock:
            st = self._install_states[addon_id]
            if cleaned:
                st.logs.append(cleaned)
                if len(st.logs) > 80:
                    st.logs = st.logs[-80:]
            if progress is not None:
                st.progress_message = progress
            st.updated_at = time.time()

    def _run_pip_install(
        self,
        addon_id: AddonId,
        *,
        enable_after: bool,
        use_china_mirror: bool,
        timeout_sec: float,
    ) -> None:
        spec = ADDON_SPECS[addon_id]
        t0 = time.monotonic()
        with self._pip_lock:
            with self._state_lock:
                st = self._install_states[addon_id]
                if st.cancel_event.is_set():
                    st.status = "cancelled"
                    st.progress_message = "已取消安装"
                    st.last_error = ""
                    st.proc = None
                    st.updated_at = time.time()
                    return
                st.status = "installing"
                st.progress_message = f"正在下载并安装 {', '.join(spec.packages)}..."
                st.last_error = ""
                st.timed_out = False
                st.started_at = time.time()
                st.timeout_sec = timeout_sec
                st.updated_at = time.time()
                cancel_evt = st.cancel_event

            cmd, env = self._build_pip_command_and_env(spec, use_china_mirror=use_china_mirror)
            self._append_log(
                addon_id,
                f"[NekoPilot] 执行安装：{' '.join(spec.packages)}（超时 {int(timeout_sec)}s，缓存目录：{env['PIP_CACHE_DIR']}）",
            )

            proc: subprocess.Popen[str] | None = None
            watchdog: threading.Timer | None = None
            returncode = -1
            error_msg = ""

            def _on_timeout() -> None:
                with self._state_lock:
                    cur = self._install_states[addon_id]
                    cur.timed_out = True
                    target_proc = cur.proc
                self._append_log(addon_id, f"[TIMEOUT] 安装超过 {int(timeout_sec)}s，正在强制终止 pip 子进程...")
                self._terminate_process_tree(target_proc)

            try:
                if self._runner_fn is not None:
                    runner_done = threading.Event()
                    runner_stop = threading.Event()
                    runner_box: dict[str, Any] = {}

                    # Cooperative cancellation protocol: pass cancel_event when runner_fn accepts it (or **kwargs)
                    accepts_cancel = False
                    try:
                        sig = inspect.signature(self._runner_fn)
                        accepts_cancel = "cancel_event" in sig.parameters or any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                        )
                    except (TypeError, ValueError):
                        accepts_cancel = False

                    def _invoke_runner() -> None:
                        try:
                            if accepts_cancel:
                                rc_val, out_lines = self._runner_fn(cmd, env, cancel_event=runner_stop)  # type: ignore[misc]
                            else:
                                rc_val, out_lines = self._runner_fn(cmd, env)  # type: ignore[misc]
                            runner_box["rc"] = rc_val
                            runner_box["lines"] = out_lines
                        except Exception as r_exc:
                            runner_box["exc"] = r_exc
                        finally:
                            runner_done.set()

                    r_thread = threading.Thread(target=_invoke_runner, name=f"nekopilot-runner-{addon_id}", daemon=True)
                    r_thread.start()
                    deadline = time.monotonic() + timeout_sec
                    while not runner_done.is_set():
                        if cancel_evt.is_set():
                            runner_stop.set()
                            break
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            runner_stop.set()
                            with self._state_lock:
                                self._install_states[addon_id].timed_out = True
                            self._append_log(addon_id, f"[TIMEOUT] 自定义安装执行超过 {int(timeout_sec)}s，已通知协作取消并中止等待。")
                            break
                        runner_done.wait(timeout=min(0.05, rem))

                    # Wait briefly for cooperative runner thread to unwind and exit cleanly
                    if runner_stop.is_set() and not runner_done.is_set():
                        r_thread.join(timeout=self._runner_join_timeout_sec)
                        if not runner_done.is_set():
                            self._append_log(
                                addon_id,
                                f"[WARN] 自定义 runner 未在 {self._runner_join_timeout_sec:.1f}s 内响应 cancel_event 退出（请确保遵循 AddonRunnerProtocol 协作式取消契约）。",
                            )

                    if runner_done.is_set() and not runner_stop.is_set():
                        if "exc" in runner_box:
                            raise runner_box["exc"]
                        returncode = int(runner_box.get("rc", -1))
                        for ln in runner_box.get("lines") or []:
                            self._append_log(addon_id, ln)
                else:
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=env,
                        creationflags=creationflags,
                    )
                    with self._state_lock:
                        self._install_states[addon_id].proc = proc

                    watchdog = threading.Timer(timeout_sec, _on_timeout)
                    watchdog.daemon = True
                    watchdog.start()

                    # If cancelled right as subprocess spawned, kill immediately
                    if cancel_evt.is_set():
                        self._terminate_process_tree(proc)

                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        line = raw_line.strip()
                        if not line:
                            continue
                        prog: str | None = None
                        low = line.lower()
                        if low.startswith("collecting "):
                            prog = f"正在解析依赖：{line[11:][:48]}"
                        elif low.startswith("downloading "):
                            prog = f"正在下载组件：{line[12:][:48]}"
                        elif low.startswith("installing collected packages"):
                            prog = "正在写入本地运行环境..."
                        elif low.startswith("successfully installed"):
                            prog = "组件写入完成，正在校验可用性..."
                        self._append_log(addon_id, line, progress=prog)
                        if cancel_evt.is_set():
                            self._terminate_process_tree(proc)
                            break
                    returncode = proc.wait()
            except Exception as exc:
                error_msg = f"安装进程异常：{exc}"
                self._append_log(addon_id, f"[ERROR] {error_msg}")
            finally:
                if watchdog is not None:
                    watchdog.cancel()
                if proc is not None:
                    try:
                        if proc.stdout is not None:
                            proc.stdout.close()
                    except Exception:
                        pass
                    if proc.poll() is None:
                        self._terminate_process_tree(proc)
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                with self._state_lock:
                    self._install_states[addon_id].proc = None

            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            with self._state_lock:
                timed_out = self._install_states[addon_id].timed_out
                cancelled = self._install_states[addon_id].cancel_event.is_set()

            if cancelled:
                with self._state_lock:
                    st = self._install_states[addon_id]
                    st.status = "cancelled"
                    st.progress_message = "用户已取消安装"
                    st.last_error = ""
                    st.updated_at = time.time()
                self._append_log(addon_id, f"[CANCELLED] {spec.name} 安装已取消并回收子进程（耗时 {elapsed_ms}ms）")
                return

            if timed_out:
                timeout_msg = f"安装超时（>{int(timeout_sec)}s），已终止 pip 子进程，请检查网络或切换国内镜像源重试。"
                with self._state_lock:
                    st = self._install_states[addon_id]
                    st.status = "error"
                    st.progress_message = "安装超时"
                    st.last_error = timeout_msg
                    st.updated_at = time.time()
                self.runtime.audit.record_sync(
                    client_id="admin",
                    module="gui",
                    tool="game_addon_install",
                    args={"addon_id": addon_id, "packages": list(spec.packages)},
                    decision="ALLOW",
                    status="TIMEOUT",
                    duration_ms=elapsed_ms,
                    message=f"Timed out installing '{addon_id}' after {timeout_sec}s.",
                )
                return

            if returncode == 0:
                importlib.invalidate_caches()
                installed_ok, ver = self._probe_fn(addon_id)
                if installed_ok:
                    if enable_after:
                        try:
                            self._persist_enabled_flag(addon_id, True)
                        except Exception as persist_exc:
                            persist_err = f"组件已安装但配置持久化失败：{persist_exc}"
                            with self._state_lock:
                                st = self._install_states[addon_id]
                                st.status = "error"
                                st.progress_message = "配置写入失败"
                                st.last_error = persist_err
                                st.updated_at = time.time()
                            self._append_log(addon_id, f"[ERROR] {persist_err}")
                            self.runtime.audit.record_sync(
                                client_id="admin",
                                module="gui",
                                tool="game_addon_install",
                                args={"addon_id": addon_id, "packages": list(spec.packages)},
                                decision="ALLOW",
                                status="ERROR",
                                duration_ms=elapsed_ms,
                                message=persist_err,
                            )
                            return
                    done_msg = (
                        f"已安装 v{ver} 并自动启用"
                        if (enable_after and ver)
                        else ("已安装并自动启用" if enable_after else f"安装完成 ({ver or 'ready'})")
                    )
                    with self._state_lock:
                        st = self._install_states[addon_id]
                        st.status = "installed"
                        st.progress_message = done_msg
                        st.last_error = ""
                        st.updated_at = time.time()
                    self._append_log(addon_id, f"[OK] {spec.name} {done_msg}（耗时 {elapsed_ms}ms）")
                    self.runtime.audit.record_sync(
                        client_id="admin",
                        module="gui",
                        tool="game_addon_install",
                        args={"addon_id": addon_id, "packages": list(spec.packages), "enable_after": enable_after},
                        decision="ALLOW",
                        status="OK",
                        duration_ms=elapsed_ms,
                        message=f"Installed game acceleration add-on '{addon_id}' (version={ver or 'unknown'}, enabled={enable_after}).",
                    )
                    return
                error_msg = f"pip 返回成功但未能检测到模块 {', '.join(spec.probe_modules)}"

            if not error_msg:
                error_msg = f"pip 安装退出码 {returncode}，请检查网络连接或切换国内镜像源重试。"
            with self._state_lock:
                st = self._install_states[addon_id]
                st.status = "error"
                st.progress_message = "安装失败"
                st.last_error = error_msg
                st.updated_at = time.time()
            self._append_log(addon_id, f"[ERROR] {error_msg}")
            self.runtime.audit.record_sync(
                client_id="admin",
                module="gui",
                tool="game_addon_install",
                args={"addon_id": addon_id, "packages": list(spec.packages)},
                decision="ALLOW",
                status="ERROR",
                duration_ms=elapsed_ms,
                message=f"Failed to install game acceleration add-on '{addon_id}': {error_msg}",
            )

    def start_install(
        self,
        addon_id: str,
        *,
        enable_after: bool = True,
        use_china_mirror: bool = False,
        timeout_sec: float | None = None,
        wait: bool = False,
    ) -> dict[str, Any]:
        """Start one-click pip install for an add-on (or immediately enable if already installed)."""
        aid = self._normalize_id(addon_id)
        eff_timeout = max(1.0, float(timeout_sec if timeout_sec is not None else self.install_timeout_sec))
        installed, ver = self._probe_fn(aid)
        if installed:
            if enable_after:
                try:
                    self._persist_enabled_flag(aid, True)
                except Exception as exc:
                    return {
                        "ok": False,
                        "error": "CONFIG_PERSIST_FAILED",
                        "started": False,
                        "already_installed": True,
                        "addon_id": aid,
                        "message": str(exc),
                        "addon": self._snapshot_item(aid),
                        "status": self.get_status(),
                    }
            with self._state_lock:
                st = self._install_states[aid]
                st.status = "installed"
                st.progress_message = f"已就绪{f' (v{ver})' if ver else ''}"
                st.last_error = ""
                st.updated_at = time.time()
            return {
                "ok": True,
                "started": False,
                "already_installed": True,
                "addon_id": aid,
                "message": f"{ADDON_SPECS[aid].name} 已安装并启用",
                "addon": self._snapshot_item(aid),
                "status": self.get_status(),
            }

        with self._state_lock:
            st = self._install_states[aid]
            prev_worker = st.worker_thread
            if st.status in ("queued", "installing"):
                return {
                    "ok": True,
                    "started": False,
                    "already_installed": False,
                    "addon_id": aid,
                    "message": f"{ADDON_SPECS[aid].name} 正在下载安装中...",
                    "addon": self._snapshot_item(aid),
                    "status": self.get_status(),
                }
        if prev_worker is not None and prev_worker.is_alive():
            prev_worker.join(timeout=1.5)
            if prev_worker.is_alive():
                return {
                    "ok": False,
                    "error": "INSTALL_STILL_STOPPING",
                    "started": False,
                    "already_installed": False,
                    "addon_id": aid,
                    "message": f"{ADDON_SPECS[aid].name} 上一次安装任务仍在收尾终止中，请稍后再试。",
                    "addon": self._snapshot_item(aid),
                    "status": self.get_status(),
                }

        with self._state_lock:
            st = self._install_states[aid]
            if st.status in ("queued", "installing"):
                return {
                    "ok": True,
                    "started": False,
                    "already_installed": False,
                    "addon_id": aid,
                    "message": f"{ADDON_SPECS[aid].name} 正在下载安装中...",
                    "addon": self._snapshot_item(aid),
                    "status": self.get_status(),
                }
            st.status = "queued"
            st.progress_message = "排队等待安装..."
            st.last_error = ""
            st.timed_out = False
            st.proc = None
            st.cancel_event = threading.Event()
            st.logs = []
            st.updated_at = time.time()

            worker = threading.Thread(
                target=self._run_pip_install,
                kwargs={
                    "addon_id": aid,
                    "enable_after": bool(enable_after),
                    "use_china_mirror": bool(use_china_mirror),
                    "timeout_sec": eff_timeout,
                },
                name=f"nekopilot-addon-{aid}",
                daemon=True,
            )
            st.worker_thread = worker
            worker.start()
        if wait:
            worker.join(timeout=eff_timeout + 15.0)

        return {
            "ok": True,
            "started": True,
            "already_installed": False,
            "addon_id": aid,
            "message": f"已开始后台下载安装 {ADDON_SPECS[aid].name}...",
            "addon": self._snapshot_item(aid),
            "status": self.get_status(),
        }
