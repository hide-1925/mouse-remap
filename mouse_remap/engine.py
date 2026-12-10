"""イベント処理の本体: デバイスに設定を書き込み、ボタン/ジェスチャー/サムホイールを動作に変える."""

from __future__ import annotations

import collections
import contextlib
import json
import logging
import math
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from . import hidpp
from .actions import MACRO_STEP_GAP, NATIVE, Action, Macro, MouseButton, Output, Wait, describe
from .config import ButtonBinding, Config, ConfigError, Profile, load_config
from .controls import cid_key, cid_label
from .hidpp import Bus, ControlInfo, Device, Feature, HidppError

log = logging.getLogger(__name__)

RECONNECT_DELAY = 0.2  # 再接続の通知からデバイスに設定を書き込むまでの待ち
RECONNECT_RETRIES = (0.3, 0.6, 1.2, 2.5, 5.0)  # まだ応答がないときに、もう一度試すまでの待ち
HEALTH_INTERVAL = 30.0  # 設定が消えていないか確認する間隔
RESCAN_INTERVAL = 5.0  # 新しいレシーバー/マウスを探す間隔
SLOT_PROBE_INTERVAL = 60.0  # レシーバーの空きスロットを確認する間隔
CONFIG_POLL_INTERVAL = 2.0
FAST_RESCAN_INTERVAL = 1.0  # レシーバーが外れた直後（PC のスリープ復帰など）は、こまめに探す
FAST_RESCAN_PERIOD = 30.0


# 横取りしたボタンが「標準の動作」のときに代わりに送るマウスボタン
NATIVE_MOUSE_BUTTONS = {0x0050: "left", 0x0051: "right", 0x0052: "middle", 0x0053: "back", 0x0056: "forward"}
SHIFT_BUTTON = 0x00C4
TILT_BUTTONS = {0x005B: -1, 0x005D: 1}  # ホイールのチルト → 横スクロールの向き
TILT_GAP = 0.35  # チルトを倒したままのとき、この間隔より短く続く通知は 1 回の操作とみなす
ELECOM_NAME = "エレコムのマウス"
# 横取りしたままでも「標準の動作」を代わりに出せるボタン
EMULATED_NATIVE = frozenset(NATIVE_MOUSE_BUTTONS) | {SHIFT_BUTTON}
SLOW_PRESS = 0.05  # ボタンを押してから動作するまでにこれ以上かかったら、原因をログに残す
SLOW_WORK = 0.02  # これ以上かかった処理を覚えておく（遅れた原因として出すため）
STATUS_MIN_INTERVAL = 1.0  # 状態ファイルを書く間隔の下限
RECENT_APPS = 20
MAX_QUEUED_MACROS = 20


class _EngineOutput(Output):
    """動作の実行用の出力。マクロだけは Engine のメインループで 1 手順ずつ実行する。"""

    def __init__(self, engine: "Engine"):
        self.engine = engine

    def key_down(self, key: str) -> None:
        self.engine.output.key_down(key)

    def key_up(self, key: str) -> None:
        self.engine.output.key_up(key)

    def mouse_down(self, button: str) -> None:
        self.engine.output.mouse_down(button)

    def mouse_up(self, button: str) -> None:
        self.engine.output.mouse_up(button)

    def scroll(self, dx: int, dy: int) -> None:
        self.engine.output.scroll(dx, dy)

    def type_text(self, text: str) -> None:
        self.engine.output.type_text(text)

    def run(self, command: str) -> None:
        self.engine.output.run(command)

    def sleep(self, seconds: float) -> None:
        self.engine.output.sleep(seconds)

    def play_macro(self, macro: Macro) -> None:
        self.engine.queue_macro(macro)


@dataclass
class GestureState:
    cid: int
    binding: Optional[ButtonBinding] = None  # 押した時点の割り当て（途中でアプリが変わっても使う）
    dx: int = 0
    dy: int = 0
    moved: bool = False  # 一度でも判定の移動量を超えた（離してもクリックにしない）
    shown: Optional[str] = None  # 画面に出している表示


# ジェスチャーの向き。角度（右 = 0 度、上 = 90 度）の順
DIRECTIONS_BY_ANGLE = ("right", "up_right", "up", "up_left", "left", "down_left", "down", "down_right")
DIRECTION_ARROWS = {
    "up": "↑", "down": "↓", "left": "←", "right": "→",
    "up_left": "↖", "up_right": "↗", "down_left": "↙", "down_right": "↘",
}
DIRECTION_NAMES = {
    "up": "上", "down": "下", "left": "左", "right": "右",
    "up_left": "左上", "up_right": "右上", "down_left": "左下", "down_right": "右下",
}


