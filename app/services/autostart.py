"""Windows current-user auto-start registry helper (no admin privileges required)."""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import BASE_DIR

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_REG_NAME = "SteamBalanceRadar"


def get_autostart_command() -> str:
    """Build the command registered for Windows user login (--minimized)."""
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        return f'"{exe_path}" --minimized'

    bundled_exe = BASE_DIR / "Steam倒余额助手.exe"
    if bundled_exe.exists():
        return f'"{bundled_exe.resolve()}" --minimized'

    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.parent / "pythonw.exe"
    interpreter = pythonw if pythonw.exists() else python_exe
    script = (BASE_DIR / "desktop_app.py").resolve()
    return f'"{interpreter}" "{script}" --minimized'


def is_autostart_enabled() -> bool:
    """Check whether HKCU Run contains SteamBalanceRadar."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_REG_NAME)
            return bool(str(val).strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enabled: bool) -> dict[str, object]:
    """Enable or disable HKCU Windows login auto-start."""
    if sys.platform != "win32":
        return {"ok": False, "enabled": False, "message": "仅支持 Windows 系统开机自启"}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = get_autostart_command()
                winreg.SetValueEx(key, APP_REG_NAME, 0, winreg.REG_SZ, cmd)
                return {"ok": True, "enabled": True, "command": cmd}
            try:
                winreg.DeleteValue(key, APP_REG_NAME)
            except FileNotFoundError:
                pass
            return {"ok": True, "enabled": False, "command": ""}
    except OSError as exc:
        return {"ok": False, "enabled": is_autostart_enabled(), "message": f"设置开机启动失败: {exc}"}
