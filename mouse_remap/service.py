"""常駐プロセスの開始・停止と、ログイン時の自動起動."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .config import APP_NAME, config_dir

log = logging.getLogger(__name__)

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
        exe = Path(sys.executable)
        gui = exe.with_name("mouse-remap-gui.exe")
        if IS_WINDOWS and windowless and exe.name.lower() == "mouse-remap.exe" and gui.exists():
            exe = gui  # コンソール版から登録しても、ログイン時に黒い画面を出さない
        return [str(exe), "run"]
    python = Path(sys.executable)
    if IS_WINDOWS and windowless:
        pythonw = python.with_name("pythonw.exe")
        if pythonw.exists():
            python = pythonw
    if RUN_LAUNCHER.exists():
        return [str(python), str(RUN_LAUNCHER)]
    return [str(python), "-m", "mouse_remap", "run"]


def code_stamp() -> str:
    """このコピーの中身の目印。ファイルを上書きして更新したときも、前の常駐と見分けられるようにする。"""
    h = hashlib.sha1()
    if getattr(sys, "frozen", False):
        exe = Path(run_command()[0])
        try:
            st = exe.stat()
            h.update(f"{exe.name}:{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            pass
    else:
        for f in sorted((ROOT_DIR / "mouse_remap").glob("*.py")):
            try:
                h.update(f.name.encode() + b"\0" + f.read_bytes())
            except OSError:
                pass
    return h.hexdigest()[:12]


def identity() -> Dict[str, Any]:
    """常駐が状態ファイルに書く「どのコピーが動いているか」。設定画面が自分と比べる。"""
    return {"version": __version__, "command": _quote(run_command()), "stamp": code_stamp(), "pid": os.getpid()}


def status_path() -> Path:
    return config_dir() / "status.json"


def read_status() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(status_path().read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def running_mismatch(status: Optional[Dict[str, Any]], mine: Dict[str, Any]) -> Optional[str]:
    """動いている常駐が、この設定画面とは別のコピー（別のフォルダーや更新前）なら、その説明。"""
    if status is None:
        return None
    proc = status.get("process")
    if not isinstance(proc, dict) or not proc.get("command"):
        return "前のバージョンの mouse-remap が常駐しています"
    if proc.get("command") != mine.get("command"):
        return f"別の場所の mouse-remap が常駐しています（{proc.get('command')}）"
    if proc.get("stamp") != mine.get("stamp"):
        old = proc.get("version")
        if old and old != mine.get("version"):
            return f"更新する前の mouse-remap（ver {old}）が常駐したままです"
        return "更新する前の mouse-remap が常駐したままです"
    return None


def keep_responsive() -> None:
    """常駐の反応が遅れないようにする（Windows）。

    画面のないプロセスは、Windows 11 の省電力（EcoQoS / 効率モード）で遅く動かされることがあるので、
    それを断り、優先度を「通常以上」にする。マウスの操作をすぐ処理するため。
    """
    if not IS_WINDOWS:
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    process = kernel32.GetCurrentProcess()
    if not kernel32.SetPriorityClass(process, 0x00008000):  # ABOVE_NORMAL_PRIORITY_CLASS
        log.debug("優先度を変えられませんでした: %s", ctypes.get_last_error())

    class PowerThrottlingState(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    try:
        set_info = kernel32.SetProcessInformation
    except AttributeError:  # Windows 7 など
        return
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    # ControlMask に入れて StateMask を 0 にすると「省電力で遅くしないで」の意味になる
    # 0x1: 実行速度（EcoQoS）、0x4: タイマーの精度（Windows 11 から）
    for mask in (0x1 | 0x4, 0x1):
        state = PowerThrottlingState(1, mask, 0)
        if set_info(process, 4, ctypes.byref(state), ctypes.sizeof(state)):  # 4 = ProcessPowerThrottling
            return
    log.debug("省電力の設定を変えられませんでした: %s", ctypes.get_last_error())


BACKGROUND_ENV = "MOUSE_REMAP_BACKGROUND"


def log_path() -> Path:
    return config_dir() / "mouse-remap.log"


def start_log_path() -> Path:
    """常駐が、ログを書き始める前に止まったときのエラーの置き場所。"""
    return config_dir() / "mouse-remap-start.log"


def start_background() -> None:
    cmd = run_command()
    config_dir().mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **{BACKGROUND_ENV: "1"})
    kwargs: Dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": str(ROOT_DIR), "env": env}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        out = open(start_log_path(), "w", encoding="utf-8")
    except OSError:  # 書けなくても起動はする
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
        return
    with out:
        subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, **kwargs)


def _tail(path: Path, lines: int) -> List[str]:
    try:
        text = path.read_text("utf-8", errors="replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()][-lines:]


def start_failure_details() -> str:
    """常駐を起動できなかったときに、原因として見せる文（起動直後のエラーか、ログの最後）。"""
    early = _tail(start_log_path(), 12)
    if early:
        return "\n".join(early)
    return "\n".join(_tail(log_path(), 8))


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


def restart_background() -> bool:
    """動いている常駐（古いものでも）を止めて、このコピーで起動し直す。止められなければ False。"""
    if is_running() and not request_stop():
        return False
    start_background()
    return True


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
# タスクマネージャーや「設定 > アプリ > スタートアップ」でオフにすると、ここに印が付く
_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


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


def autostart_command() -> Optional[str]:
    """登録されている自動起動のコマンド（なければ None）。"""
    if IS_WINDOWS:
        import winreg

        try:
            with _windows_run_key() as key:
                return str(winreg.QueryValueEx(key, APP_NAME)[0])
        except OSError:
            return None
    if IS_MAC:
        import plistlib

        try:
            with open(_mac_plist_path(), "rb") as f:
                return _quote([str(a) for a in plistlib.load(f).get("ProgramArguments", [])])
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None
    try:
        for line in _linux_desktop_path().read_text("utf-8").splitlines():
            if line.startswith("Exec="):
                return line[len("Exec=") :]
    except OSError:
        return None
    return ""


def autostart_blocked() -> bool:
    """登録はあるのに、Windows のスタートアップの設定でオフにされているか。"""
    if not IS_WINDOWS:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED_KEY, 0, winreg.KEY_READ) as key:
            data = winreg.QueryValueEx(key, APP_NAME)[0]
    except OSError:
        return False
    return bool(isinstance(data, bytes) and data and data[0] & 0x01)  # 02 = オン、03 = オフ


def _clear_blocked() -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_NAME)  # 印がなければ Windows はオンとして扱う
    except OSError:
        pass


def autostart_enabled() -> bool:
    """ログイン時に自動で起動するか（Windows でスタートアップをオフにされている場合は False）。"""
    return autostart_command() is not None and not autostart_blocked()


def autostart_is_this_copy() -> bool:
    return autostart_command() == _quote(run_command())


def sync_autostart() -> bool:
    """自動起動が登録されていて、別の場所（前に使っていたフォルダーなど）を指していれば、このコピーに直す。

    直したら True。設定画面を開いたときに呼ぶ（開いたコピーを使っているはずなので）。
    """
    registered = autostart_command()
    if registered is None or registered == _quote(run_command()):
        return False
    blocked = autostart_blocked()
    set_autostart(True)
    if blocked and IS_WINDOWS:  # オフにしてあったなら、オフのままにする
        _set_blocked_marker()
    return True


def _set_blocked_marker() -> None:
    import winreg

    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_BINARY, b"\x03" + b"\x00" * 11)
    except OSError:
        pass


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
        _clear_blocked()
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
