"""設定ファイル（TOML）の読み書き."""

from __future__ import annotations

import copy
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import actions
from .actions import NATIVE, Action
from .controls import cid_from_name, cid_key

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

APP_NAME = "mouse-remap"
MAIN_DIRECTIONS = ("up", "down", "left", "right")
DIAGONAL_DIRECTIONS = ("up_left", "up_right", "down_left", "down_right")
GESTURE_DIRECTIONS = MAIN_DIRECTIONS + DIAGONAL_DIRECTIONS
GESTURE_DISTANCE_RANGE = (0.2, 30)  # mm
GESTURES_SWITCH = "gestures"  # false にすると、そのボタンではジェスチャーを使わない（押したままドラッグできる）
BUTTON_KEYS = ("click",) + GESTURE_DIRECTIONS + (GESTURES_SWITCH,)

# エレコムのマウス（HUGE PLUS など）。Windows のマウスの操作を横取りして割り当てを変える
ELECOM = "elecom"
ELECOM_BUTTONS = ("middle", "back", "forward", "tilt_left", "tilt_right")  # 横取りできるボタン
ELECOM_KEYS = ("buttons", "app", "dpi")
ELECOM_DEFAULT_DPI = 1500  # ジェスチャーの距離（mm）を移動量に直すときの、マウスの分解能


class ConfigError(Exception):
    pass


# --- 置き場所 -------------------------------------------------------------------


def config_dir() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / APP_NAME


def default_config_path() -> Path:
    return config_dir() / "config.toml"


# --- 設定の中身 -------------------------------------------------------------------


@dataclass
class ButtonBinding:
    cid: int
    click: Any = NATIVE  # Action または NATIVE
    gestures: Dict[str, Action] = field(default_factory=dict)

    @property
    def diverted(self) -> bool:
        return self.click is not NATIVE or bool(self.gestures)

    @property
    def has_gestures(self) -> bool:
        return bool(self.gestures)


@dataclass
class ThumbwheelConfig:
    divert: bool = False
    invert: Optional[bool] = None
    up: Optional[Action] = None
    down: Optional[Action] = None
    step: int = 0  # 0 = 自動


@dataclass
class SmartShiftConfig:
    mode: str = "keep"  # keep / smartshift / ratchet / freespin
    sensitivity: int = 10
    torque: int = 0  # 0 = 変更しない


@dataclass
class Profile:
    buttons: Dict[int, ButtonBinding] = field(default_factory=dict)
    thumbwheel: ThumbwheelConfig = field(default_factory=ThumbwheelConfig)
    smartshift: SmartShiftConfig = field(default_factory=SmartShiftConfig)
    wheel_invert: Optional[bool] = None
    wheel_smooth: Optional[bool] = None
    dpi: int = 0  # 0 = 変更しない
    gesture_threshold: int = 50  # 旧形式: マウスの移動量（DPI によって距離が変わる）
    gesture_distance: Optional[float] = None  # ジェスチャーが効き始める距離（mm）。書いてあればこちらを使う
    show_gesture: bool = True  # ジェスチャーの向きと動作を画面に出す（Windows）


def _parse_action(value: Any, where: str, mac: bool, macros: Optional[Dict[str, Any]] = None):
    if isinstance(value, list):
        raise ConfigError(f'{where}: 複数の動作は [macros] にマクロとして書き、"macro:名前" で指定してください')
    if isinstance(value, bool) or not isinstance(value, (str, type(None))):
        raise ConfigError(f"{where}: 動作は文字列で書いてください（例: \"ctrl+c\"）")
    try:
        return actions.parse_action(value, mac, macros=macros)
    except ValueError as e:
        raise ConfigError(f"{where}: {e}") from None


def parse_macros(table: Any, mac: bool) -> Dict[str, actions.Macro]:
    """[macros] の各マクロ（名前 = ["手順", ...]）を読み込む。"""
    if not isinstance(table, dict):
        raise ConfigError('macros: [macros] の下に 名前 = ["ctrl+c", "wait:100", ...] の形で書いてください')
    result: Dict[str, actions.Macro] = {}
    for name, steps in table.items():
        if not isinstance(steps, list):
            raise ConfigError(f'macros.{name}: ["ctrl+c", "wait:100", "ctrl+v"] のように手順の一覧で書いてください')
        try:
            result[name] = actions.parse_macro_steps(name, steps, mac)
        except ValueError as e:
            raise ConfigError(f"macros.{name}: {e}") from None
    return result


