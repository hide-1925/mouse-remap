"""常駐プロセスの開始・停止と、ログイン時の自動起動."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

from .config import APP_NAME, config_dir

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
ROOT_DIR = Path(__file__).resolve().parent.parent
RUN_LAUNCHER = ROOT_DIR / "mouse_remap_run.pyw"
LAUNCH_AGENT_LABEL = "local.mouse-remap"


def lock_path() -> Path:
    return config_dir() / "mouse-remap.lock"


def stop_request_path() -> Path:
    return config_dir() / "stop.request"


class SingleInstance:
    """同時に 2 つ動かさないためのロック。"""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or lock_path()
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+")
        try:
            if IS_WINDOWS:
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if IS_WINDOWS:
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._fh.close()
        self._fh = None


def is_running() -> bool:
    lock = SingleInstance()
    if lock.acquire():
        lock.release()
        return False
    return True


def run_command(windowless: bool = True) -> List[str]:
    """常駐（run）を起動するコマンド。"""
    if getattr(sys, "frozen", False):  # PyInstaller で作った実行ファイル
        return [sys.executable, "run"]
    python = Path(sys.executable)
    if IS_WINDOWS and windowless:
        pythonw = python.with_name("pythonw.exe")
        if pythonw.exists():
            python = pythonw
    if RUN_LAUNCHER.exists():
        return [str(python), str(RUN_LAUNCHER)]
    return [str(python), "-m", "mouse_remap", "run"]


def start_background() -> None:
    cmd = run_command()
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(ROOT_DIR)}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def request_stop(wait: float = 6.0) -> bool:
    """動いている常駐プロセスに終了を頼む。終了を確認できたら True。"""
    path = stop_request_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(time.time()), "utf-8")
    deadline = time.time() + wait
    while time.time() < deadline:
        if not is_running():
            return True
        time.sleep(0.2)
    return False


def consume_stop_request() -> bool:
    path = stop_request_path()
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
        return True
    return False


def clear_stale_stop_request() -> None:
    try:
        stop_request_path().unlink()
    except OSError:
        pass


# --- ログイン時の自動起動 ---------------------------------------------------------


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _windows_run_key(write: bool = False):
    import winreg

    if write:  # キーがない環境もあるので、なければ作る
        return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_ALL_ACCESS)
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ)


def _quote(cmd: List[str]) -> str:
    return " ".join(f'"{c}"' if " " in c or not c else c for c in cmd)


def _mac_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def _linux_desktop_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "autostart" / f"{APP_NAME}.desktop"


def autostart_enabled() -> bool:
    if IS_WINDOWS:
        import winreg

        try:
            with _windows_run_key() as key:
                winreg.QueryValueEx(key, APP_NAME)
            return True
        except OSError:
            return False
    if IS_MAC:
        return _mac_plist_path().exists()
    return _linux_desktop_path().exists()


def set_autostart(enabled: bool) -> None:
    cmd = run_command()
    if IS_WINDOWS:
        import winreg

        with _windows_run_key(write=True) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, _quote(cmd))
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except OSError:
                    pass
        return
    if IS_MAC:
        import plistlib

        path = _mac_plist_path()
        if enabled:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as f:
                plistlib.dump(
                    {
                        "Label": LAUNCH_AGENT_LABEL,
                        "ProgramArguments": cmd,
                        "WorkingDirectory": str(ROOT_DIR),
                        "RunAtLoad": True,
                        "KeepAlive": False,
                    },
                    f,
                )
        elif path.exists():
            path.unlink()
        return
    path = _linux_desktop_path()
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nExec={_quote(cmd)}\nPath={ROOT_DIR}\n"
            "X-GNOME-Autostart-enabled=true\n",
            "utf-8",
        )
    elif path.exists():
        path.unlink()
