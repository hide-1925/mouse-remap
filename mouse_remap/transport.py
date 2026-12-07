"""hidapi を使った Logitech デバイスの検出と HID レポートの入出力.

- レシーバー（Bolt / Unifying）: ベンダー定義の HID コレクション（usage page 0xFF00）
  Windows では短いレポート(0x10)と長いレポート(0x11)が別々のコレクションになるため、
  両方を開いてレポート ID で書き分ける。
- Bluetooth 直結: usage page 0xFF43 / usage 0x0202（長いレポートのみ）
"""

from __future__ import annotations

import functools
import logging
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Tuple

from .hidpp import SHORT_ID

log = logging.getLogger(__name__)

LOGITECH_VID = 0x046D

RECEIVER_NAMES = {
    0xC548: "Logi Bolt レシーバー",
    0xC52B: "Unifying レシーバー",
    0xC532: "Unifying レシーバー",
}


@functools.lru_cache(maxsize=None)
def _import_hid():
    if sys.platform.startswith("linux"):
        try:
            import hidraw as hid  # hidraw バックエンド（カーネルドライバーを外さない）

            return hid
        except ImportError:
            pass
    import hid

    if sys.platform == "darwin":
        _darwin_non_exclusive(hid)
    return hid


def _darwin_non_exclusive(hid_module) -> None:
    """macOS の hidapi は既定でデバイスを占有して開くため、共有モードに切り替える。

    占有されると Bluetooth 接続のマウスでカーソルが動かなくなる。
    """
    try:
        import ctypes

        lib = ctypes.CDLL(hid_module.__file__)
        lib.hid_darwin_set_open_exclusive(0)
    except Exception as e:  # pragma: no cover - macOS のみ
        log.warning("hidapi を共有モードにできませんでした: %s", e)


@dataclass
class ChannelInfo:
    """1 台の物理デバイス（レシーバーまたは Bluetooth マウス）。"""

    key: Tuple
    vid: int
    pid: int
    product: str
    is_receiver: bool
    # path -> (短いレポートを送れるか, 長いレポートを送れるか)
    paths: Dict[bytes, List[bool]] = field(default_factory=dict)

    @property
    def label(self) -> str:
        if self.is_receiver:
            return RECEIVER_NAMES.get(self.pid, self.product or f"レシーバー {self.pid:04X}")
        return self.product or f"デバイス {self.pid:04X}"


# hidapi の列挙とオープンを同時に行わないためのロック（macOS の hidapi はスレッド安全でない）
_hid_lock = threading.Lock()


def discover() -> List[ChannelInfo]:
    hid = _import_hid()
    groups: Dict[Tuple, ChannelInfo] = {}
    with _hid_lock:
        entries = list(hid.enumerate(LOGITECH_VID, 0))
    for d in entries:
        usage_page = d.get("usage_page", 0)
        usage = d.get("usage", 0)
        pid = d["product_id"]
        is_receiver = 0xC500 <= pid <= 0xC5FF
        if usage_page == 0xFF00 and usage in (0x0001, 0x0002):
            caps = [usage == 0x0001, usage == 0x0002]
        elif usage_page == 0xFF43 and usage == 0x0202:
            caps = [False, True]
        elif usage_page == 0 and d.get("interface_number") == 2 and is_receiver:
            caps = [True, True]  # usage が取れない環境（古い Linux バックエンドなど）
        else:
            continue
        key = (pid, d.get("serial_number") or "", d.get("interface_number", -1))
        info = groups.get(key)
        if info is None:
            info = ChannelInfo(key, d["vendor_id"], pid, d.get("product_string") or "", is_receiver)
            groups[key] = info
        current = info.paths.setdefault(d["path"], [False, False])
        current[0] = current[0] or caps[0]
        current[1] = current[1] or caps[1]
    return list(groups.values())


class Channel:
    """開いた物理デバイス。受信したレポートは on_report に渡す（リーダースレッドから）。"""

    def __init__(self, info: ChannelInfo):
        self.info = info
        self._hid = _import_hid()
        self._handles: List[Tuple[object, bool, bool]] = []
        self._threads: List[threading.Thread] = []
        self._stop = threading.Event()
        self.dead = False
        self._write_lock = threading.Lock()

    def open(self) -> None:
        with _hid_lock:
            for path, (can_short, can_long) in self.info.paths.items():
                dev = self._hid.device()
                try:
                    dev.open_path(path)
                except (IOError, OSError):
                    for opened, _, _ in self._handles:
                        opened.close()
                    self._handles.clear()
                    raise
                self._handles.append((dev, can_short, can_long))

    @property
    def supports_short(self) -> bool:
        return any(s for _, s, _ in self._handles)

    def write(self, report: bytes) -> None:
        want_short = report[0] == SHORT_ID
        target = None
        for dev, can_short, can_long in self._handles:
            if (want_short and can_short) or (not want_short and can_long):
                target = dev
                break
        if target is None:
            if want_short:
                raise IOError("短いレポートを送れるコレクションがありません")
            raise IOError("長いレポートを送れるコレクションがありません")
        with self._write_lock:
            n = target.write(report)
        if n is not None and n < 0:
            raise IOError("HID への書き込みに失敗しました")

    def start(self, on_report: Callable[[bytes], None], on_dead: Callable[[], None]) -> None:
        for dev, _, _ in self._handles:
            t = threading.Thread(target=self._reader, args=(dev, on_report, on_dead), daemon=True)
            t.start()
            self._threads.append(t)

    def _reader(self, dev, on_report, on_dead) -> None:
        while not self._stop.is_set():
            try:
                data = dev.read(64, 200)
            except (IOError, OSError, ValueError) as e:
                if not self._stop.is_set():
                    log.info("%s: 読み取りが止まりました（%s）", self.info.label, e)
                    self.dead = True
                    on_dead()
                return
            if data:
                try:
                    on_report(bytes(data))
                except Exception:  # pragma: no cover - 想定外のエラーでもスレッドは止めない
                    log.exception("レポートの処理中にエラー")

    def close(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.0)
        for dev, _, _ in self._handles:
            try:
                dev.close()
            except Exception:
                pass
        self._handles.clear()
