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

from nekopilot.config import AppConfig, CommandRuleConfig
from nekopilot.runtime import RuntimeState
from nekopilot.security.path_guard import PathGuard, SandboxViolationError

logger = logging.getLogger("nekopilot.cmd_guard")

_SHELL_META_RE = re.compile(r"[;&|`$<>]")
_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


@dataclass(frozen=True)
class DangerousCommandRule:
    rule_id: str
    category: str
    description: str
    pattern: re.Pattern[str]


_BUILTIN_DANGEROUS_RULES: tuple[DangerousCommandRule, ...] = (
    DangerousCommandRule(
        rule_id="disk_format_wipe",
        category="磁盘格式化与分区破坏",
        description="禁止格式化磁盘、清空分区或破坏原始块设备",
        pattern=re.compile(
            r"(?i)(?:^|[\s;|&(])(?:format(?:\.com)?\s+[a-z]:|format-volume\b|diskpart(?:\.exe)?\b|clear-disk\b|initialize-disk\b|remove-partition\b|cipher(?:\.exe)?\s+/w\b|mkfs(?:\.[a-z0-9]+)?\b|dd\s+[^;&|\n]*\bof=/dev/)",
        ),
    ),
    DangerousCommandRule(
        rule_id="recursive_root_delete",
        category="系统根目录递归强删",
        description="禁止对磁盘根目录或 Windows/Users 核心系统目录执行递归强删",
        pattern=re.compile(
            r"(?i)(?:"
            r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(?:/(?:\*|\s|$)|['\"]?[a-z]:[/\\](?:windows|program\s+files(?:\s*\(x86\))?|users|system32)?['\"]?(?:\s|$|[/\\]\*?))"
            r"|\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+(?:/(?:\*|\s|$)|['\"]?[a-z]:[/\\](?:windows|program\s+files(?:\s*\(x86\))?|users|system32)?['\"]?(?:\s|$|[/\\]\*?))"
            r"|\b(?:rd|rmdir)(?:\.exe)?\s+[^\n;|&]*/s[^\n;|&]*['\"]?(?:[a-z]:[/\\](?:windows|program\s+files(?:\s*\(x86\))?|users)?|%(?:systemroot|windir|systemdrive)%)(?:[/\\]?\s|['\"]|$)"
            r"|\bdel(?:\.exe)?\s+[^\n;|&]*/[sqf][^\n;|&]*['\"]?(?:[a-z]:[/\\](?:windows|system32)?|%(?:systemroot|windir|systemdrive)%)[/\\]?(?:\*|\s|['\"]|$)"
            r"|\b(?:remove-item|ri)\b[^\n;|&]*-r(?:ecurse)?[^\n;|&]*['\"]?(?:[a-z]:[/\\](?:windows|program\s+files(?:\s*\(x86\))?|users)?|\$env:(?:systemroot|windir|systemdrive))(?:[/\\]\*?|['\"]?(?:\s|$))"
            r")",
        ),
    ),
    DangerousCommandRule(
        rule_id="system_integrity_tamper",
        category="系统引导/卷影/核心注册表与凭据保护",
        description="禁止篡改引导配置、删除卷影副本、删除核心注册表项或导出 SAM/SYSTEM/SECURITY 凭据库",
        pattern=re.compile(
            r"(?i)(?:"
            r"\bbcdedit(?:\.exe)?\b[^\n;|&]*\b(?:delete|set|bootsequence)\b"
            r"|\bbootrec(?:\.exe)?\b"
            r"|\bvssadmin(?:\.exe)?\s+delete\s+shadows\b"
            r"|\bwmic(?:\.exe)?\s+shadowcopy\s+delete\b"
            r"|\bwbadmin(?:\.exe)?\s+delete\b"
            r"|\breg(?:\.exe)?\s+delete\s+['\"]?(?:hklm|hkey_local_machine|hkcr|hkey_classes_root)\\(?:system|sam|security|software\\microsoft\\windows(?:\\currentversion)?)\b"
            r"|\breg(?:\.exe)?\s+save\s+['\"]?(?:hklm|hkey_local_machine)\\(?:sam|system|security)\b"
            r"|\b(?:takeown|icacls)(?:\.exe)?\b[^\n;|&]*[a-z]:\\windows\\system32\b"
            r")",
        ),
    ),
    DangerousCommandRule(
        rule_id="system_power_control",
        category="系统关机/重启/注销",
        description="禁止远程执行关机、强制重启或注销主机",
        pattern=re.compile(
            r"(?i)(?:^|[\s;|&(])(?:"
            r"shutdown(?:\.exe)?\s+[^\n;|&]*(?:[/\-][srphl]\b|\bnow\b)"
            r"|stop-computer\b"
            r"|restart-computer\b"
            r"|logoff(?:\.exe)?(?:\s|$)"
            r")",
        ),
    ),
    DangerousCommandRule(
        rule_id="security_tamper",
        category="账户提权/防火墙与杀毒篡改",
        description="禁止远程创建管理员账户、关闭 Windows 防火墙或关闭 Defender 实时防护",
        pattern=re.compile(
            r"(?i)(?:"
            r"\bnet(?:\.exe)?\s+user\b[^\n;|&]*/add\b"
            r"|\bnet(?:\.exe)?\s+localgroup\s+administrators\b[^\n;|&]*/add\b"
            r"|\bnew-localuser\b"
            r"|\badd-localgroupmember\b[^\n;|&]*administrators\b"
            r"|\bset-mppreference\b[^\n;|&]*-disablerealtimemonitoring\s+\$?true\b"
            r"|\badd-mppreference\b[^\n;|&]*-exclusionpath\b"
            r"|\bnetsh(?:\.exe)?\s+advfirewall\b[^\n;|&]*\bstate\s+off\b"
            r"|\bset-netfirewallprofile\b[^\n;|&]*-enabled\s+(?:false|\$false)\b"
            r")",
        ),
    ),
    DangerousCommandRule(
        rule_id="remote_script_exec",
        category="远程无落地脚本执行与混淆载荷",
        description="禁止直接管道执行远程脚本 (irm/curl | iex/sh) 或运行 Base64 混淆 PowerShell 命令",
        pattern=re.compile(
            r"(?i)(?:"
            r"\b(?:irm|iwr|invoke-restmethod|invoke-webrequest|curl(?:\.exe)?|wget(?:\.exe)?)\b[^\n|]*\|\s*(?:iex|invoke-expression|sh|bash|powershell(?:\.exe)?|pwsh(?:\.exe)?)\b"
            r"|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n;|&]*\s-(?:e|en|enc|encodedcommand)\s+[A-Za-z0-9+/=]{16,}"
            r"|\bcertutil(?:\.exe)?\b[^\n;|&]*-urlcache\b"
            r"|\bbitsadmin(?:\.exe)?\b[^\n;|&]*/transfer\b"
            r")",
        ),
    ),
    DangerousCommandRule(
        rule_id="protected_process_kill",
        category="受保护进程强杀防护",
        description="禁止通过终端指令终止 NekoPilot 自身或 Windows 核心系统进程",
        pattern=re.compile(
            r"(?i)(?:"
            r"\b(?:taskkill|tskill)(?:\.exe)?\b[^\n;|&]*\b(?:nekopilot(?:\.exe)?|lsass(?:\.exe)?|csrss(?:\.exe)?|wininit(?:\.exe)?|smss(?:\.exe)?|winlogon(?:\.exe)?|services(?:\.exe)?)\b"
            r"|\b(?:stop-process|spps|kill)\b[^\n;|&]*\b(?:nekopilot|lsass|csrss|wininit|smss|winlogon|services)\b"
            r")",
        ),
    ),
)


def list_builtin_dangerous_rules() -> list[dict[str, str]]:
    """Return metadata for built-in high-risk command interception rules."""
    return [
        {
            "rule_id": r.rule_id,
            "category": r.category,
            "description": r.description,
        }
        for r in _BUILTIN_DANGEROUS_RULES
    ]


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

        # Check denied flags (exact match, =value, attached short flags like -cfoo=bar, or unambiguous --prefix)
        for arg in clean_args:
            lower_arg = arg.lower()
            opt_name = lower_arg.split("=", 1)[0]
            for denied in rule.denied_flags:
                d_low = denied.lower()
                is_attached_short = (
                    len(d_low) == 2
                    and d_low.startswith("-")
                    and not d_low.startswith("--")
                    and lower_arg.startswith(d_low)
                    and len(lower_arg) > 2
                )
                is_long_prefix = (
                    d_low.startswith("--")
                    and opt_name.startswith("--")
                    and len(opt_name) >= 3
                    and d_low.startswith(opt_name)
                )
                if lower_arg == d_low or lower_arg.startswith(d_low + "=") or is_attached_short or is_long_prefix:
                    raise SandboxViolationError(
                        "FLAG_BLOCKED",
                        f"Flag '{arg}' is explicitly blocked by command rule '{command_id}'.",
                    )

            # Check path-like args for sandbox escape & sensitive deny_globs
            self._validate_path_like_arg(arg, resolved_cwd)

        # P0-5: Enforce strict read-only guard for 'git branch' in git_readonly rules
        if (
            clean_args
            and clean_args[0] == "branch"
            and Path(rule.executable).stem.lower() == "git"
            and (command_id == "git_readonly" or "--edit-description" in rule.denied_flags)
        ):
            self._enforce_git_branch_readonly(clean_args[1:], command_id)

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

    @staticmethod
    def _enforce_git_branch_readonly(branch_args: list[str], command_id: str) -> None:
        """Prevent 'git branch' from deleting, renaming, editing, or creating branches in read-only mode."""
        _MUTATING_BRANCH_FLAGS = frozenset(
            {
                "-d",
                "-D",
                "-m",
                "-M",
                "-c",
                "-C",
                "-f",
                "-u",
                "--delete",
                "--move",
                "--copy",
                "--force",
                "--edit-description",
                "--set-upstream-to",
                "--unset-upstream",
                "--track",
                "--no-track",
                "--create-reflog",
                "--recurse-submodules",
            }
        )
        has_list_mode = False
        positionals: list[str] = []
        skip_next = False
        for tok in branch_args:
            if skip_next:
                skip_next = False
                continue
            low = tok.lower()
            opt_name = low.split("=", 1)[0]
            if tok == "--list" or tok == "-l":
                has_list_mode = True
                continue
            if tok in _MUTATING_BRANCH_FLAGS or opt_name in _MUTATING_BRANCH_FLAGS:
                raise SandboxViolationError(
                    "FLAG_BLOCKED",
                    f"Mutating git branch flag '{tok}' is blocked by read-only rule '{command_id}'.",
                )
            # Short combined flags like -Df, -dfoo, -mbar
            if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                for ch in tok[1:]:
                    if f"-{ch}" in _MUTATING_BRANCH_FLAGS:
                        raise SandboxViolationError(
                            "FLAG_BLOCKED",
                            f"Mutating git branch flag '{tok}' is blocked by read-only rule '{command_id}'.",
                        )
                if tok in ("-a", "-r", "-v", "-vv"):
                    continue
                continue
            if tok.startswith("--"):
                # Prefix check against mutating long flags
                for mf in _MUTATING_BRANCH_FLAGS:
                    if mf.startswith("--") and len(opt_name) >= 3 and mf.startswith(opt_name):
                        raise SandboxViolationError(
                            "FLAG_BLOCKED",
                            f"Mutating git branch flag '{tok}' is blocked by read-only rule '{command_id}'.",
                        )
                if opt_name in ("--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format") and "=" not in tok:
                    skip_next = True
                continue
            positionals.append(tok)

        if positionals and not has_list_mode:
            raise SandboxViolationError(
                "FLAG_BLOCKED",
                f"Positional 'git branch' arguments ({positionals}) can create/mutate branches; pass '--list' for read-only listing.",
            )

    def _validate_path_segment(
        self,
        val: str,
        raw_arg: str,
        resolved_cwd: Path,
        *,
        check_relative_sandbox: bool = False,
    ) -> None:
        if not val:
            return
        # Reject UNC / device paths anywhere
        if val.startswith("\\\\") or val.startswith("//"):
            raise SandboxViolationError(
                "UNC_ARG_BLOCKED", "UNC or Windows device paths are forbidden in arguments."
            )
        norm = val.replace("\\", "/")
        parts = [p for p in norm.split("/") if p]
        if ".." in parts or norm == ".." or "/../" in norm or norm.startswith("../") or norm.endswith("/.."):
            raise SandboxViolationError(
                "TRAVERSAL_ARG_BLOCKED",
                f"Parent traversal '..' in argument '{raw_arg}' is forbidden.",
            )
        # Reject Windows root-relative paths (\Windows\..., /Users/...) and drive-relative paths (C:foo)
        if val.startswith("\\") or val.startswith("/"):
            self._path_guard.resolve_and_validate(val, allow_root=True)
            return
        if _ABS_DRIVE_RE.match(val):
            self._path_guard.resolve_and_validate(val, allow_root=True)
            return
        # Drive-relative path like C:secret or attached flag path like -fC:\secret
        if len(val) >= 2 and val[0].isalpha() and val[1] == ":":
            raise SandboxViolationError(
                "PATH_OUTSIDE_SANDBOX",
                f"Drive-relative path '{raw_arg}' is forbidden in strict command arguments.",
            )
        if re.search(r"[A-Za-z]:[/\\]", val):
            m = re.search(r"[A-Za-z]:[/\\].*", val)
            if m:
                self._path_guard.resolve_and_validate(m.group(0), allow_root=True)
                return

        if check_relative_sandbox:
            # Handle git revspec path syntax (e.g. HEAD:.env) without false-positiving on --format=%H:%s
            if ":" in val:
                _, after_colon = val.split(":", 1)
                if after_colon and not val.startswith("%"):
                    self._validate_path_segment(
                        after_colon,
                        raw_arg,
                        resolved_cwd,
                        check_relative_sandbox=True,
                    )
                return
            candidate_str = str(resolved_cwd / val)
            # Validate via PathGuard to enforce deny_globs (.env, .git/config, *.key), .mcp_trash,
            # Windows reserved names, trailing dot/space, and symlink/junction escape checks.
            self._path_guard.resolve_and_validate(candidate_str, allow_root=True)

    def _validate_path_like_arg(self, arg: str, resolved_cwd: Path) -> None:
        is_flag = arg.startswith("-")
        self._validate_path_segment(arg, arg, resolved_cwd, check_relative_sandbox=not is_flag)
        if "=" in arg:
            _, val = arg.split("=", 1)
            looks_path = (
                bool(val)
                and (
                    val[0] in ("/", "\\", ".", "~")
                    or "/" in val
                    or "\\" in val
                    or (resolved_cwd / val).exists()
                    or (resolved_cwd / val).is_symlink()
                )
            )
            self._validate_path_segment(val, arg, resolved_cwd, check_relative_sandbox=looks_path)
        elif is_flag and not arg.startswith("--") and len(arg) > 2:
            # Attached short-flag value, e.g. -o\Windows\win.ini, -o\\server\share, -fC:secret, -f.env
            attached = arg[2:]
            looks_path = (
                attached[0] in ("/", "\\", ".", "~")
                or "/" in attached
                or "\\" in attached
                or (len(attached) >= 2 and attached[0].isalpha() and attached[1] == ":")
                or (resolved_cwd / attached).exists()
                or (resolved_cwd / attached).is_symlink()
            )
            self._validate_path_segment(attached, arg, resolved_cwd, check_relative_sandbox=looks_path)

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

    def check_dangerous_command(self, command_text: str) -> None:
        """Block high-risk / destructive commands (enabled by default even in Turbo Mode).

        Applies anti-obfuscation preprocessing (PowerShell backticks, CMD carets, Base64
        payload decoding) and dynamic NekoPilot PID-tree kill protection.
        """
        if not self._term_cfg.block_dangerous_commands:
            return
        text = (command_text or "").strip()
        if not text:
            return

        # Build candidate texts: original + de-obfuscated (strip PS ` and CMD ^ escapes + redundant quotes)
        deobf = re.sub(r"[`^]", "", text)
        deobf = re.sub(r'(["\'])(?=[A-Za-z0-9_./\\-])|(?<=[A-Za-z0-9_./\\-])(["\'])', "", deobf)
        candidates: list[str] = [text]
        if deobf != text:
            candidates.append(deobf)

        # Try decoding PowerShell -EncodedCommand / FromBase64String payloads so obfuscated commands are inspected
        import base64

        for b64_match in re.finditer(
            r"(?i)(?:-(?:e|en|enc|encodedcommand)\s+|frombase64string\(\s*['\"])([A-Za-z0-9+/=]{16,})",
            deobf,
        ):
            raw_b64 = b64_match.group(1)
            padded = raw_b64 + "=" * ((4 - len(raw_b64) % 4) % 4)
            try:
                decoded_bytes = base64.b64decode(padded, validate=False)
                for enc in ("utf-16-le", "utf-8"):
                    try:
                        decoded_str = decoded_bytes.decode(enc)
                        if decoded_str and any(ch.isalpha() for ch in decoded_str):
                            candidates.append(decoded_str)
                    except Exception:
                        pass
            except Exception:
                pass

        for cand in candidates:
            for rule in _BUILTIN_DANGEROUS_RULES:
                if rule.pattern.search(cand):
                    raise SandboxViolationError(
                        "DANGEROUS_COMMAND_BLOCKED",
                        f"已拦截高危指令 [{rule.category} / {rule.rule_id}]：{rule.description}。"
                        "如需放行，请先在桌面端「沙箱策略 → 终端命令」确认风险后关闭高危指令拦截。",
                    )

        # Dynamic protection: block taskkill / Stop-Process targeting NekoPilot's own PID tree
        if re.search(r"(?i)\b(?:taskkill|tskill|stop-process|spps|kill)\b", deobf):
            try:
                from nekopilot.modules.system import _collect_protected_nekopilot_pids

                protected_pids = _collect_protected_nekopilot_pids()
            except Exception:
                protected_pids = {os.getpid()}
            for pid_match in re.finditer(r"(?i)(?:/pid|-id|-pid)\s+(\d+)", deobf):
                target_pid = int(pid_match.group(1))
                if target_pid in protected_pids:
                    raise SandboxViolationError(
                        "DANGEROUS_COMMAND_BLOCKED",
                        f"已拦截高危指令 [受保护进程强杀防护 / protected_process_kill]："
                        f"禁止通过终端终止 NekoPilot 自身进程树 (PID={target_pid})。",
                    )

        for idx, raw_pat in enumerate(self._term_cfg.custom_blocked_patterns or []):
            pat_str = str(raw_pat or "").strip()
            if not pat_str:
                continue
            matched = False
            for cand in candidates:
                try:
                    if re.search(pat_str, cand, flags=re.IGNORECASE):
                        matched = True
                        break
                except re.error:
                    if pat_str.lower() in cand.lower():
                        matched = True
                        break
            if matched:
                raise SandboxViolationError(
                    "DANGEROUS_COMMAND_BLOCKED",
                    f"已拦截自定义高危规则 (#{idx + 1}: {pat_str}) 匹配的终端指令。",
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

        self.check_dangerous_command(command)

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

        from nekopilot.security.auth import scrub_internal_secrets_env

        env = scrub_internal_secrets_env(self._runtime.config.auth)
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
        self.check_dangerous_command(display_cmd)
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
