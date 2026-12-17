"""Tests for optional Game Acceleration add-on switches & one-click installer (DXGI / OpenCV / ONNX Runtime)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import yaml
from starlette.testclient import TestClient

from nekopilot.admin_api import create_admin_app
from nekopilot.config import AppConfig, GameAccelerationConfig, GuiModuleConfig, ModulesConfig, ServerConfig
from nekopilot.modules.game.addons import (
    CHINA_PYPI_INDEX,
    GameAddonManager,
    set_active_addon_flag,
)
from nekopilot.modules.game.capture import available_capture_backends
from nekopilot.modules.game.perception import OnnxObjectDetector, TemplateMatcher, available_perception_backends
from nekopilot.runtime import RuntimeState


def _make_runtime(tmp_path: Path, *, write_config: bool = True) -> tuple[RuntimeState, Path]:
    cfg_path = tmp_path / "config.yaml"
    if write_config:
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "server": {"audit_log_path": str(tmp_path / "audit.jsonl"), "cache_dir": str(tmp_path / ".cache")},
                    "modules": {"gui": {"enabled": True}},
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "audit.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(gui=GuiModuleConfig(enabled=True, game_acceleration=GameAccelerationConfig())),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg, config_path=cfg_path if write_config else None)
    return rt, cfg_path


def test_game_addon_toggle_persists_config_and_gates_backends(tmp_path: Path, monkeypatch: Any) -> None:
    rt, cfg_path = _make_runtime(tmp_path)

    installed_state = {"dxgi": False, "opencv": True, "onnxruntime": True}
    mgr = GameAddonManager(
        rt,
        probe_fn=lambda aid: (installed_state[aid], "4.10.0" if installed_state[aid] else ""),
    )

    # 1. Status reports all 3 add-ons and pip cache strictly inside project .cache/pip
    st = mgr.get_status()
    assert [a["id"] for a in st["addons"]] == ["dxgi", "opencv", "onnxruntime"]
    assert st["pip_cache_dir"].endswith(str(Path(".cache") / "pip"))

    # 2. Enabling an uninstalled add-on returns needs_install=True
    r_uninst = mgr.toggle_addon("dxgi", True)
    assert r_uninst["ok"] is False
    assert r_uninst["needs_install"] is True

    # 3. Enabling an installed add-on persists to config.yaml and gates runtime backend availability
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name in ("cv2", "numpy", "onnxruntime", "dxcam", "mss") else None)
    assert available_perception_backends(rt.config)["opencv"] is False
    assert TemplateMatcher._use_opencv() is False
    assert OnnxObjectDetector.is_available() is False

    r_on = mgr.toggle_addon("opencv", True)
    assert r_on["ok"] is True
    assert r_on["addon"]["active"] is True
    assert available_perception_backends(rt.config)["opencv"] is True
    assert TemplateMatcher._use_opencv() is True

    # Verify persisted YAML
    disk = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert disk["modules"]["gui"]["game_acceleration"]["enable_opencv"] is True
    assert disk["modules"]["gui"]["game_acceleration"]["enable_dxgi"] is False

    # Turning toggle OFF immediately disables OpenCV without uninstalling
    r_off = mgr.toggle_addon("opencv", False)
    assert r_off["ok"] is True
    assert r_off["addon"]["installed"] is True
    assert r_off["addon"]["active"] is False
    assert available_perception_backends(rt.config)["opencv"] is False
    assert TemplateMatcher._use_opencv() is False

    # DXGI toggle gates available_capture_backends
    installed_state["dxgi"] = True
    assert available_capture_backends(rt.config)["dxgi"] is False
    assert mgr.toggle_addon("dxgi", True)["ok"] is True
    assert available_capture_backends(rt.config)["dxgi"] is True

    # Restore process flags cleanly for subsequent tests
    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)


def test_game_addon_one_click_install_uses_project_cache_and_auto_enables(tmp_path: Path) -> None:
    rt, cfg_path = _make_runtime(tmp_path)
    installed = {"onnxruntime": False}
    captured: dict[str, Any] = {}

    def _fake_runner(cmd: list[str], env: dict[str, str]) -> tuple[int, list[str]]:
        captured["cmd"] = list(cmd)
        captured["env"] = dict(env)
        installed["onnxruntime"] = True
        return 0, ["Collecting onnxruntime", "Successfully installed onnxruntime-1.20.0"]

    mgr = GameAddonManager(
        rt,
        probe_fn=lambda aid: (installed.get(aid, False), "1.20.0" if installed.get(aid) else ""),
        runner_fn=_fake_runner,
    )

    res = mgr.start_install("onnxruntime", enable_after=True, use_china_mirror=True, wait=True)
    assert res["ok"] is True
    assert res["started"] is True
    assert res["addon"]["installed"] is True
    assert res["addon"]["enabled"] is True
    assert res["addon"]["active"] is True
    assert res["addon"]["version"] == "1.20.0"

    # Verify pip cache & TEMP/TMP stay under project .cache (NEVER C: drive)
    assert "--cache-dir" in captured["cmd"]
    assert CHINA_PYPI_INDEX in captured["cmd"]
    assert captured["env"]["PIP_CACHE_DIR"].startswith(str(tmp_path / ".cache"))
    assert captured["env"]["TEMP"].startswith(str(tmp_path / ".cache"))
    assert captured["env"]["TMP"].startswith(str(tmp_path / ".cache"))

    disk = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert disk["modules"]["gui"]["game_acceleration"]["enable_onnxruntime"] is True

    # Failure case preserves clean error state
    mgr_err = GameAddonManager(
        rt,
        probe_fn=lambda aid: (False, ""),
        runner_fn=lambda cmd, env: (1, ["ERROR: Could not find a version"]),
    )
    res_err = mgr_err.start_install("dxgi", enable_after=True, wait=True)
    assert res_err["addon"]["status"] == "error"
    assert res_err["addon"]["installed"] is False
    assert "退出码 1" in res_err["addon"]["last_error"]

    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)


def test_admin_api_game_addons_endpoints(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "test-admin-secret")
    rt, _ = _make_runtime(tmp_path)
    installed = {"dxgi": False, "opencv": False, "onnxruntime": False}

    def _fake_runner(cmd: list[str], env: dict[str, str]) -> tuple[int, list[str]]:
        installed["opencv"] = True
        return 0, ["Successfully installed opencv-python-headless"]

    rt._game_addons = GameAddonManager(
        rt,
        probe_fn=lambda aid: (installed[aid], "4.10.0" if installed[aid] else ""),
        runner_fn=_fake_runner,
    )

    client = TestClient(create_admin_app(rt))
    headers = {"x-admin-secret": "test-admin-secret"}

    r_get = client.get("/admin/game/addons", headers=headers)
    assert r_get.status_code == 200
    body = r_get.json()
    assert len(body["addons"]) == 3

    r_bad = client.post("/admin/game/addons/toggle", headers=headers, json={"addon_id": "invalid", "enabled": True})
    assert r_bad.status_code == 400

    r_inst = client.post(
        "/admin/game/addons/install",
        headers=headers,
        json={"addon_id": "opencv", "enable_after": True, "use_china_mirror": True},
    )
    assert r_inst.status_code == 200
    assert r_inst.json()["ok"] is True

    # Wait briefly for background thread to complete mock install
    import time
    for _ in range(30):
        st = client.get("/admin/game/addons", headers=headers).json()
        cv = next(a for a in st["addons"] if a["id"] == "opencv")
        if cv["installed"] and cv["active"]:
            break
        time.sleep(0.05)
    assert cv["installed"] is True
    assert cv["active"] is True

    r_off = client.post("/admin/game/addons/toggle", headers=headers, json={"addon_id": "opencv", "enabled": False})
    assert r_off.status_code == 200
    assert r_off.json()["addon"]["active"] is False

    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)


def test_game_addon_persistence_failure_returns_error_without_state_divergence(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Issue A regression: config persistence failure MUST fail explicitly and never diverge in-memory state."""
    import os

    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "test-admin-secret")
    rt, cfg_path = _make_runtime(tmp_path)
    rt._game_addons = GameAddonManager(rt, probe_fn=lambda aid: (True, "4.10.0"))

    def _boom_replace(src: Any, dst: Any) -> None:
        raise PermissionError("simulated read-only config.yaml")

    monkeypatch.setattr(os, "replace", _boom_replace)

    res = rt.game_addons.toggle_addon("opencv", True)
    assert res["ok"] is False
    assert res["error"] == "CONFIG_PERSIST_FAILED"
    assert rt.config.modules.gui.game_acceleration.enable_opencv is False
    assert not cfg_path.with_suffix(".yaml.tmp").exists()

    # Admin API also returns HTTP 500 on persistence failure
    client = TestClient(create_admin_app(rt))
    r_api = client.post(
        "/admin/game/addons/toggle",
        headers={"x-admin-secret": "test-admin-secret"},
        json={"addon_id": "opencv", "enabled": True},
    )
    assert r_api.status_code == 500
    assert r_api.json()["error"] == "CONFIG_PERSIST_FAILED"

    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)


