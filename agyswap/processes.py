"""Detect running agy processes that could write shared credentials."""

from __future__ import annotations

import os
from pathlib import Path

import psutil

from agyswap import paths


def _credential_flags(args: list[str]) -> dict[str, str]:
    values = {}
    for index, arg in enumerate(args):
        if arg == "--":
            break
        flag, separator, value = arg.partition("=")
        name = flag.replace("_", "-")
        if name in {"--gemini-dir", "--app-data-dir"}:
            if not separator and index + 1 < len(args):
                value = args[index + 1]
            values[name] = value
    return values


def _is_isolated(process: psutil.Process, shared_roots: set[Path]) -> bool:
    args = process.cmdline()[1:]
    if args in (["--version"], ["--help"], ["-h"], ["acp", "--help"]):
        return True  # These commands exit before opening the credential store.

    flags = _credential_flags(args)
    root = Path(flags.get("--gemini-dir", ""))
    if not root.is_absolute() or root.resolve() in shared_roots:
        return False

    app_dir = flags.get("--app-data-dir", paths.APP_DATA_DIR_NAME)
    token_dir = (root / app_dir).resolve()
    if any(token_dir in (shared, shared / paths.APP_DATA_DIR_NAME) for shared in shared_roots):
        return False

    # A separate directory alone can still use the shared OS keyring.
    file_only = process.environ().get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "")
    return file_only.lower() in {"1", "true"}


def shared_agy_pids() -> list[int]:
    """List same-user agy processes whose credentials may be shared."""
    names = {"agy", "agy.exe"}
    override = os.environ.get("AGY_EXE")
    if override:
        names.add(Path(override).name.lower())
    username = psutil.Process().username()
    windows = os.name == "nt"
    if windows:
        username = username.casefold()
    shared_roots = {paths.GEMINI_DIR.resolve(), (Path.home() / ".gemini").resolve()}

    pids = []
    psutil.process_iter.cache_clear()
    for process in psutil.process_iter(["name", "status"]):
        if (process.info["name"] or "").lower() not in names:
            continue
        if process.info["status"] == psutil.STATUS_ZOMBIE:
            continue
        try:
            owner = process.username()
            if (owner.casefold() if windows else owner) != username:
                continue
            if _is_isolated(process, shared_roots):
                continue
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, OSError, RuntimeError):
            # The process exists, and we could not confirm it is isolated.
            pass
        pids.append(process.pid)
    return sorted(pids)