def _parse_button(name: str, value: Any, mac: bool, macros: Optional[Dict[str, Any]] = None) -> ButtonBinding:
    cid = cid_from_name(name)
    if cid is None:
        raise ConfigError(f"buttons.{name}: 不明なボタン名です（`list` コマンドで確認できます）")
    binding = ButtonBinding(cid)
    if isinstance(value, dict):
        for key, spec in value.items():
            if key not in BUTTON_KEYS:
                raise ConfigError(f"buttons.{name}.{key}: 使えるのは {', '.join(BUTTON_KEYS)} です")
            if key == GESTURES_SWITCH:
                continue
            action = _parse_action(spec, f"buttons.{name}.{key}", mac, macros)
            if key == "click":
                binding.click = action
            elif action is not NATIVE:
                binding.gestures[key] = action
        if _bool_or_none(value, GESTURES_SWITCH, f"buttons.{name}") is False:
            # ジェスチャーを切る（CAD などで、押したままマウスを動かしてドラッグするため）
            binding.gestures.clear()
        # ジェスチャーを使うボタンは必ず横取りする。クリックが native なら、動かさずに離したときに
        # マウス本来のクリック（戻る・進む・ホイール押し込みなど）を代わりに送る
    else:
        binding.click = _parse_action(value, f"buttons.{name}", mac, macros)
    return binding


def _bool_or_none(table: Dict[str, Any], key: str, where: str) -> Optional[bool]:
    if key not in table:
        return None
    value = table[key]
    if isinstance(value, str) and value.lower() == "keep":
        return None
    if not isinstance(value, bool):
        raise ConfigError(f"{where}.{key}: true か false で書いてください")
    return value


def _int(table: Dict[str, Any], key: str, default: int, where: str, lo: int, hi: int) -> int:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ConfigError(f"{where}.{key}: {lo}〜{hi} の整数で書いてください")
    return value


def build_profile(data: Dict[str, Any], mac: Optional[bool] = None) -> Profile:
    if mac is None:
        mac = actions.IS_MAC
    profile = Profile()

    general = data.get("general", {})
    profile.gesture_threshold = _int(general, "gesture_threshold", 50, "general", 5, 2000)
    if "gesture_distance" in general:
        distance = general["gesture_distance"]
        if isinstance(distance, bool) or not isinstance(distance, (int, float)) or not GESTURE_DISTANCE_RANGE[0] <= distance <= GESTURE_DISTANCE_RANGE[1]:
            raise ConfigError(f"general.gesture_distance: {GESTURE_DISTANCE_RANGE[0]}〜{GESTURE_DISTANCE_RANGE[1]} の数（mm）で書いてください")
        profile.gesture_distance = float(distance)
    show = _bool_or_none(general, "show_gesture", "general")
    profile.show_gesture = True if show is None else show
    macros = parse_macros(data.get("macros", {}), mac)

    for name, value in data.get("buttons", {}).items():
        binding = _parse_button(name, value, mac, macros)
        profile.buttons[binding.cid] = binding

    tw = data.get("thumbwheel", {})
    mode = str(tw.get("mode", "native")).lower()
    if mode not in ("native", "actions"):
        raise ConfigError("thumbwheel.mode: native か actions です")
    profile.thumbwheel = ThumbwheelConfig(
        divert=mode == "actions",
        invert=_bool_or_none(tw, "invert", "thumbwheel"),
        up=_optional_action(tw.get("up"), "thumbwheel.up", mac, macros),
        down=_optional_action(tw.get("down"), "thumbwheel.down", mac, macros),
        step=_int(tw, "step", 0, "thumbwheel", 0, 10000),
    )

    ss = data.get("smartshift", {})
    ss_mode = str(ss.get("mode", "keep")).lower()
    if ss_mode not in ("keep", "smartshift", "ratchet", "freespin"):
        raise ConfigError("smartshift.mode: keep / smartshift / ratchet / freespin のどれかです")
    profile.smartshift = SmartShiftConfig(
        mode=ss_mode,
        sensitivity=_int(ss, "sensitivity", 10, "smartshift", 1, 50),
        torque=_int(ss, "torque", 0, "smartshift", 0, 100),
    )

    wheel = data.get("wheel", {})
    profile.wheel_invert = _bool_or_none(wheel, "invert", "wheel")
    profile.wheel_smooth = _bool_or_none(wheel, "smooth", "wheel")

    pointer = data.get("pointer", {})
    profile.dpi = _int(pointer, "dpi", 0, "pointer", 0, 32000)
    return profile