def test_game_addon_subprocess_cancel_and_timeout_lifecycle(tmp_path: Path, monkeypatch: Any) -> None:
    """Issue B regression: real subprocess cancel and timeout both terminate/reap cleanly and recover state."""
    import sys
    import time

    rt, _ = _make_runtime(tmp_path)
    mgr = GameAddonManager(rt, probe_fn=lambda aid: (False, ""), install_timeout_sec=30.0)

    # Override pip command with a real Python sleeper subprocess so we test actual process termination & reaping
    monkeypatch.setattr(
        mgr,
        "_build_pip_command_and_env",
        lambda spec, use_china_mirror=False: (
            [sys.executable, "-c", "import time; print('Collecting test-pkg', flush=True); time.sleep(25)"],
            {"PIP_CACHE_DIR": str(tmp_path / ".cache" / "pip"), "TEMP": str(tmp_path / ".cache" / "tmp")},
        ),
    )

    # 1. User cancel terminates & reaps subprocess cleanly
    start_res = mgr.start_install("dxgi", enable_after=True, timeout_sec=20.0, wait=False)
    assert start_res["ok"] is True
    for _ in range(40):
        st = mgr._install_states["dxgi"]
        if st.proc is not None and st.status == "installing":
            break
        time.sleep(0.05)
    assert mgr._install_states["dxgi"].proc is not None

    cancel_res = mgr.cancel_install("dxgi")
    assert cancel_res["ok"] is True
    assert cancel_res["cancelled"] is True

    for _ in range(60):
        cur = next(a for a in mgr.get_status()["addons"] if a["id"] == "dxgi")
        if not cur["installing"] and cur["status"] == "cancelled":
            break
        time.sleep(0.05)
    assert cur["installing"] is False
    assert cur["status"] == "cancelled"
    assert mgr._install_states["dxgi"].proc is None

    # 2. Timeout watchdog terminates & reaps hung subprocess and recovers to clean error state
    t_res = mgr.start_install("opencv", enable_after=True, timeout_sec=1.0, wait=True)
    assert t_res["ok"] is True
    cur_cv = next(a for a in mgr.get_status()["addons"] if a["id"] == "opencv")
    assert cur_cv["installing"] is False
    assert cur_cv["status"] == "error"
    assert "安装超时" in cur_cv["last_error"]
    assert mgr._install_states["opencv"].proc is None

    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)


