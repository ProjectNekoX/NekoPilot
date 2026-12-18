"""Strict filesystem sandbox guard preventing traversal, symlink, UNC, and ADS escapes."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

from nekopilot.config import AppConfig


class SandboxViolationError(PermissionError):
    """Raised whenever an operation violates sandbox boundaries."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[/\\]")


class PathGuard:
    """Validates and resolves all filesystem paths strictly inside allowed_roots."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._turbo = config.server.turbo_mode
        self._roots: dict[str, Path] = config.resolved_allowed_roots()
        self._deny_globs: list[str] = list(config.modules.filesystem.deny_globs)

    @property
    def roots(self) -> dict[str, Path]:
        return dict(self._roots)

    @property
    def turbo(self) -> bool:
        return self._turbo

    def validate_resolved_path(self, resolved: Path, *, allow_root: bool = True) -> tuple[str, Path]:
        """Re-validate an already-canonicalized OS handle path against sandbox roots & deny_globs."""
        canon = resolved.resolve(strict=False)
        if self._turbo:
            for alias, root_path in self._roots.items():
                if self._is_within(canon, root_path):
                    return alias, canon
            return "__turbo__", canon

        if not self._roots:
            raise SandboxViolationError("NO_SANDBOX_ROOTS", "No allowed_roots configured.")

        owner_alias: str | None = None
        for alias, root_path in self._roots.items():
            if self._is_within(canon, root_path):
                owner_alias = alias
                break

        if owner_alias is None:
            raise SandboxViolationError(
                "PATH_OUTSIDE_SANDBOX",
                "Opened file handle resolves outside configured allowed_roots.",
            )

        root_path = self._roots[owner_alias]
        if not allow_root and canon == root_path:
            raise SandboxViolationError(
                "ROOT_OPERATION_FORBIDDEN",
                "This destructive operation cannot target the sandbox root itself.",
            )

        self._check_deny_globs(owner_alias, root_path, canon)
        return owner_alias, canon

    def resolve_and_validate(self, raw_path: str, *, allow_root: bool = True) -> tuple[str, Path]:
        """Resolve a logical ('workspace/sub') or absolute path and enforce containment (bypassed in Turbo Mode).

        Returns (root_alias, resolved_path).
        """
        if not raw_path or not isinstance(raw_path, str):
            raise SandboxViolationError("INVALID_PATH", "Path must be a non-empty string.")

        if "\x00" in raw_path:
            raise SandboxViolationError("INVALID_PATH", "Null byte in path is forbidden.")

        cleaned = raw_path.strip()

        if self._turbo:
            posix_norm = cleaned.replace("\\", "/")
            first_seg = posix_norm.split("/", 1)[0]
            if first_seg in self._roots and not _DRIVE_PREFIX_RE.match(cleaned):
                rest = posix_norm[len(first_seg) :].lstrip("/")
                target = self._roots[first_seg] / rest if rest else self._roots[first_seg]
                return first_seg, target.resolve(strict=False)
            p = Path(cleaned).expanduser()
            if not p.is_absolute() and self._roots:
                default_alias = next(iter(self._roots.keys()))
                return default_alias, (self._roots[default_alias] / p).resolve(strict=False)
            return "__turbo__", p.resolve(strict=False)

        # Block UNC paths and Windows device namespace paths (\\server\share, \\.\, \\?\)
        if cleaned.startswith("\\\\") or cleaned.startswith("//"):
            raise SandboxViolationError(
                "UNC_OR_DEVICE_PATH_BLOCKED",
                "UNC network paths and Windows device paths are forbidden.",
            )

        # Block NTFS Alternate Data Streams (colon outside Windows drive prefix like C:\)
        check_ads = cleaned[2:] if _DRIVE_PREFIX_RE.match(cleaned) else cleaned
        if ":" in check_ads:
            raise SandboxViolationError(
                "ADS_PATH_BLOCKED",
                "Colon / NTFS Alternate Data Streams are forbidden in paths.",
            )

        # On Windows, NTFS silently strips trailing dots/spaces (e.g. 'secret.key.' -> 'secret.key')
        # and reserves DOS device names (CON, CONIN$, CONOUT$, NUL, PRN, AUX, COM1-9, LPT1-9). Reject in strict mode.
        _reserved_dos = frozenset(
            {
                "CON",
                "CONIN$",
                "CONOUT$",
                "PRN",
                "AUX",
                "NUL",
                *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10)),
            }
        )
        raw_parts = [seg for seg in cleaned.replace("\\", "/").split("/") if seg]
        for idx, seg in enumerate(raw_parts):
            if idx == 0 and _DRIVE_PREFIX_RE.match(seg + "\\"):
                continue
            if seg in (".", ".."):
                continue
            if seg.lower() == ".mcp_trash":
                raise SandboxViolationError(
                    "SENSITIVE_FILE_BLOCKED",
                    "Direct access to internal '.mcp_trash' metadata directory is forbidden.",
                )
            if os.name == "nt":
                if seg.endswith(".") or seg.endswith(" "):
                    raise SandboxViolationError(
                        "SENSITIVE_FILE_BLOCKED",
                        f"Path component '{seg}' with trailing dot or space is forbidden on Windows.",
                    )
                stem = seg.split(".", 1)[0].upper()
                if stem in _reserved_dos:
                    raise SandboxViolationError(
                        "UNC_OR_DEVICE_PATH_BLOCKED",
                        f"Reserved Windows device name '{seg}' is forbidden in paths.",
                    )

        if not self._roots:
            raise SandboxViolationError("NO_SANDBOX_ROOTS", "No allowed_roots configured.")

        candidate: Path
        matched_alias: str | None = None

        # Check if raw_path starts with a logical alias, e.g., "workspace" or "workspace/a/b"
        posix_norm = cleaned.replace("\\", "/")
        first_seg = posix_norm.split("/", 1)[0]
        if first_seg in self._roots and not _DRIVE_PREFIX_RE.match(cleaned):
            matched_alias = first_seg
            rest = posix_norm[len(first_seg) :].lstrip("/")
            candidate = self._roots[first_seg] / rest if rest else self._roots[first_seg]
        elif Path(cleaned).is_absolute():
            candidate = Path(cleaned)
        else:
            # Relative path defaults to the first configured root (typically "workspace")
            default_alias = next(iter(self._roots.keys()))
            matched_alias = default_alias
            candidate = self._roots[default_alias] / cleaned

        # Resolve symlinks/junctions strictly on every existing prefix + final path
        resolved = self._resolve_strict_no_escape(candidate)

        # Verify resolved path is inside one of the allowed roots
        owner_alias: str | None = None
        if matched_alias is not None:
            root_path = self._roots[matched_alias]
            if self._is_within(resolved, root_path):
                owner_alias = matched_alias
        else:
            for alias, root_path in self._roots.items():
                if self._is_within(resolved, root_path):
                    owner_alias = alias
                    break

        if owner_alias is None:
            raise SandboxViolationError(
                "PATH_OUTSIDE_SANDBOX",
                "Target path resolves outside configured allowed_roots.",
            )

        root_path = self._roots[owner_alias]
        if not allow_root and resolved == root_path:
            raise SandboxViolationError(
                "ROOT_OPERATION_FORBIDDEN",
                "This destructive operation cannot target the sandbox root itself.",
            )

        # Check deny_globs against relative POSIX path and basename
        self._check_deny_globs(owner_alias, root_path, resolved)
        return owner_alias, resolved

    def format_sandbox_path(self, alias: str, resolved: Path) -> str:
        if alias == "__turbo__" or alias not in self._roots:
            return str(resolved)
        root_path = self._roots[alias]
        if resolved == root_path:
            return alias
        try:
            rel = resolved.relative_to(root_path).as_posix()
            return f"{alias}/{rel}"
        except ValueError:
            return str(resolved)

    def _resolve_strict_no_escape(self, candidate: Path) -> Path:
        """Resolve realpath safely, checking existing ancestors for symlink/junction escapes."""
        # Walk up to find deepest existing ancestor and resolve it via realpath
        parts_to_append: list[str] = []
        current = candidate
        while not current.exists() and not current.is_symlink():
            parent = current.parent
            if parent == current:
                break
            parts_to_append.append(current.name)
            current = parent

        real_base = Path(os.path.realpath(current))
        reconstructed = real_base
        for part in reversed(parts_to_append):
            if part in ("", "."):
                continue
            if part == "..":
                reconstructed = reconstructed.parent
            else:
                reconstructed = reconstructed / part

        return reconstructed.resolve(strict=False)

    @staticmethod
    def _is_within(target: Path, root: Path) -> bool:
        try:
            target.relative_to(root)
            return True
        except ValueError:
            return False

    def _check_deny_globs(self, alias: str, root: Path, resolved: Path) -> None:
        if resolved == root:
            return
        rel_posix = resolved.relative_to(root).as_posix()
        rel_parts = [p.lower() for p in resolved.relative_to(root).parts]
        if ".mcp_trash" in rel_parts:
            raise SandboxViolationError(
                "SENSITIVE_FILE_BLOCKED",
                f"Access to '{alias}/{rel_posix}' is denied (internal trash directory).",
            )
        name = resolved.name
        for pattern in self._deny_globs:
            # Support both full relative path matching and basename matching
            norm_pat = pattern.replace("\\", "/")
            if (
                fnmatch.fnmatch(rel_posix, norm_pat)
                or fnmatch.fnmatch(f"/{rel_posix}", norm_pat)
                or fnmatch.fnmatch(name, norm_pat)
                or (norm_pat.startswith("**/") and fnmatch.fnmatch(rel_posix, norm_pat[3:]))
            ):
                raise SandboxViolationError(
                    "SENSITIVE_FILE_BLOCKED",
                    f"Access to '{alias}/{rel_posix}' is denied by sandbox deny_globs.",
                )
