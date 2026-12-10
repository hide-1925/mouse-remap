"""エレコムのマウスから Windows に何が届くかを調べる（Fn ボタンなどの調査用）.

HUGE PLUS の Fn1〜Fn3 は、ふつうのマウスのボタンとしては Windows に届かないことがある。
エレコムのマウスから届くものを、次の 3 種類すべてについて記録する。

- マウスとして届く操作（ボタン・ホイール・チルト）
- キーボードとして届く操作（マウスアシスタントや本体の設定で、ボタンにキーを割り当てたとき）
- そのほかの HID の報告（メーカー独自の形式など。生のバイト列のまま）

ほかのキーボードで打った文字は記録しない（エレコムの機器から来たものだけ）。
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from .winmouse import ELECOM_VID, product_id_from_path, vendor_id_from_path

MOUSE_FLAGS = {
    0x0001: "左 押した", 0x0002: "左 離した", 0x0004: "右 押した", 0x0008: "右 離した",
    0x0010: "ホイールボタン 押した", 0x0020: "ホイールボタン 離した",
    0x0040: "ボタン4（戻る）押した", 0x0080: "ボタン4（戻る）離した",
    0x0100: "ボタン5（進む）押した", 0x0200: "ボタン5（進む）離した",
}
RI_MOUSE_WHEEL, RI_MOUSE_HWHEEL = 0x0400, 0x0800
TYPES = {0: "マウス", 1: "キーボード", 2: "HID"}


def describe_mouse(flags: int, data: int) -> List[str]:
    parts = [text for bit, text in MOUSE_FLAGS.items() if flags & bit]
    delta = data - 0x10000 if data & 0x8000 else data
    if flags & RI_MOUSE_WHEEL:
        parts.append(f"ホイール {delta:+d}")
    if flags & RI_MOUSE_HWHEEL:
        parts.append(f"チルト（横ホイール） {delta:+d}")
    return parts


def describe_key(vkey: int, make: int, flags: int) -> str:
    up = "離した" if flags & 0x01 else "押した"
    e0 = " E0" if flags & 0x02 else ""
    return f"キー vk=0x{vkey:02X}（{_vk_name(vkey)}） scan=0x{make:02X}{e0} {up}"


def _vk_name(vk: int) -> str:
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    return {
        0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt", 0x5B: "Win", 0x5C: "Win", 0x0D: "Enter", 0x1B: "Esc",
        0x09: "Tab", 0x20: "Space", 0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0xA0: "Shift", 0xA1: "Shift",
        0xA2: "Ctrl", 0xA3: "Ctrl", 0xA4: "Alt", 0xA5: "Alt", 0xAD: "ミュート", 0xAE: "音量−", 0xAF: "音量＋",
        0xB0: "次の曲", 0xB1: "前の曲", 0xB3: "再生/停止", 0xA6: "ブラウザ戻る", 0xA7: "ブラウザ進む",
    }.get(vk, "?")


def run_probe(seconds: float, emit: Callable[[str], None], stop: Optional[threading.Event] = None,
              vendor_ids=(ELECOM_VID,)) -> None:
    """seconds 秒のあいだ、エレコムの機器から届いたものを emit に 1 行ずつ渡す（Windows のみ）。"""
    if not sys.platform.startswith("win"):
        emit("この調査は Windows でだけ使えます。")
        return
    _Probe(set(vendor_ids), emit).run(seconds, stop or threading.Event())


class _Probe:
    def __init__(self, vendor_ids, emit):
        self.vendor_ids = vendor_ids
        self.emit = emit
        self.devices: Dict[int, Tuple[int, str, str]] = {}  # ハンドル → (種類, 短い名前, パス)
        self.others = 0
        self.t0 = time.perf_counter()

    def run(self, seconds: float, stop: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes as w

        self.ct, self.w = ctypes, w
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32 = user32
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                        ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]

        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [("usUsagePage", w.USHORT), ("usUsage", w.USHORT), ("dwFlags", w.DWORD), ("hwndTarget", w.HWND)]

        class RAWINPUTDEVICELIST(ctypes.Structure):
            _fields_ = [("hDevice", w.HANDLE), ("dwType", w.DWORD)]

        class RID_DEVICE_INFO(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("dwType", w.DWORD), ("d", w.DWORD * 6)]

        sigs = {
            "RegisterClassExW": ([ctypes.POINTER(WNDCLASSEXW)], w.ATOM),
            "CreateWindowExW": ([w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID], w.HWND),
            "DefWindowProcW": ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], LRESULT),
            "DestroyWindow": ([w.HWND], w.BOOL),
            "PeekMessageW": ([ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT], w.BOOL),
            "TranslateMessage": ([ctypes.POINTER(w.MSG)], w.BOOL),
            "DispatchMessageW": ([ctypes.POINTER(w.MSG)], LRESULT),
            "MsgWaitForMultipleObjects": ([w.DWORD, w.LPVOID, w.BOOL, w.DWORD, w.DWORD], w.DWORD),
            "RegisterRawInputDevices": ([ctypes.POINTER(RAWINPUTDEVICE), w.UINT, w.UINT], w.BOOL),
            "GetRawInputData": ([w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT), w.UINT], w.UINT),
            "GetRawInputDeviceInfoW": ([w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT)], w.UINT),
            "GetRawInputDeviceList": ([w.LPVOID, ctypes.POINTER(w.UINT), w.UINT], w.UINT),
        }
        for name, (args, res) in sigs.items():
            fn = getattr(user32, name)
            fn.argtypes, fn.restype = args, res
        kernel32.GetModuleHandleW.restype = w.HMODULE
        hinst = kernel32.GetModuleHandleW(None)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == 0x00FF:  # WM_INPUT
                try:
                    self._on_input(lparam)
                except Exception as e:  # 調査を続ける
                    self.emit(f"（読み取りエラー: {e}）")
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        proc = WNDPROC(wndproc)
        cls = "mouse-remap-elecom-probe"
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=proc, hInstance=hinst, lpszClassName=cls)
        user32.RegisterClassExW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(0, cls, "probe", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            self.emit(f"準備できませんでした: {ctypes.WinError(ctypes.get_last_error())}")
            return

        # エレコムの機器の一覧（Raw Input）
        count = w.UINT(0)
        user32.GetRawInputDeviceList(None, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST))
        items = (RAWINPUTDEVICELIST * max(count.value, 1))()
        n = user32.GetRawInputDeviceList(items, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST))
        usages = {(0x01, 0x02), (0x01, 0x06)}
        self.emit("■ Windows から見えるエレコムの機器")
        for i in range(n if n != 0xFFFFFFFF else 0):
            handle = items[i].hDevice or 0
            path = self._path(handle)
            if vendor_id_from_path(path) not in self.vendor_ids:
                continue
            info = RID_DEVICE_INFO(cbSize=ctypes.sizeof(RID_DEVICE_INFO))
            size = w.UINT(ctypes.sizeof(info))
            user32.GetRawInputDeviceInfoW(w.HANDLE(handle), 0x2000000B, ctypes.byref(info), ctypes.byref(size))
            kind = items[i].dwType
            short = f"#{len(self.devices) + 1}"
            self.devices[handle] = (kind, short, path)
            if kind == 0:
                detail = f"ボタン {info.d[1]} 個、横ホイール {'あり' if info.d[3] else 'なし'}"
            elif kind == 1:
                detail = f"キー {info.d[5]} 個"
            else:
                page, usage = info.d[3] & 0xFFFF, info.d[3] >> 16
                usages.add((page, usage))
                detail = f"用途 0x{page:04X}/0x{usage:04X}"
            pid = product_id_from_path(path)
            self.emit(f"  {short} {TYPES.get(kind, kind)}  PID {pid or 0:04X}  {detail}")
            self.emit(f"      {path}")
        if not self.devices:
            self.emit("  見つかりません（つながっているか、受信機や Bluetooth の接続を確かめてください）")
        self._hidapi()

        rids = (RAWINPUTDEVICE * len(usages))(*[RAWINPUTDEVICE(p, u, 0x00000100, hwnd) for p, u in sorted(usages)])
        if not user32.RegisterRawInputDevices(rids, len(usages), ctypes.sizeof(RAWINPUTDEVICE)):
            self.emit(f"受け取りの登録に失敗しました: {ctypes.WinError(ctypes.get_last_error())}")
        self.emit("")
        self.emit(f"■ 届いたもの（{int(seconds)} 秒間。各ボタンを 1 回ずつ、ゆっくり押してください）")
        msg = w.MSG()
        deadline = time.perf_counter() + seconds
        while not stop.is_set() and time.perf_counter() < deadline:
            user32.MsgWaitForMultipleObjects(0, None, False, 100, 0x04FF)  # QS_ALLINPUT
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        user32.DestroyWindow(hwnd)
        if self.others:
            self.emit(f"（エレコム以外の機器からの {self.others} 件は記録していません）")
        self.emit("■ 終わり")

    def _path(self, handle: int) -> str:
        ct, w = self.ct, self.w
        size = w.UINT(0)
        self.user32.GetRawInputDeviceInfoW(w.HANDLE(handle), 0x20000007, None, ct.byref(size))
        if not size.value:
            return ""
        buf = ct.create_unicode_buffer(size.value + 1)
        self.user32.GetRawInputDeviceInfoW(w.HANDLE(handle), 0x20000007, buf, ct.byref(size))
        return buf.value

    def _hidapi(self) -> None:
        try:
            import hid

            infos = [i for v in self.vendor_ids for i in hid.enumerate(v, 0)]
        except Exception as e:
            self.emit(f"（hidapi で一覧を取れませんでした: {e}）")
            return
        if infos:
            self.emit("■ HID の一覧（hidapi）")
        for i in infos:
            self.emit(
                f"  {i.get('product_string') or '?'}  PID {i.get('product_id', 0):04X}  "
                f"用途 0x{i.get('usage_page', 0):04X}/0x{i.get('usage', 0):04X}  interface {i.get('interface_number')}"
            )

    def _on_input(self, lparam) -> None:
        ct, w = self.ct, self.w
        header_size = 8 + 2 * ct.sizeof(ct.c_void_p)
        size = w.UINT(0)
        self.user32.GetRawInputData(w.HANDLE(lparam), 0x10000003, None, ct.byref(size), header_size)
        buf = (ct.c_ubyte * max(size.value, 1))()
        if self.user32.GetRawInputData(w.HANDLE(lparam), 0x10000003, buf, ct.byref(size), header_size) == 0xFFFFFFFF:
            return
        raw = bytes(buf)
        kind = int.from_bytes(raw[0:4], "little")
        handle = int.from_bytes(raw[8:8 + ct.sizeof(ct.c_void_p)], "little")
        if handle not in self.devices:
            path = self._path(handle) if handle else ""
            if vendor_id_from_path(path) not in self.vendor_ids:
                self.others += 1
                return
            self.devices[handle] = (kind, f"#{len(self.devices) + 1}", path)
        short = self.devices[handle][1]
        body = raw[header_size:]
        t = f"{time.perf_counter() - self.t0:7.2f}s"
        if kind == 0:
            flags = int.from_bytes(body[4:6], "little")
            data = int.from_bytes(body[6:8], "little")
            raw_buttons = int.from_bytes(body[8:12], "little")
            parts = describe_mouse(flags, data)
            if parts or raw_buttons:
                extra = f"  （生のボタン 0x{raw_buttons:X}）" if raw_buttons else ""
                self.emit(f"{t} {short} マウス: {'、'.join(parts) or '（ボタンの変化なし）'}{extra}")
        elif kind == 1:
            make, flags, vkey = (int.from_bytes(body[i:i + 2], "little") for i in (0, 2, 6))
            self.emit(f"{t} {short} {describe_key(vkey, make, flags)}")
        else:
            report_size = int.from_bytes(body[0:4], "little")
            count = int.from_bytes(body[4:8], "little")
            data = body[8:8 + report_size * count]
            self.emit(f"{t} {short} HID: {data.hex(' ')}")
