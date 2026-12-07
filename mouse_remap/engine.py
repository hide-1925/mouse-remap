"""イベント処理の本体: デバイスに設定を書き込み、ボタン/ジェスチャー/サムホイールを動作に変える."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from . import hidpp
from .actions import NATIVE, Action, Output
from .config import Config, ConfigError, Profile, load_config
from .controls import cid_key, cid_label
from .hidpp import Bus, ControlInfo, Device, Feature, HidppError

log = logging.getLogger(__name__)

RECONNECT_DELAY = 1.0  # 再接続の通知からデバイスに設定を書き込むまでの待ち
HEALTH_INTERVAL = 30.0  # 設定が消えていないか確認する間隔
RESCAN_INTERVAL = 5.0  # 新しいレシーバー/マウスを探す間隔
SLOT_PROBE_INTERVAL = 60.0  # レシーバーの空きスロットを確認する間隔
CONFIG_POLL_INTERVAL = 2.0


@dataclass
class GestureState:
    cid: int
    dx: int = 0
    dy: int = 0
    fired: bool = False


@dataclass
class ManagedDevice:
    channel_id: int
    number: int
    device: Device
    name: str = ""
    active: bool = False
    profile: Optional[Profile] = None
    controls: List[ControlInfo] = field(default_factory=list)
    diverted: Set[int] = field(default_factory=set)
    thumbwheel_diverted: bool = False
    thumbwheel_step: int = 15
    pressed: Set[int] = field(default_factory=set)
    held: Dict[int, Action] = field(default_factory=dict)
    gesture: Optional[GestureState] = None
    wheel_acc: int = 0
    last_check: float = 0.0
    battery: Optional[Tuple[int, bool]] = None
    error: str = ""


class ChannelState:
    def __init__(self, cid: int, channel, bus: Bus, is_receiver: bool, label: str):
        self.id = cid
        self.channel = channel
        self.bus = bus
        self.is_receiver = is_receiver
        self.label = label
        self.devices: Dict[int, ManagedDevice] = {}
        self.last_probe = 0.0


class Engine:
    """デバイスの検出・設定・イベント処理をまとめて行う。

    スレッド構成: HID のリーダースレッドが応答を Bus に返し、それ以外の通知を
    キューへ積む。設定の書き込みや動作の実行は run() のスレッドだけで行う。
    """

    def __init__(
        self,
        config: Config,
        output: Output,
        config_path: Optional[Path] = None,
        status_path: Optional[Path] = None,
        discover: Optional[Callable] = None,
        open_channel: Optional[Callable] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.output = output
        self.config_path = config_path
        self.status_path = status_path
        self._discover = discover
        self._open_channel = open_channel
        self.clock = clock
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.channels: Dict[int, ChannelState] = {}
        self._known_keys: Dict[Tuple, int] = {}
        self._next_id = 1
        self._scheduled: Dict[Tuple[int, int], float] = {}
        self._stop = threading.Event()
        self._config_mtime = self._mtime()
        self._last_config_poll = 0.0
        self.monitor: Optional[Callable[[str], None]] = None  # monitor コマンド用
        self.stop_requested: Optional[Callable[[], bool]] = None  # stop コマンドからの終了依頼

    # --- 外部からの操作 ---------------------------------------------------------

    def stop(self) -> None:
        self._stop.set()
        self.events.put(("wake",))

    def request_reload(self) -> None:
        self.events.put(("reload",))

    # --- チャネル（レシーバー / BT マウス）の管理 ----------------------------------

    def add_channel(self, channel, is_receiver: bool, label: str, key=None) -> ChannelState:
        cid = self._next_id
        self._next_id += 1
        bus = Bus(channel.write, lambda r, c=cid: self.events.put(("report", c, r)))
        state = ChannelState(cid, channel, bus, is_receiver, label)
        self.channels[cid] = state
        if key is not None:
            self._known_keys[key] = cid
        channel.start(bus.feed, lambda c=cid: self.events.put(("dead", c)))
        log.info("接続: %s", label)
        if is_receiver:
            self._enable_receiver_notifications(state)
            for number in range(1, 7):
                self._schedule(cid, number, 0.0)
        else:
            self._schedule(cid, hidpp.RECEIVER_INDEX, 0.0)
        state.last_probe = self.clock()
        return state

    def _enable_receiver_notifications(self, ch: ChannelState) -> None:
        """レシーバーに「マウスの接続/切断を知らせて」と頼む（レジスタ 0x00 の wireless ビット）。"""
        if hasattr(ch.channel, "supports_short") and not ch.channel.supports_short:
            return
        try:
            current = ch.bus.read_register(0x00)[:3]
            flags = bytes([current[0], current[1] | 0x01, current[2]])
            ch.bus.write_register(0x00, flags)
        except HidppError as e:
            log.debug("%s: 接続通知を有効にできませんでした: %s", ch.label, e)

    def _rescan(self) -> None:
        if self._discover is None:
            return
        try:
            infos = self._discover()
        except Exception as e:
            log.debug("デバイスの検出に失敗: %s", e)
            return
        self._open_new(infos)

    def _discovery_loop(self) -> None:
        """新しいレシーバー/マウスを別スレッドで探す（列挙は時間がかかるため）。"""
        while not self._stop.wait(RESCAN_INTERVAL):
            try:
                infos = self._discover()
            except Exception as e:
                log.debug("デバイスの検出に失敗: %s", e)
                continue
            if any(self._known_keys.get(i.key) not in self.channels for i in infos):
                self.events.put(("discovered", infos))

    def _open_new(self, infos) -> None:
        for info in infos:
            existing = self._known_keys.get(info.key)
            if existing is not None and existing in self.channels:
                continue
            try:
                channel = self._open_channel(info)
            except Exception as e:
                log.warning("%s を開けませんでした: %s", info.label, e)
                continue
            self.add_channel(channel, info.is_receiver, info.label, info.key)

    def _drop_channel(self, cid: int) -> None:
        ch = self.channels.pop(cid, None)
        if ch is None:
            return
        for md in ch.devices.values():
            self._release_all(md)
        for key, value in list(self._known_keys.items()):
            if value == cid:
                del self._known_keys[key]
        try:
            ch.channel.close()
        except Exception:
            pass
        log.info("切断: %s", ch.label)
        self._write_status()

    # --- デバイスの初期化 -------------------------------------------------------

    def _schedule(self, channel_id: int, number: int, delay: float) -> None:
        when = self.clock() + delay
        key = (channel_id, number)
        if key not in self._scheduled or self._scheduled[key] > when:
            self._scheduled[key] = when

    def _run_scheduled(self) -> None:
        now = self.clock()
        due = [k for k, t in self._scheduled.items() if t <= now]
        for key in due:
            del self._scheduled[key]
            ch = self.channels.get(key[0])
            if ch is not None:
                self._setup_device(ch, key[1])

    def _setup_device(self, ch: ChannelState, number: int) -> None:
        md = ch.devices.get(number)
        if md is None:
            md = ManagedDevice(ch.id, number, Device(ch.bus, number))
        dev = md.device
        dev.reset_cache()
        try:
            major, _minor = dev.ping(timeout=1.0 if ch.is_receiver else 2.0)
        except HidppError:
            if md.active:
                log.info("%s: オフライン", md.name or f"slot {number}")
            self._mark_inactive(md)
            if number in ch.devices:
                self._write_status()
            return
        if major < 2:
            return
        ch.devices[number] = md
        try:
            md.name = dev.name() if dev.has(Feature.DEVICE_NAME) else f"device {number}"
            for fid in (Feature.REPROG_CONTROLS_V4, Feature.THUMB_WHEEL, Feature.WIRELESS_DEVICE_STATUS):
                dev.feature_index(fid)  # イベントの解析に使うので先に調べておく
            md.controls = dev.controls() if dev.has(Feature.REPROG_CONTROLS_V4) else []
            md.diverted.clear()
            md.thumbwheel_diverted = False
            self._apply_profile(md)
            md.active = True
            md.error = ""
            md.last_check = self.clock()
            try:
                md.battery = dev.battery()
            except HidppError:
                md.battery = None
            log.info("%s: 設定を適用しました（横取り中のボタン: %s）", md.name, self._diverted_names(md))
        except HidppError as e:
            md.error = str(e)
            log.warning("%s: 設定の適用に失敗しました: %s", md.name or f"slot {number}", e)
            self._mark_inactive(md)
            self._schedule(ch.id, number, 5.0)
        self._write_status()

    def _diverted_names(self, md: ManagedDevice) -> str:
        names = [cid_key(c) for c in sorted(md.diverted)]
        if md.thumbwheel_diverted:
            names.append("thumbwheel")
        return ", ".join(names) or "なし"

    def _apply_profile(self, md: ManagedDevice) -> None:
        dev = md.device
        profile = self.config.profile_for(md.name)
        md.profile = profile
        self._release_all(md)

        # ボタン
        controls = {c.cid: c for c in md.controls}
        for cid, binding in profile.buttons.items():
            if binding.diverted and cid not in controls:
                log.warning("%s: このマウスには %s がありません", md.name, cid_label(cid))
        for c in md.controls:
            if not c.divertable:
                continue
            binding = profile.buttons.get(c.cid)
            if self.monitor is not None:
                # 左右クリックまで横取りすると操作できなくなるので除外する
                want, raw = c.cid not in (0x0050, 0x0051), c.raw_xy
            elif binding is not None and binding.diverted:
                want, raw = True, binding.has_gestures and c.raw_xy
                if binding.has_gestures and not c.raw_xy:
                    log.warning("%s: %s はジェスチャーに対応していません", md.name, cid_label(c.cid))
            else:
                want, raw = False, False
            if want:
                dev.set_cid_reporting(c.cid, True, raw)
                md.diverted.add(c.cid)
            else:
                # 以前の設定（ほかのソフトを含む）で横取りされたままにならないよう戻す
                dev.set_cid_reporting(c.cid, False)

        # サムホイール
        tw = profile.thumbwheel
        info = dev.thumbwheel_info()
        if info is not None:
            divert = tw.divert or self.monitor is not None
            invert = bool(tw.invert)
            dev.set_thumbwheel(divert, invert)
            md.thumbwheel_diverted = divert
            if tw.step:
                md.thumbwheel_step = tw.step
            else:
                md.thumbwheel_step = max(1, round(info["diverted_res"] / 12)) if info["diverted_res"] else 15

        # SmartShift
        ss = profile.smartshift
        if ss.mode != "keep" and dev.smartshift_feature() is not None:
            if ss.mode == "smartshift":
                dev.set_smartshift(2, ss.sensitivity, ss.torque or None)
            elif ss.mode == "ratchet":
                dev.set_smartshift(2, 255, ss.torque or None)
            else:
                dev.set_smartshift(1, 0, ss.torque or None)

        # 縦ホイール
        if profile.wheel_invert is not None or profile.wheel_smooth is not None:
            mode = dev.get_wheel_mode()
            if mode is not None:
                new = mode & ~0x01  # HID++ への転送は使わない（スクロールが止まるため）
                if profile.wheel_smooth is not None:
                    new = (new | 0x02) if profile.wheel_smooth else (new & ~0x02)
                if profile.wheel_invert is not None:
                    new = (new | 0x04) if profile.wheel_invert else (new & ~0x04)
                if new != mode:
                    dev.set_wheel_mode(new)

        # DPI
        if profile.dpi and dev.has(Feature.ADJUSTABLE_DPI):
            dpi = profile.dpi
            try:
                choices = dev.dpi_list()
            except HidppError:
                choices = []
            if choices:
                dpi = min(choices, key=lambda v: abs(v - profile.dpi))
            dev.set_dpi(dpi)

    def restore_device(self, md: ManagedDevice) -> None:
        """横取りしたボタンを元に戻す（終了時）。"""
        self._release_all(md)
        if not md.active:
            return
        try:
            for cid in sorted(md.diverted):
                md.device.set_cid_reporting(cid, False)
            md.diverted.clear()
            if md.thumbwheel_diverted:
                invert = bool(md.profile and md.profile.thumbwheel.invert)
                md.device.set_thumbwheel(False, invert)
                md.thumbwheel_diverted = False
        except HidppError as e:
            log.debug("%s: 元に戻せませんでした: %s", md.name, e)

    def _mark_inactive(self, md: ManagedDevice) -> None:
        self._release_all(md)
        md.active = False
        md.pressed.clear()
        md.gesture = None

    def _release_all(self, md: ManagedDevice) -> None:
        for action in list(md.held.values()):
            try:
                action.release(self.output)
            except Exception as e:
                log.warning("動作の解除に失敗: %s", e)
        md.held.clear()

    # --- 通知の処理 -------------------------------------------------------------

    def handle_report(self, channel_id: int, r: bytes) -> None:
        ch = self.channels.get(channel_id)
        if ch is None or len(r) < 4:
            return
        number = r[1]
        if ch.is_receiver and r[0] == hidpp.SHORT_ID and r[2] in (0x40, 0x41):
            self._handle_connection(ch, number, r)
            return
        md = ch.devices.get(number)
        if md is None and not ch.is_receiver and number == 0x00:
            md = ch.devices.get(hidpp.RECEIVER_INDEX)
        if md is None:
            if ch.is_receiver and 1 <= number <= 6 and r[0] == hidpp.LONG_ID:
                self._schedule(ch.id, number, RECONNECT_DELAY)
            return
        if r[3] & 0x0F != 0:
            return  # 自分（または他のソフト）の要求への応答
        feature = md.device.feature_for_index(r[2])
        event = r[3] >> 4
        params = r[4:]
        if feature == Feature.WIRELESS_DEVICE_STATUS and event == 0:
            if len(params) > 1 and params[1] == 1:
                log.info("%s: 再接続しました", md.name)
                self._mark_inactive(md)
                self._schedule(ch.id, md.number, RECONNECT_DELAY)
            return
        if not md.active:
            if feature in (Feature.REPROG_CONTROLS_V4, Feature.THUMB_WHEEL):
                self._schedule(ch.id, md.number, 0.0)
            return
        if feature == Feature.REPROG_CONTROLS_V4:
            if event == 0:
                self._on_buttons(md, hidpp.parse_diverted_buttons(params))
            elif event == 1:
                self._on_raw_xy(md, *hidpp.parse_raw_xy(params))
        elif feature == Feature.THUMB_WHEEL and event == 0:
            self._on_thumbwheel(md, *hidpp.parse_thumbwheel(params))

    def _handle_connection(self, ch: ChannelState, number: int, r: bytes) -> None:
        if not 1 <= number <= 6:
            return
        md = ch.devices.get(number)
        connected = r[2] == 0x41 and not (r[4] & 0x40)
        if connected:
            self._schedule(ch.id, number, RECONNECT_DELAY)
        elif md is not None:
            if md.active:
                log.info("%s: 切断されました", md.name)
            self._mark_inactive(md)
            self._write_status()

    # --- ボタン -----------------------------------------------------------------

    def _on_buttons(self, md: ManagedDevice, cids: List[int]) -> None:
        now = set(cids)
        for cid in [c for c in cids if c not in md.pressed]:
            self._button_down(md, cid)
        for cid in [c for c in md.pressed if c not in now]:
            self._button_up(md, cid)
        md.pressed = now

    def _binding(self, md: ManagedDevice, cid: int):
        return md.profile.buttons.get(cid) if md.profile else None

    def _button_down(self, md: ManagedDevice, cid: int) -> None:
        if self.monitor is not None:
            self.monitor(f"[{md.name}] 押した: {cid_key(cid)} (0x{cid:04X}) {cid_label(cid)}")
            md.gesture = GestureState(cid)
            return
        binding = self._binding(md, cid)
        if binding is None:
            return
        if binding.has_gestures:
            md.gesture = GestureState(cid)
            return
        action = binding.click
        if action is NATIVE:
            return
        if action.holdable:
            self._do(action.press)
            md.held[cid] = action
        else:
            self._do(action.trigger)

    def _button_up(self, md: ManagedDevice, cid: int) -> None:
        if self.monitor is not None:
            g = md.gesture
            moved = f"（移動量 x={g.dx}, y={g.dy}）" if g and g.cid == cid and (g.dx or g.dy) else ""
            self.monitor(f"[{md.name}] 離した: {cid_key(cid)}{moved}")
            md.gesture = None
            return
        held = md.held.pop(cid, None)
        if held is not None:
            self._do(held.release)
            return
        g = md.gesture
        if g is not None and g.cid == cid:
            md.gesture = None
            if not g.fired:
                binding = self._binding(md, cid)
                if binding is not None and binding.click is not NATIVE:
                    self._do(binding.click.trigger)

    def _on_raw_xy(self, md: ManagedDevice, dx: int, dy: int) -> None:
        g = md.gesture
        if g is None:
            return
        g.dx += dx
        g.dy += dy
        if self.monitor is not None or g.fired or md.profile is None:
            return
        threshold = md.profile.gesture_threshold
        if max(abs(g.dx), abs(g.dy)) < threshold:
            return
        if abs(g.dx) >= abs(g.dy):
            direction = "right" if g.dx > 0 else "left"
        else:
            direction = "down" if g.dy > 0 else "up"
        g.fired = True
        binding = self._binding(md, g.cid)
        action = binding.gestures.get(direction) if binding else None
        log.debug("%s: ジェスチャー %s", md.name, direction)
        if action is not None:
            self._do(action.trigger)

    # --- サムホイール -------------------------------------------------------------

    def _on_thumbwheel(self, md: ManagedDevice, rotation: int, status: int) -> None:
        if self.monitor is not None:
            if rotation:
                self.monitor(f"[{md.name}] サムホイール: {rotation:+d}")
            return
        if md.profile is None or not md.thumbwheel_diverted:
            return
        if status == 1:
            md.wheel_acc = 0
        md.wheel_acc += rotation
        tw = md.profile.thumbwheel
        step = md.thumbwheel_step
        while md.wheel_acc <= -step:
            md.wheel_acc += step
            if tw.up is not None:
                self._do(tw.up.trigger)
        while md.wheel_acc >= step:
            md.wheel_acc -= step
            if tw.down is not None:
                self._do(tw.down.trigger)
        if status == 3:
            md.wheel_acc = 0

    def _do(self, fn: Callable[[Output], None]) -> None:
        try:
            fn(self.output)
        except Exception as e:
            log.warning("動作の実行に失敗しました: %s", e)

    # --- 定期処理 ---------------------------------------------------------------

    def _health_check(self) -> None:
        now = self.clock()
        for ch in list(self.channels.values()):
            if ch.is_receiver and now - ch.last_probe >= SLOT_PROBE_INTERVAL:
                ch.last_probe = now
                for number in range(1, 7):
                    md = ch.devices.get(number)
                    if md is None or not md.active:
                        self._schedule(ch.id, number, 0.0)
            for md in list(ch.devices.values()):
                if not md.active:
                    if not ch.is_receiver and now - md.last_check >= HEALTH_INTERVAL:
                        md.last_check = now
                        self._schedule(ch.id, md.number, 0.0)
                    continue
                if now - md.last_check < HEALTH_INTERVAL:
                    continue
                md.last_check = now
                if md.pressed or md.gesture:
                    continue
                try:
                    lost = False
                    if md.diverted:
                        cid = min(md.diverted)
                        lost = not (md.device.get_cid_reporting(cid) & hidpp.MapFlag.DIVERTED)
                    else:
                        md.device.ping(timeout=1.0)
                    try:
                        md.battery = md.device.battery()
                    except HidppError:
                        pass
                except HidppError:
                    log.info("%s: 応答がありません（スリープ中かもしれません）", md.name)
                    self._mark_inactive(md)
                    self._write_status()
                    continue
                if lost:
                    log.info("%s: 設定が初期化されていたので書き込み直します", md.name)
                    self._schedule(ch.id, md.number, 0.0)

    def _mtime(self) -> float:
        try:
            return self.config_path.stat().st_mtime if self.config_path else 0.0
        except OSError:
            return 0.0

    def _poll_config(self) -> None:
        now = self.clock()
        if now - self._last_config_poll < CONFIG_POLL_INTERVAL:
            return
        self._last_config_poll = now
        if self.stop_requested is not None and self.stop_requested():
            log.info("終了の依頼を受け取りました")
            self.stop()
            return
        if self.config_path is None:
            return
        mtime = self._mtime()
        if mtime and mtime != self._config_mtime:
            self._config_mtime = mtime
            self.reload()

    def reload(self) -> None:
        if self.config_path is not None:
            try:
                self.config = load_config(self.config_path)
            except (ConfigError, OSError) as e:
                log.error("設定ファイルを読み込めませんでした（前の設定のまま動きます）: %s", e)
                return
        log.info("設定を読み込み直しました")
        for ch in self.channels.values():
            for md in ch.devices.values():
                if md.active:
                    self._schedule(ch.id, md.number, 0.0)

    def _write_status(self) -> None:
        if self.status_path is None:
            return
        devices = []
        for ch in self.channels.values():
            for md in ch.devices.values():
                devices.append(
                    {
                        "name": md.name,
                        "via": ch.label,
                        "active": md.active,
                        "battery": md.battery[0] if md.battery else None,
                        "error": md.error,
                        "controls": [
                            {
                                "cid": c.cid,
                                "key": cid_key(c.cid),
                                "label": cid_label(c.cid),
                                "divertable": c.divertable,
                                "gesture": c.raw_xy,
                            }
                            for c in md.controls
                        ],
                        "thumbwheel": md.device._features.get(Feature.THUMB_WHEEL) is not None,
                        "smartshift": any(
                            md.device._features.get(f) is not None
                            for f in (Feature.SMART_SHIFT, Feature.SMART_SHIFT_ENHANCED)
                        ),
                    }
                )
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"updated": time.time(), "devices": devices}, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(self.status_path)
        except OSError as e:
            log.debug("状態ファイルを書けませんでした: %s", e)

    # --- メインループ -------------------------------------------------------------

    def step(self, timeout: float = 0.2) -> None:
        """イベントを 1 回分処理する（テストからも呼ぶ）。"""
        try:
            ev = self.events.get(timeout=timeout)
        except queue.Empty:
            ev = None
        while ev is not None:
            kind = ev[0]
            if kind == "report":
                self.handle_report(ev[1], ev[2])
            elif kind == "dead":
                self._drop_channel(ev[1])
            elif kind == "reload":
                self.reload()
            elif kind == "discovered":
                self._open_new(ev[1])
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                ev = None
        self._run_scheduled()

    def run(self) -> None:
        log.info("mouse-remap を開始しました（Ctrl+C で終了）")
        self._rescan()
        if self._discover is not None:
            threading.Thread(target=self._discovery_loop, daemon=True).start()
        try:
            while not self._stop.is_set():
                self.step()
                self._health_check()
                self._poll_config()
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        for ch in list(self.channels.values()):
            for md in ch.devices.values():
                self.restore_device(md)
            try:
                ch.channel.close()
            except Exception:
                pass
        self.channels.clear()
        if self.status_path is not None:
            try:
                self.status_path.unlink()
            except OSError:
                pass
        log.info("終了しました（横取りしていたボタンは元に戻しました）")
