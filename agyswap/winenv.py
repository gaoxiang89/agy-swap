"""Windows file-only token storage: detect and configure the user environment.

On Windows, plain ``agy`` keeps its token in Credential Manager, which an SSH
session cannot read.  Two user-level variables make desktop and SSH share one
token file:

* ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`` -- read by agy.
* ``AGYSWAP_DISABLE_KEYRING=1``          -- read by agy-swap.

They only reach processes started *after* they are set, so the status is
three-valued: ``ok`` (this process has it), ``pending`` (registry has it, this
process does not: restart the terminal or the app), ``missing``.
"""

from __future__ import annotations

import os
from typing import Optional

from agyswap import credentials

IS_WINDOWS = os.name == "nt"

REQUIRED_VARS = {
    "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
    "AGYSWAP_DISABLE_KEYRING": "1",
}

_TRUTHY = {"1", "true", "yes", "on"}


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in _TRUTHY


def read_user_env(name: str) -> Optional[str]:  # pragma: no cover - Windows only
    """Value of a user-level environment variable from the registry."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def set_user_env(name: str, value: str) -> None:  # pragma: no cover - Windows only
    """Persist a user-level variable and tell Explorer to pick it up."""
    import ctypes
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None
        )
    except Exception:
        pass


def env_status() -> dict[str, str]:
    """``ok`` / ``pending`` / ``missing`` for each required variable."""
    status: dict[str, str] = {}
    for name in REQUIRED_VARS:
        if _truthy(os.environ.get(name)):
            status[name] = "ok"
        elif _truthy(read_user_env(name)):
            status[name] = "pending"
        else:
            status[name] = "missing"
    return status


def wincred_has_token() -> bool:
    """True when Credential Manager holds an agy token (never reads it aloud)."""
    return credentials._windows_keyring_read() is not None


def needs_setup() -> bool:
    """Windows with at least one variable neither active nor configured."""
    if not IS_WINDOWS:
        return False
    return any(state == "missing" for state in env_status().values())


def apply(names: Optional[list[str]] = None) -> list[str]:
    """Set the missing variables for the current user.  Returns those written."""
    written = []
    for name in names if names is not None else list(REQUIRED_VARS):
        if env_status().get(name) != "missing":
            continue
        set_user_env(name, REQUIRED_VARS[name])
        written.append(name)
    return written
