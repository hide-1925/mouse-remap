"""設定画面（tkinter）。保存すると、常駐中の mouse-remap が自動で読み込み直す."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import actions, service
from .config import (
    GESTURE_DIRECTIONS,
    ConfigError,
    config_dir,
    dump_toml,
    parse_config_text,
    write_default_config,
)
from .controls import cid_from_name, cid_key, cid_label

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

SEP = " — "
DEFAULT_BUTTONS = ["gesture", "back", "forward", "middle", "shift"]
DIRECTION_LABELS = {"click": "クリック", "up": "上へ", "down": "下へ", "left": "左へ", "right": "右へ"}

HEADER = """\
# mouse-remap 設定ファイル（設定画面から保存）
# 書き方は README を参照してください。保存すると数秒以内に反映されます。
"""


def action_to_display(value: Optional[str], presets: Dict[str, str]) -> str:
    if value is None or value == "":
        value = "native"
    key = str(value).strip().lower()
    if key in presets:
        return f"{key}{SEP}{presets[key]}"
    return str(value)


def display_to_action(text: str) -> str:
    text = text.strip()
    if SEP in text:
        return text.split(SEP, 1)[0].strip()
    return text or "native"


def read_status() -> Tuple[List[Dict[str, Any]], bool]:
    path = config_dir() / "status.json"
    try:
        data = json.loads(path.read_text("utf-8"))
        return data.get("devices", []), True
    except (OSError, ValueError):
        return [], False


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
    for name, value in config_data.get("buttons", {}).items():
        cid = cid_from_name(name)
        key = cid_key(cid) if cid is not None else name
        if key not in names:
            names[key] = isinstance(value, dict) and any(k in value for k in GESTURE_DIRECTIONS)
    return list(names.items())


def run_gui(config_path: Path) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    if not config_path.exists():
        write_default_config(config_path)
    try:
        data = tomllib.loads(config_path.read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        data = {}
        load_error: Optional[str] = str(e)
    else:
        load_error = None

    presets = {name: label for name, label in actions.preset_choices()}
    choices = [f"{n}{SEP}{label}" for n, label in presets.items()]
    devices, running = read_status()

    root = tk.Tk()
    root.title("mouse-remap 設定")
    root.geometry("780x740")
    style = ttk.Style(root)
    try:
        style.theme_use("vista" if "vista" in style.theme_names() else style.theme_use())
    except tk.TclError:
        pass

    # --- 状態表示 ---
    status_var = tk.StringVar()

    def refresh_status(reschedule: bool = True) -> None:
        devs, alive = read_status()
        alive = alive and service.is_running()
        if not alive:
            status_var.set("⚠ 常駐プログラムが動いていません。「常駐を開始」を押すと割り当てが有効になります。")
        elif not devs:
            status_var.set("起動中：マウスが見つかりません（マウスを動かして起こしてください）")
        else:
            parts = []
            for d in devs:
                state = "接続中" if d.get("active") else "スリープ/切断"
                bat = f"・電池 {d['battery']}%" if d.get("battery") is not None else ""
                parts.append(f"{d.get('name')}（{state}{bat}）")
            status_var.set("起動中：" + " / ".join(parts))
        if reschedule:
            root.after(3000, refresh_status)

    top = ttk.Frame(root, padding=(10, 8))
    top.pack(fill="x")
    ttk.Label(top, textvariable=status_var, wraplength=740).pack(anchor="w")
    service_row = ttk.Frame(top)
    service_row.pack(fill="x", pady=(6, 0))

    def start_service() -> None:
        if not service.is_running():
            try:
                service.start_background()
            except OSError as e:
                messagebox.showerror("起動できません", str(e))
                return
        root.after(1500, lambda: refresh_status(reschedule=False))

    def stop_service() -> None:
        if service.is_running() and not service.request_stop():
            messagebox.showwarning("停止", "終了を確認できませんでした。")
        refresh_status(reschedule=False)

    autostart_var = tk.BooleanVar(value=service.autostart_enabled())

    def toggle_autostart() -> None:
        try:
            service.set_autostart(bool(autostart_var.get()))
        except OSError as e:
            messagebox.showerror("自動起動", str(e))
            autostart_var.set(service.autostart_enabled())

    ttk.Button(service_row, text="常駐を開始", command=start_service).pack(side="left")
    ttk.Button(service_row, text="常駐を停止", command=stop_service).pack(side="left", padx=6)
    ttk.Checkbutton(
        service_row, text="ログイン時に自動で開始", variable=autostart_var, command=toggle_autostart
    ).pack(side="left", padx=12)
    refresh_status()

    # --- スクロールできる本体 ---
    outer = ttk.Frame(root)
    outer.pack(fill="both", expand=True)
    canvas = tk.Canvas(outer, highlightthickness=0)
    scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    body = ttk.Frame(canvas, padding=10)
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=body, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")
    canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units"))
    canvas.bind_all("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))  # Linux
    canvas.bind_all("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))

    def combo(parent, value: Optional[str], width: int = 52) -> ttk.Combobox:
        cb = ttk.Combobox(parent, values=choices, width=width)
        cb.set(action_to_display(value, presets))
        return cb

    # --- ボタン ---
    buttons_cfg = data.get("buttons", {})
    btn_frame = ttk.LabelFrame(body, text="ボタンの割り当て（一覧から選ぶか、ctrl+shift+t のように入力）", padding=8)
    btn_frame.pack(fill="x", pady=(0, 10))
    button_widgets: Dict[str, Dict[str, ttk.Combobox]] = {}

    def lookup_button(name: str):
        for k, v in buttons_cfg.items():
            cid = cid_from_name(k)
            if k == name or (cid is not None and cid_key(cid) == name):
                return v
        return None

    row = 0
    for name, gesture_capable in button_names(data, devices):
        cid = cid_from_name(name)
        label = cid_label(cid) if cid is not None else name
        value = lookup_button(name)
        widgets: Dict[str, ttk.Combobox] = {}
        ttk.Label(btn_frame, text=label, font=("", 10, "bold")).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 2))
        row += 1
        keys = ["click"] + (list(GESTURE_DIRECTIONS) if gesture_capable else [])
        for key in keys:
            if isinstance(value, dict):
                current = value.get(key)
            else:
                current = value if key == "click" else None
            text = DIRECTION_LABELS[key] if gesture_capable else "動作"
            if gesture_capable and key != "click":
                text = f"押しながら{text}"
            ttk.Label(btn_frame, text=text).grid(row=row, column=0, sticky="e", padx=(16, 6))
            cb = combo(btn_frame, current)
            cb.grid(row=row, column=1, sticky="w", pady=1)
            widgets[key] = cb
            row += 1
        button_widgets[name] = widgets

    # --- サムホイール ---
    tw = data.get("thumbwheel", {})
    tw_frame = ttk.LabelFrame(body, text="サムホイール（親指のホイール）", padding=8)
    tw_frame.pack(fill="x", pady=(0, 10))
    tw_mode = tk.StringVar(value=str(tw.get("mode", "native")))
    ttk.Radiobutton(tw_frame, text="横スクロール（標準）", variable=tw_mode, value="native").grid(row=0, column=0, sticky="w")
    ttk.Radiobutton(tw_frame, text="下の動作を実行", variable=tw_mode, value="actions").grid(row=0, column=1, sticky="w")
    tw_invert = tk.BooleanVar(value=bool(tw.get("invert", False)))
    ttk.Checkbutton(tw_frame, text="向きを反転", variable=tw_invert).grid(row=1, column=0, sticky="w")
    ttk.Label(tw_frame, text="上（奥）へ回す").grid(row=2, column=0, sticky="e", padx=6)
    tw_up = combo(tw_frame, tw.get("up", "prev_tab"))
    tw_up.grid(row=2, column=1, sticky="w")
    ttk.Label(tw_frame, text="下（手前）へ回す").grid(row=3, column=0, sticky="e", padx=6)
    tw_down = combo(tw_frame, tw.get("down", "next_tab"))
    tw_down.grid(row=3, column=1, sticky="w")
    ttk.Label(tw_frame, text="1 回あたりの回転量（0 = 自動）").grid(row=4, column=0, sticky="e", padx=6)
    tw_step = tk.IntVar(value=int(tw.get("step", 0)))
    ttk.Spinbox(tw_frame, from_=0, to=500, textvariable=tw_step, width=8).grid(row=4, column=1, sticky="w")

    # --- ホイール ---
    ss = data.get("smartshift", {})
    wheel = data.get("wheel", {})
    wh_frame = ttk.LabelFrame(body, text="スクロールホイール", padding=8)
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

    # --- ポインター / ジェスチャー ---
    misc = ttk.LabelFrame(body, text="ポインターとジェスチャー", padding=8)
    misc.pack(fill="x", pady=(0, 10))
    ttk.Label(misc, text="ポインターの速さ DPI（0 = 変更しない）").grid(row=0, column=0, sticky="e", padx=6)
    dpi = tk.IntVar(value=int(data.get("pointer", {}).get("dpi", 0)))
    ttk.Spinbox(misc, from_=0, to=8000, increment=50, textvariable=dpi, width=8).grid(row=0, column=1, sticky="w")
    ttk.Label(misc, text="ジェスチャーと判定する移動量（小さいほど敏感）").grid(row=1, column=0, sticky="e", padx=6)
    threshold = tk.IntVar(value=int(data.get("general", {}).get("gesture_threshold", 50)))
    ttk.Spinbox(misc, from_=5, to=500, increment=5, textvariable=threshold, width=8).grid(row=1, column=1, sticky="w")

    # --- 保存 ---
    def collect() -> Dict[str, Any]:
        new: Dict[str, Any] = {}
        new["general"] = {"gesture_threshold": int(threshold.get())}
        buttons: Dict[str, Any] = {}
        for name, widgets in button_widgets.items():
            values = {k: display_to_action(cb.get()) for k, cb in widgets.items()}
            if len(values) == 1:
                buttons[name] = values["click"]
            else:
                buttons[name] = values
        # 画面にないボタン（手で書いた設定）はそのまま残す
        for k, v in buttons_cfg.items():
            cid = cid_from_name(k)
            name = cid_key(cid) if cid is not None else k
            if name not in buttons:
                buttons[k] = v
        new["buttons"] = buttons
        new["thumbwheel"] = {
            "mode": tw_mode.get(),
            "invert": bool(tw_invert.get()),
            "up": display_to_action(tw_up.get()),
            "down": display_to_action(tw_down.get()),
            "step": int(tw_step.get()),
        }
        new["smartshift"] = {"mode": display_to_action(ss_mode.get()), "sensitivity": int(ss_sens.get())}
        if "torque" in ss:
            new["smartshift"]["torque"] = ss["torque"]
        wheel_new: Dict[str, Any] = {}
        for key, cb in (("invert", wh_invert), ("smooth", wh_smooth)):
            v = display_to_action(cb.get())
            if v != "keep":
                wheel_new[key] = v == "true"
        new["wheel"] = wheel_new
        new["pointer"] = {"dpi": int(dpi.get())}
        if "device" in data:
            new["device"] = data["device"]
        return new

    def save() -> None:
        try:
            new = collect()
            text = dump_toml(new, HEADER)
            parse_config_text(text)  # 書式の確認
        except (ConfigError, ValueError, tk.TclError) as e:
            messagebox.showerror("保存できません", str(e))
            return
        if config_path.exists():
            backup = config_path.with_suffix(".bak")
            try:
                backup.write_text(config_path.read_text("utf-8"), "utf-8")
            except OSError:
                pass
        config_path.write_text(text, "utf-8")
        saved_var.set(f"保存しました（{time.strftime('%H:%M:%S')}）。数秒以内に反映されます。")

    def open_file() -> None:
        from .cli import open_in_editor

        open_in_editor(config_path)

    bottom = ttk.Frame(root, padding=(10, 6, 10, 10))
    bottom.pack(fill="x", side="bottom", before=outer)
    saved_var = tk.StringVar(value=f"設定ファイル: {config_path}")
    ttk.Label(bottom, textvariable=saved_var, wraplength=740, foreground="#555").pack(anchor="w", pady=(0, 6))
    actions_row = ttk.Frame(bottom)
    actions_row.pack(fill="x")
    ttk.Button(actions_row, text="閉じる", command=root.destroy).pack(side="right")
    ttk.Button(actions_row, text="保存して反映", command=save).pack(side="right", padx=6)
    ttk.Button(actions_row, text="ファイルを直接編集", command=open_file).pack(side="right")

    if load_error:
        messagebox.showwarning("設定ファイル", f"設定ファイルを読み込めませんでした。保存すると上書きされます。\n{load_error}")
    root.mainloop()
    return 0