def gesture_direction(dx: int, dy: int, assigned: Iterable[str] = ()) -> str:
    """移動量からジェスチャーの向きを決める（dy は下向きが正）。

    斜めは、その斜めに動作が割り当ててあるときだけ使う。割り当てのない斜めは、近い上下左右にする。
    """
    angle = math.degrees(math.atan2(-dy, dx)) % 360
    direction = DIRECTIONS_BY_ANGLE[int((angle + 22.5) // 45) % 8]
    if "_" in direction and direction not in assigned:
        if abs(dx) >= abs(dy):
            direction = "right" if dx > 0 else "left"
        else:
            direction = "down" if dy > 0 else "up"
    return direction


class GestureDisplay:
    """ジェスチャーの向きと動作を画面に出す（何もしない版。Windows では gesture_display.py のものを使う）。"""

    def show(self, text: str, final: bool) -> None:
        pass

    def hide(self) -> None:
        pass


@dataclass
class ManagedDevice:
    channel_id: int
    number: int
    device: Optional[Device]  # エレコムのマウスでは None（HID++ ではなく、Windows のマウスの操作を横取りする）
    name: str = ""
    active: bool = False
    profile: Optional[Profile] = None  # いま前面のアプリに対する割り当て
    base_profile: Optional[Profile] = None  # 共通の設定（SmartShift・DPI などはこちら）
    controls: List[ControlInfo] = field(default_factory=list)
    diverted: Dict[int, bool] = field(default_factory=dict)  # 横取り中のボタン → raw XY も受け取るか
    pending_divert: bool = False  # ボタンを離してから横取りの設定を変える
    has_thumbwheel: bool = False
    thumbwheel_diverted: bool = False
    thumbwheel_invert: bool = False
    thumbwheel_auto_step: int = 15
    pressed: Set[int] = field(default_factory=set)
    held: Dict[int, Action] = field(default_factory=dict)
    gesture: Optional[GestureState] = None
    wheel_acc: int = 0
    last_check: float = 0.0
    battery: Optional[Tuple[int, bool]] = None
    error: str = ""
    # 名前・機能の番号・ボタンの一覧など、マウスが変わらない限り同じ情報を読み終えているか。
    # スリープからの復帰では読み直さずに使い、横取りの設定だけをすぐ書き込む。
    info_ok: bool = False
    dpi: Optional[int] = None  # いまのセンサーの DPI（ジェスチャーの距離を mm から移動量に直すため）
    thumbwheel_info: Optional[Dict[str, int]] = None
    # どれかのアプリの割り当てで横取りするボタン（標準の動作を代わりに出せるものだけ）。
    # アプリを切り替えるたびにマウスへ書き込まなくて済むよう、横取りしたままにする。
    keep_diverted: Set[int] = field(default_factory=set)
    wpid: Optional[bytes] = None  # レシーバーが知らせるマウスの種類（入れ替わりの検出用）
    elecom: bool = False  # エレコムのマウス（[elecom] の割り当てを使う）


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
        self._action_output = _EngineOutput(self)
        self._macros: "collections.deque[list]" = collections.deque()  # [マクロ, 次の手順の番号]
        self._macro_next = 0.0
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
        self._retries: Dict[Tuple[int, int], int] = {}  # 応答がなかったときに、あと何回試すか
        self._rescan_now = threading.Event()
        self._fast_rescan_until = 0.0  # time.monotonic() の値。この時刻までは FAST_RESCAN_INTERVAL で探す
        self._open_failed: Set[Tuple] = set()
        self._stop = threading.Event()
        self._config_mtime = self._mtime()
        self._last_config_poll = 0.0
        self.monitor: Optional[Callable[[str], None]] = None  # monitor コマンド用
        self.stop_requested: Optional[Callable[[], bool]] = None  # stop コマンドからの終了依頼
        self.app_provider: Optional[Callable[[], Optional[str]]] = None  # 前面のアプリ名を返す関数
        self.gesture_display: GestureDisplay = GestureDisplay()  # ジェスチャーの表示（Windows では画面に出す）
        self.current_app: Optional[str] = None
        self.recent_apps: List[str] = []  # 最近使ったアプリ（設定画面の「アプリを追加」用）
        self._app_watcher = None
        self.identity: Dict[str, Any] = {}  # 状態ファイルに書く、この常駐の版や場所（設定画面が見分けるため）
        self._status_dirty = False
        self._status_written = float("-inf")
        self._received_at: Optional[float] = None  # いま処理しているレポートを受け取った時刻（perf_counter）
        self._slow_work: "collections.deque[Tuple[str, float, float]]" = collections.deque(maxlen=30)
        # エレコムのマウス（Windows）。elecom_hook はマウスの操作を横取りする部品（winmouse.ElecomHook）
        self.elecom: Optional[ManagedDevice] = None
        self.elecom_hook = None
        # 横取りの部品を作る関数（post を受け取る）。Windows では winmouse.create_hook
        self.elecom_factory: Optional[Callable[[Callable[[tuple], None]], Any]] = None
        self.elecom_devices: List[str] = []  # つながっているエレコムのマウスの名前
        self._tilt_last: Dict[int, float] = {}
        self._elecom_announced = False

    # --- 外部からの操作 ---------------------------------------------------------

    def stop(self) -> None:
        self._stop.set()
        self._rescan_now.set()
        self.events.put(("wake",))

    def request_reload(self) -> None:
        self.events.put(("reload",))

    # --- チャネル（レシーバー / BT マウス）の管理 ----------------------------------

    def add_channel(self, channel, is_receiver: bool, label: str, key=None) -> ChannelState:
        cid = self._next_id
        self._next_id += 1
        bus = Bus(channel.write, lambda r, c=cid: self.events.put(("report", c, r, time.perf_counter())))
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
        while not self._stop.is_set():
            fast = time.monotonic() < self._fast_rescan_until
            self._rescan_now.wait(FAST_RESCAN_INTERVAL if fast else RESCAN_INTERVAL)
            self._rescan_now.clear()
            if self._stop.is_set():
                return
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
                # 復帰の直後などは何度も試すので、ログに残すのは最初の 1 回だけ
                log.log(logging.DEBUG if info.key in self._open_failed else logging.WARNING, "%s を開けませんでした: %s", info.label, e)
                self._open_failed.add(info.key)
                continue
            self._open_failed.discard(info.key)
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
        # PC のスリープ復帰やレシーバーの抜き差しなら、すぐにまた見つかるはずなので、しばらくこまめに探す
        self._fast_rescan_until = time.monotonic() + FAST_RESCAN_PERIOD
        self._rescan_now.set()

    # --- デバイスの初期化 -------------------------------------------------------

    def _schedule(self, channel_id: int, number: int, delay: float, retries: int = 0) -> None:
        """delay 秒後にマウスの設定を書き込む。retries: 応答がなければ、あと何回試すか。"""
        when = self.clock() + delay
        key = (channel_id, number)
        if key not in self._scheduled or self._scheduled[key] > when:
            self._scheduled[key] = when
        if retries:
            self._retries[key] = max(retries, self._retries.get(key, 0))

    def _run_scheduled(self) -> None:
        now = self.clock()
        due = [k for k, t in self._scheduled.items() if t <= now]
        for key in due:
            del self._scheduled[key]
            ch = self.channels.get(key[0])
            if ch is not None:
                with self._work("マウスへの設定の書き込み（接続・復帰・設定の保存）"):
                    self._setup_device(ch, key[1])

    def _setup_device(self, ch: ChannelState, number: int) -> None:
        key = (ch.id, number)
        retries = self._retries.pop(key, 0)
        md = ch.devices.get(number)
        if md is None:
            md = ManagedDevice(ch.id, number, Device(ch.bus, number))
        dev = md.device
        if not md.info_ok:
            dev.reset_cache()
        try:
            major, _minor = dev.ping(timeout=1.0 if ch.is_receiver else 2.0)
        except HidppError:
            if md.active:
                log.info("%s: オフライン", md.name or f"slot {number}")
            self._mark_inactive(md)
            if retries:
                # 起きた直後でまだ答えられないことがあるので、少し待ってもう一度
                delay = RECONNECT_RETRIES[len(RECONNECT_RETRIES) - retries]
                self._schedule(ch.id, number, delay, retries - 1)
            if number in ch.devices:
                self._write_status()
            return
        if major < 2:
            return
        ch.devices[number] = md
        first = not md.info_ok
        try:
            if md.info_ok and dev.query_feature_index(Feature.REPROG_CONTROLS_V4) != dev.feature_index(
                Feature.REPROG_CONTROLS_V4
            ):
                md.info_ok = False  # ファームウェアの更新などで中身が変わった
                dev.reset_cache()
            if not md.info_ok:
                self._read_device_info(md)
            md.diverted.clear()
            md.thumbwheel_diverted = False
            self._apply_profile(md)
            md.active = True
            md.info_ok = True
            md.error = ""
            md.last_check = self.clock()
            if first:  # 復帰のたびには読まない（ボタンを早く使えるように。電池は定期的に読む）
                try:
                    md.battery = dev.battery()
                except HidppError:
                    md.battery = None
                if not (md.base_profile and md.base_profile.dpi):
                    try:
                        md.dpi = dev.get_dpi()
                    except HidppError:
                        md.dpi = None
            log.info("%s: 設定を適用しました（横取り中のボタン: %s）", md.name, self._diverted_names(md))
        except HidppError as e:
            md.error = str(e)
            md.info_ok = False
            log.warning("%s: 設定の適用に失敗しました: %s", md.name or f"slot {number}", e)
            self._mark_inactive(md)
            self._schedule(ch.id, number, 5.0)
        self._write_status()

    def _read_device_info(self, md: ManagedDevice) -> None:
        """マウスが変わらない限り同じ情報（名前・機能の番号・ボタンの一覧）を読む。"""
        dev = md.device
        md.name = dev.name() if dev.has(Feature.DEVICE_NAME) else f"device {md.number}"
        for fid in (Feature.REPROG_CONTROLS_V4, Feature.THUMB_WHEEL, Feature.WIRELESS_DEVICE_STATUS):
            dev.feature_index(fid)  # イベントの解析に使うので先に調べておく
        md.controls = dev.controls() if dev.has(Feature.REPROG_CONTROLS_V4) else []
        md.thumbwheel_info = dev.thumbwheel_info()

    def _diverted_names(self, md: ManagedDevice) -> str:
        names = [cid_key(c) for c in sorted(md.diverted)]
        if md.thumbwheel_diverted:
            names.append("thumbwheel")
        return ", ".join(names) or "なし"

    def _apply_profile(self, md: ManagedDevice) -> None:
        dev = md.device
        base = self.config.profile_for(md.name)
        md.base_profile = base
        md.profile = self.config.profile_for(md.name, self.current_app)
        md.pending_divert = False
        self._release_all(md)
        md.keep_diverted = self._diverted_somewhere(md)

        controls = {c.cid: c for c in md.controls}
        for cid, binding in md.profile.buttons.items():
            if binding.diverted and cid not in controls:
                log.warning("%s: このマウスには %s がありません", md.name, cid_label(cid))
            elif cid in controls and binding.has_gestures and controls[cid].divertable and not controls[cid].raw_xy:
                log.warning("%s: %s はジェスチャーに対応していません", md.name, cid_label(cid))

        # サムホイール（向きは共通の設定だけ）
        info = md.thumbwheel_info
        md.has_thumbwheel = info is not None
        md.thumbwheel_invert = bool(base.thumbwheel.invert)
        if info is not None and info["diverted_res"]:
            md.thumbwheel_auto_step = max(1, round(info["diverted_res"] / 12))

        # ボタンとサムホイールの横取り（以前の設定やほかのソフトの設定も含めて、すべて書き直す）
        self._sync_diversion(md, force=True)

        # ここから下はマウス本体の設定なので、アプリごとには変えず共通の設定を使う
        profile = base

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
            md.dpi = dpi

    def _diverted_somewhere(self, md: ManagedDevice) -> Set[int]:
        """共通やどれかのアプリの割り当てで横取りする、標準の動作を代わりに出せるボタン。"""
        cids: Set[int] = set()
        for app in [None] + self.config.app_names():
            for cid, binding in self.config.profile_for(md.name, app).buttons.items():
                if binding.diverted and cid in EMULATED_NATIVE:
                    cids.add(cid)
        return cids

    def _desired_diversion(self, md: ManagedDevice) -> Tuple[Dict[int, bool], bool]:
        """いまの割り当てで横取りが必要なボタン（→ raw XY も必要か）と、サムホイールを横取りするか。"""
        wanted: Dict[int, bool] = {}
        profile = md.profile
        for c in md.controls:
            if not c.divertable:
                continue
            if self.monitor is not None:
                # 左右クリックまで横取りすると操作できなくなるので除外する
                if c.cid not in (0x0050, 0x0051):
                    wanted[c.cid] = c.raw_xy
                continue
            binding = profile.buttons.get(c.cid) if profile else None
            if binding is not None and binding.diverted:
                wanted[c.cid] = binding.has_gestures and c.raw_xy
            elif c.cid in md.keep_diverted:
                wanted[c.cid] = False  # このアプリでは標準の動作。押されたら代わりに出す
        thumb = md.has_thumbwheel and (self.monitor is not None or bool(profile and profile.thumbwheel.divert))
        return wanted, thumb

    def _sync_diversion(self, md: ManagedDevice, force: bool = False) -> None:
        """横取りの設定を、いまの割り当てに合わせる（変わったボタンだけ書き込む）。"""
        dev = md.device
        wanted, thumb = self._desired_diversion(md)
        for c in md.controls:
            if not c.divertable:
                continue
            want = wanted.get(c.cid)
            have = md.diverted.get(c.cid)
            if not force and want == have:
                continue
            if want is not None:
                dev.set_cid_reporting(c.cid, True, want)
                md.diverted[c.cid] = want
            else:
                dev.set_cid_reporting(c.cid, False)
                md.diverted.pop(c.cid, None)
        if md.has_thumbwheel and (force or thumb != md.thumbwheel_diverted):
            dev.set_thumbwheel(thumb, md.thumbwheel_invert)
            md.thumbwheel_diverted = thumb
            md.wheel_acc = 0
        md.pending_divert = False

    # --- アプリごとの設定 -------------------------------------------------------

    def set_app(self, name: Optional[str], defer: bool = False) -> None:
        """前面のアプリが変わったときに呼ぶ。各マウスの割り当てを切り替える。"""
        if not name or name == self.current_app:
            return
        self.current_app = name
        self._remember_app(name)
        for ch in self.channels.values():
            for md in ch.devices.values():
                if not md.active or md.profile is None:
                    continue
                profile = self.config.profile_for(md.name, name)
                if profile is md.profile:
                    continue  # 割り当てが同じ（どちらも共通の設定など）
                md.profile = profile
                log.info("%s: %s の割り当てに切り替えました", md.name, self._profile_label(md))
                if defer or md.pressed or md.gesture or md.held:
                    md.pending_divert = True
                else:
                    self._try_sync(md)
        self._apply_elecom(announce=True)
        self._write_status()

    def _remember_app(self, name: str) -> None:
        if name in self.recent_apps:
            self.recent_apps.remove(name)
        self.recent_apps.insert(0, name)
        del self.recent_apps[RECENT_APPS:]

    # --- 反応の遅れの記録 ---------------------------------------------------------

    @contextlib.contextmanager
    def _work(self, label: str):
        """時間のかかった処理を覚えておく（ボタンの反応が遅れたときに、原因としてログに出す）。"""
        start = time.perf_counter()
        try:
            yield
        finally:
            end = time.perf_counter()
            if end - start >= SLOW_WORK:
                self._slow_work.append((label, start, end))

    def _note_press_delay(self, md: ManagedDevice, cids: List[int]) -> None:
        if self._received_at is None:
            return
        now = time.perf_counter()
        delay = now - self._received_at
        if delay < SLOW_PRESS:
            return
        causes = [f"{label} {round((end - start) * 1000)} ms" for label, start, end in self._slow_work if end > self._received_at - 0.5]
        log.info(
            "%s: %s を押してから動作するまで %d ms かかりました（%s）",
            md.name,
            ", ".join(cid_key(c) for c in cids),
            round(delay * 1000),
            "その間の処理: " + "、".join(causes) if causes else "原因になる処理は見つかりません。PC が忙しかったのかもしれません",
        )

    def _try_sync(self, md: ManagedDevice) -> None:
        try:
            with self._work("アプリ切り替えでのマウスへの書き込み"):
                self._sync_diversion(md)
        except HidppError as e:
            log.info("%s: 割り当ての切り替えに失敗しました（次の接続時に設定します）: %s", md.name, e)
            self._mark_inactive(md)
            self._schedule(md.channel_id, md.number, RECONNECT_DELAY)

    def _refresh_app(self) -> None:
        """ボタンを押した瞬間の前面アプリを確かめる（切り替え直後に押した場合のため）。"""
        if self.app_provider is None or self.monitor is not None:
            return
        try:
            with self._work("前面のアプリの確認"):
                name = self.app_provider()
        except Exception:
            return
        if name and name != self.current_app:
            self.set_app(name, defer=True)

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
                md.device.set_thumbwheel(False, md.thumbwheel_invert)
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
                self._schedule(ch.id, number, RECONNECT_DELAY, len(RECONNECT_RETRIES))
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
                self._schedule(ch.id, md.number, RECONNECT_DELAY, len(RECONNECT_RETRIES))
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
        if md is not None:
            wpid = bytes(r[5:7]) if r[2] == 0x41 and len(r) >= 7 else None
            if r[2] == 0x40 or wpid != md.wpid:
                md.info_ok = False  # 別のマウスかもしれないので、次は全部読み直す
            md.wpid = wpid
        if connected:
            self._schedule(ch.id, number, RECONNECT_DELAY, len(RECONNECT_RETRIES))
        elif md is not None:
            if md.active:
                log.info("%s: 切断されました", md.name)
            self._mark_inactive(md)
            self._write_status()

    # --- ボタン -----------------------------------------------------------------

    def _on_buttons(self, md: ManagedDevice, cids: List[int]) -> None:
        now = set(cids)
        new = [c for c in cids if c not in md.pressed]
        if new:
            self._refresh_app()
        for cid in new:
            self._button_down(md, cid)
        if new:
            self._note_press_delay(md, new)
        for cid in [c for c in md.pressed if c not in now]:
            self._button_up(md, cid)
        md.pressed = now
        if md.pending_divert and not now and md.gesture is None and not md.held:
            self._try_sync(md)

    def _profile_label(self, md: ManagedDevice) -> str:
        """いま使っている割り当ての名前（ログ用）。共通の割り当てなら、そのときのアプリ名も付ける。"""
        if md.elecom:
            app = self.config.matching_elecom_app(self.current_app)
        else:
            app = self.config.matching_app(md.name, self.current_app)
        if app:
            return f"{app} 用"
        return f"共通（{self.current_app}）" if self.current_app else "共通"

    def _log_press(self, md: ManagedDevice, cid: int, what: str) -> None:
        """押したボタンで何をしたか。「反応しない」ときに、ボタンが届いていたかと、何をしたかを見られるように。"""
        log.info("%s: %s %s [%s の割り当て]", md.name, cid_key(cid), what, self._profile_label(md))

    def _binding(self, md: ManagedDevice, cid: int) -> Optional[ButtonBinding]:
        return md.profile.buttons.get(cid) if md.profile else None

    def _button_down(self, md: ManagedDevice, cid: int) -> None:
        if self.monitor is not None:
            self.monitor(f"[{md.name}] 押した: {cid_key(cid)} (0x{cid:04X}) {cid_label(cid)}")
            md.gesture = GestureState(cid)
            return
        binding = self._binding(md, cid)
        if binding is not None and binding.has_gestures:
            md.gesture = GestureState(cid, binding)
            return
        action = binding.click if binding is not None else NATIVE
        if action is NATIVE:
            # このアプリでは「標準の動作」。横取りしたままのボタンなので、本来の動作を代わりに出す
            if cid in NATIVE_MOUSE_BUTTONS:
                action = MouseButton(NATIVE_MOUSE_BUTTONS[cid])
            elif cid == SHIFT_BUTTON:
                self._toggle_ratchet(md)
                self._log_press(md, cid, "→ 標準の動作（ラチェットの切り替え）")
                return
            else:
                self._log_press(md, cid, "→ 標準の動作（代わりに出せないので何もしない）")
                return
            what = f"→ 標準の動作（{action.text}）"
        else:
            what = f"→ {action.text}"
        if action.holdable:
            self._do(action.press)
            md.held[cid] = action
        else:
            self._do(action.trigger)
        self._log_press(md, cid, what)

    def _toggle_ratchet(self, md: ManagedDevice) -> None:
        """モードシフトボタン本来の動作（ラチェット ⇔ フリースピン）を代わりに行う。"""
        try:
            state = md.device.get_smartshift()
            if state is not None:
                md.device.set_smartshift(1 if state.mode == 2 else 2, 0)
        except HidppError as e:
            log.debug("%s: ラチェットを切り替えられませんでした: %s", md.name, e)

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
            if g.moved and g.binding is not None:
                self._finish_gesture(md, g)
            elif g.binding is not None:
                moved = f"（移動 x={g.dx:+d}, y={g.dy:+d}）"
                if g.binding.click is not NATIVE:
                    self._do(g.binding.click.trigger)
                    what = f"→ {g.binding.click.text}"
                elif cid in NATIVE_MOUSE_BUTTONS:  # ジェスチャーだけ割り当てたボタンの、ふつうのクリック
                    action = MouseButton(NATIVE_MOUSE_BUTTONS[cid])
                    self._do(action.trigger)
                    what = f"→ 標準の動作（{action.text}）"
                elif cid == SHIFT_BUTTON:
                    self._toggle_ratchet(md)
                    what = "→ 標準の動作（ラチェットの切り替え）"
                else:
                    what = "→ 何もしない（クリックの割り当てなし）"
                self._log_press(md, cid, f"をクリック{moved}{what}")

    def _gesture_threshold(self, md: ManagedDevice) -> float:
        """ジェスチャーと判定する移動量（マウスの移動量の単位）。

        距離（mm）で設定してあれば、いまの DPI で移動量に直す。カーソルの速さ（OS の設定）は、
        マウスから届く移動量には関係しないので、DPI だけ見ればよい。
        """
        profile = md.base_profile or md.profile
        if profile is None:
            return 50
        if profile.gesture_distance is not None:
            return profile.gesture_distance / 25.4 * (md.dpi or 1000)
        return profile.gesture_threshold

    def _on_raw_xy(self, md: ManagedDevice, dx: int, dy: int) -> None:
        g = md.gesture
        if g is None:
            return
        g.dx += dx
        g.dy += dy
        if self.monitor is not None or g.binding is None:
            return
        threshold = self._gesture_threshold(md)
        far = math.hypot(g.dx, g.dy) >= threshold
        if not g.moved and not far:
            return
        g.moved = True
        # 離すまで向きは決めない。いまの向きと動作を画面に出す（戻すとキャンセル）
        if far:
            direction = gesture_direction(g.dx, g.dy, g.binding.gestures)
            text = f"{DIRECTION_ARROWS[direction]}  {describe(g.binding.gestures.get(direction))}"
        else:
            text = "×  キャンセル"
        if text != g.shown:
            g.shown = text
            self._show_gesture(md, text, final=False)

    def _finish_gesture(self, md: ManagedDevice, g: GestureState) -> None:
        """ジェスチャーボタンを離したとき。動かした向きの動作をする。"""
        moved = f"（移動 x={g.dx:+d}, y={g.dy:+d}）"
        if math.hypot(g.dx, g.dy) < self._gesture_threshold(md):
            self._show_gesture(md, "×  キャンセル", final=True)
            self._log_press(md, g.cid, f"を動かしてから戻した{moved}→ キャンセル（何もしない）")
            return
        assert g.binding is not None
        direction = gesture_direction(g.dx, g.dy, g.binding.gestures)
        action = g.binding.gestures.get(direction)
        if action is not None:
            self._do(action.trigger)
        self._show_gesture(md, f"{DIRECTION_ARROWS[direction]}  {describe(action)}", final=True)
        what = f"→ {action.text}" if action is not None else "→ 何もしない（この向きの割り当てなし）"
        self._log_press(md, g.cid, f"を押しながら{DIRECTION_NAMES[direction]}へ動かした{moved}{what}")

    def _show_gesture(self, md: ManagedDevice, text: str, final: bool) -> None:
        profile = md.base_profile or md.profile
        if profile is not None and not profile.show_gesture:
            return
        try:
            self.gesture_display.show(text, final)
        except Exception as e:  # 表示できなくても動作には関係ない
            log.debug("ジェスチャーを表示できませんでした: %s", e)

    # --- エレコムのマウス（Windows のマウスの操作を横取りする） ------------------------

    def start_elecom(self, hook) -> None:
        """エレコムのマウスの横取りを始める。hook は set_rules / close を持つもの（winmouse.ElecomHook）。"""
        self.elecom_hook = hook
        self.elecom = ManagedDevice(channel_id=0, number=0, device=None, name=ELECOM_NAME, active=True, elecom=True)
        self._apply_elecom()

    def _sync_elecom(self) -> None:
        """[elecom] に割り当てがあれば横取りを始め、なくなれば止める。"""
        wanted = self.monitor is not None or self.config.has_elecom()
        if wanted and self.elecom_hook is None and self.elecom_factory is not None:
            hook = self.elecom_factory(self.events.put)
            if hook is not None:
                log.info("エレコムのマウスのボタンの横取りを始めました")
                self.start_elecom(hook)
        elif not wanted and self.elecom_hook is not None:
            self._stop_elecom()
            log.info("エレコムのマウスの割り当てがないので、横取りをやめました")

    def _stop_elecom(self) -> None:
        hook, self.elecom_hook = self.elecom_hook, None
        self.elecom = None
        self.elecom_devices = []
        if hook is not None:
            try:
                hook.close()
            except Exception as e:
                log.debug("エレコムのマウスの横取りを止められませんでした: %s", e)

    def _apply_elecom(self, announce: bool = False) -> None:
        """いまのアプリに合わせて、エレコムのマウスの割り当てと、横取りするボタンを決め直す。"""
        md = self.elecom
        if md is None:
            return
        md.base_profile = self.config.elecom_profile(None)
        md.dpi = self.config.elecom_dpi()
        profile = self.config.elecom_profile(self.current_app)
        if profile is md.profile:
            return
        md.profile = profile
        if announce:
            log.info("%s: %s の割り当てに切り替えました", md.name, self._profile_label(md))
        if self.elecom_hook is not None:
            self.elecom_hook.set_rules(self.elecom_rules(profile), observe=self.monitor is not None)

    @staticmethod
    def elecom_rules(profile: Profile) -> Dict[int, Tuple[bool, bool]]:
        """ボタン → (横取りするか, ジェスチャーを使うか)。「標準の動作」のボタンは横取りしない（そのまま届く）。"""
        rules = {}
        for cid, binding in profile.buttons.items():
            gestures = binding.has_gestures and cid not in TILT_BUTTONS
            rules[cid] = (binding.click is not NATIVE or gestures, gestures)
        return rules

    def _on_elecom(self, ev: tuple) -> None:
        md = self.elecom
        kind = ev[1]
        if kind == "devices":
            if list(ev[2]) == self.elecom_devices and self._elecom_announced:
                return
            self._elecom_announced = True
            self.elecom_devices = list(ev[2])
            log.info("エレコムのマウス: %s", "、".join(self.elecom_devices) if self.elecom_devices else "見つかりません")
            self._write_status()
            return
        if md is None:
            return
        if kind == "down":
            self._refresh_app()
            md.pressed.add(ev[2])
            self._button_down(md, ev[2])
        elif kind == "up":
            md.pressed.discard(ev[2])
            self._button_up(md, ev[2])
        elif kind == "move":
            self._on_raw_xy(md, ev[2], ev[3])
        elif kind == "tilt":
            self._on_tilt(md, ev[2])

    def _on_tilt(self, md: ManagedDevice, cid: int) -> None:
        """ホイールのチルト。倒している間は通知が続くので、続いている間は 1 回の操作にする。"""
        if self.monitor is not None:
            self.monitor(f"[{md.name}] チルト: {cid_key(cid)} {cid_label(cid)}")
            return
        now = self.clock()
        first = now - self._tilt_last.get(cid, float("-inf")) > TILT_GAP
        self._tilt_last[cid] = now
        binding = self._binding(md, cid)
        if binding is None or binding.click is NATIVE:
            # 横取りの設定が切り替わる間に届いた通知。本来の横スクロールを代わりに出す
            self._do(lambda out: out.scroll(TILT_BUTTONS[cid], 0))
            return
        if not first:
            return
        self._refresh_app()
        binding = self._binding(md, cid) or binding
        self._do(binding.click.trigger)
        self._log_press(md, cid, f"→ {binding.click.text}")

    # --- サムホイール -------------------------------------------------------------

    def _on_thumbwheel(self, md: ManagedDevice, rotation: int, status: int) -> None:
        if self.monitor is not None:
            if rotation:
                self.monitor(f"[{md.name}] サムホイール: {rotation:+d}")
            return
        if md.profile is None or not md.thumbwheel_diverted or not md.profile.thumbwheel.divert:
            return
        if status == 1:
            md.wheel_acc = 0
        md.wheel_acc += rotation
        tw = md.profile.thumbwheel
        step = tw.step or md.thumbwheel_auto_step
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
            with self._work("キー操作・マウス操作の送信"):
                fn(self._action_output)
        except Exception as e:
            log.warning("動作の実行に失敗しました: %s", e)

    # --- マクロ -----------------------------------------------------------------

    def queue_macro(self, macro: Macro) -> None:
        """マクロを実行待ちに加える。押した順に 1 つずつ、メインループで実行する。"""
        if len(self._macros) >= MAX_QUEUED_MACROS:
            log.warning("マクロの実行待ちが多すぎるため、「%s」は実行しません", macro.name)
            return
        self._macros.append([macro, 0])
        self._run_macros()

    def _run_macros(self) -> None:
        now = self.clock()
        while self._macros and now >= self._macro_next:
            entry = self._macros[0]
            macro, i = entry
            if i >= len(macro.steps):
                self._macros.popleft()
                continue
            entry[1] = i + 1
            step = macro.steps[i]
            if isinstance(step, Wait):
                self._macro_next = now + step.ms / 1000
                continue
            try:
                step.trigger(self.output)
            except Exception as e:
                log.warning("マクロ「%s」の %d 番目（%s）で止まりました: %s", macro.name, i + 1, step.text, e)
                self._macros.popleft()
                continue
            self._macro_next = now + MACRO_STEP_GAP

    def _macro_wait(self, timeout: float) -> float:
        if not self._macros:
            return timeout
        return max(0.0, min(timeout, self._macro_next - self.clock()))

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
                    with self._work("定期確認（設定が消えていないか・電池）"):
                        lost = self._check_device(md)
                except HidppError:
                    log.info("%s: 応答がありません（スリープ中かもしれません）", md.name)
                    self._mark_inactive(md)
                    self._write_status()
                    continue
                if lost:
                    log.info("%s: 設定が初期化されていたので書き込み直します", md.name)
                    self._schedule(ch.id, md.number, 0.0)

    def _check_device(self, md: ManagedDevice) -> bool:
        """横取りの設定が消えていれば True。電池の残量も読み直す。応答がなければ HidppError。"""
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
        return lost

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
        if self.elecom is not None:
            self.elecom.profile = None
            self._apply_elecom()
        self._sync_elecom()
        for ch in self.channels.values():
            for md in ch.devices.values():
                if md.active:
                    self._schedule(ch.id, md.number, 0.0)

    def _write_status(self) -> None:
        """状態ファイルを書く予約をする（ボタンの処理を待たせないよう、イベントを処理し終えてから書く）。"""
        self._status_dirty = True

    def _flush_status(self) -> None:
        if self.status_path is None:
            self._status_dirty = False
            return
        if not self._status_dirty or self.clock() - self._status_written < STATUS_MIN_INTERVAL:
            return
        self._status_dirty = False
        self._status_written = self.clock()
        with self._work("状態ファイルの書き込み"):
            self._write_status_now()

    def _write_status_now(self) -> None:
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
                        "dpi": md.dpi,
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
            status = {
                "updated": time.time(),
                "process": self.identity,
                "app": self.current_app,
                "app_settings": self.config.matching_app("", self.current_app),
                "recent_apps": self.recent_apps,
                "devices": devices,
                "elecom": {"running": self.elecom_hook is not None, "devices": self.elecom_devices},
            }
            tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(self.status_path)
        except OSError as e:
            log.debug("状態ファイルを書けませんでした: %s", e)

    # --- メインループ -------------------------------------------------------------

    def step(self, timeout: float = 0.2) -> None:
        """イベントを 1 回分処理する（テストからも呼ぶ）。"""
        timeout = self._macro_wait(timeout)
        try:
            ev = self.events.get(timeout=timeout) if timeout > 0 else self.events.get_nowait()
        except queue.Empty:
            ev = None
        while ev is not None:
            kind = ev[0]
            if kind == "report":
                self._received_at = ev[3] if len(ev) > 3 else None
                self.handle_report(ev[1], ev[2])
                self._received_at = None
            elif kind == "dead":
                self._drop_channel(ev[1])
            elif kind == "reload":
                self.reload()
            elif kind == "discovered":
                self._open_new(ev[1])
            elif kind == "app":
                self.set_app(ev[1])
            elif kind == "elecom":
                self._on_elecom(ev)
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                ev = None
        self._run_scheduled()
        self._run_macros()
        self._flush_status()

    def run(self) -> None:
        log.info("mouse-remap を開始しました（Ctrl+C で終了）")
        if self.app_provider is not None and self.monitor is None:
            from .foreground import AppWatcher

            try:
                self.current_app = self.app_provider()
            except Exception:
                self.current_app = None
            if self.current_app:
                self._remember_app(self.current_app)
            self._app_watcher = AppWatcher(self.app_provider, lambda name: self.events.put(("app", name)))
            self._app_watcher.start()
        self._rescan()
        self._sync_elecom()
        self._write_status()  # マウスが見つからなくても、動いていることを設定画面に知らせる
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
        if self._app_watcher is not None:
            self._app_watcher.stop()
        self._stop_elecom()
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
