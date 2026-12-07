"""Logitech HID++ プロトコル（要求/応答の対応付けと各機能の呼び出し）.

ここではハードウェアに依存しない部分だけを扱う。実際の HID 入出力は
transport.py の Channel が受け持ち、受信したレポートを Bus.feed() に渡す。

参考にした公開仕様:
  - HID++ 2.0 の基本形式: [report_id, device_index, feature_index, fn<<4|sw_id, params...]
  - x1b04 REPROG_CONTROLS_V4 / x2150 THUMB_WHEEL / x2110,x2111 SMART_SHIFT /
    x2121 HIRES_WHEEL / x2201 ADJUSTABLE_DPI / x1d4b WIRELESS_DEVICE_STATUS
"""

from __future__ import annotations

import logging
import struct
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

SHORT_ID = 0x10
LONG_ID = 0x11
SHORT_LEN = 7
LONG_LEN = 20

# 自分の要求を識別するためのソフトウェア ID（1〜15）。デバイス発のイベントは 0。
SW_ID = 0x0B

RECEIVER_INDEX = 0xFF  # レシーバー自身、または Bluetooth 直結デバイス

DEFAULT_TIMEOUT = 2.0


class Feature:
    ROOT = 0x0000
    FEATURE_SET = 0x0001
    DEVICE_NAME = 0x0005
    UNIFIED_BATTERY = 0x1004
    REPROG_CONTROLS_V4 = 0x1B04
    WIRELESS_DEVICE_STATUS = 0x1D4B
    SMART_SHIFT = 0x2110
    SMART_SHIFT_ENHANCED = 0x2111
    HIRES_WHEEL = 0x2121
    THUMB_WHEEL = 0x2150
    ADJUSTABLE_DPI = 0x2201


# getCidInfo の flags（バイト4 | バイト8<<8）
class KeyFlag:
    MSE = 0x01
    REPROGRAMMABLE = 0x10
    DIVERTABLE = 0x20
    PERSISTENTLY_DIVERTABLE = 0x40
    VIRTUAL = 0x80
    RAW_XY = 0x100
    FORCE_RAW_XY = 0x200


# get/setCidReporting の flags
class MapFlag:
    DIVERTED = 0x01
    DIVERT_VALID = 0x02
    PERSIST = 0x04
    PERSIST_VALID = 0x08
    RAW_XY = 0x10
    RAW_XY_VALID = 0x20


class HidppError(Exception):
    """デバイスがエラーを返した。"""

    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.code = code


class DeviceUnreachable(HidppError):
    """レシーバーから「デバイスに届かない」と返された、または応答がない。"""


class FeatureNotSupported(HidppError):
    pass


def pad_report(data: bytes) -> bytes:
    if data[0] == SHORT_ID:
        return data.ljust(SHORT_LEN, b"\x00")[:SHORT_LEN]
    return data.ljust(LONG_LEN, b"\x00")[:LONG_LEN]


@dataclass
class _Pending:
    devnumber: int
    sub_id: int  # HID++ 2.0 では feature index、HID++ 1.0 ではレジスタ操作の sub id
    address: int  # HID++ 2.0 では fn<<4|sw_id、HID++ 1.0 ではレジスタ番号
    event: threading.Event = field(default_factory=threading.Event)
    reply: Optional[bytes] = None

    def _dev_matches(self, dev: int) -> bool:
        # Bluetooth 直結のデバイスは 0xFF 宛ての要求に 0x00 で答えることがある
        return dev == self.devnumber or (self.devnumber == RECEIVER_INDEX and dev == 0x00)

    def matches(self, r: bytes) -> bool:
        if len(r) < 5 or not self._dev_matches(r[1]):
            return False
        if r[2] == self.sub_id and r[3] == self.address:
            return True
        if r[2] == 0xFF and r[3] == self.sub_id and r[4] == self.address:
            return True  # HID++ 2.0 エラー
        if r[0] == SHORT_ID and r[2] == 0x8F and r[3] == self.sub_id and r[4] == self.address:
            return True  # HID++ 1.0 エラー（オフラインのデバイスなど）
        return False