def _optional_action(value: Any, where: str, mac: bool, macros: Optional[Dict[str, Any]] = None) -> Optional[Action]:
    action = _parse_action(value, where, mac, macros)
    return None if action is NATIVE else action


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


APP_KEYS = ("buttons", "thumbwheel")  # アプリごとに変えられる項目
APP_THUMBWHEEL_KEYS = ("mode", "up", "down", "step")


def normalize_buttons(table: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """[buttons] を {名前: {click/up/down/left/right: 動作}} の形にそろえる。

    共通の設定とアプリごとの設定を「方向ごと」に重ねられるようにするため。
    別名（smartshift → shift など）も正式な名前にそろえる。
    """
    result: Dict[str, Dict[str, Any]] = {}
    for name, value in table.items():
        cid = cid_from_name(str(name))
        key = cid_key(cid) if cid is not None else str(name)
        entry = dict(value) if isinstance(value, dict) else {"click": value}
        result[key] = {**result.get(key, {}), **entry}
    return result


def _normalized(table: Dict[str, Any]) -> Dict[str, Any]:
    result = {k: v for k, v in table.items() if k not in ("device", "app")}
    if isinstance(result.get("buttons"), dict):
        result["buttons"] = normalize_buttons(result["buttons"])
    return result


def app_name_matches(key: str, app_name: str) -> bool:
    """設定の名前とアプリ名が同じか。大文字小文字と末尾の .exe は区別しない。"""

    def norm(value: str) -> str:
        value = value.strip().lower()
        return value[:-4] if value.endswith(".exe") else value

    return bool(app_name) and norm(key) == norm(app_name)


def _app_tables(table: Dict[str, Any], where: str) -> List[tuple]:
    apps = table.get("app", {})
    if not isinstance(apps, dict):
        raise ConfigError(f"{where}app: [app.\"アプリ名\"] の形で書いてください")
    result = []
    for name, app in apps.items():
        place = f"{where}app.{name}"
        if not isinstance(app, dict):
            raise ConfigError(f"{place}: テーブルで書いてください")
        for key in app:
            if key not in APP_KEYS:
                hint = ""
                if isinstance(app[key], dict):
                    hint = f'（名前に「.」があるときは [app."{name}.{key}".buttons] のように "" で囲んでください）'
                raise ConfigError(f"{place}.{key}: アプリごとに設定できるのは buttons と thumbwheel だけです{hint}")
        for key in app.get("thumbwheel", {}):
            if key not in APP_THUMBWHEEL_KEYS:
                raise ConfigError(
                    f"{place}.thumbwheel.{key}: アプリごとに設定できるのは {', '.join(APP_THUMBWHEEL_KEYS)} です"
                )
        result.append((name, _normalized(app)))
    return result


def _check_elecom_buttons(table: Any, where: str) -> None:
    if not isinstance(table, dict):
        raise ConfigError(f"{where}: テーブルで書いてください")
    for name in table:
        cid = cid_from_name(str(name))
        if cid is None or cid_key(cid) not in ELECOM_BUTTONS:
            raise ConfigError(f"{where}.{name}: エレコムのマウスで変えられるのは {', '.join(ELECOM_BUTTONS)} です")


def _elecom_tables(data: Dict[str, Any]) -> tuple:
    """[elecom] を読む。(共通の割り当ての元, [(アプリ名, アプリの割り当て)], DPI)"""
    table = data.get(ELECOM, {})
    if not isinstance(table, dict):
        raise ConfigError("elecom: [elecom] の形で書いてください")
    for key in table:
        if key not in ELECOM_KEYS:
            raise ConfigError(f"elecom.{key}: [elecom] に書けるのは {', '.join(ELECOM_KEYS)} です")
    dpi = _int(table, "dpi", ELECOM_DEFAULT_DPI, ELECOM, 100, 32000)
    buttons = table.get("buttons", {})
    _check_elecom_buttons(buttons, "elecom.buttons")
    base = {k: data[k] for k in ("general", "macros") if k in data}
    base["buttons"] = normalize_buttons(buttons)
    apps = []
    app_tables = table.get("app", {})
    if not isinstance(app_tables, dict):
        raise ConfigError('elecom.app: [elecom.app."アプリ名".buttons] の形で書いてください')
    for name, app in app_tables.items():
        place = f"elecom.app.{name}"
        if not isinstance(app, dict):
            raise ConfigError(f"{place}: テーブルで書いてください")
        for key in app:
            if key != "buttons":
                raise ConfigError(f"{place}.{key}: アプリごとに設定できるのは buttons だけです")
        _check_elecom_buttons(app.get("buttons", {}), f"{place}.buttons")
        apps.append((name, {"buttons": normalize_buttons(app.get("buttons", {}))}))
    return base, apps, dpi


class Config:
    """読み込んだ設定。

    重ねる順番: 共通の設定 → [device."マウス名"] → [app."アプリ名"]
    アプリの設定で決めていないボタン（方向）は、共通の設定がそのまま使われる。
    """

    def __init__(self, data: Dict[str, Any], mac: Optional[bool] = None):
        self.data = data
        self.mac = actions.IS_MAC if mac is None else mac
        self._base = _normalized(data)
        self._apps = _app_tables(data, "")
        self._overrides: List[tuple] = []
        devices = data.get("device", {})
        if not isinstance(devices, dict):
            raise ConfigError('device: [device."マウス名"] の形で書いてください')
        for name, table in devices.items():
            if not isinstance(table, dict):
                raise ConfigError(f"device.{name}: テーブルで書いてください")
            self._overrides.append((name.lower(), _normalized(table), _app_tables(table, f"device.{name}.")))
        self._cache: Dict[tuple, Profile] = {}
        self._elecom_base, self._elecom_apps, self._elecom_dpi = _elecom_tables(data)
        # 書式の誤りは読み込み時にまとめて検出する
        build_profile(self._base, self.mac)
        for app_name, app in self._apps:
            build_profile(deep_merge(self._base, app), self.mac)
        for _, table, apps in self._overrides:
            merged = deep_merge(self._base, table)
            build_profile(merged, self.mac)
            for app_name, app in self._apps + apps:
                build_profile(deep_merge(merged, app), self.mac)
        for app_name in [None] + self.elecom_app_names():
            self.elecom_profile(app_name)

    def app_names(self) -> List[str]:
        names = [n for n, _ in self._apps]
        for _, _, apps in self._overrides:
            names += [n for n, _ in apps if n not in names]
        return names

    def has_app_settings(self) -> bool:
        return bool(self.app_names())

    # --- エレコムのマウス -----------------------------------------------------------

    def has_elecom(self) -> bool:
        """[elecom] に、横取りが必要な割り当てがあるか。"""
        if not isinstance(self.data.get(ELECOM), dict):
            return False
        return any(
            binding.diverted
            for app in [None] + self.elecom_app_names()
            for binding in self.elecom_profile(app).buttons.values()
        )

    def elecom_app_names(self) -> List[str]:
        return [n for n, _ in self._elecom_apps]

    def matching_elecom_app(self, app_name: Optional[str]) -> Optional[str]:
        if not app_name:
            return None
        for name, _ in self._elecom_apps:
            if app_name_matches(name, app_name):
                return name
        return None

    def elecom_dpi(self) -> int:
        return self._elecom_dpi

    def elecom_profile(self, app_name: Optional[str] = None) -> Profile:
        """エレコムのマウスの割り当て。MX Master などの [buttons] とは別で、[elecom.buttons] から作る。

        [general]（ジェスチャーの距離・表示）と [macros] は共通のものを使う。
        """
        key = (ELECOM, self.matching_elecom_app(app_name))
        if key not in self._cache:
            merged = self._elecom_base
            for name, table in self._elecom_apps:
                if name == key[1]:
                    merged = deep_merge(merged, table)
            self._cache[key] = build_profile(merged, self.mac)
        return self._cache[key]

    def _merged(self, device_name: str, app_name: Optional[str]) -> Dict[str, Any]:
        merged = self._base
        apps = list(self._apps)
        lname = device_name.lower()
        for name, table, device_apps in self._overrides:
            if name in lname:
                merged = deep_merge(merged, table)
                apps += device_apps
        if app_name:
            for name, table in apps:
                if app_name_matches(name, app_name):
                    merged = deep_merge(merged, table)
        return merged

    def matching_app(self, device_name: str, app_name: Optional[str]) -> Optional[str]:
        """そのアプリ用の設定があれば、設定ファイル上の名前を返す。"""
        if not app_name:
            return None
        lname = device_name.lower()
        apps = list(self._apps)
        for name, _table, device_apps in self._overrides:
            if name in lname:
                apps += device_apps
        for name, _ in apps:
            if app_name_matches(name, app_name):
                return name
        return None

    def profile_for(self, device_name: str, app_name: Optional[str] = None) -> Profile:
        key = (device_name.lower(), self.matching_app(device_name, app_name))
        if key not in self._cache:
            self._cache[key] = build_profile(self._merged(device_name, key[1]), self.mac)
        return self._cache[key]


def parse_config_text(text: str, mac: Optional[bool] = None) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"設定ファイルの書式が正しくありません: {e}") from None
    return Config(data, mac)


