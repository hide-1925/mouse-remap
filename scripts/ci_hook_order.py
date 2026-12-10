"""CI 用の調査: 低レベルのマウスフック（WH_MOUSE_LL）と Raw Input（WM_INPUT）の届く順番.

エレコムのマウスなどのボタンを、どのマウスから来たか見分けて横取りするには、
フックの中で、同じ操作の Raw Input（どのデバイスからか分かる）を見られる必要がある。
SendInput で送った操作で、次を調べて表示する。

1. フックが呼ばれた時点で、その操作の WM_INPUT がもう届いているか
2. フックの中で少し待つと、WM_INPUT が届くか
3. フックで止めた（1 を返した）操作でも、WM_INPUT は届くか（ジェスチャー中の移動量を Raw Input で数えられるか）
"""

import ctypes
import sys
import threading
import time
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)
ULONG_PTR = ctypes.c_size_t

WM_INPUT = 0x00FF
WM_MOUSEMOVE = 0x0200
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
WM_MOUSEHWHEEL = 0x020E
NAMES = {WM_MOUSEMOVE: "move", WM_MBUTTONDOWN: "mdown", WM_MBUTTONUP: "mup", WM_XBUTTONDOWN: "xdown",
         WM_XBUTTONUP: "xup", WM_MOUSEHWHEEL: "hwheel"}
PM_REMOVE, PM_NOREMOVE = 1, 0
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
QS_RAWINPUT = 0x0400


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", w.USHORT), ("usUsage", w.USHORT), ("dwFlags", w.DWORD), ("hwndTarget", w.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", w.DWORD), ("dwSize", w.DWORD), ("hDevice", w.HANDLE), ("wParam", w.WPARAM)]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", w.USHORT), ("_pad", w.USHORT), ("usButtonFlags", w.USHORT), ("usButtonData", w.USHORT),
                ("ulRawButtons", w.ULONG), ("lLastX", w.LONG), ("lLastY", w.LONG), ("ulExtraInformation", w.ULONG)]


class RAWINPUT(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", w.POINT), ("mouseData", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]

    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _U)]


user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CallNextHookEx.argtypes = [w.HANDLE, ctypes.c_int, w.WPARAM, w.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]
user32.SetWindowsHookExW.restype = w.HANDLE
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.GetRawInputData.argtypes = [w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT), w.UINT]
user32.GetRawInputData.restype = w.UINT
user32.PeekMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), w.UINT, w.UINT]
user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]
kernel32.GetModuleHandleW.restype = w.HMODULE

T0 = time.perf_counter()
log = []
state = {"mode": "pass", "hwnd": None}


def now_ms():
    return (time.perf_counter() - T0) * 1000


def read_raw(lparam):
    raw = RAWINPUT()
    size = w.UINT(ctypes.sizeof(raw))
    got = user32.GetRawInputData(w.HANDLE(lparam), RID_INPUT, ctypes.byref(raw), ctypes.byref(size),
                                 ctypes.sizeof(RAWINPUTHEADER))
    if got == 0xFFFFFFFF or raw.header.dwType != 0:
        return None
    m = raw.mouse
    return f"flags=0x{m.usButtonFlags:04x} data={ctypes.c_short(m.usButtonData).value} " \
           f"dx={m.lLastX} dy={m.lLastY} dev={raw.header.hDevice or 0}"


def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_INPUT:
        log.append((now_ms(), "raw", read_raw(lparam)))
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def drain_raw(where):
    msg = w.MSG()
    n = 0
    while user32.PeekMessageW(ctypes.byref(msg), state["hwnd"], WM_INPUT, WM_INPUT, PM_REMOVE):
        log.append((now_ms(), f"raw({where})", read_raw(msg.lParam)))
        user32.DefWindowProcW(msg.hWnd, msg.message, msg.wParam, msg.lParam)
        n += 1
    return n


def hookproc(code, wparam, lparam):
    if code == 0 and wparam in NAMES:
        info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
        queued = bool(user32.GetQueueStatus(QS_RAWINPUT) >> 16 & QS_RAWINPUT)
        msg = w.MSG()
        pending = bool(user32.PeekMessageW(ctypes.byref(msg), state["hwnd"], WM_INPUT, WM_INPUT, PM_NOREMOVE))
        entry = f"{NAMES[wparam]} injected={info.flags & 1} pt=({info.pt.x},{info.pt.y}) " \
                f"queued_raw={queued} pending_raw={pending}"
        log.append((now_ms(), "hook", entry))
        mode = state["mode"]
        if mode == "wait":
            got = drain_raw("in hook")
            deadline = time.perf_counter() + 0.05
            while not got and time.perf_counter() < deadline:
                time.sleep(0.002)
                got = drain_raw("in hook, waited")
            log.append((now_ms(), "hook", f"wait done, raw seen in hook: {got}"))
        if mode == "block":
            return 1
    return user32.CallNextHookEx(None, code, wparam, lparam)


def ui_thread(ready):
    state["tid"] = kernel32.GetCurrentThreadId()
    hinst = kernel32.GetModuleHandleW(None)
    state["wndproc"] = WNDPROC(wndproc)
    wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=state["wndproc"], hInstance=hinst,
                     lpszClassName="hook-order-probe")
    user32.RegisterClassExW(ctypes.byref(wc))
    hwnd = user32.CreateWindowExW(0, "hook-order-probe", "probe", 0, 0, 0, 0, 0, None, None, hinst, None)
    state["hwnd"] = hwnd
    rid = RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, hwnd)
    ok = user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
    print("RegisterRawInputDevices:", bool(ok), ctypes.get_last_error())
    state["hookproc"] = HOOKPROC(hookproc)
    hook = user32.SetWindowsHookExW(14, state["hookproc"], hinst, 0)  # WH_MOUSE_LL
    print("SetWindowsHookExW:", bool(hook), ctypes.get_last_error())
    ready.set()
    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    user32.UnhookWindowsHookEx(hook)


def send(flags, data=0, dx=0, dy=0):
    inp = INPUT(type=0)
    inp.mi = MOUSEINPUT(dx, dy, data, flags, 0, 0)
    n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if n != 1:
        print("SendInput failed", ctypes.get_last_error())


MOUSEEVENTF_MOVE, MIDDLEDOWN, MIDDLEUP, XDOWN, XUP, HWHEEL = 0x1, 0x20, 0x40, 0x80, 0x100, 0x1000


def scenario(name, mode, actions):
    state["mode"] = mode
    log.append((now_ms(), "----", f"{name} (hook mode: {mode})"))
    for a in actions:
        send(*a)
        time.sleep(0.15)


def main():
    if not sys.platform.startswith("win"):
        print("Windows only")
        return 0
    ready = threading.Event()
    threading.Thread(target=ui_thread, args=(ready,), daemon=True).start()
    ready.wait(5)
    time.sleep(0.3)
    scenario("middle and back, hook passes", "pass", [(MIDDLEDOWN,), (MIDDLEUP,), (XDOWN, 1), (XUP, 1)])
    scenario("tilt right, hook passes", "pass", [(HWHEEL, 120)])
    scenario("back, hook waits for raw input", "wait", [(XDOWN, 1), (XUP, 1)])
    scenario("back and move, hook blocks", "block", [(XDOWN, 1), (MOUSEEVENTF_MOVE, 0, 5, 3), (XUP, 1)])
    state["mode"] = "pass"
    time.sleep(0.3)
    user32.PostThreadMessageW(state["tid"], 0x0012, 0, 0)  # WM_QUIT
    for t, kind, text in log:
        print(f"{t:9.2f} ms  {kind:22s} {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