class Bus:
    """1 本の HID チャネル上で要求と応答を対応付ける。

    write は 1 レポート分の bytes を送る関数。受信したレポートはすべて
    feed() に渡すこと（リーダースレッドから呼ばれる想定）。自分の要求への
    応答でないものは on_notification に渡される。
    """

    def __init__(self, write: Callable[[bytes], None], on_notification: Callable[[bytes], None]):
        self._write = write
        self.on_notification = on_notification
        self._lock = threading.Lock()
        self._pending: Optional[_Pending] = None

    def feed(self, report: bytes) -> None:
        if not report or report[0] not in (SHORT_ID, LONG_ID, 0x12):
            return
        p = self._pending
        if p is not None and p.reply is None and p.matches(report):
            p.reply = bytes(report)
            p.event.set()
            return
        self.on_notification(bytes(report))

    def _transact(self, report: bytes, devnumber: int, sub_id: int, address: int, timeout: float) -> bytes:
        with self._lock:
            pending = _Pending(devnumber, sub_id, address)
            self._pending = pending
            try:
                try:
                    self._write(pad_report(report))
                except (IOError, OSError, ValueError) as e:
                    raise DeviceUnreachable(f"device {devnumber:#04x}: write failed: {e}") from None
                if not pending.event.wait(timeout):
                    raise DeviceUnreachable(f"device {devnumber:#04x}: no reply")
            finally:
                self._pending = None
        r = pending.reply
        assert r is not None
        if r[2] == 0xFF and r[3] == sub_id:
            raise HidppError(f"device {devnumber:#04x}: HID++ 2.0 error {r[5]:#04x}", r[5])
        if r[0] == SHORT_ID and r[2] == 0x8F:
            raise DeviceUnreachable(f"device {devnumber:#04x}: HID++ 1.0 error {r[5]:#04x}", r[5])
        return r[4:]

    def request(
        self,
        devnumber: int,
        feature_index: int,
        function: int,
        params: bytes = b"",
        timeout: float = DEFAULT_TIMEOUT,
    ) -> bytes:
        """HID++ 2.0 の機能呼び出し。常にロングレポートで送る。"""
        address = ((function & 0x0F) << 4) | SW_ID
        report = bytes([LONG_ID, devnumber, feature_index, address]) + bytes(params)
        return self._transact(report, devnumber, feature_index, address, timeout)

    def read_register(self, register: int, devnumber: int = RECEIVER_INDEX, timeout: float = 1.0) -> bytes:
        report = bytes([SHORT_ID, devnumber, 0x81, register, 0, 0, 0])
        return self._transact(report, devnumber, 0x81, register, timeout)

    def write_register(
        self, register: int, value: bytes, devnumber: int = RECEIVER_INDEX, timeout: float = 1.0
    ) -> bytes:
        report = bytes([SHORT_ID, devnumber, 0x80, register]) + bytes(value[:3]).ljust(3, b"\x00")
        return self._transact(report, devnumber, 0x80, register, timeout)


@dataclass
class ControlInfo:
    cid: int
    task: int
    flags: int
    pos: int = 0
    group: int = 0
    gmask: int = 0

    @property
    def divertable(self) -> bool:
        return bool(self.flags & KeyFlag.DIVERTABLE)

    @property
    def raw_xy(self) -> bool:
        return bool(self.flags & KeyFlag.RAW_XY)


@dataclass
class SmartShiftState:
    mode: int  # 1 = フリースピン固定, 2 = ラチェット（SmartShift 有効）
    threshold: int  # 自動切替のしきい値（1〜50 程度、255 = 常にラチェット）
    torque: Optional[int] = None


