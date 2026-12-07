"""テスト用の偽マウス / 偽レシーバー（HID++ レポートの単位で振る舞いを真似る）."""

from __future__ import annotations

import struct
from typing import Callable, Dict, List, Optional

from mouse_remap.actions import Output

LONG, SHORT = 0x11, 0x10

DIVERTABLE = 0x20 | 0x10 | 0x01
RAWXY = 0x100


class FakeMouse:
    def __init__(self, name: str = "MX Master 3S", with_rawxy=True):
        self.name = name
        self.features: Dict[int, int] = {
            0x0000: 0,
            0x0001: 1,
            0x0005: 2,
            0x1004: 3,
            0x1B04: 4,
            0x1D4B: 5,
            0x2111: 6,
            0x2121: 7,
            0x2150: 8,
            0x2201: 9,
        }
        self.controls = [
            (0x0050, 0x0038, 0x01),  # 左クリック（割り当て不可）
            (0x0051, 0x0039, 0x01),
            (0x0052, 0x003A, DIVERTABLE | (RAWXY if with_rawxy else 0)),  # MX Master 3S のホイールボタンも raw XY 可
            (0x0053, 0x003C, DIVERTABLE),
            (0x0056, 0x003E, DIVERTABLE),
            (0x00C3, 0x00A9, DIVERTABLE | (RAWXY if with_rawxy else 0)),
            (0x00C4, 0x00AA, DIVERTABLE),
        ]
        self.reporting: Dict[int, int] = {c[0]: 0 for c in self.controls}
        self.thumbwheel = [0, 0]
        self.smartshift = [2, 10, 50]
        self.wheel_mode = 0x02
        self.dpi = 1000
        self.battery = 80
        self.requests: List[bytes] = []

    def index_of(self, feature_id: int) -> int:
        return self.features[feature_id]

    def reset_runtime_config(self) -> None:
        """スリープ復帰などで一時的な設定が消えた状態を真似る。"""
        for cid in self.reporting:
            self.reporting[cid] = 0
        self.thumbwheel = [0, 0]

    def handle(self, idx: int, fn: int, p: bytes) -> Optional[bytes]:
        """応答の params を返す。None ならエラー（未対応）。"""
        inv = {v: k for k, v in self.features.items()}
        feature = inv.get(idx)
        if feature is None:
            return None
        if feature == 0x0000:
            if fn == 0:
                fid = struct.unpack(">H", p[:2])[0]
                return bytes([self.features.get(fid, 0), 0, 0])
            if fn == 1:
                return bytes([4, 5, p[2]])
        if feature == 0x0005:
            name = self.name.encode()
            if fn == 0:
                return bytes([len(name)])
            if fn == 1:
                return name[p[0] : p[0] + 16]
        if feature == 0x1004 and fn == 1:
            return bytes([self.battery, 4, 0, 0])
        if feature == 0x1B04:
            if fn == 0:
                return bytes([len(self.controls)])
            if fn == 1:
                cid, task, flags = self.controls[p[0]]
                return struct.pack(">HHBBBBB", cid, task, flags & 0xFF, 0, 0, 0, flags >> 8)
            if fn == 2:
                cid = struct.unpack(">H", p[:2])[0]
                return struct.pack(">HBHB", cid, self.reporting[cid], 0, 0)
            if fn == 3:
                cid, flags, _remap = struct.unpack(">HBH", p[:5])
                cur = self.reporting[cid]
                for bit in (0x01, 0x04, 0x10, 0x40):
                    if flags & (bit << 1):
                        cur = (cur | bit) if flags & bit else (cur & ~bit)
                self.reporting[cid] = cur
                return p[:5]
        if feature == 0x2150:
            if fn == 0:
                return struct.pack(">HHBBH", 18, 120, 0, 0, 0)
            if fn == 1:
                return bytes(self.thumbwheel)
            if fn == 2:
                self.thumbwheel = [p[0], p[1]]
                return bytes(self.thumbwheel)
        if feature == 0x2111:
            if fn == 1:
                return bytes(self.smartshift)
            if fn == 2:
                for i in range(3):
                    if p[i]:
                        self.smartshift[i] = p[i]
                return bytes(self.smartshift)
        if feature == 0x2121:
            if fn == 1:
                return bytes([self.wheel_mode])
            if fn == 2:
                self.wheel_mode = p[0]
                return bytes([self.wheel_mode])
        if feature == 0x2201:
            if fn == 1:
                # 200, 刻み50 で 4000 まで
                return bytes([0]) + struct.pack(">HHH", 200, 0xE000 | 50, 4000) + b"\x00\x00"
            if fn == 2:
                return bytes([0]) + struct.pack(">HH", self.dpi, 1000)
            if fn == 3:
                self.dpi = struct.unpack(">H", p[1:3])[0]
                return p[:3]
        return None


