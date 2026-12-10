"""CI 用: エレコムのマウスの横取り（winmouse.ElecomHook）を、実際の Windows で動かして確かめる.

CI にはエレコムのマウスがないので、SendInput で送った操作（デバイスのハンドルが 0）を
エレコムのマウスからの操作とみなすようにして、次を確かめる。

1. 割り当てたボタン（戻る）は止まり（アプリに届かない）、常駐に押した・離したが届く
2. 割り当てていないボタン（進む）はそのまま届く
3. ジェスチャー中はカーソルが動かず、移動量が常駐に届く。離すとまた動く
4. チルトを止めて、常駐に届く
"""

import ctypes
import sys
import time
from ctypes import wintypes as w
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mouse_remap import winmouse as wm  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]

    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _U)]


user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
MOVE, MIDDLEDOWN, MIDDLEUP, XDOWN, XUP, HWHEEL = 0x1, 0x20, 0x40, 0x80, 0x100, 0x1000
VK_MBUTTON, VK_XBUTTON1, VK_XBUTTON2 = 0x04, 0x05, 0x06


def send(flags, data=0, dx=0, dy=0):
    inp = INPUT(type=0)
    inp.mi = MOUSEINPUT(dx, dy, data, flags, 0, 0)
    assert user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1
    time.sleep(0.15)


def pressed(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def cursor():
    pt = w.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def main():
    if not sys.platform.startswith("win"):
        print("Windows only")
        return 0
    # SendInput の操作を、エレコムのマウスからの操作とみなす
    wm.LLMHF_INJECTED = 0
    wm.LLMHF_LOWER_IL_INJECTED = 0
    posted = []
    hook = wm.ElecomHook(posted.append)
    hook._is_target = lambda handle: True
    hook.core.is_target = hook._is_target
    hook.set_rules({wm.BACK: (True, False), wm.MIDDLE: (True, True), wm.TILT_LEFT: (True, False)})
    time.sleep(0.3)
    failures = []

    def check(ok, what):
        print(("ok    " if ok else "FAIL  ") + what)
        if not ok:
            failures.append(what)

    print("devices:", [p for p in posted if p[1] == "devices"])
    posted[:] = [p for p in posted if p[1] != "devices"]

    send(XDOWN, 1)
    check(not pressed(VK_XBUTTON1), "戻るボタンを止めた（Windows に押されていない）")
    send(XUP, 1)
    check(posted == [("elecom", "down", wm.BACK), ("elecom", "up", wm.BACK)], f"戻るの押した・離した: {posted}")
    posted.clear()

    send(XDOWN, 2)
    check(pressed(VK_XBUTTON2), "割り当てていない進むボタンはそのまま届く")
    send(XUP, 2)
    check(posted == [], f"進むは常駐に送らない: {posted}")

    before = cursor()
    send(MIDDLEDOWN)
    send(MOVE, 0, 40, -10)
    during = cursor()
    send(MIDDLEUP)
    check(during == before, f"ジェスチャー中はカーソルが止まる: {before} → {during}")
    check(("elecom", "move", 40, -10) in posted, f"ジェスチャーの移動量が届く: {posted}")
    send(MOVE, 0, 5, 5)
    check(cursor() != before, "離したらカーソルが動く")
    posted.clear()

    send(HWHEEL, (-120) & 0xFFFFFFFF)
    check(posted == [("elecom", "tilt", wm.TILT_LEFT)], f"左チルト: {posted}")

    hook.close()
    print("names:", wm.list_devices({wm.ELECOM_VID}, []))
    if failures:
        print(f"{len(failures)} 件うまくいきませんでした")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
