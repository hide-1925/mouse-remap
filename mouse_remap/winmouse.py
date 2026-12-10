"""エレコムのマウス（HUGE PLUS など）のボタンを横取りする（Windows）.

ロジクールのマウスは HID++ でボタンを横取りするが、エレコムのマウスにはその仕組みがない。
そこで、Windows に届くマウスの操作を次の 2 つで受け取る。

- 低レベルのマウスフック（WH_MOUSE_LL）: 操作を止めたり通したりできる。どのマウスからかは分からない
- Raw Input（WM_INPUT）: どのマウスからか分かる。止めることはできない

同じスレッドで両方を受け取ると、フックが呼ばれる時点で、その操作の Raw Input はもう届いている
（処理済みか、キューにある）。そこで、フックの中でキューの Raw Input を読み、同じボタンの同じ操作が
エレコムのマウスから来ていれば止めて、割り当てた動作をする。ほかのマウス（MX Master など）の操作や、
mouse-remap 自身が送った操作（SendInput、injected）はそのまま通す。

フックで止めた操作の移動量も Raw Input には届くので、ジェスチャー中はカーソルを止めたまま、
Raw Input の移動量（マウスのカウント）で向きを決める。
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

ELECOM_VID = 0x056E
MIDDLE, BACK, FORWARD, TILT_LEFT, TILT_RIGHT = 0x0052, 0x0053, 0x0056, 0x005B, 0x005D

WM_MOUSEMOVE = 0x0200
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
WM_MOUSEHWHEEL = 0x020E
LLMHF_INJECTED, LLMHF_LOWER_IL_INJECTED = 0x01, 0x02

# Raw Input のボタンの通知 → (ボタン, 押したか)
RAW_BUTTONS = {
    0x0010: (MIDDLE, True),
    0x0020: (MIDDLE, False),
    0x0040: (BACK, True),
    0x0080: (BACK, False),
    0x0100: (FORWARD, True),
    0x0200: (FORWARD, False),
}
RI_MOUSE_HWHEEL = 0x0800
MOUSE_MOVE_ABSOLUTE = 0x01
DOWN, UP, TILT = "down", "up", "tilt"
RAW_MAX_AGE = 0.5  # これより前に届いた Raw Input は、フックの操作と結びつけない
REHOOK_INTERVAL_MS = 30_000  # Windows が応答の遅いフックを外すことがあるので、ときどき付け直す


def _signed16(value: int) -> int:
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def vendor_id_from_path(path: str) -> Optional[int]:
    """デバイスのパスからベンダー ID を読む。

    USB: ...VID_056E&PID_011C...  Bluetooth: ..._VID&0002056e_PID&...  BLE: ..._VID&02056e_PID&...
    """
    m = re.search(r"VID[_&]([0-9A-Fa-f]+)", path)
    if not m or len(m.group(1)) < 4:
        return None
    return int(m.group(1)[-4:], 16)


def product_id_from_path(path: str) -> Optional[int]:
    m = re.search(r"PID[_&]([0-9A-Fa-f]{4})", path)
    return int(m.group(1), 16) if m else None


def hook_event(message: int, mouse_data: int) -> Optional[Tuple[int, str]]:
    """フックに届いた操作 → (ボタン, down / up / tilt)。横取りの対象でなければ None。"""
    if message in (WM_MBUTTONDOWN, WM_MBUTTONUP):
        return MIDDLE, DOWN if message == WM_MBUTTONDOWN else UP
    if message in (WM_XBUTTONDOWN, WM_XBUTTONUP):
        which = (mouse_data >> 16) & 0xFFFF
        cid = {1: BACK, 2: FORWARD}.get(which)
        if cid is None:
            return None
        return cid, DOWN if message == WM_XBUTTONDOWN else UP
    if message == WM_MOUSEHWHEEL:
        delta = _signed16(mouse_data >> 16)
        if delta == 0:
            return None
        return (TILT_RIGHT if delta > 0 else TILT_LEFT), TILT
    return None


class HookCore:
    """どのマウスからの操作かを Raw Input で見分けて、止めるかどうか決める（OS に依存しない部分）。

    post: 常駐のメインループへ送る関数（("elecom", "down", ボタン) などを渡す）
    is_target: Raw Input のデバイスのハンドル → 横取りするマウスか
    """

    def __init__(self, post: Callable[[tuple], None], is_target: Callable[[int], bool], clock=time.monotonic):
        self.post = post
        self.is_target = is_target
        self.clock = clock
        self.rules: Dict[int, Tuple[bool, bool]] = {}  # ボタン → (止めるか, ジェスチャーを使うか)
        self.observe = False  # monitor コマンド用: 止めずに、押したボタンを知らせるだけ
        self._pending: Dict[Tuple[int, str], Tuple[float, int]] = {}  # (ボタン, 操作) → (届いた時刻, デバイス)
        self._blocked: Dict[int, bool] = {}  # 押したときに止めたボタン → ジェスチャー中か
        self._observed: set = set()
        self.gesture: Optional[int] = None  # ジェスチャー中のボタン（この間はカーソルを止める）

    def set_rules(self, rules: Dict[int, Tuple[bool, bool]], observe: bool = False) -> None:
        self.rules = dict(rules)  # フックのスレッドからは、入れ替えたものだけを見る
        self.observe = observe

    def on_raw(self, handle: int, button_flags: int, button_data: int, dx: int, dy: int, absolute: bool = False) -> None:
        now = self.clock()
        for flag, (cid, down) in RAW_BUTTONS.items():
            if button_flags & flag:
                self._pending[(cid, DOWN if down else UP)] = (now, handle)
        if button_flags & RI_MOUSE_HWHEEL:
            delta = _signed16(button_data)
            if delta:
                self._pending[(TILT_RIGHT if delta > 0 else TILT_LEFT, TILT)] = (now, handle)
        if self.gesture is not None and (dx or dy) and not absolute and self.is_target(handle):
            self.post(("elecom", "move", dx, dy))

    def on_hook(self, message: int, mouse_data: int, flags: int) -> bool:
        """フックに届いた操作。止めるなら True。"""
        injected = bool(flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))
        if message == WM_MOUSEMOVE:
            return self.gesture is not None and not injected
        event = hook_event(message, mouse_data)
        if event is None:
            return False
        cid, kind = event
        raw = self._pending.pop((cid, kind), None)
        if injected:
            return False  # mouse-remap などが送った操作
        source = raw[1] if raw is not None and self.clock() - raw[0] <= RAW_MAX_AGE else None
        if kind == UP:
            if cid in self._blocked:  # 押したときに止めたボタンは、離したときも止める
                del self._blocked[cid]
                if self.gesture == cid:
                    self.gesture = None
                self.post(("elecom", UP, cid))
                return True
            if cid in self._observed:
                self._observed.discard(cid)
                self.post(("elecom", UP, cid))
            return False
        if source is None or not self.is_target(source):
            return False
        block, gestures = self.rules.get(cid, (False, False))
        if self.observe:
            if kind == DOWN:
                self._observed.add(cid)
            self.post(("elecom", kind, cid))
            return False
        if not block:
            return False
        if kind == DOWN:
            self._blocked[cid] = gestures
            if gestures and self.gesture is None:
                self.gesture = cid
        self.post(("elecom", kind, cid))
        return True


class ElecomHook:
    """Windows: 専用のスレッドで、Raw Input とマウスフックを受け取る。"""

    WM_INPUT = 0x00FF
    WM_INPUT_DEVICE_CHANGE = 0x00FE
    WM_TIMER = 0x0113
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002

    def __init__(self, post: Callable[[tuple], None], vendor_ids=(ELECOM_VID,), timeout: float = 5.0):
        self.vendor_ids = set(vendor_ids)
        self.core = HookCore(post, self._is_target)
        self.post = post
        self._paths: Dict[int, str] = {}
        self._error: Optional[BaseException] = None
        self._ready = threading.Event()
        self.hwnd = None
        self._hook = None
        self._thread = threading.Thread(target=self._run, name="elecom-hook", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise RuntimeError("マウスの操作を受け取る準備ができませんでした（時間切れ）")
        if self._error is not None:
            raise RuntimeError(f"マウスの操作を受け取れません: {self._error}")

    # --- 常駐のスレッドから呼ぶ ---------------------------------------------------

    def set_rules(self, rules: Dict[int, Tuple[bool, bool]], observe: bool = False) -> None:
        self.core.set_rules(rules, observe)

    def close(self) -> None:
        if self.hwnd:
            self._user32.PostMessageW(self.hwnd, self.WM_CLOSE, 0, 0)
        self._thread.join(2.0)

    def device_names(self) -> List[str]:
        return list_devices(self.vendor_ids, self._device_paths())

    # --- デバイス -----------------------------------------------------------------

    def _device_path(self, handle: int) -> str:
        path = self._paths.get(handle)
        if path is None:
            path = self._read_device_path(handle)
            self._paths[handle] = path
        return path

    def _is_target(self, handle: int) -> bool:
        if not handle:
            return False  # SendInput で送られた操作
        return vendor_id_from_path(self._device_path(handle)) in self.vendor_ids

    def _read_device_path(self, handle: int) -> str:
        ct, wt = self._ct, self._wt
        size = wt.UINT(0)
        RIDI_DEVICENAME = 0x20000007
        self._user32.GetRawInputDeviceInfoW(wt.HANDLE(handle), RIDI_DEVICENAME, None, ct.byref(size))
        if not size.value:
            return ""
        buf = ct.create_unicode_buffer(size.value + 1)
        if self._user32.GetRawInputDeviceInfoW(wt.HANDLE(handle), RIDI_DEVICENAME, buf, ct.byref(size)) in (0, 0xFFFFFFFF):
            return ""
        return buf.value

    def _device_paths(self) -> List[str]:
        ct, wt = self._ct, self._wt

        class RAWINPUTDEVICELIST(ct.Structure):
            _fields_ = [("hDevice", wt.HANDLE), ("dwType", wt.DWORD)]

        count = wt.UINT(0)
        self._user32.GetRawInputDeviceList(None, ct.byref(count), ct.sizeof(RAWINPUTDEVICELIST))
        if not count.value:
            return []
        items = (RAWINPUTDEVICELIST * count.value)()
        n = self._user32.GetRawInputDeviceList(items, ct.byref(count), ct.sizeof(RAWINPUTDEVICELIST))
        if n == 0xFFFFFFFF:
            return []
        return [self._read_device_path(items[i].hDevice or 0) for i in range(n) if items[i].dwType == 0]

    def _announce_devices(self) -> None:
        self._paths.clear()
        try:
            names = self.device_names()
        except Exception as e:  # 一覧が取れなくても、横取りには関係ない
            log.debug("エレコムのマウスの一覧を取れませんでした: %s", e)
            return
        self.post(("elecom", "devices", names))

    # --- 専用のスレッド -------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._create()
        except BaseException as e:  # noqa: BLE001 - 呼び出し元に伝える
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        self._announce_devices()
        ct, user32 = self._ct, self._user32
        msg = self._wt.MSG()
        try:
            while user32.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ct.byref(msg))
                user32.DispatchMessageW(ct.byref(msg))
        finally:
            self._unhook()

    def _create(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ct, self._wt = ctypes, wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._user32 = user32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
            ]

        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                        ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]

        class RAWINPUTHEADER(ctypes.Structure):
            _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                        ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]

        class RAWMOUSE(ctypes.Structure):
            _fields_ = [("usFlags", wintypes.USHORT), ("_pad", wintypes.USHORT),
                        ("usButtonFlags", wintypes.USHORT), ("usButtonData", wintypes.USHORT),
                        ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG), ("lLastY", wintypes.LONG),
                        ("ulExtraInformation", wintypes.ULONG)]

        class RAWINPUT(ctypes.Structure):
            _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE), ("_rest", ctypes.c_byte * 64)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        self._RAWINPUT, self._RAWINPUTHEADER = RAWINPUT, RAWINPUTHEADER
        H = wintypes.HANDLE
        sigs = {
            "RegisterClassExW": ([ctypes.POINTER(WNDCLASSEXW)], wintypes.ATOM),
            "CreateWindowExW": ([wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                 wintypes.HINSTANCE, wintypes.LPVOID], wintypes.HWND),
            "DefWindowProcW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
            "DestroyWindow": ([wintypes.HWND], wintypes.BOOL),
            "PostQuitMessage": ([ctypes.c_int], None),
            "PostMessageW": ([wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
            "GetMessageW": ([ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
            "PeekMessageW": ([ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT],
                             wintypes.BOOL),
            "TranslateMessage": ([ctypes.POINTER(wintypes.MSG)], wintypes.BOOL),
            "DispatchMessageW": ([ctypes.POINTER(wintypes.MSG)], LRESULT),
            "RegisterRawInputDevices": ([ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT], wintypes.BOOL),
            "GetRawInputData": ([H, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT), wintypes.UINT],
                                wintypes.UINT),
            "GetRawInputDeviceInfoW": ([H, wintypes.UINT, wintypes.LPVOID, ctypes.POINTER(wintypes.UINT)], wintypes.UINT),
            "GetRawInputDeviceList": ([wintypes.LPVOID, ctypes.POINTER(wintypes.UINT), wintypes.UINT], wintypes.UINT),
            "SetWindowsHookExW": ([ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD], H),
            "UnhookWindowsHookEx": ([H], wintypes.BOOL),
            "CallNextHookEx": ([H, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
            "SetTimer": ([wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID], ctypes.c_size_t),
        }
        for name, (args, res) in sigs.items():
            fn = getattr(user32, name)
            fn.argtypes, fn.restype = args, res
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        self._hinst = kernel32.GetModuleHandleW(None)

        def wndproc(hwnd, msg, wparam, lparam):
            try:
                if msg == self.WM_INPUT:
                    self._read_raw(lparam)
                elif msg == self.WM_INPUT_DEVICE_CHANGE:
                    self._announce_devices()
                elif msg == self.WM_TIMER:
                    self._rehook()
                elif msg == self.WM_CLOSE:
                    user32.DestroyWindow(hwnd)
                    return 0
                elif msg == self.WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
            except Exception as e:  # ウィンドウの処理で止まらないように
                log.debug("マウスの操作の処理でエラー: %s", e)
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def hookproc(code, wparam, lparam):
            block = False
            if code == 0:
                try:
                    info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if wparam != WM_MOUSEMOVE:
                        self._drain_raw()  # この操作の Raw Input が、まだキューにあれば先に読む
                    block = self.core.on_hook(wparam, info.mouseData, info.flags)
                except Exception as e:  # フックで止まるとマウスが動かなくなるので、必ず通す
                    log.debug("マウスフックでエラー: %s", e)
                    block = False
            if block:
                return 1
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        self._hookproc = HOOKPROC(hookproc)
        cls = "mouse-remap-elecom"
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._wndproc, hInstance=self._hinst,
                         lpszClassName=cls)
        if not user32.RegisterClassExW(ctypes.byref(wc)) and ctypes.get_last_error() != 1410:  # 登録済み
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd = user32.CreateWindowExW(0, cls, "mouse-remap elecom", 0, 0, 0, 0, 0, None, None, self._hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        RIDEV_INPUTSINK, RIDEV_DEVNOTIFY = 0x00000100, 0x00002000
        rid = RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, self.hwnd)  # マウス
        if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._install_hook()
        user32.SetTimer(self.hwnd, 1, REHOOK_INTERVAL_MS, None)

    def _install_hook(self) -> None:
        WH_MOUSE_LL = 14
        self._hook = self._user32.SetWindowsHookExW(WH_MOUSE_LL, self._hookproc, self._hinst, 0)
        if not self._hook:
            raise self._ct.WinError(self._ct.get_last_error())

    def _unhook(self) -> None:
        if self._hook:
            self._user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def _rehook(self) -> None:
        """フックを付け直す（処理が遅れたときに Windows が黙って外すことがあるため）。"""
        self._unhook()
        try:
            self._install_hook()
        except OSError as e:
            log.warning("マウスフックを付け直せませんでした: %s", e)

    def _read_raw(self, lparam) -> None:
        ct, wt = self._ct, self._wt
        raw = self._RAWINPUT()
        size = wt.UINT(ct.sizeof(raw))
        got = self._user32.GetRawInputData(wt.HANDLE(lparam), 0x10000003, ct.byref(raw), ct.byref(size),
                                           ct.sizeof(self._RAWINPUTHEADER))
        if got == 0xFFFFFFFF or raw.header.dwType != 0:  # RIM_TYPEMOUSE
            return
        m = raw.mouse
        self.core.on_raw(raw.header.hDevice or 0, m.usButtonFlags, m.usButtonData, m.lLastX, m.lLastY,
                         bool(m.usFlags & MOUSE_MOVE_ABSOLUTE))

    def _drain_raw(self) -> None:
        ct, user32 = self._ct, self._user32
        msg = self._wt.MSG()
        PM_REMOVE = 1
        while user32.PeekMessageW(ct.byref(msg), self.hwnd, self.WM_INPUT, self.WM_INPUT, PM_REMOVE):
            self._read_raw(msg.lParam)
            user32.DefWindowProcW(msg.hWnd, msg.message, msg.wParam, msg.lParam)


def list_devices(vendor_ids, paths: List[str]) -> List[str]:
    """Raw Input のマウスのうち、対象のメーカーのものの名前（製品名が分かればそれを使う）。"""
    pids = []
    for path in paths:
        vid = vendor_id_from_path(path)
        if vid in vendor_ids:
            pid = product_id_from_path(path)
            if (vid, pid) not in pids:
                pids.append((vid, pid))
    names = {}
    try:
        import hid

        for vid in {v for v, _ in pids}:
            for info in hid.enumerate(vid, 0):
                if info.get("product_string"):
                    names.setdefault((vid, info["product_id"]), info["product_string"].strip())
    except Exception:
        pass
    return [names.get((vid, pid)) or f"VID {vid:04X} PID {pid or 0:04X}" for vid, pid in pids]


def create_hook(post: Callable[[tuple], None]) -> Optional[ElecomHook]:
    """この OS で使える横取りの部品。Windows 以外や、準備できなかったときは None。"""
    if not sys.platform.startswith("win"):
        return None
    try:
        return ElecomHook(post)
    except Exception as e:
        log.warning("エレコムのマウスのボタンを横取りできません: %s", e)
        return None