def test_p2_missing_config_refuses_overwrite_and_custom_runner_honors_timeout_and_cancel(
    tmp_path: Path,
) -> None:
    """P2 regression: missing/empty config.yaml refuses partial overwrite, and custom runner_fn enforces timeout & cancel."""
    import threading
    import time

    # 1. Missing config.yaml -> explicit error, does NOT create a partial config file
    missing_path = tmp_path / "missing_config.yaml"
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "audit.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(gui=GuiModuleConfig(enabled=True, game_acceleration=GameAccelerationConfig())),
        base_dir=tmp_path,
    )
    rt_missing = RuntimeState(cfg, config_path=missing_path)
    mgr_missing = GameAddonManager(rt_missing, probe_fn=lambda aid: (True, "4.10.0"))

    res_missing = mgr_missing.toggle_addon("opencv", True)
    assert res_missing["ok"] is False
    assert res_missing["error"] == "CONFIG_PERSIST_FAILED"
    assert "配置文件不存在" in res_missing["message"]
    assert not missing_path.exists()
    assert rt_missing.config.modules.gui.game_acceleration.enable_opencv is False

    # Empty config.yaml -> also refuses overwrite
    empty_path = tmp_path / "empty_config.yaml"
    empty_path.write_text("", encoding="utf-8")
    rt_empty = RuntimeState(cfg, config_path=empty_path)
    mgr_empty = GameAddonManager(rt_empty, probe_fn=lambda aid: (True, "4.10.0"))
    res_empty = mgr_empty.toggle_addon("opencv", True)
    assert res_empty["ok"] is False
    assert res_empty["error"] == "CONFIG_PERSIST_FAILED"
    assert empty_path.read_text(encoding="utf-8") == ""

    # Malformed node types for modules / modules.gui / modules.gui.game_acceleration -> refuse overwrite & preserve file
    for label, bad_yaml in [
        ("modules_list", "modules: [1, 2, 3]\n"),
        ("gui_str", "modules:\n  gui: invalid_string\n"),
        ("gacc_int", "modules:\n  gui:\n    enabled: true\n    game_acceleration: 42\n"),
    ]:
        bad_path = tmp_path / f"bad_{label}.yaml"
        bad_path.write_text(bad_yaml, encoding="utf-8")
        rt_bad = RuntimeState(cfg, config_path=bad_path)
        mgr_bad = GameAddonManager(rt_bad, probe_fn=lambda aid: (True, "4.10.0"))
        res_bad = mgr_bad.toggle_addon("opencv", True)
        assert res_bad["ok"] is False, label
        assert res_bad["error"] == "CONFIG_PERSIST_FAILED", label
        assert "类型异常" in res_bad["message"], label
        assert bad_path.read_text(encoding="utf-8") == bad_yaml, label
        assert rt_bad.config.modules.gui.game_acceleration.enable_opencv is False, label

    # 2. Custom runner_fn cooperative timeout -> signals cancel_event and runner thread actually exits
    timeout_exited = threading.Event()

    def _coop_timeout_runner(
        cmd: list[str], env: dict[str, str], cancel_event: threading.Event
    ) -> tuple[int, list[str]]:
        try:
            cancel_event.wait(timeout=15.0)
            return -1, ["cancelled on timeout"]
        finally:
            timeout_exited.set()

    rt_ok, _ = _make_runtime(tmp_path)
    mgr_timeout = GameAddonManager(rt_ok, probe_fn=lambda aid: (False, ""), runner_fn=_coop_timeout_runner)
    t0 = time.monotonic()
    mgr_timeout.start_install("onnxruntime", enable_after=True, timeout_sec=1.0, wait=True)
    elapsed = time.monotonic() - t0
    assert elapsed < 4.0
    assert timeout_exited.wait(timeout=2.0) is True
    st_ort = next(a for a in mgr_timeout.get_status()["addons"] if a["id"] == "onnxruntime")
    assert st_ort["installing"] is False
    assert st_ort["status"] == "error"
    assert "安装超时" in st_ort["last_error"]

    # 3. Custom runner_fn cooperative cancel -> cancel_install() signals cancel_event, thread exits, state -> cancelled
    cancel_started = threading.Event()
    cancel_exited = threading.Event()

    def _coop_cancel_runner(
        cmd: list[str], env: dict[str, str], cancel_event: threading.Event
    ) -> tuple[int, list[str]]:
        cancel_started.set()
        try:
            cancel_event.wait(timeout=15.0)
            return -1, ["cancelled by user"]
        finally:
            cancel_exited.set()

    mgr_cancel = GameAddonManager(rt_ok, probe_fn=lambda aid: (False, ""), runner_fn=_coop_cancel_runner)
    mgr_cancel.start_install("dxgi", enable_after=True, timeout_sec=15.0, wait=False)
    assert cancel_started.wait(timeout=3.0) is True
    c_res = mgr_cancel.cancel_install("dxgi")
    assert c_res["ok"] is True
    assert c_res["cancelled"] is True
    assert cancel_exited.wait(timeout=3.0) is True

    for _ in range(40):
        st_dx = next(a for a in mgr_cancel.get_status()["addons"] if a["id"] == "dxgi")
        if not st_dx["installing"] and st_dx["status"] == "cancelled":
            break
        time.sleep(0.05)
    assert st_dx["installing"] is False
    assert st_dx["status"] == "cancelled"

    # 4. Non-cooperative runner that ignores cancel_event -> manager recovers cleanly and emits explicit [WARN] log
    unblock_stubborn = threading.Event()
    stubborn_started = threading.Event()

    def _non_cooperative_runner(
        cmd: list[str], env: dict[str, str], cancel_event: threading.Event
    ) -> tuple[int, list[str]]:
        stubborn_started.set()
        unblock_stubborn.wait(timeout=10.0)  # Deliberately ignores cancel_event!
        return 0, []

    mgr_stubborn = GameAddonManager(rt_ok, probe_fn=lambda aid: (False, ""), runner_fn=_non_cooperative_runner)
    mgr_stubborn._runner_join_timeout_sec = 0.2
    mgr_stubborn.start_install("opencv", enable_after=True, timeout_sec=10.0, wait=False)
    assert stubborn_started.wait(timeout=3.0) is True
    mgr_stubborn.cancel_install("opencv")

    for _ in range(40):
        st_nc = next(a for a in mgr_stubborn.get_status()["addons"] if a["id"] == "opencv")
        if not st_nc["installing"] and st_nc["status"] == "cancelled":
            break
        time.sleep(0.05)
    unblock_stubborn.set()
    assert st_nc["installing"] is False
    assert st_nc["status"] == "cancelled"
    assert any("[WARN]" in ln and "AddonRunnerProtocol" in ln for ln in st_nc["logs"])

    for aid in ("dxgi", "opencv", "onnxruntime"):
        set_active_addon_flag(aid, None)

