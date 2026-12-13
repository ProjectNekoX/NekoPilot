"""Strict terminal command sandbox with allowlist rules, env scrubbing, and Windows Job Objects."""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import psutil

from local_pc_mcp.config import AppConfig, CommandRuleConfig
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.path_guard import PathGuard, SandboxViolationError

logger = logging.getLogger("local_pc_mcp.cmd_guard")

_SHELL_META_RE = re.compile(r"[;&|`$<>]")
_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


@dataclass
class CommandResult:
    command_id: str
    executed_command: str
    cwd: str
    shell: str
    trace_id: str
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    duration_ms: float

    def format_transcript(self) -> str:
        lines = [f"[{self.shell} @ {self.cwd}] $ {self.executed_command}"]
        if self.stdout.strip():
            lines.append(self.stdout.rstrip())
        if self.stderr.strip():
            lines.append("[stderr]\n" + self.stderr.rstrip())
        status = "TIMED OUT" if self.timed_out else f"exit {self.exit_code}"
        lines.append(f"--- {status} ({self.duration_ms:.0f}ms){' [truncated]' if self.truncated else ''} ---")
        return "\n".join(lines)


class CmdGuard:
    """Validates and executes strictly allowlisted commands with shell=False and Job Objects."""

    def __init__(self, config: AppConfig, path_guard: PathGuard, runtime: RuntimeState) -> None:
        self._config = config
        self._turbo = config.server.turbo_mode
        self._term_cfg = config.modules.terminal
        self._path_guard = path_guard
        self._runtime = runtime

    def list_rules(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for cmd_id, rule in self._term_cfg.commands.items():
            result.append(
                {
                    "command_id": cmd_id,
                    "executable": rule.executable,
                    "description": rule.description,
                    "allowed_subcommands": list(rule.allowed_subcommands),
                    "denied_flags": list(rule.denied_flags),
                    "max_timeout_sec": rule.max_timeout_sec,
                }
            )
        return result

    def validate_invocation(
        self,
        command_id: str,
        args: list[str],
        cwd: str,
        timeout_sec: int | None = None,
    ) -> tuple[CommandRuleConfig, str, list[str], Path, int]:
        if command_id not in self._term_cfg.commands:
            raise SandboxViolationError(
                "COMMAND_NOT_ALLOWED",
                f"Command rule '{command_id}' is not in the terminal allowlist.",
            )
        rule = self._term_cfg.commands[command_id]

        # Validate CWD inside sandbox
        _, resolved_cwd = self._path_guard.resolve_and_validate(cwd, allow_root=True)
        if not resolved_cwd.exists() or not resolved_cwd.is_dir():
            raise SandboxViolationError(
                "INVALID_CWD",
                "Working directory does not exist or is not a directory.",
            )

        # Validate args list
        clean_args: list[str] = []
        for idx, arg in enumerate(args):
            if not isinstance(arg, str):
                raise SandboxViolationError("INVALID_ARG", "All arguments must be strings.")
            if "\x00" in arg or "\n" in arg or "\r" in arg:
                raise SandboxViolationError(
                    "INVALID_ARG", "Control characters (NUL/CR/LF) are forbidden in arguments."
                )
            if _SHELL_META_RE.search(arg):
                raise SandboxViolationError(
                    "SHELL_METACHAR_BLOCKED",
                    f"Argument '{arg}' contains forbidden shell metacharacters.",
                )
            clean_args.append(arg)

        if rule.allowed_subcommands:
            if not clean_args or clean_args[0] not in rule.allowed_subcommands:
                raise SandboxViolationError(
                    "SUBCOMMAND_NOT_ALLOWED",
                    f"First argument must be one of allowed subcommands: {rule.allowed_subcommands}.",
                )

        # Check denied flags
        for arg in clean_args:
            lower_arg = arg.lower()
            for denied in rule.denied_flags:
                d_low = denied.lower()
                if lower_arg == d_low or lower_arg.startswith(d_low + "="):
                    raise SandboxViolationError(
                        "FLAG_BLOCKED",
                        f"Flag '{arg}' is explicitly blocked by command rule '{command_id}'.",
                    )

            # Check path-like args for sandbox escape
            self._validate_path_like_arg(arg, resolved_cwd)

        # Resolve executable path
        exe_path = shutil.which(rule.executable)
        if exe_path is None:
            p = Path(rule.executable)
            if p.is_absolute() and p.exists():
                exe_path = str(p)
            else:
                raise SandboxViolationError(
                    "EXECUTABLE_NOT_FOUND",
                    f"Allowlisted executable '{rule.executable}' was not found on PATH.",
                )

        effective_timeout = min(
            timeout_sec if timeout_sec is not None else self._term_cfg.default_timeout_sec,
            rule.max_timeout_sec,
        )
        effective_timeout = max(1, effective_timeout)
        return rule, exe_path, clean_args, resolved_cwd, effective_timeout

    def _validate_path_like_arg(self, arg: str, resolved_cwd: Path) -> None:
        # Reject UNC / device paths anywhere in args
        if arg.startswith("\\\\") or arg.startswith("//"):
            raise SandboxViolationError(
                "UNC_ARG_BLOCKED", "UNC or Windows device paths are forbidden in arguments."
            )
        # Reject parent directory traversal tokens
        norm = arg.replace("\\", "/")
        if norm == ".." or "/../" in norm or norm.startswith("../") or norm.endswith("/.."):
            raise SandboxViolationError(
                "TRAVERSAL_ARG_BLOCKED",
                f"Parent traversal '..' in argument '{arg}' is forbidden.",
            )
        # If arg is an absolute drive path, it MUST pass PathGuard
        if _ABS_DRIVE_RE.match(arg):
            self._path_guard.resolve_and_validate(arg, allow_root=True)
        # If arg has a path value after '=' like --file=C:\secret.txt
        if "=" in arg:
            _, val = arg.split("=", 1)
            if val.startswith("\\\\") or val.startswith("//") or _ABS_DRIVE_RE.match(val):
                self._path_guard.resolve_and_validate(val, allow_root=True)
            val_norm = val.replace("\\", "/")
            if val_norm == ".." or "/../" in val_norm or val_norm.startswith("../"):
                raise SandboxViolationError(
                    "TRAVERSAL_ARG_BLOCKED",
                    f"Parent traversal '..' in argument '{arg}' is forbidden.",
                )

    def build_scrubbed_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        for key in self._term_cfg.allowed_env_vars:
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
        # Ensure child processes use the unified root .cache/tmp instead of C:\Users\...\Temp
        tmp_str = str(self._runtime.tmp_dir)
        env["TEMP"] = tmp_str
        env["TMP"] = tmp_str
        env.setdefault("PYTHONUTF8", "1")
        return env

    def _run_streaming_process(
        self,
        *,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        command_id: str,
        executed_command: str,
        shell_label: str,
        timeout_sec: int,
        max_bytes: int,
        on_chunk: Callable[[str, str], None] | None = None,
        allow_breakaway: bool = False,
    ) -> CommandResult:
        started = time.perf_counter()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        trace_id = f"cmd_{int(time.time() * 1000) & 0xFFFFFFFF:08x}"

        hjob: Any = None
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
        )
        if os.name == "nt":
            hjob = _attach_windows_job_object(proc, allow_breakaway=allow_breakaway)

        self._runtime.register_subprocess(proc, hjob)

        out_buf = bytearray()
        err_buf = bytearray()
        trunc_flag = {"val": False}

        def _reader(pipe: Any, stream_name: str, target_buf: bytearray) -> None:
            if pipe is None:
                return
            try:
                for raw_line in iter(pipe.readline, b""):
                    if not raw_line:
                        break
                    if len(target_buf) < max_bytes:
                        remain = max_bytes - len(target_buf)
                        if len(raw_line) > remain:
                            target_buf.extend(raw_line[:remain])
                            trunc_flag["val"] = True
                        else:
                            target_buf.extend(raw_line)
                    else:
                        trunc_flag["val"] = True
                    text_line = raw_line.decode("utf-8", errors="replace")
                    if on_chunk is not None:
                        try:
                            on_chunk(stream_name, text_line)
                        except Exception:
                            pass
            finally:
                try:
                    pipe.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=_reader, args=(proc.stdout, "stdout", out_buf), daemon=True)
        t_err = threading.Thread(target=_reader, args=(proc.stderr, "stderr", err_buf), daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        try:
            proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_job_or_proc(proc, hjob)
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        finally:
            self._runtime.unregister_subprocess(proc, hjob)
            _close_windows_job(hjob)

        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)

        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        exit_code = proc.returncode if proc.returncode is not None else -1

        return CommandResult(
            command_id=command_id,
            executed_command=executed_command,
            cwd=str(cwd),
            shell=shell_label,
            trace_id=trace_id,
            exit_code=exit_code,
            stdout=bytes(out_buf).decode("utf-8", errors="replace"),
            stderr=bytes(err_buf).decode("utf-8", errors="replace"),
            truncated=trunc_flag["val"],
            timed_out=timed_out,
            duration_ms=duration_ms,
        )

    def execute_turbo_shell(
        self,
        command: str,
        *,
        shell_type: str = "powershell",
        cwd: str = "",
        timeout_sec: int = 60,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> CommandResult:
        """Unrestricted Turbo Mode shell execution (PowerShell/CMD) with real-time live streaming."""
        if not self._turbo:
            raise SandboxViolationError(
                "TURBO_MODE_REQUIRED",
                "Arbitrary shell execution requires Turbo Mode to be enabled.",
            )
        if self._runtime.is_locked_down:
            raise SandboxViolationError("SERVER_LOCKED", "Server is in panic lockdown mode.")
        if not command or not command.strip():
            raise ValueError("command must be non-empty.")

        resolved_cwd: Path
        if cwd.strip():
            _, resolved_cwd = self._path_guard.resolve_and_validate(cwd, allow_root=True)
        elif self._path_guard.roots:
            resolved_cwd = next(iter(self._path_guard.roots.values()))
        else:
            resolved_cwd = Path.cwd()
        if not resolved_cwd.exists() or not resolved_cwd.is_dir():
            raise SandboxViolationError("INVALID_CWD", f"Working directory not found: {resolved_cwd}")

        if os.name == "nt":
            if shell_type.lower() == "cmd":
                argv = ["cmd.exe", "/c", command]
            else:
                argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]
        else:
            argv = ["/bin/sh", "-c", command]

        env = os.environ.copy()
        tmp_str = str(self._runtime.tmp_dir)
        env["TEMP"] = tmp_str
        env["TMP"] = tmp_str
        env.setdefault("PYTHONUTF8", "1")
        effective_timeout = max(1, min(timeout_sec, 600))
        max_bytes = max(self._term_cfg.max_output_bytes, 262_144)

        return self._run_streaming_process(
            argv=argv,
            cwd=resolved_cwd,
            env=env,
            command_id=f"turbo:{shell_type}",
            executed_command=command,
            shell_label=shell_type,
            timeout_sec=effective_timeout,
            max_bytes=max_bytes,
            on_chunk=on_chunk,
            allow_breakaway=True,
        )

    def execute(
        self,
        command_id: str,
        args: list[str] | None = None,
        cwd: str = "workspace",
        timeout_sec: int | None = None,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> CommandResult:
        if self._runtime.is_locked_down:
            raise SandboxViolationError("SERVER_LOCKED", "Server is in panic lockdown mode.")

        rule, exe_path, clean_args, resolved_cwd, effective_timeout = self.validate_invocation(
            command_id=command_id,
            args=args or [],
            cwd=cwd,
            timeout_sec=timeout_sec,
        )

        env = self.build_scrubbed_env()
        display_cmd = " ".join([rule.executable, *(shlex.quote(a) for a in clean_args)])
        return self._run_streaming_process(
            argv=[exe_path, *clean_args],
            cwd=resolved_cwd,
            env=env,
            command_id=command_id,
            executed_command=display_cmd,
            shell_label=f"sandbox:{command_id}",
            timeout_sec=effective_timeout,
            max_bytes=self._term_cfg.max_output_bytes,
            on_chunk=on_chunk,
        )


def _attach_windows_job_object(proc: subprocess.Popen[Any], *, allow_breakaway: bool = False) -> Any:
    hjob: Any = None
    try:
        import win32api  # type: ignore
        import win32con  # type: ignore
        import win32job  # type: ignore

        hjob = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(
            hjob, win32job.JobObjectExtendedLimitInformation
        )
        flags = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if allow_breakaway:
            flags |= win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK
        info["BasicLimitInformation"]["LimitFlags"] |= flags
        win32job.SetInformationJobObject(
            hjob, win32job.JobObjectExtendedLimitInformation, info
        )
        hproc = win32api.OpenProcess(win32con.PROCESS_ALL_ACCESS, False, proc.pid)
        try:
            win32job.AssignProcessToJobObject(hjob, hproc)
        finally:
            win32api.CloseHandle(hproc)
        # Return the PyHANDLE object itself so it stays open until explicitly closed
        return hjob
    except Exception as exc:
        logger.warning(
            "Failed to attach Windows Job Object for pid=%s (allow_breakaway=%s): %s; "
            "falling back to process-tree cleanup on timeout/panic.",
            getattr(proc, "pid", None),
            allow_breakaway,
            exc,
        )
        if hjob is not None:
            _close_windows_job(hjob)
        return None


def _terminate_process_tree(pid: int) -> None:
    """Best-effort recursive process-tree termination when a Windows Job Object is unavailable."""
    if pid <= 0:
        return
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    except Exception as exc:
        logger.warning("Failed to inspect process tree for pid=%s: %s", pid, exc)
        _fallback_taskkill_tree(pid)
        return

    targets: list[psutil.Process] = []
    try:
        children = parent.children(recursive=True)
        # Terminate deepest descendants before parent
        targets.extend(reversed(children))
    except Exception as exc:
        logger.warning("Failed to enumerate child processes for pid=%s: %s", pid, exc)
    targets.append(parent)

    for p in targets:
        try:
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        except Exception:
            pass

    _, alive = psutil.wait_procs(targets, timeout=1.5)
    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        except Exception:
            pass
    if alive:
        _, still_alive = psutil.wait_procs(alive, timeout=1.0)
        if still_alive and os.name == "nt":
            _fallback_taskkill_tree(pid)


def _fallback_taskkill_tree(pid: int) -> None:
    if os.name != "nt" or pid <= 0:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception as exc:
        logger.warning("Fallback taskkill /T /F failed for pid=%s: %s", pid, exc)


def _kill_job_or_proc(proc: subprocess.Popen[Any], hjob: Any) -> None:
    if os.name == "nt" and hjob is not None:
        try:
            import win32job  # type: ignore

            win32job.TerminateJobObject(hjob, 1)
            return
        except Exception as exc:
            logger.warning(
                "TerminateJobObject failed for pid=%s: %s; falling back to process-tree termination.",
                getattr(proc, "pid", None),
                exc,
            )
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and pid > 0:
        _terminate_process_tree(pid)
    try:
        proc.kill()
    except Exception:
        pass


def _close_windows_job(hjob: Any) -> None:
    if os.name == "nt" and hjob is not None:
        try:
            hjob.Close()
        except Exception:
            pass