class Device:
    """レシーバー越し（番号 1〜6）または直結（0xFF）の HID++ 2.0 デバイス。"""

    def __init__(self, bus: Bus, number: int):
        self.bus = bus
        self.number = number
        self._features: Dict[int, Optional[int]] = {}
        self._index_to_feature: Dict[int, int] = {}

    # --- 基本 -----------------------------------------------------------------

    def reset_cache(self) -> None:
        self._features.clear()
        self._index_to_feature.clear()

    def ping(self, timeout: float = 1.0) -> Tuple[int, int]:
        r = self.bus.request(self.number, 0x00, 1, b"\x00\x00\x5a", timeout=timeout)
        return r[0], r[1]

    def feature_index(self, feature_id: int) -> Optional[int]:
        if feature_id == Feature.ROOT:
            return 0
        if feature_id not in self._features:
            r = self.bus.request(self.number, 0x00, 0, struct.pack(">H", feature_id))
            index = r[0] or None
            self._features[feature_id] = index
            if index is not None:
                self._index_to_feature[index] = feature_id
        return self._features[feature_id]

    def query_feature_index(self, feature_id: int) -> Optional[int]:
        """覚えている番号を使わずに、マウスに機能の番号を問い合わせる。"""
        r = self.bus.request(self.number, 0x00, 0, struct.pack(">H", feature_id))
        return r[0] or None

    def has(self, feature_id: int) -> bool:
        return self.feature_index(feature_id) is not None

    def feature_for_index(self, index: int) -> Optional[int]:
        return self._index_to_feature.get(index)

    def call(self, feature_id: int, function: int, *params: int, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        index = self.feature_index(feature_id)
        if index is None:
            raise FeatureNotSupported(f"feature {feature_id:#06x} not supported")
        return self.bus.request(self.number, index, function, bytes(params), timeout=timeout)

    # --- 0x0005 デバイス名 ----------------------------------------------------

    def name(self) -> str:
        length = self.call(Feature.DEVICE_NAME, 0)[0]
        chunks = b""
        while len(chunks) < length:
            part = self.call(Feature.DEVICE_NAME, 1, len(chunks))
            if not part.strip(b"\x00"):
                break
            chunks += part
        return chunks[:length].split(b"\x00")[0].decode("utf-8", "replace").strip()

    # --- 0x1004 バッテリー ----------------------------------------------------

    def battery(self) -> Optional[Tuple[int, bool]]:
        """(残量 %, 充電中か) を返す。非対応なら None。"""
        if not self.has(Feature.UNIFIED_BATTERY):
            return None
        r = self.call(Feature.UNIFIED_BATTERY, 1)
        return r[0], r[2] in (1, 2)

    # --- 0x1B04 ボタンの割り当て（divert） -----------------------------------

    def controls(self) -> List[ControlInfo]:
        count = self.call(Feature.REPROG_CONTROLS_V4, 0)[0]
        result = []
        for i in range(count):
            r = self.call(Feature.REPROG_CONTROLS_V4, 1, i)
            cid, task, flags1, pos, group, gmask, flags2 = struct.unpack(">HHBBBBB", r[:9])
            result.append(ControlInfo(cid, task, flags1 | (flags2 << 8), pos, group, gmask))
        return result

    def get_cid_reporting(self, cid: int) -> int:
        r = self.call(Feature.REPROG_CONTROLS_V4, 2, *struct.pack(">H", cid))
        return r[2]

    def set_cid_reporting(self, cid: int, divert: bool, raw_xy: bool = False) -> None:
        flags = MapFlag.DIVERT_VALID | MapFlag.RAW_XY_VALID
        if divert:
            flags |= MapFlag.DIVERTED
            if raw_xy:
                flags |= MapFlag.RAW_XY
        self.call(Feature.REPROG_CONTROLS_V4, 3, *struct.pack(">HBH", cid, flags, 0))

    # --- 0x2150 サムホイール --------------------------------------------------

    def thumbwheel_info(self) -> Optional[Dict[str, int]]:
        if not self.has(Feature.THUMB_WHEEL):
            return None
        r = self.call(Feature.THUMB_WHEEL, 0)
        native, diverted = struct.unpack(">HH", r[:4])
        return {"native_res": native, "diverted_res": diverted}

    def set_thumbwheel(self, divert: bool, invert: bool) -> None:
        self.call(Feature.THUMB_WHEEL, 2, 1 if divert else 0, 1 if invert else 0)

    # --- 0x2110 / 0x2111 SmartShift ------------------------------------------

    def smartshift_feature(self) -> Optional[int]:
        for fid in (Feature.SMART_SHIFT_ENHANCED, Feature.SMART_SHIFT):
            if self.has(fid):
                return fid
        return None

    def get_smartshift(self) -> Optional[SmartShiftState]:
        fid = self.smartshift_feature()
        if fid is None:
            return None
        if fid == Feature.SMART_SHIFT_ENHANCED:
            r = self.call(fid, 1)
            return SmartShiftState(r[0], r[1], r[2])
        r = self.call(fid, 0)
        return SmartShiftState(r[0], r[1])

    def set_smartshift(self, mode: int, threshold: int, torque: Optional[int] = None) -> None:
        """mode: 1=フリースピン, 2=ラチェット。threshold: 1〜50、255 で常にラチェット。"""
        fid = self.smartshift_feature()
        if fid is None:
            raise FeatureNotSupported("SmartShift not supported")
        if fid == Feature.SMART_SHIFT_ENHANCED:
            self.call(fid, 2, mode, threshold, torque or 0)
        else:
            self.call(fid, 1, mode, threshold)

    # --- 0x2121 高解像度ホイール ----------------------------------------------

    def get_wheel_mode(self) -> Optional[int]:
        if not self.has(Feature.HIRES_WHEEL):
            return None
        return self.call(Feature.HIRES_WHEEL, 1)[0]

    def set_wheel_mode(self, mode: int) -> None:
        """bit0: HID++ へ転送, bit1: 高解像度, bit2: 方向反転。"""
        self.call(Feature.HIRES_WHEEL, 2, mode & 0x07)

    # --- 0x2201 DPI -----------------------------------------------------------

    def dpi_list(self) -> List[int]:
        # 応答: [センサー番号, DPI(2バイト) の並び..., 0x0000]。
        # 上位3ビットが 111 の値は「刻み幅」で、次の値までその刻みで続く。
        data = self.call(Feature.ADJUSTABLE_DPI, 1, 0)[1:]
        values: List[int] = []
        i = 0
        while i + 1 < len(data):
            v = struct.unpack(">H", data[i : i + 2])[0]
            if v == 0:
                break
            if v >> 13 == 0b111 and values:
                step = v & 0x1FFF
                last = struct.unpack(">H", data[i + 2 : i + 4])[0]
                values.extend(range(values[-1] + step, last + 1, step))
                i += 4
            else:
                values.append(v)
                i += 2
        return values

    def get_dpi(self) -> Optional[int]:
        if not self.has(Feature.ADJUSTABLE_DPI):
            return None
        r = self.call(Feature.ADJUSTABLE_DPI, 2, 0)
        current, default = struct.unpack(">HH", r[1:5])
        return current or default

    def set_dpi(self, dpi: int) -> None:
        self.call(Feature.ADJUSTABLE_DPI, 3, 0, *struct.pack(">H", dpi))


# --- イベントの解析 -----------------------------------------------------------


def parse_diverted_buttons(params: bytes) -> List[int]:
    cids = struct.unpack(">HHHH", params[:8].ljust(8, b"\x00"))
    return [c for c in cids if c]


def parse_raw_xy(params: bytes) -> Tuple[int, int]:
    dx, dy = struct.unpack(">hh", params[:4])
    return dx, dy


def parse_thumbwheel(params: bytes) -> Tuple[int, int]:
    """(回転量, 状態) を返す。状態: 0=停止中, 1=回転開始, 2=回転中, 3=回転終了。"""
    rotation = struct.unpack(">h", params[:2])[0]
    status = params[4] if len(params) > 4 else 2
    return rotation, status