def load_config(path: Path, mac: Optional[bool] = None) -> Config:
    if not path.exists():
        write_default_config(path, mac)
    return parse_config_text(path.read_text(encoding="utf-8"), mac)


def write_default_config(path: Path, mac: Optional[bool] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(default_config_text(actions.IS_MAC if mac is None else mac), encoding="utf-8")


# --- 書き出しと読み込み（バックアップや別の PC への移行用） ---------------------------

EXPORT_HEADER = """\
# mouse-remap の設定（{when} に書き出し）
# 読み込むには、設定画面の「設定を読み込む…」か、次のコマンドを使います:
#   python -m mouse_remap import このファイル
"""


def export_header() -> str:
    return EXPORT_HEADER.format(when=time.strftime("%Y-%m-%d %H:%M"))


def default_export_name() -> str:
    return f"mouse-remap-config-{time.strftime('%Y%m%d')}.toml"


def read_config_file(path: Path) -> str:
    # メモ帳で保存したファイルの BOM も受け付ける
    return path.read_text(encoding="utf-8-sig")


def export_config(path: Path, dest: Path) -> Path:
    """いまの設定ファイルを、コメントも含めてそのまま書き出す。

    設定に誤りがあれば ConfigError（書き出さない）。dest がフォルダーなら、その中に日付入りの名前で書く。
    """
    text = read_config_file(path) if path.exists() else default_config_text(actions.IS_MAC)
    parse_config_text(text)
    if dest.is_dir():
        dest = dest / default_export_name()
    dest.write_text(text, encoding="utf-8")
    return dest


def install_config(text: str, path: Path) -> Optional[Path]:
    """text を確認してから設定ファイルにする。前の設定は .bak に残し、その場所を返す。

    書式や内容に誤りがあれば ConfigError で、設定ファイルは変更しない。
    """
    parse_config_text(text)
    backup: Optional[Path] = None
    if path.exists():
        backup = path.with_suffix(".bak")
        try:
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            backup = None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return backup


def import_config(src: Path, path: Path) -> Optional[Path]:
    """書き出した設定ファイルを読み込んで、いまの設定と置き換える（前の設定は .bak に残す）。"""
    try:
        text = read_config_file(src)
    except UnicodeDecodeError:
        raise ConfigError(f"{src.name}: 文字コードが UTF-8 ではありません（mouse-remap の設定ファイルではないかもしれません）") from None
    return install_config(text, path)


def default_config_text(mac: bool) -> str:
    gesture_down = "app_expose" if mac else "show_desktop"
    return f"""\
# mouse-remap 設定ファイル
# 保存すると、動いている mouse-remap が数秒以内に読み込み直します。
#
# 動作の書き方:
#   "native"        変更しない（マウス本来の動作）
#   "none"          何もしない（ボタンを無効化）
#   "ctrl+c"        キーの組み合わせ（win / cmd / ctrl / alt / shift / f1〜f20 / left など）
#   "copy"          プリセット（一覧は README を参照。OS に合わせたキーに変換されます）
#   "mouse:middle"  マウスボタン（left / right / middle / back / forward / double）
#   "scroll:left"   スクロール（up / down / left / right）
#   "zoom:in"       拡大（zoom:out で縮小）
#   "run:notepad"   コマンドを実行
#   "text:お疲れさまです"  文字列を入力
#   "macro:名前"    下の [macros] に書いたマクロ（複数の動作を順番に実行）

[general]
# ジェスチャーが効き始める距離（mm）。マウスを実際に動かす距離で、カーソルの速さや DPI を変えても変わりません
gesture_distance = 1.5
# ジェスチャーを認識したら、向き（上下左右・斜め）と動作を画面に表示する（Windows）
show_gesture = true

[buttons]
back = "native"       # 戻るボタン
forward = "native"    # 進むボタン
middle = "native"     # ホイール押し込み
shift = "native"      # ホイール後ろのボタン（native のままならラチェット/フリースピン切替）

# ジェスチャーボタン（親指の付け根）: 押してマウスを動かした方向で動作が変わる
# 斜め（up_left / up_right / down_left / down_right）も割り当てられます。割り当てのない斜めは、近い上下左右になります
# gestures = false にすると、そのボタンではジェスチャーを使いません（CAD などで、押したままドラッグするとき）
[buttons.gesture]
click = "task_view"
up = "task_view"
down = "{gesture_down}"
left = "desktop_left"
right = "desktop_right"

# MX Master 4 の親指前方のパネルなど、ほかのボタンも名前か番号で指定できます。
# `python -m mouse_remap list` で使えるボタンの一覧を表示できます。
# [buttons.haptic]
# click = "screenshot"

[thumbwheel]
mode = "native"       # native: 横スクロール（標準） / actions: 下の up/down を実行
# invert = false      # 横スクロールの向きを反転
up = "prev_tab"       # mode = "actions" のとき、上（奥）へ回したときの動作
down = "next_tab"     # mode = "actions" のとき、下（手前）へ回したときの動作
step = 0              # 1 回の動作に必要な回転量（0 = 自動）

[smartshift]
mode = "keep"         # keep（変更しない） / smartshift / ratchet（常にカリカリ） / freespin（常に高速）
sensitivity = 10      # smartshift のとき、高速回転に切り替わる速さ（1〜50）

[wheel]
# invert = false      # 縦スクロールの向きを反転
# smooth = true       # 高解像度（なめらか）スクロール

[pointer]
dpi = 0               # ポインターの速さ（DPI）。0 = 変更しない（例: 1000, 1600, 2000）

# マクロ: 複数の動作を順番に実行します。ボタンには "macro:名前" で割り当てます。
# 手順には上の「動作の書き方」のどれでも使えるほか、"wait:200" で 200 ミリ秒待てます。
# 設定画面の「マクロ」タブで、キー操作を記録して作ることもできます。
# [macros]
# "コピーして隣へ貼り付け" = ["ctrl+c", "wait:100", "alt+tab", "wait:300", "ctrl+v"]
# "署名" = ["text:お疲れさまです。", "enter", "text:よろしくお願いいたします。"]

# アプリごとの設定（Logi Options+ の「アプリ固有の設定」と同じ）
# そのアプリで書かなかったボタン・方向には、上の共通の設定が使われます。
# 名前は Windows では実行ファイル名（例: "EXCEL.EXE"、"chrome.exe"）、Mac ではアプリ名（例: "Microsoft Excel"）。
# 動いているアプリの名前は、設定画面の「アプリを追加」で確認できます。
# アプリごとに変えられるのは [buttons] と [thumbwheel]（mode / up / down / step）です。
# [app."EXCEL.EXE".buttons]
# back = "undo"
# forward = "redo"
#
# [app."chrome.exe".thumbwheel]
# mode = "actions"
# up = "prev_tab"
# down = "next_tab"

# デバイスごとの上書き。名前の一部で指定します（例: "MX Master 4"）
# [device."MX Master 4".buttons]
# back = "copy"
# forward = "paste"

# エレコムのマウス（HUGE PLUS など。Windows のみ）。上の [buttons] とは別に割り当てます。
# 変えられるのは middle / back / forward / tilt_left / tilt_right です。
# [elecom.buttons]
# back = "undo"
# tilt_left = "prev_tab"
# [elecom.app."chrome.exe".buttons]
# back = "prev_tab"
"""


# --- 書き出し（GUI から保存するとき用） -------------------------------------------


def _toml_key(key: str) -> str:
    if key and all(c.isascii() and (c.isalnum() or c in "_-") for c in key):
        return key
    return _toml_value(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
        return f'"{escaped}"'
    if isinstance(value, list):
        items = [_toml_value(v) for v in value]
        if len(items) <= 3 and sum(len(i) for i in items) < 60:
            return "[" + ", ".join(items) + "]"
        return "[\n" + "".join(f"    {i},\n" for i in items) + "]"
    raise TypeError(f"TOML に書けない値です: {value!r}")


def dump_toml(data: Dict[str, Any], header: str = "") -> str:
    lines: List[str] = [header.rstrip()] if header else []

    def emit_table(path: List[str], table: Dict[str, Any]) -> None:
        scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
        tables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
        if path and (scalars or not tables):
            if lines:
                lines.append("")
            lines.append("[" + ".".join(_toml_key(p) for p in path) + "]")
        for k, v in scalars:
            lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
        for k, v in tables:
            emit_table(path + [k], v)

    emit_table([], data)
    return "\n".join(lines) + "\n"