class FakeChannel:
    """Channel の代わり。書き込まれた要求に同期的に応答する。"""

    def __init__(self, receiver: bool, devices: Dict[int, FakeMouse], supports_short: bool = True):
        self.receiver = receiver
        self.devices = devices
        self.supports_short = supports_short
        self.registers = {0x00: [0, 0, 0]}
        self.on_report: Optional[Callable[[bytes], None]] = None
        self.on_dead: Optional[Callable[[], None]] = None
        self.closed = False
        self.written: List[bytes] = []
        self.online: Dict[int, bool] = {n: True for n in devices}

    def start(self, on_report, on_dead) -> None:
        self.on_report = on_report
        self.on_dead = on_dead

    def close(self) -> None:
        self.closed = True

    def emit(self, report: bytes) -> None:
        assert self.on_report is not None
        self.on_report(bytes(report))

    def write(self, r: bytes) -> None:
        self.written.append(bytes(r))
        dev, sub, addr = r[1], r[2], r[3]
        if r[0] == SHORT and dev == 0xFF and self.receiver and sub in (0x80, 0x81):
            if sub == 0x81:
                self.emit(bytes([SHORT, 0xFF, 0x81, addr] + self.registers.get(addr, [0, 0, 0])))
            else:
                self.registers[addr] = list(r[4:7])
                self.emit(bytes([SHORT, 0xFF, 0x80, addr, 0, 0, 0]))
            return
        mouse = self.devices.get(dev)
        if mouse is None or not self.online.get(dev, False):
            if self.receiver:
                self.emit(bytes([SHORT, dev, 0x8F, sub, addr, 0x09, 0]))
            return  # BT: 応答なし（タイムアウト）
        mouse.requests.append(bytes(r))
        params = mouse.handle(sub, addr >> 4, r[4:])
        reply_dev = 0x00 if not self.receiver else dev
        if params is None:
            self.emit(bytes([LONG, reply_dev, 0xFF, sub, addr, 0x02]).ljust(20, b"\x00"))
        else:
            self.emit((bytes([LONG, reply_dev, sub, addr]) + params).ljust(20, b"\x00")[:20])

    # --- マウス側からのイベント ---
    def mouse_event(self, number: int, feature_id: int, event: int, params: bytes) -> None:
        mouse = self.devices[number]
        idx = mouse.index_of(feature_id)
        self.emit((bytes([LONG, number, idx, event << 4]) + params).ljust(20, b"\x00"))

    def buttons(self, number: int, *cids: int) -> None:
        self.mouse_event(number, 0x1B04, 0, b"".join(struct.pack(">H", c) for c in cids))

    def raw_xy(self, number: int, dx: int, dy: int) -> None:
        self.mouse_event(number, 0x1B04, 1, struct.pack(">hh", dx, dy))

    def thumbwheel(self, number: int, rotation: int, status: int = 2) -> None:
        self.mouse_event(number, 0x2150, 0, struct.pack(">hHB", rotation, 0, status))

    def connection(self, number: int, connected: bool, wpid: bytes = b"\x34\x40") -> None:
        flags = 0x00 if connected else 0x40
        self.emit(bytes([SHORT, number, 0x41, 0x10, flags]) + wpid)


class RecordingOutput(Output):
    def __init__(self):
        self.log: List[tuple] = []

    def key_down(self, key):
        self.log.append(("down", key))

    def key_up(self, key):
        self.log.append(("up", key))

    def mouse_down(self, button):
        self.log.append(("mdown", button))

    def mouse_up(self, button):
        self.log.append(("mup", button))

    def scroll(self, dx, dy):
        self.log.append(("scroll", dx, dy))

    def type_text(self, text):
        self.log.append(("type", text))

    def run(self, command):
        self.log.append(("run", command))

    def sleep(self, seconds):
        self.log.append(("sleep", round(seconds * 1000)))

    def take(self):
        out, self.log = self.log, []
        return out


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds
