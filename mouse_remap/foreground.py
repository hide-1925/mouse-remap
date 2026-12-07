"""いま前面にあるアプリの名前を調べる（アプリごとの設定用）.

- Windows: 実行ファイル名（例: EXCEL.EXE、chrome.exe）
- Mac: アプリ名（例: Microsoft Excel、Google Chrome）
- Linux(X11): プロセス名（できる範囲で）
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Callable, List, Optional, Tuple

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"


# --- Windows -------------------------------------------------------------------

_win = None


def _win32():
    """必要な Win32 API を ctypes で用意する（初回だけ）。"""
    global _win
    if _win is not None:
        return _win
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc, wintypes.LPARAM]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _win = (ctypes, wintypes, user32, kernel32, enum_proc)
    return _win


def _win_process(hwnd) -> Optional[Tuple[str, int]]:
    """ウィンドウのプロセスの (実行ファイル名, プロセス ID)。"""
    ctypes, wintypes, user32, kernel32, _ = _win32()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return os.path.basename(buf.value), int(pid.value)
    finally:
        kernel32.CloseHandle(handle)


def _win_process_name(hwnd) -> Optional[str]:
    info = _win_process(hwnd)
    return info[0] if info else None


# 前回調べたウィンドウとその結果 (hwnd, プロセス ID, (名前, プロセス ID))。
# ボタンを押すたびと 0.3 秒ごとに調べるので、同じウィンドウならプロセスを開き直さない
# （セキュリティソフトが入った PC では、ほかのプロセスを開くのに時間がかかることがあるため）。
_last_foreground: Optional[Tuple[int, int, Tuple[str, int]]] = None


def _windows_foreground_info() -> Optional[Tuple[str, int]]:
    global _last_foreground
    ctypes, wintypes, user32, kernel32, enum_proc = _win32()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    cached = _last_foreground
    if cached is not None and cached[0] == hwnd and cached[1] == pid.value:
        return cached[2]
    info = _windows_foreground_lookup(hwnd)
    if info and info[0].lower() != "applicationframehost.exe":
        _last_foreground = (hwnd, pid.value, info)
    return info


def _windows_foreground_lookup(hwnd) -> Optional[Tuple[str, int]]:
    ctypes, wintypes, user32, kernel32, enum_proc = _win32()
    info = _win_process(hwnd)
    if info and info[0].lower() == "applicationframehost.exe":
        # ストアアプリ（電卓など）は枠のプロセスの中に本体のウィンドウがある
        found: List[Tuple[str, int]] = []

        def callback(child, _):
            child_info = _win_process(child)
            if child_info and child_info[0].lower() != "applicationframehost.exe":
                found.append(child_info)
                return False
            return True

        user32.EnumChildWindows(hwnd, enum_proc(callback), 0)
        if found:
            return found[0]
    return info


def _windows_foreground() -> Optional[str]:
    info = _windows_foreground_info()
    return info[0] if info else None


def _windows_running_apps() -> List[str]:
    ctypes, wintypes, user32, kernel32, enum_proc = _win32()
    names = set()

    def callback(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            ex_style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            if not ex_style & 0x00000080:  # WS_EX_TOOLWINDOW
                name = _win_process_name(hwnd)
                if name:
                    names.add(name)
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return sorted(names, key=str.lower)


# --- macOS ---------------------------------------------------------------------


def _mac_windows():
    import Quartz  # pynput が依存している pyobjc に含まれる

    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    return Quartz, Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []


def _mac_foreground_info() -> Optional[Tuple[str, int]]:
    Quartz, windows = _mac_windows()
    for w in windows:  # 手前のウィンドウから順に並んでいる
        if w.get(Quartz.kCGWindowLayer, 1) == 0:
            name = w.get(Quartz.kCGWindowOwnerName)
            if name:
                return str(name), int(w.get(Quartz.kCGWindowOwnerPID, 0))
    return None


def _mac_workspace_info() -> Optional[Tuple[str, int]]:
    """OS が「いま使っているアプリ」としているもの（NSWorkspace）。

    Cocoa のイベントループが動いているプロセス（設定画面）でだけ正確なので、設定画面から使う。
    名前は常駐側と同じになるよう、ウィンドウの一覧の名前を優先する。
    """
    from AppKit import NSWorkspace  # pynput が依存している pyobjc に含まれる

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    pid = int(app.processIdentifier())
    Quartz, windows = _mac_windows()
    for w in windows:
        if w.get(Quartz.kCGWindowLayer, 1) == 0 and int(w.get(Quartz.kCGWindowOwnerPID, 0)) == pid:
            name = w.get(Quartz.kCGWindowOwnerName)
            if name:
                return str(name), pid
    name = app.localizedName()
    return (str(name), pid) if name else None


def _mac_foreground() -> Optional[str]:
    info = _mac_foreground_info()
    return info[0] if info else None


def _mac_running_apps() -> List[str]:
    Quartz, windows = _mac_windows()
    names = {str(w.get(Quartz.kCGWindowOwnerName)) for w in windows if w.get(Quartz.kCGWindowLayer, 1) == 0}
    names.discard("None")
    return sorted(names, key=str.lower)


# --- Linux (X11) ---------------------------------------------------------------

_x11 = None
_x11_lock = threading.Lock()


def _linux_foreground_info() -> Optional[Tuple[str, int]]:
    global _x11
    with _x11_lock:
        if _x11 is None:
            from Xlib import X, display

            d = display.Display()
            _x11 = (X, d, d.intern_atom("_NET_ACTIVE_WINDOW"), d.intern_atom("_NET_WM_PID"))
        X, d, active_atom, pid_atom = _x11
        prop = d.screen().root.get_full_property(active_atom, X.AnyPropertyType)
        if not prop or not prop.value or not prop.value[0]:
            return None
        win = d.create_resource_object("window", prop.value[0])
        pid_prop = win.get_full_property(pid_atom, X.AnyPropertyType)
        if not pid_prop or not pid_prop.value:
            return None
        pid = int(pid_prop.value[0])
        with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
            name = f.read().strip()
        return (name, pid) if name else None


def _linux_foreground() -> Optional[str]:
    info = _linux_foreground_info()
    return info[0] if info else None


# --- 共通 -----------------------------------------------------------------------


def get_foreground_app() -> Optional[str]:
    """前面のアプリ名。わからないときは None。"""
    try:
        if IS_WINDOWS:
            return _windows_foreground()
        if IS_MAC:
            return _mac_foreground()
        return _linux_foreground()
    except Exception as e:  # 取れなくても割り当て自体は共通の設定で動く
        log.debug("前面のアプリを取得できませんでした: %s", e)
        return None


def get_foreground_info(event_loop: bool = False) -> Optional[Tuple[str, int]]:
    """前面のアプリの (名前, プロセス ID)。設定画面が自分のウィンドウを見分けるのに使う。

    event_loop: GUI のイベントループの中から呼ぶとき True（Mac では OS の「使用中のアプリ」を直接使える）。
    """
    try:
        if IS_WINDOWS:
            return _windows_foreground_info()
        if IS_MAC:
            if event_loop:
                try:
                    info = _mac_workspace_info()
                    if info:
                        return info
                except Exception as e:
                    log.debug("NSWorkspace から取得できませんでした: %s", e)
            return _mac_foreground_info()
        return _linux_foreground_info()
    except Exception as e:
        log.debug("前面のアプリを取得できませんでした: %s", e)
        return None


class ActiveAppTracker:
    """設定画面を開いている間、前面になったアプリを覚えておく（「アプリを追加」の候補用）。

    自分（設定画面）のウィンドウはプロセス ID で見分け、その名前（pythonw.exe や Python など）は候補から外す。
    """

    def __init__(self, provider: Optional[Callable[[], Optional[Tuple[str, int]]]] = None, own_pid: Optional[int] = None):
        self.provider = provider or (lambda: get_foreground_info(event_loop=True))
        self.own_pid = os.getpid() if own_pid is None else own_pid
        self.own_names: set = set()
        self.history: List[str] = []  # 新しい順
        self._last: Optional[str] = None

    def poll(self) -> Optional[str]:
        """前面のアプリを確かめる。ほかのアプリに切り替わった直後なら、その名前を返す。"""
        info = self.provider()
        if not info:
            return None
        name, pid = info
        if pid == self.own_pid:
            self.own_names.add(name.lower())
            self._last = None
            return None
        if name in self.history:
            self.history.remove(name)
        self.history.insert(0, name)
        if name == self._last:
            return None
        self._last = name
        return name


def list_running_apps() -> List[str]:
    """ウィンドウを開いているアプリの名前の一覧（設定画面の「アプリを追加」用）。"""
    try:
        if IS_WINDOWS:
            return _windows_running_apps()
        if IS_MAC:
            return _mac_running_apps()
    except Exception as e:
        log.debug("アプリの一覧を取得できませんでした: %s", e)
    return []


class AppWatcher:
    """前面のアプリが変わったら on_change(名前) を呼ぶ（別スレッドで定期的に確認）。"""

    def __init__(
        self,
        provider: Callable[[], Optional[str]],
        on_change: Callable[[str], None],
        interval: float = 0.3,
    ):
        self.provider = provider
        self.on_change = on_change
        self.interval = interval
        self._stop = threading.Event()
        self._last: Optional[str] = None

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            name = self.provider()
            if name and name != self._last:
                self._last = name
                self.on_change(name)
