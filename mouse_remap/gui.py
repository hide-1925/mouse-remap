"""設定画面（tkinter）。保存すると、常駐中の mouse-remap が自動で読み込み直す.

Logi Options+ と同じように、「すべてのアプリ（共通）」の割り当てと、
アプリごとの割り当てを切り替えて編集できる。アプリ側で「共通の設定を使う」のままの
ボタン（方向）には、共通の割り当てが使われる。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import __version__, actions, service
from .gui_macro import build_macro_tab, rename_macro_refs
from .keyrecord import ask_keystroke, recording, split_spec
from .config import (
    DIAGONAL_DIRECTIONS,
    ELECOM,
    ELECOM_BUTTONS,
    GESTURE_DIRECTIONS,
    GESTURE_DISTANCE_RANGE,
    GESTURES_SWITCH,
    MAIN_DIRECTIONS,
    ConfigError,
    app_name_matches,
    config_dir,
    default_export_name,
    dump_toml,
    export_header,
    install_config,
    parse_config_text,
    read_config_file,
    write_default_config,
)
from .controls import cid_from_name, cid_key, cid_label

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

SEP = " — "
DEFAULT_BUTTONS = ["gesture", "back", "forward", "middle", "shift"]
DIRECTION_LABELS = {
    "click": "クリック", "up": "上へ", "down": "下へ", "left": "左へ", "right": "右へ",
    "up_left": "左上へ", "up_right": "右上へ", "down_left": "左下へ", "down_right": "右下へ",
}
GESTURES_OFF_LABEL = "このボタンではジェスチャーを使わない（押したままドラッグする。CAD など）"
COMMON_LABEL = "すべてのアプリ（共通）"
MOUSE_LOGI = "ロジクール（MX Master など）"
MOUSE_ELECOM = "エレコム（HUGE PLUS など）"
ELECOM_GESTURE_BUTTONS = ("middle", "back", "forward")  # 押しながらボールを転がすジェスチャーが使えるボタン
ELECOM_LABELS = {
    "middle": "ホイールボタン（ホイール押し込み）",
    "back": "戻るボタン",
    "forward": "進むボタン",
    "tilt_left": "ホイール左チルト",
    "tilt_right": "ホイール右チルト",
}
INHERIT_PREFIX = "↩ 共通の設定を使う"
THUMBWHEEL_MODES = {"native": "横スクロール（標準）", "actions": "下の動作を実行"}
OWN_PROCESS_NAMES = {"mouse-remap", "mouse-remap.exe", "mouse-remap-gui", "mouse-remap-gui.exe"}
# 前面になっても「アプリ」ではないもの（Windows のタスクバーやスタートメニューなど）
IGNORED_APPS = {
    "searchhost.exe",
    "searchapp.exe",
    "startmenuexperiencehost.exe",
    "shellexperiencehost.exe",
    "textinputhost.exe",
    "lockapp.exe",
    "applicationframehost.exe",
}

HEADER = """\
# mouse-remap 設定ファイル（設定画面から保存）
# 書き方は README を参照してください。保存すると数秒以内に反映されます。
"""


# --- 画面の表示と設定の値の変換（tkinter なしでテストできるように分けてある） ------------


def action_to_display(value: Optional[str], presets: Dict[str, str]) -> str:
    if value is None or value == "":
        value = "native"
    key = str(value).strip().lower()
    if key in presets:
        return f"{key}{SEP}{presets[key]}"
    if key.startswith("macro:"):
        return f"{str(value).strip()}{SEP}マクロ"
    return str(value)


def action_choices(presets: Dict[str, str], data: Dict[str, Any]) -> List[str]:
    """動作の一覧（プリセット + マクロ）。"""
    result = [f"{n}{SEP}{label}" for n, label in presets.items()]
    macros = data.get("macros", {})
    if isinstance(macros, dict):
        result += [action_to_display(f"macro:{name}", presets) for name in macros]
    return result


def inherit_display(common_value: Optional[str], presets: Dict[str, str]) -> str:
    return f"{INHERIT_PREFIX}（{action_to_display(common_value, presets)}）"


def display_to_action(text: str) -> Optional[str]:
    """画面の文字を設定の値に。「共通の設定を使う」は None（設定ファイルに書かない）。"""
    text = text.strip()
    if text.startswith(INHERIT_PREFIX):
        return None
    if SEP in text:
        return text.split(SEP, 1)[0].strip()
    return text or "native"


def gestures_off(table: Dict[str, Any], name: str) -> Optional[bool]:
    """そのボタンの「ジェスチャーを使わない」。書かれていなければ None。"""
    value = find_button(table, name)
    if isinstance(value, dict) and isinstance(value.get(GESTURES_SWITCH), bool):
        return value[GESTURES_SWITCH] is False
    return None


def gestures_switch_value(off: bool, common_off: bool, app_mode: bool) -> Optional[bool]:
    """「ジェスチャーを使わない」のチェックを、設定ファイルの gestures の値に。書かなくてよければ None。"""
    if not app_mode:
        return False if off else None
    if off == common_off:
        return None  # 共通の設定と同じ
    return not off


def gesture_distance_mm(general: Dict[str, Any], dpi: int) -> float:
    """設定のジェスチャーの距離（mm）。古い形式（移動量 gesture_threshold）なら、DPI で mm に直す。"""
    value = general.get("gesture_distance")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 1)
    counts = general.get("gesture_threshold", 50)
    if isinstance(counts, bool) or not isinstance(counts, (int, float)):
        counts = 50
    return round(counts / (dpi if dpi > 0 else 1000) * 25.4, 1)


def current_dpi(devices: List[Dict[str, Any]], configured: int) -> int:
    """マウスのいまの DPI（常駐が読んだ値）。わからなければ設定の値か 1000。"""
    for dev in devices:
        if isinstance(dev.get("dpi"), int) and dev["dpi"] > 0:
            return dev["dpi"]
    return configured if configured > 0 else 1000


def canonical_button(name: str) -> str:
    cid = cid_from_name(name)
    return cid_key(cid) if cid is not None else name


def find_button(table: Dict[str, Any], name: str) -> Any:
    """[buttons] から、別名（smartshift → shift など）も含めてボタンの設定を探す。"""
    for key, value in table.items():
        if key == name or canonical_button(key) == name:
            return value
    return None


def button_value(table: Dict[str, Any], name: str, key: str) -> Optional[str]:
    """ボタン name の click / up / down / left / right の設定。書かれていなければ None。"""
    value = find_button(table, name)
    if isinstance(value, dict):
        return value.get(key)
    if value is not None and key == "click":
        return value
    return None


def merge_buttons(old: Dict[str, Any], screen: Dict[str, Dict[str, Optional[str]]]) -> Dict[str, Any]:
    """画面の値で [buttons] を作り直す。

    値が None の方向は書かない（アプリの設定では「共通の設定を使う」）。
    画面に出ていないボタン（手で書いた設定）はそのまま残す。
    """
    result: Dict[str, Any] = {}
    for name, values in screen.items():
        kept = {k: v for k, v in values.items() if v is not None}
        if not kept:
            continue
        result[name] = kept["click"] if list(kept) == ["click"] else kept
    for key, value in old.items():
        if canonical_button(key) not in screen and key not in result:
            result[key] = value
    return result


def merge_table(old: Dict[str, Any], screen: Dict[str, Any]) -> Dict[str, Any]:
    """画面の値で表を更新する。None の項目は消し、画面にない項目は残す。"""
    result = {k: v for k, v in screen.items() if v is not None}
    for key, value in old.items():
        if key not in screen:
            result[key] = value
    return result


def app_targets(data: Dict[str, Any]) -> List[str]:
    """設定ファイルにあるアプリ（[app."名前"]）の一覧。"""
    apps = data.get("app", {})
    if not isinstance(apps, dict):
        return []
    return [name for name, table in apps.items() if isinstance(table, dict)]


def app_candidates(recent: Iterable[str], running: Iterable[str], exclude: Iterable[str] = ()) -> List[str]:
    """「アプリを追加」の候補。最近使ったアプリ → 開いているアプリの順。重複と自分自身は除く。"""
    skip = {n.lower() for n in OWN_PROCESS_NAMES} | IGNORED_APPS | {n.lower() for n in exclude}
    result: List[str] = []
    seen = set()
    for name in list(recent) + list(running):
        if not name or name.lower() in skip:
            continue
        norm = name.lower()[:-4] if name.lower().endswith(".exe") else name.lower()
        if norm in seen:
            continue
        seen.add(norm)
        result.append(name)
    return result


def is_candidate_app(name: str, exclude: Iterable[str] = ()) -> bool:
    """「アプリを追加」で自動で読み込んでよいアプリか（自分自身やタスクバーなどは除く）。"""
    return bool(app_candidates([name], [], exclude))


def read_status_data() -> Optional[Dict[str, Any]]:
    return service.read_status()


AUTOSTART_LABEL = "サインイン時に自動で開始（スタートアップ）" if sys.platform.startswith("win") else "ログイン時に自動で開始"


def _gui_state_path() -> Path:
    return config_dir() / "gui-state.json"


def load_gui_state() -> Dict[str, Any]:
    try:
        data = json.loads(_gui_state_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_gui_state(**values: Any) -> None:
    state = load_gui_state()
    state.update(values)
    try:
        _gui_state_path().parent.mkdir(parents=True, exist_ok=True)
        _gui_state_path().write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    except OSError:
        pass


def status_message(status: Optional[Dict[str, Any]], alive: bool, mismatch: Optional[str]) -> str:
    """設定画面のいちばん上に出す、常駐の状態。"""
    if not alive:
        return "⚠ 常駐プログラムが動いていません。「常駐を開始」を押すと割り当てが有効になります。"
    if mismatch:
        return f"⚠ {mismatch}。「常駐を再起動」を押すと、この画面と同じ mouse-remap に切り替わります。"
    devs = (status or {}).get("devices") or []
    if not devs:
        return "起動中：マウスが見つかりません（マウスを動かして起こしてください）"
    parts = []
    for d in devs:
        state = "接続中" if d.get("active") else "スリープ/切断"
        bat = f"・電池 {d['battery']}%" if d.get("battery") is not None else ""
        parts.append(f"{d.get('name')}（{state}{bat}）")
    return "起動中：" + " / ".join(parts)


def window_title() -> str:
    return f"mouse-remap 設定  ver {__version__}"


VERSION_LABEL = f"ver {__version__}"
WARNING_COLOR = "#c42b1c"
START_TIMEOUT = 10.0  # 常駐を開始してから、動き出すのを待つ秒数


def start_failure_message() -> str:
    """常駐を開始できなかったときのダイアログの文。"""
    details = service.start_failure_details()
    lines = ["mouse-remap の常駐が動き出しませんでした。"]
    if details:
        lines += ["", "記録されていた内容:", details]
    lines += [
        "",
        "次のファイルを送ってもらえれば原因を調べられます:",
        f"  {service.start_log_path()}",
        f"  {service.log_path()}",
    ]
    return "\n".join(lines)


def read_status() -> Tuple[List[Dict[str, Any]], bool]:
    data = read_status_data()
    if data is None:
        return [], False
    return data.get("devices", []), True


def button_names(config_data: Dict[str, Any], devices: List[Dict[str, Any]]) -> List[Tuple[str, bool]]:
    """(設定ファイルでの名前, ジェスチャー可) の一覧。"""
    names: Dict[str, bool] = {}
    for name in DEFAULT_BUTTONS:
        names[name] = name == "gesture"
    for dev in devices:
        for c in dev.get("controls", []):
            if c.get("divertable") and c.get("cid") not in (0x0050, 0x0051):
                key = c.get("key") or cid_key(c["cid"])
                names[key] = names.get(key, False) or bool(c.get("gesture"))
    tables = [config_data.get("buttons", {})]
    for app in app_targets(config_data):
        tables.append(config_data["app"][app].get("buttons", {}))
    for table in tables:
        if not isinstance(table, dict):
            continue
        for name, value in table.items():
            key = canonical_button(name)
            has_directions = isinstance(value, dict) and any(k in value for k in GESTURE_DIRECTIONS)
            names[key] = names.get(key, False) or has_directions
    return list(names.items())


def elecom_connected() -> List[str]:
    """つながっているエレコムのマウスの名前。"""
    try:
        import hid

        from .winmouse import ELECOM_VID

        infos = hid.enumerate(ELECOM_VID, 0)
    except Exception:
        return []
    names: List[str] = []
    for info in infos:
        name = (info.get("product_string") or "").strip() or f"PID {info.get('product_id', 0):04X}"
        if name not in names:
            names.append(name)
    return names


def elecom_button_names() -> List[Tuple[str, bool]]:
    """エレコムのマウスで変えられるボタン（設定ファイルでの名前, ジェスチャー可）。"""
    return [(name, name in ELECOM_GESTURE_BUTTONS) for name in ELECOM_BUTTONS]


def show_mouse_selector(data: Dict[str, Any], windows: Optional[bool] = None) -> bool:
    """「マウス」の切り替えを出すか。エレコムのマウスは Windows だけで使える。"""
    if windows is None:
        windows = sys.platform.startswith("win")
    return windows or isinstance(data.get(ELECOM), dict)


def _all_native(table: Any) -> bool:
    if not isinstance(table, dict):
        return False
    for value in table.values():
        if isinstance(value, dict):
            if not _all_native(value):
                return False
        elif value != "native":
            return False
    return True


def cleaned_for_save(data: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(data)
    for key in ("app", "macros"):
        if not result.get(key):
            result.pop(key, None)
    elecom = result.get(ELECOM)
    if isinstance(elecom, dict):
        elecom = dict(elecom)
        if not elecom.get("app"):
            elecom.pop("app", None)
        if elecom.get("buttons") is not None and _all_native(elecom["buttons"]) and "app" not in elecom:
            elecom.pop("buttons")  # 何も変えていなければ書かない
        if elecom:
            result[ELECOM] = elecom
        else:
            result.pop(ELECOM)
    return result


def _own_process_names() -> List[str]:
    names = [os.path.basename(sys.executable)]
    if actions.IS_MAC:
        names.append("Python")  # Mac で Python から開いた設定画面のアプリ名
    return names


def _activate_mac_app() -> None:
    """Mac でターミナルから開いたとき、設定画面が後ろに隠れないように前面に出す。"""
    try:
        from AppKit import NSApplication  # pynput が依存している pyobjc に含まれる

        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:
        pass


# --- 画面 ---------------------------------------------------------------------------


def run_gui(config_path: Path, notice: Optional[str] = None) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    if not config_path.exists():
        write_default_config(config_path)
    try:
        data: Dict[str, Any] = tomllib.loads(config_path.read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        data = {}
        load_error: Optional[str] = str(e)
    else:
        load_error = None

    presets = {name: label for name, label in actions.preset_choices()}
    choices = action_choices(presets, data)
    devices, running = read_status()

    root = tk.Tk()
    root.title(window_title())
    root.geometry("860x800")
    if actions.IS_MAC:
        # キーの記録中に Cmd+Q を押しても終了しないようにする
        root.createcommand("::tk::mac::Quit", lambda: None if recording["active"] else root.destroy())
        root.after(200, _activate_mac_app)
    style = ttk.Style(root)
    try:
        style.theme_use("vista" if "vista" in style.theme_names() else style.theme_use())
    except tk.TclError:
        pass

    # --- 状態表示 ---
    status_var = tk.StringVar()
    mine = service.identity()  # この設定画面と同じコピーの常駐か見分けるため
    try:
        if service.sync_autostart():
            notice = notice or "自動起動を、この mouse-remap（このフォルダー）で起動するように直しました。"
    except OSError:
        pass

    def current_mismatch() -> Optional[str]:
        if not service.is_running():
            return None
        return service.running_mismatch(read_status_data(), mine)

    def refresh_status(reschedule: bool = True) -> None:
        status = read_status_data()
        alive = status is not None and service.is_running()
        mismatch = service.running_mismatch(status, mine) if alive else None
        show_status(status_message(status, alive, mismatch))
        if reschedule:
            root.after(3000, refresh_status)

    def show_status(text: str) -> None:
        status_var.set(text)
        status_label.configure(foreground=WARNING_COLOR if text.startswith("⚠") else "")

    top = ttk.Frame(root, padding=(10, 8))
    top.pack(fill="x")
    status_label = ttk.Label(top, textvariable=status_var, wraplength=820)
    status_label.pack(anchor="w")
    service_row = ttk.Frame(top)
    service_row.pack(fill="x", pady=(6, 0))

    autostart_var = tk.BooleanVar(value=service.autostart_enabled())

    def ask_autostart() -> None:
        """初めて常駐を開始したときに 1 回だけ、自動起動にするか聞く。"""
        if autostart_var.get() or load_gui_state().get("autostart_asked"):
            return
        save_gui_state(autostart_asked=True)
        when = "Windows にサインインしたとき" if sys.platform.startswith("win") else "ログインしたとき"
        if messagebox.askyesno(
            "自動で開始",
            f"{when}も、自動で常駐を開始しますか？\n（あとから「{AUTOSTART_LABEL}」のチェックで変えられます）",
            parent=root,
        ):
            autostart_var.set(True)
            toggle_autostart()

    def watch_start(deadline: float, then=None) -> None:
        """起動した常駐が、この画面と同じコピーとして動き出したか確かめる。だめなら理由を見せる。"""
        status = read_status_data()
        if service.is_running() and status is not None and service.running_mismatch(status, mine) is None:
            refresh_status(reschedule=False)
            if then:
                then()
            return
        if time.monotonic() < deadline:
            root.after(500, lambda: watch_start(deadline, then))
            return
        refresh_status(reschedule=False)
        if service.is_running():
            return  # 動いてはいる（状態ファイルを書けない、など）。表示は上の状態欄に任せる
        messagebox.showerror("常駐を開始できませんでした", start_failure_message(), parent=root)

    def start_service() -> None:
        try:
            if current_mismatch():
                restart_service()
                return
            if service.is_running():
                refresh_status(reschedule=False)
                return
            service.start_background()
        except OSError as e:
            messagebox.showerror("起動できません", str(e))
            return
        show_status("常駐を開始しています…")
        root.after(500, lambda: watch_start(time.monotonic() + START_TIMEOUT, ask_autostart))

    def restart_service() -> None:
        try:
            if not service.restart_background():
                messagebox.showwarning("再起動", "動いている mouse-remap を終了できませんでした。")
                return
        except OSError as e:
            messagebox.showerror("起動できません", str(e))
            return
        show_status("常駐を起動し直しています…")
        root.after(500, lambda: watch_start(time.monotonic() + START_TIMEOUT))

    def stop_service() -> None:
        if service.is_running() and not service.request_stop():
            messagebox.showwarning("停止", "終了を確認できませんでした。")
        refresh_status(reschedule=False)

    def toggle_autostart() -> None:
        save_gui_state(autostart_asked=True)
        try:
            service.set_autostart(bool(autostart_var.get()))
        except OSError as e:
            messagebox.showerror("自動起動", str(e))
        autostart_var.set(service.autostart_enabled())

    ttk.Label(service_row, text=VERSION_LABEL, foreground="#555").pack(side="right")
    ttk.Button(service_row, text="常駐を開始", command=start_service).pack(side="left")
    ttk.Button(service_row, text="常駐を停止", command=stop_service).pack(side="left", padx=6)
    ttk.Button(service_row, text="常駐を再起動", command=restart_service).pack(side="left")
    ttk.Checkbutton(service_row, text=AUTOSTART_LABEL, variable=autostart_var, command=toggle_autostart).pack(
        side="left", padx=12
    )
    refresh_status()

    # --- 前面のアプリの見張り（「アプリを追加」で、使っているアプリを自動で読み込むため） ---
    from .foreground import ActiveAppTracker

    tracker = ActiveAppTracker()
    app_listeners: List[Any] = []

    def own_names() -> List[str]:
        return _own_process_names() + sorted(tracker.own_names)

    def poll_active() -> None:
        name = tracker.poll()
        if name and is_candidate_app(name, own_names()):
            for listener in list(app_listeners):
                listener(name)
        root.after(400, poll_active)

    root.after(400, poll_active)

    # --- タブ（ボタンの割り当て / マクロ） ---
    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=6)
    buttons_tab = ttk.Frame(notebook, padding=(4, 6, 4, 0))
    macro_tab = ttk.Frame(notebook)
    notebook.add(buttons_tab, text="ボタンの割り当て")
    notebook.add(macro_tab, text="マクロ")

    # --- 設定の対象（共通 / アプリごと） ---
    target_box = ttk.LabelFrame(buttons_tab, text="設定するマウスとアプリ", padding=(10, 6))
    target_box.pack(fill="x", padx=4, pady=(0, 4))
    mouse_row = ttk.Frame(target_box)
    ttk.Label(mouse_row, text="マウス").pack(side="left")
    mouse_cb = ttk.Combobox(mouse_row, state="readonly", width=30, values=[MOUSE_LOGI, MOUSE_ELECOM])
    mouse_cb.set(MOUSE_LOGI)
    mouse_cb.pack(side="left", padx=(6, 0))
    if show_mouse_selector(data):
        mouse_row.pack(fill="x", pady=(0, 6))
    target_row = ttk.Frame(target_box)
    target_row.pack(fill="x")
    target_cb = ttk.Combobox(target_row, state="readonly", width=40)
    target_cb.pack(side="left")
    add_btn = ttk.Button(target_row, text="アプリを追加…")
    add_btn.pack(side="left", padx=6)
    del_btn = ttk.Button(target_row, text="このアプリの設定を削除")
    del_btn.pack(side="left")
    probe_btn = ttk.Button(target_row, text="ボタンを調べる…")  # エレコムのマウスのときだけ出す
    target_note = tk.StringVar()
    ttk.Label(target_box, textvariable=target_note, wraplength=800, foreground="#555").pack(anchor="w", pady=(4, 0))

    # --- スクロールできる本体 ---
    outer = ttk.Frame(buttons_tab)
    outer.pack(fill="both", expand=True)
    canvas = tk.Canvas(outer, highlightthickness=0)
    scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    body = ttk.Frame(canvas, padding=10)
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=body, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")

    def scroll_body(units: int) -> None:
        if notebook.select() == str(buttons_tab):  # マクロのタブではスクロールしない
            canvas.yview_scroll(units, "units")

    canvas.bind_all("<MouseWheel>", lambda e: scroll_body(int(-e.delta / 120) or (-1 if e.delta > 0 else 1)))
    canvas.bind_all("<Button-4>", lambda e: scroll_body(-1))  # Linux
    canvas.bind_all("<Button-5>", lambda e: scroll_body(1))

    def combo(parent, width: int = 50) -> ttk.Combobox:
        return ttk.Combobox(parent, values=choices, width=width)

    def record_into(cb: ttk.Combobox) -> None:
        """「キー登録…」: キーを押して、その組み合わせを割り当てる。"""
        current = display_to_action(cb.get())
        initial = current if current and split_spec(current)[1] else None
        spec = ask_keystroke(root, initial, mac=actions.IS_MAC)
        if spec:
            cb.set(action_to_display(spec, presets))

    def record_button(parent, cb: ttk.Combobox) -> ttk.Button:
        return ttk.Button(parent, text="キー登録…", command=lambda: record_into(cb))

    def fill_combo(cb: ttk.Combobox, value: Optional[str], common_value: Optional[str], app_mode: bool) -> None:
        """アプリの設定では、先頭に「共通の設定を使う（共通での動作）」を置く。"""
        if app_mode:
            inherit = inherit_display(common_value, presets)
            cb.configure(values=[inherit] + choices)
            cb.set(inherit if value is None else action_to_display(value, presets))
        else:
            cb.configure(values=choices)
            cb.set(action_to_display(value, presets))

    def set_enabled(widget, enabled: bool) -> None:
        for child in widget.winfo_children():
            try:
                child.state(["!disabled"] if enabled else ["disabled"])
            except (AttributeError, tk.TclError):
                pass
            set_enabled(child, enabled)

    # --- ボタン ---
    btn_frame = ttk.LabelFrame(
        body, text="ボタンの割り当て（一覧から選ぶか、「キー登録…」でキーを押して登録。ctrl+shift+t のように入力もできます）", padding=8
    )
    btn_frame.pack(fill="x", pady=(0, 10))
    button_widgets: Dict[str, Dict[str, ttk.Combobox]] = {}

    gesture_off_vars: Dict[str, tk.BooleanVar] = {}  # 「ジェスチャーを使わない」
    diagonal_vars: Dict[str, tk.BooleanVar] = {}  # 「斜めも割り当てる」（斜めの行を出す）
    diagonal_rows: Dict[str, List[Any]] = {}
    direction_rows: Dict[str, List[Any]] = {}

    def update_gesture_rows(name: str) -> None:
        """斜めの行の表示と、ジェスチャーを使わないときに向きの行を無効にする。"""
        off = gesture_off_vars[name].get()
        show_diagonal = diagonal_vars[name].get()
        for widget in diagonal_rows[name]:
            if show_diagonal:
                widget.grid()
            else:
                widget.grid_remove()
        for widget in direction_rows[name]:
            try:
                widget.state(["disabled"] if off else ["!disabled"])
            except tk.TclError:
                pass

    def build_rows(names: List[Tuple[str, bool]], labels: Dict[str, str]) -> None:
        """ボタンの行を作り直す（マウスを切り替えたとき）。"""
        for child in btn_frame.winfo_children():
            child.destroy()
        for table in (button_widgets, gesture_off_vars, diagonal_vars, diagonal_rows, direction_rows):
            table.clear()
        row = 0
        for name, gesture_capable in names:
            row = build_button_rows(name, gesture_capable, labels, row)

    def build_button_rows(name: str, gesture_capable: bool, labels: Dict[str, str], row: int) -> int:
        cid = cid_from_name(name)
        label = labels.get(name) or (cid_label(cid) if cid is not None else name)
        widgets: Dict[str, ttk.Combobox] = {}
        ttk.Label(btn_frame, text=label, font=("", 10, "bold")).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 2))
        row += 1
        keys = ["click"] + (list(MAIN_DIRECTIONS) if gesture_capable else [])
        if gesture_capable:
            direction_rows[name], diagonal_rows[name] = [], []
        for key in keys + (list(DIAGONAL_DIRECTIONS) if gesture_capable else []):
            if key == DIAGONAL_DIRECTIONS[0]:
                # 斜めの行の前に、ジェスチャーの切り替え
                switches = ttk.Frame(btn_frame)
                switches.grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, 2))
                off_var, diag_var = tk.BooleanVar(value=False), tk.BooleanVar(value=False)
                gesture_off_vars[name], diagonal_vars[name] = off_var, diag_var
                diag_check = ttk.Checkbutton(
                    switches, text="斜めも割り当てる", variable=diag_var, command=lambda n=name: update_gesture_rows(n)
                )
                diag_check.pack(side="left")
                direction_rows[name].append(diag_check)
                ttk.Checkbutton(
                    switches, text=GESTURES_OFF_LABEL, variable=off_var, command=lambda n=name: update_gesture_rows(n)
                ).pack(side="left", padx=(12, 0))
                row += 1
            text = DIRECTION_LABELS[key] if gesture_capable else "動作"
            if gesture_capable and key != "click":
                text = f"押しながら{text}"
            row_label = ttk.Label(btn_frame, text=text)
            row_label.grid(row=row, column=0, sticky="e", padx=(16, 6))
            cb = combo(btn_frame)
            cb.grid(row=row, column=1, sticky="w", pady=1)
            rec = record_button(btn_frame, cb)
            rec.grid(row=row, column=2, sticky="w", padx=(6, 0))
            widgets[key] = cb
            if key in GESTURE_DIRECTIONS:
                direction_rows[name] += [row_label, cb, rec]
            if key in DIAGONAL_DIRECTIONS:
                diagonal_rows[name] += [row_label, cb, rec]
            row += 1
        button_widgets[name] = widgets
        return row

    build_rows(button_names(data, devices), {})

    # --- サムホイール ---
    tw_frame = ttk.LabelFrame(body, text="サムホイール（親指のホイール）", padding=8)
    tw_frame.pack(fill="x", pady=(0, 10))
    tw_mode = tk.StringVar(value="native")
    mode_row = ttk.Frame(tw_frame)
    mode_row.grid(row=0, column=0, columnspan=2, sticky="w")
    tw_inherit_radio = ttk.Radiobutton(mode_row, variable=tw_mode, value="inherit")
    tw_mode_radios = []
    for value, text in THUMBWHEEL_MODES.items():
        radio = ttk.Radiobutton(mode_row, text=text, variable=tw_mode, value=value)
        radio.pack(side="left", padx=(0, 12))
        tw_mode_radios.append(radio)
    tw_invert = tk.BooleanVar(value=False)
    tw_invert_check = ttk.Checkbutton(tw_frame, text="向きを反転（全アプリ共通）", variable=tw_invert)
    tw_invert_check.grid(row=1, column=0, columnspan=2, sticky="w")
    ttk.Label(tw_frame, text="上（奥）へ回す").grid(row=2, column=0, sticky="e", padx=6)
    tw_up = combo(tw_frame)
    tw_up.grid(row=2, column=1, sticky="w")
    record_button(tw_frame, tw_up).grid(row=2, column=2, sticky="w", padx=(6, 0))
    ttk.Label(tw_frame, text="下（手前）へ回す").grid(row=3, column=0, sticky="e", padx=6)
    tw_down = combo(tw_frame)
    tw_down.grid(row=3, column=1, sticky="w")
    record_button(tw_frame, tw_down).grid(row=3, column=2, sticky="w", padx=(6, 0))
    tw_step_label = ttk.Label(tw_frame, text="1 回あたりの回転量（0 = 自動）")
    tw_step_label.grid(row=4, column=0, sticky="e", padx=6)
    tw_step = tk.IntVar(value=0)
    tw_step_box = ttk.Spinbox(tw_frame, from_=0, to=500, textvariable=tw_step, width=8)
    tw_step_box.grid(row=4, column=1, sticky="w")

    # --- ホイール（全アプリ共通） ---
    ss = data.get("smartshift", {})
    wheel = data.get("wheel", {})
    wh_frame = ttk.LabelFrame(body, text="スクロールホイール（全アプリ共通）", padding=8)
    wh_frame.pack(fill="x", pady=(0, 10))
    ss_labels = {
        "keep": "変更しない",
        "smartshift": "SmartShift（速く回すと自動で高速回転）",
        "ratchet": "常にラチェット（カリカリ）",
        "freespin": "常にフリースピン（高速回転）",
    }
    ttk.Label(wh_frame, text="回転モード").grid(row=0, column=0, sticky="e", padx=6)
    ss_mode = ttk.Combobox(wh_frame, values=[f"{k}{SEP}{v}" for k, v in ss_labels.items()], state="readonly", width=44)
    ss_mode.set(f"{ss.get('mode', 'keep')}{SEP}{ss_labels.get(ss.get('mode', 'keep'), '')}")
    ss_mode.grid(row=0, column=1, sticky="w")
    ttk.Label(wh_frame, text="SmartShift の感度（1〜50）").grid(row=1, column=0, sticky="e", padx=6)
    ss_sens = tk.IntVar(value=int(ss.get("sensitivity", 10)))
    ttk.Scale(wh_frame, from_=1, to=50, variable=ss_sens, orient="horizontal", length=260,
              command=lambda v: ss_sens.set(int(float(v)))).grid(row=1, column=1, sticky="w")
    ttk.Label(wh_frame, textvariable=ss_sens).grid(row=1, column=2, sticky="w")

    tri = {"keep": "変更しない", "true": "オン", "false": "オフ"}

    def tri_combo(row_: int, text: str, value: Any) -> ttk.Combobox:
        ttk.Label(wh_frame, text=text).grid(row=row_, column=0, sticky="e", padx=6)
        cb = ttk.Combobox(wh_frame, values=[f"{k}{SEP}{v}" for k, v in tri.items()], state="readonly", width=20)
        key = "keep" if value is None else ("true" if value else "false")
        cb.set(f"{key}{SEP}{tri[key]}")
        cb.grid(row=row_, column=1, sticky="w")
        return cb

    wh_invert = tri_combo(2, "スクロール方向を反転", wheel.get("invert"))
    wh_smooth = tri_combo(3, "なめらかスクロール", wheel.get("smooth"))

    # --- ポインター / ジェスチャー（全アプリ共通） ---
    misc = ttk.LabelFrame(body, text="ポインターとジェスチャー（全アプリ共通）", padding=8)
    misc.pack(fill="x", pady=(0, 10))
    ttk.Label(misc, text="ポインターの速さ DPI（0 = 変更しない）").grid(row=0, column=0, sticky="e", padx=6)
    dpi = tk.IntVar(value=int(data.get("pointer", {}).get("dpi", 0)))
    dpi_box = ttk.Spinbox(misc, from_=0, to=8000, increment=50, textvariable=dpi, width=8)
    dpi_box.grid(row=0, column=1, sticky="w")
    ttk.Label(misc, text="ジェスチャーが効き始める距離").grid(row=1, column=0, sticky="e", padx=6)
    general = data.get("general", {})
    pointer_dpi = int(data.get("pointer", {}).get("dpi", 0) or 0)
    distance = tk.DoubleVar(value=gesture_distance_mm(general, current_dpi(devices, pointer_dpi)))
    sens_row = ttk.Frame(misc)
    sens_row.grid(row=1, column=1, sticky="w")
    ttk.Label(sens_row, text="短い（敏感）").pack(side="left")
    ttk.Scale(sens_row, from_=0.5, to=8.0, variable=distance, orient="horizontal", length=200,
              command=lambda v: distance.set(round(float(v), 1))).pack(side="left", padx=4)
    ttk.Label(sens_row, text="長い").pack(side="left")
    ttk.Spinbox(
        sens_row, from_=GESTURE_DISTANCE_RANGE[0], to=GESTURE_DISTANCE_RANGE[1], increment=0.1, format="%.1f",
        textvariable=distance, width=5,
    ).pack(side="left", padx=(10, 2))
    ttk.Label(sens_row, text="mm").pack(side="left")
    ttk.Label(
        misc,
        text="ボタンを押したまま、この距離だけ動かすとジェスチャーになります。\n"
        "カーソルの速さや DPI を変えても、この距離は変わりません。",
        foreground="#555",
    ).grid(row=2, column=1, sticky="w")
    show_gesture = tk.BooleanVar(value=general.get("show_gesture", True) is not False)
    ttk.Checkbutton(
        misc,
        text="ジェスチャーで動かしている間、向き（上下左右・斜め）と動作を画面に表示する" + ("" if sys.platform.startswith("win") else "（Windows のみ）"),
        variable=show_gesture,
    ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))

    # --- 対象の切り替え ---
    current: Dict[str, Optional[str]] = {"target": None}  # None = すべてのアプリ（共通）
    mouse = {"elecom": False}  # 設定しているのがエレコムのマウスか

    def scope_read() -> Dict[str, Any]:
        """いま設定しているマウスの設定（ロジクールは設定ファイル全体、エレコムは [elecom]）。"""
        if not mouse["elecom"]:
            return data
        table = data.get(ELECOM)
        return table if isinstance(table, dict) else {}

    def scope_write() -> Dict[str, Any]:
        if not mouse["elecom"]:
            return data
        if not isinstance(data.get(ELECOM), dict):
            data[ELECOM] = {}
        return data[ELECOM]

    def load_target(target: Optional[str]) -> None:
        """data の値を画面に出す。"""
        app_mode = target is not None
        common_buttons = scope_read().get("buttons", {})
        app = scope_read().get("app", {}).get(target, {}) if app_mode else {}
        app_buttons = app.get("buttons", {})
        for name, widgets in button_widgets.items():
            for key, cb in widgets.items():
                common_value = button_value(common_buttons, name, key)
                value = button_value(app_buttons, name, key) if app_mode else common_value
                fill_combo(cb, value, common_value, app_mode)
            if name in gesture_off_vars:
                common_off = bool(gestures_off(common_buttons, name))
                app_off = gestures_off(app_buttons, name) if app_mode else None
                gesture_off_vars[name].set(common_off if app_off is None else app_off)
                tables = [common_buttons] + ([app_buttons] if app_mode else [])
                diagonal_vars[name].set(
                    any(button_value(t, name, k) not in (None, "native") for t in tables for k in DIAGONAL_DIRECTIONS)
                )
                update_gesture_rows(name)

        tw_common = data.get("thumbwheel", {})
        tw_invert.set(bool(tw_common.get("invert", False)))
        if app_mode:
            tw_app = app.get("thumbwheel", {})
            common_mode = str(tw_common.get("mode", "native"))
            tw_inherit_radio.configure(text=f"共通の設定を使う（{THUMBWHEEL_MODES.get(common_mode, common_mode)}）")
            tw_inherit_radio.pack(side="left", padx=(0, 12), before=tw_mode_radios[0])
            tw_mode.set(str(tw_app.get("mode", "inherit")))
            fill_combo(tw_up, tw_app.get("up"), tw_common.get("up"), True)
            fill_combo(tw_down, tw_app.get("down"), tw_common.get("down"), True)
            tw_step.set(int(tw_app.get("step", tw_common.get("step", 0))))
        else:
            tw_inherit_radio.pack_forget()
            tw_mode.set(str(tw_common.get("mode", "native")))
            fill_combo(tw_up, tw_common.get("up", "prev_tab"), None, False)
            fill_combo(tw_down, tw_common.get("down", "next_tab"), None, False)
            tw_step.set(int(tw_common.get("step", 0)))

        # 全アプリ共通の項目は、アプリの設定では変えられない
        for widget in (tw_invert_check, tw_step_label, tw_step_box):
            widget.state(["disabled"] if app_mode else ["!disabled"])
        set_enabled(wh_frame, not app_mode)
        set_enabled(misc, not app_mode)
        if mouse["elecom"]:
            dpi_box.state(["disabled"])

        if mouse["elecom"]:
            found = elecom_connected()
            target_note.set(
                ("エレコムのマウスの割り当てです（Windows のみ）。MX Master などの割り当てとは別に設定します。"
                 if not app_mode else f"「{target}」を使っているときの、エレコムのマウスの割り当てです。")
                + (f"\n見つかったマウス: {'、'.join(found)}" if found else "\nエレコムのマウスがまだ見つかりません（つないでから設定画面を開き直してください）。")
            )
        elif app_mode:
            target_note.set(
                f"「{target}」を使っているときの割り当てです。「共通の設定を使う」のままのボタンには、"
                "共通の割り当てが使われます。スクロールホイールなど全アプリ共通の項目は"
                f"「{COMMON_LABEL}」で変更してください。"
            )
        else:
            apps = app_targets(data)
            extra = f"（アプリ別の設定あり: {', '.join(apps)}）" if apps else ""
            target_note.set(
                "どのアプリでも使う割り当てです。アプリごとに変えたいときは「アプリを追加…」を押してください。" + extra
            )
        del_btn.state(["!disabled"] if app_mode else ["disabled"])
        current["target"] = target

    def store_target() -> None:
        """画面の値を data に書き戻す（対象を切り替える前と保存する前）。"""
        target = current["target"]
        screen = {
            name: {key: display_to_action(cb.get()) for key, cb in widgets.items()}
            for name, widgets in button_widgets.items()
        }
        up, down = display_to_action(tw_up.get()), display_to_action(tw_down.get())
        if target is None:
            for values in screen.values():
                for key, value in values.items():
                    if key in DIAGONAL_DIRECTIONS and value in (None, "native"):
                        values[key] = None  # 使っていない斜めは書かない
                    else:
                        values[key] = value or "native"
        common_buttons = scope_read().get("buttons", {})
        for name, var in gesture_off_vars.items():
            screen[name][GESTURES_SWITCH] = gestures_switch_value(
                bool(var.get()), bool(gestures_off(common_buttons, name)), target is not None
            )
        if target is None:
            general_screen = {
                "gesture_distance": round(float(distance.get()), 1),
                "gesture_threshold": None,  # 古い形式（移動量）は消す
                "show_gesture": bool(show_gesture.get()),
            }
            if mouse["elecom"]:
                scope = scope_write()
                scope["buttons"] = merge_buttons(scope.get("buttons", {}), screen)
                data["general"] = merge_table(data.get("general", {}), general_screen)
                return
            data["buttons"] = merge_buttons(data.get("buttons", {}), screen)
            data["thumbwheel"] = merge_table(
                data.get("thumbwheel", {}),
                {
                    "mode": tw_mode.get() if tw_mode.get() in THUMBWHEEL_MODES else "native",
                    "invert": bool(tw_invert.get()),
                    "up": up or "native",
                    "down": down or "native",
                    "step": int(tw_step.get()),
                },
            )
            data["smartshift"] = merge_table(
                data.get("smartshift", {}),
                {"mode": display_to_action(ss_mode.get()), "sensitivity": int(ss_sens.get())},
            )
            wheel_screen: Dict[str, Any] = {}
            for key, cb in (("invert", wh_invert), ("smooth", wh_smooth)):
                v = display_to_action(cb.get())
                wheel_screen[key] = None if v == "keep" else v == "true"
            data["wheel"] = merge_table(data.get("wheel", {}), wheel_screen)
            data["pointer"] = merge_table(data.get("pointer", {}), {"dpi": int(dpi.get())})
            data["general"] = merge_table(data.get("general", {}), general_screen)
        else:
            app = scope_write().setdefault("app", {}).setdefault(target, {})
            buttons = merge_buttons(app.get("buttons", {}), screen)
            if mouse["elecom"]:
                if buttons:
                    app["buttons"] = buttons
                else:
                    app.pop("buttons", None)
                return
            thumb = merge_table(
                app.get("thumbwheel", {}),
                {"mode": tw_mode.get() if tw_mode.get() in THUMBWHEEL_MODES else None, "up": up, "down": down},
            )
            for key, table in (("buttons", buttons), ("thumbwheel", thumb)):
                if table:
                    app[key] = table
                else:
                    app.pop(key, None)

    def refresh_targets(select: Optional[str]) -> None:
        apps = app_targets(scope_read())
        target_cb.configure(values=[COMMON_LABEL] + apps)
        target_cb.set(select if select in apps else COMMON_LABEL)

    def on_target_selected(_event=None) -> None:
        chosen = target_cb.get()
        target = None if chosen == COMMON_LABEL else chosen
        if target == current["target"]:
            return
        try:
            store_target()
        except (ValueError, tk.TclError) as e:
            messagebox.showerror("入力を確認してください", str(e))
            refresh_targets(current["target"])
            return
        load_target(target)

    target_cb.bind("<<ComboboxSelected>>", on_target_selected)

    def add_app() -> None:
        status = read_status_data() or {}
        recent = [n for n in status.get("recent_apps", []) if isinstance(n, str)]

        def active_apps() -> List[str]:
            """実際に前面で使われたアプリ（新しい順）。設定画面を開いてからのもの → 常駐側の記録の順。"""
            return app_candidates(tracker.history + recent, [], own_names())

        def candidates() -> List[str]:
            running: List[str] = []
            if show_background.get():
                from .foreground import list_running_apps

                running = list_running_apps()
            return app_candidates(active_apps(), running, own_names())

        dlg = tk.Toplevel(root)
        dlg.title("アプリを追加")
        dlg.transient(root)
        frame = ttk.Frame(dlg, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text=(
                "割り当てを変えたいアプリを選んでください。\n"
                "この画面を開いたまま、そのアプリのウィンドウをクリックすると、自動でここに読み込みます。"
            ),
            justify="left",
        ).pack(anchor="w")
        name_cb = ttk.Combobox(frame, width=48)
        name_cb.pack(anchor="w", pady=(8, 2))
        hint_var = tk.StringVar()
        ttk.Label(frame, textvariable=hint_var, foreground="#1a5fb4", wraplength=620, justify="left").pack(anchor="w")
        show_background = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="バックグラウンドのアプリ（開いているだけのアプリ）も一覧に出す",
            variable=show_background,
            command=lambda: name_cb.configure(values=candidates()),
        ).pack(anchor="w", pady=(6, 0))
        ttk.Label(
            frame,
            text="名前は Windows では実行ファイル名（例: EXCEL.EXE）、Mac ではアプリ名（例: Microsoft Excel）です。直接入力もできます。",
            foreground="#555",
            wraplength=620,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))
        row_ = ttk.Frame(frame)
        row_.pack(fill="x", pady=(10, 0))

        def on_active(name: str) -> None:
            """ほかのアプリがクリックされたら、そのアプリを読み込む。"""
            name_cb.configure(values=candidates())
            name_cb.set(name)
            hint_var.set(f"いま使った「{name}」を読み込みました。よければこの画面に戻って「追加」を押してください。")

        def close() -> None:
            if on_active in app_listeners:
                app_listeners.remove(on_active)
            dlg.destroy()

        def ok() -> None:
            name = name_cb.get().strip()
            if not name:
                hint_var.set("アプリを選ぶか、名前を入力してください。")
                return
            existing = next((a for a in app_targets(scope_read()) if app_name_matches(a, name)), None)
            try:
                store_target()
            except (ValueError, tk.TclError) as e:
                messagebox.showerror("入力を確認してください", str(e), parent=dlg)
                return
            if existing is None:
                scope_write().setdefault("app", {})[name] = {}
                existing = name
            close()
            refresh_targets(existing)
            load_target(existing)

        ttk.Button(row_, text="キャンセル", command=close).pack(side="right")
        ttk.Button(row_, text="追加", command=ok).pack(side="right", padx=6)
        name_cb.bind("<Return>", lambda e: ok())
        dlg.protocol("WM_DELETE_WINDOW", close)

        name_cb.configure(values=candidates())
        latest = active_apps()
        if latest:
            name_cb.set(latest[0])
            hint_var.set(
                f"直前に使っていた「{latest[0]}」を読み込みました。"
                "違うときは、使いたいアプリのウィンドウを一度クリックしてください。"
            )
        else:
            hint_var.set("使いたいアプリのウィンドウを一度クリックすると、ここに読み込みます。")
        app_listeners.append(on_active)
        dlg.wait_visibility()
        dlg.grab_set()
        name_cb.focus_set()

    def delete_app() -> None:
        target = current["target"]
        if target is None:
            return
        if not messagebox.askyesno(
            "アプリの設定を削除",
            f"「{target}」用の割り当てを削除して、共通の割り当てを使うようにしますか？\n（「保存して反映」を押すと確定します）",
        ):
            return
        scope_read().get("app", {}).pop(target, None)
        current["target"] = None  # 削除した対象の画面の値は書き戻さない
        refresh_targets(None)
        load_target(None)

    def on_mouse_selected(_event=None) -> None:
        elecom = mouse_cb.get() == MOUSE_ELECOM
        if elecom == mouse["elecom"]:
            return
        try:
            store_target()
        except (ValueError, tk.TclError) as e:
            messagebox.showerror("入力を確認してください", str(e))
            mouse_cb.set(MOUSE_ELECOM if mouse["elecom"] else MOUSE_LOGI)
            return
        mouse["elecom"] = elecom
        current["target"] = None
        if elecom:
            build_rows(elecom_button_names(), ELECOM_LABELS)
            tw_frame.pack_forget()
            wh_frame.pack_forget()
            probe_btn.pack(side="left", padx=6)
        else:
            probe_btn.pack_forget()
            build_rows(button_names(data, devices), {})
            tw_frame.pack(fill="x", pady=(0, 10), before=misc)
            wh_frame.pack(fill="x", pady=(0, 10), before=misc)
        refresh_targets(None)
        load_target(None)

    def open_probe() -> None:
        """エレコムのマウスから届くものを調べる（Fn ボタンを使えるようにするための調査）。"""
        import queue as queue_mod

        from .cli import probe_path
        from .elecom_probe import run_probe

        dlg = tk.Toplevel(root)
        dlg.title("エレコムのマウスのボタンを調べる")
        dlg.transient(root)
        frame = ttk.Frame(dlg, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="30 秒のあいだに、エレコムのマウスのボタン（Fn1〜Fn3・チルトも）を 1 つずつ、ゆっくり押してください。\n"
            "エレコムの機器から届いたものだけを記録します（ほかのキーボードで打った文字は記録しません）。",
            justify="left",
        ).pack(anchor="w")
        text = tk.Text(frame, width=100, height=26, font=("Consolas", 9) if sys.platform.startswith("win") else None)
        text.pack(fill="both", expand=True, pady=(8, 8))
        result_var = tk.StringVar(value="調べています…")
        ttk.Label(frame, textvariable=result_var, foreground="#1a5fb4", wraplength=700, justify="left").pack(anchor="w")
        lines: "queue_mod.Queue[Optional[str]]" = queue_mod.Queue()
        stop = threading.Event()
        collected: List[str] = []

        def worker() -> None:
            try:
                run_probe(30, lines.put, stop)
            except Exception as e:  # 調査できなくても設定画面は使える
                lines.put(f"調べられませんでした: {e}")
            lines.put(None)

        def poll() -> None:
            try:
                while True:
                    line = lines.get_nowait()
                    if line is None:
                        finish()
                        return
                    collected.append(line)
                    text.insert("end", line + "\n")
                    text.see("end")
            except queue_mod.Empty:
                pass
            if dlg.winfo_exists():
                dlg.after(100, poll)

        def finish() -> None:
            try:
                probe_path().parent.mkdir(parents=True, exist_ok=True)
                probe_path().write_text("\n".join(collected) + "\n", "utf-8")
                result_var.set(f"終わりました。結果は次のファイルに保存しました（送ってもらえれば Fn ボタンに対応できます）:\n{probe_path()}")
            except OSError as e:
                result_var.set(f"終わりました（ファイルには保存できませんでした: {e}）")

        def close() -> None:
            stop.set()
            dlg.destroy()

        ttk.Button(frame, text="閉じる", command=close).pack(anchor="e")
        dlg.protocol("WM_DELETE_WINDOW", close)
        threading.Thread(target=worker, daemon=True).start()
        poll()

    probe_btn.configure(command=open_probe)
    mouse_cb.bind("<<ComboboxSelected>>", on_mouse_selected)
    add_btn.configure(command=add_app)
    del_btn.configure(command=delete_app)
    refresh_targets(None)
    load_target(None)

    # --- マクロ ---
    def on_macros_changed(old: Optional[str], new: Optional[str]) -> None:
        """マクロの追加・名前の変更・削除を、割り当ての一覧と各ボタンの設定に反映する。"""
        try:
            store_target()
        except (ValueError, tk.TclError):
            pass
        if old is not None:
            rename_macro_refs(data, old, new)
        choices[:] = action_choices(presets, data)
        load_target(current["target"])

    if not isinstance(data.get("macros"), dict):
        data["macros"] = {}
    build_macro_tab(macro_tab, data, presets, lambda: list(choices), on_macros_changed, mac=actions.IS_MAC)

    # --- 保存 ---
    def current_text(header: str) -> Optional[str]:
        """画面の設定を設定ファイルの形にする。誤りがあればメッセージを出して None。"""
        try:
            store_target()
            text = dump_toml(cleaned_for_save(data), header)
            parse_config_text(text)  # 書式の確認
        except (ConfigError, ValueError, TypeError, tk.TclError) as e:
            messagebox.showerror("設定に誤りがあります", str(e))
            return None
        return text

    def save() -> None:
        text = current_text(HEADER)
        if text is None:
            return
        try:
            install_config(text, config_path)
        except (ConfigError, OSError) as e:
            messagebox.showerror("保存できません", str(e))
            return
        saved_var.set(f"保存しました（{time.strftime('%H:%M:%S')}）。数秒以内に反映されます。")

    def export_settings() -> None:
        """画面に出ている設定を、ファイルに書き出す（バックアップや別の PC への移行用）。"""
        text = current_text(export_header())
        if text is None:
            return
        dest = filedialog.asksaveasfilename(
            parent=root,
            title="設定を書き出す",
            initialfile=default_export_name(),
            defaultextension=".toml",
            filetypes=[("mouse-remap の設定", "*.toml"), ("すべてのファイル", "*")],
        )
        if not dest:
            return
        try:
            Path(dest).write_text(text, "utf-8")
        except OSError as e:
            messagebox.showerror("書き出せません", str(e))
            return
        saved_var.set(f"設定を書き出しました: {dest}")

    def import_settings() -> None:
        """書き出した設定ファイルを読み込んで、いまの設定と置き換える。"""
        src = filedialog.askopenfilename(
            parent=root,
            title="設定を読み込む",
            filetypes=[("mouse-remap の設定", "*.toml"), ("すべてのファイル", "*")],
        )
        if not src:
            return
        try:
            text = read_config_file(Path(src))
            parse_config_text(text)
        except (OSError, UnicodeDecodeError, ConfigError) as e:
            messagebox.showerror("読み込めません", f"{Path(src).name} を読み込めませんでした（いまの設定は変更していません）。\n{e}")
            return
        if not messagebox.askyesno(
            "設定を読み込む",
            f"「{Path(src).name}」の設定で、いまの設定を置き換えますか？\n"
            f"いまの設定は {config_path.with_suffix('.bak').name} に残します。画面で保存していない変更は消えます。",
        ):
            return
        try:
            backup = install_config(text, config_path)
        except (ConfigError, OSError) as e:
            messagebox.showerror("読み込めません", str(e))
            return
        reopen["notice"] = f"「{Path(src).name}」の設定を読み込みました。数秒以内に反映されます。" + (
            f"（前の設定: {backup}）" if backup else ""
        )
        close_window()  # 読み込んだ設定で画面を開き直す

    def close_window() -> None:
        # 状態表示などの定期処理を止めてから閉じる（開き直したときに古い処理が動かないように）
        for after_id in root.tk.splitlist(root.tk.call("after", "info")):
            try:
                root.after_cancel(after_id)
            except tk.TclError:
                pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close_window)

    def open_file() -> None:
        from .cli import open_in_editor

        open_in_editor(config_path)

    bottom = ttk.Frame(root, padding=(10, 6, 10, 10))
    bottom.pack(fill="x", side="bottom", before=notebook)
    saved_var = tk.StringVar(value=notice or f"設定ファイル: {config_path}")
    reopen: Dict[str, Optional[str]] = {"notice": None}
    ttk.Label(bottom, textvariable=saved_var, wraplength=820, foreground="#555").pack(anchor="w", pady=(0, 6))
    actions_row = ttk.Frame(bottom)
    actions_row.pack(fill="x")
    ttk.Button(actions_row, text="閉じる", command=close_window).pack(side="right")
    ttk.Button(actions_row, text="保存して反映", command=save).pack(side="right", padx=6)
    ttk.Button(actions_row, text="ファイルを直接編集", command=open_file).pack(side="right")
    ttk.Button(actions_row, text="設定を書き出す…", command=export_settings).pack(side="left")
    ttk.Button(actions_row, text="設定を読み込む…", command=import_settings).pack(side="left", padx=6)

    if load_error:
        messagebox.showwarning("設定ファイル", f"設定ファイルを読み込めませんでした。保存すると上書きされます。\n{load_error}")
    root.mainloop()
    if reopen["notice"]:
        return run_gui(config_path, reopen["notice"])
    return 0
