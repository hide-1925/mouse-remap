"""キー操作の記録（設定画面の「キー登録」とマクロの記録用）.

tkinter のキーイベント（keysym）を、設定ファイルのキーの書き方（"ctrl+shift+t" など）に変換する。
変換の部分は tkinter なしでテストできるように分けてある。
"""

from __future__ import annotations

import sys
from typing import Callable, Iterable, List, Optional, Set, Tuple

from . import actions

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")

MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")

_MODIFIER_KEYSYMS = {
    "Control_L": "ctrl",
    "Control_R": "ctrl",
    "Shift_L": "shift",
    "Shift_R": "shift",
    "Alt_L": "alt",
    "Alt_R": "alt",
    "Option_L": "alt",
    "Option_R": "alt",
    "Win_L": "win",
    "Win_R": "win",
    "Super_L": "win",
    "Super_R": "win",
    "Hyper_L": "win",
    "Hyper_R": "win",
    "Command": "win",
    "Command_L": "win",
    "Command_R": "win",
}

_NAMED_KEYS = {
    "Return": "enter",
    "KP_Enter": "enter",
    "Escape": "esc",
    "Tab": "tab",
    "ISO_Left_Tab": "tab",
    "space": "space",
    "BackSpace": "backspace",
    "Delete": "delete",
    "KP_Delete": "delete",
    "Insert": "insert",
    "Home": "home",
    "End": "end",
    "Prior": "page_up",
    "Next": "page_down",
    "Up": "up",
    "Down": "down",
    "Left": "left",
    "Right": "right",
    "Print": "print_screen",
    "Menu": "menu",
    "App": "menu",
    "Pause": "pause",
    "Caps_Lock": "caps_lock",
    "Num_Lock": "num_lock",
    "Scroll_Lock": "scroll_lock",
    "KP_Add": "plus",
    "KP_Subtract": "minus",
    "KP_Multiply": "*",
    "KP_Divide": "/",
    "KP_Decimal": ".",
    "XF86AudioRaiseVolume": "volume_up",
    "XF86AudioLowerVolume": "volume_down",
    "XF86AudioMute": "mute",
    "XF86AudioPlay": "play_pause",
    "XF86AudioNext": "next_track",
    "XF86AudioPrev": "prev_track",
}

# 記号キーの keysym → 文字
_SYMBOLS = {
    "comma": ",",
    "period": ".",
    "slash": "/",
    "semicolon": ";",
    "colon": ":",
    "apostrophe": "'",
    "quotedbl": '"',
    "bracketleft": "[",
    "bracketright": "]",
    "braceleft": "{",
    "braceright": "}",
    "backslash": "\\",
    "bar": "|",
    "grave": "`",
    "asciitilde": "~",
    "equal": "=",
    "minus": "minus",
    "plus": "plus",
    "underscore": "_",
    "exclam": "!",
    "at": "@",
    "numbersign": "#",
    "dollar": "$",
    "percent": "%",
    "asciicircum": "^",
    "ampersand": "&",
    "asterisk": "*",
    "parenleft": "(",
    "parenright": ")",
    "question": "?",
    "less": "<",
    "greater": ">",
}

# キーの一覧（記録できないキーを選ぶため）
KEY_CHOICES: List[str] = (
    [chr(c) for c in range(ord("a"), ord("z") + 1)]
    + [str(i) for i in range(10)]
    + [f"f{i}" for i in range(1, 21)]
    + [
        "enter", "esc", "tab", "space", "backspace", "delete", "insert", "home", "end",
        "page_up", "page_down", "up", "down", "left", "right", "print_screen", "menu", "pause",
        "caps_lock", "volume_up", "volume_down", "mute", "play_pause", "next_track", "prev_track",
        "plus", "minus", ",", ".", "/", ";", "'", "[", "]", "\\", "`", "=",
    ]
)


def modifier_of(keysym: str, mac: bool = IS_MAC) -> Optional[str]:
    """修飾キーなら "ctrl" / "alt" / "shift" / "win"（Mac の Command も "win" として扱う）。"""
    if keysym in ("Meta_L", "Meta_R"):
        # Mac の Tk では Command が Meta。Linux では Alt+Shift で Meta になることがある
        return "win" if mac else "alt"
    return _MODIFIER_KEYSYMS.get(keysym)


def key_name(keysym: str, keycode: int = 0, shift: bool = False, windows: bool = IS_WINDOWS) -> Optional[str]:
    """修飾キー以外のキーの名前（設定ファイルの書き方）。記録できないキーは None。"""
    if windows and shift and (0x30 <= keycode <= 0x39 or 0x41 <= keycode <= 0x5A):
        # Shift を押していると "!" などになるので、仮想キーコードから元のキーを取る
        return chr(keycode).lower()
    if keysym in _NAMED_KEYS:
        return _NAMED_KEYS[keysym]
    if keysym.startswith("KP_") and keysym[3:].isdigit():
        return keysym[3:]
    if keysym[:1] == "F" and keysym[1:].isdigit() and 1 <= int(keysym[1:]) <= 20:
        return keysym.lower()
    if keysym in _SYMBOLS:
        return _SYMBOLS[keysym]
    if len(keysym) == 1 and keysym.isprintable() and keysym != "+":
        return keysym.lower()
    return None


def combo_spec(mods: Iterable[str], key: Optional[str], mac: bool = IS_MAC) -> str:
    """("ctrl", "shift"), "t" → "ctrl+shift+t"。Mac では win を cmd と書く。"""
    held = set(mods)
    parts = [("cmd" if mac else "win") if m == "win" else m for m in MODIFIER_ORDER if m in held]
    if key:
        parts.append(key)
    return "+".join(parts)


def split_spec(spec: Optional[str]) -> Tuple[Set[str], str]:
    """"ctrl+shift+t" → ({"ctrl", "shift"}, "t")。キーの組み合わせでなければ (空, "")。"""
    if not spec:
        return set(), ""
    low = spec.strip().lower()
    if low in actions.PRESETS or ":" in low:
        return set(), ""
    mods: Set[str] = set()
    key = ""
    for part in low.split("+"):
        part = part.strip()
        if part in actions.MODIFIER_ALIASES:
            normalized = actions.MODIFIER_ALIASES[part]
            mods.add("win" if normalized == "cmd" else normalized)
        elif part:
            key = part
    return mods, key


def is_valid_combo(spec: str) -> bool:
    try:
        return isinstance(actions.parse_action(spec, _presets=False), actions.KeyCombo)
    except ValueError:
        return False


class KeyCapture:
    """キーの押下/解放を受け取り、組み合わせが決まるたびに on_combo(spec, 時刻ms) を呼ぶ。

    - 修飾キー + キー: キーを押した時点で "ctrl+c" など
    - 修飾キーだけ: 何も押さずに全部離した時点で "ctrl" や "ctrl+shift"
    - キーを押しっぱなしにしたときの自動リピートは無視する
    """

    def __init__(self, on_combo: Callable[[str, int], None], mac: bool = IS_MAC, windows: bool = IS_WINDOWS):
        self.on_combo = on_combo
        self.on_unknown: Optional[Callable[[str], None]] = None
        self.mac = mac
        self.windows = windows
        self.held: Set[str] = set()
        self.peak: Set[str] = set()
        self.used = False
        self.down: Set[str] = set()
        self._last_release: Optional[Tuple[str, int]] = None

    def press(self, keysym: str, keycode: int = 0, time_ms: int = 0) -> None:
        mod = modifier_of(keysym, self.mac)
        if mod is not None:
            if not self.held:
                self.peak = set()
                self.used = False
            self.held.add(mod)
            self.peak.add(mod)
            return
        key = key_name(keysym, keycode, "shift" in self.held, self.windows)
        if key is None:
            if self.on_unknown is not None:
                self.on_unknown(keysym)
            return
        if key in self.down or self._last_release == (key, time_ms):
            return  # 自動リピート
        self.down.add(key)
        self.used = True
        self.on_combo(combo_spec(self.held, key, self.mac), time_ms)

    def release(self, keysym: str, keycode: int = 0, time_ms: int = 0) -> None:
        mod = modifier_of(keysym, self.mac)
        if mod is not None:
            self.held.discard(mod)
            if not self.held and self.peak and not self.used:
                self.on_combo(combo_spec(self.peak, None, self.mac), time_ms)
            if not self.held:
                self.peak = set()
                self.used = False
            return
        key = key_name(keysym, keycode, "shift" in self.held, self.windows)
        if key is not None:
            self.down.discard(key)
            self._last_release = (key, time_ms)

    def reset(self) -> None:
        self.held.clear()
        self.peak.clear()
        self.down.clear()
        self.used = False
        self._last_release = None


def bind_capture(widget, capture: KeyCapture) -> None:
    """tkinter のウィジェットにキー記録をつなぐ（Tab なども横取りして記録する）。"""

    def on_press(event):
        capture.press(event.keysym, event.keycode, event.time)
        return "break"

    def on_release(event):
        capture.release(event.keysym, event.keycode, event.time)
        return "break"

    widget.bind("<KeyPress>", on_press)
    widget.bind("<KeyRelease>", on_release)
    widget.bind("<FocusOut>", lambda e: capture.reset(), add="+")


# --- 「キー登録」の画面 ------------------------------------------------------------

recording = {"active": False}  # 記録中は Mac の Cmd+Q などで終了しないようにする


def ask_keystroke(parent, initial: Optional[str] = None, mac: bool = IS_MAC) -> Optional[str]:
    """キーの組み合わせを押して登録する画面。OK なら "ctrl+shift+t" などを返す。"""
    import tkinter as tk
    from tkinter import ttk

    win_label = "Command" if mac else "Win"
    alt_label = "Option" if mac else "Alt"
    result: List[Optional[str]] = [None]

    dlg = tk.Toplevel(parent)
    dlg.title("キー操作を登録")
    dlg.transient(parent)
    dlg.resizable(False, False)
    frame = ttk.Frame(dlg, padding=14)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="割り当てたいキーの組み合わせを押してください（例: Ctrl + Shift + T）").pack(anchor="w")

    capture_box = tk.Label(
        frame,
        text="",
        font=("", 16, "bold"),
        width=28,
        height=2,
        relief="solid",
        borderwidth=1,
        bg="white",
        fg="#1a1a1a",
        takefocus=1,
        highlightthickness=3,
        highlightcolor="#2f7ae5",
        highlightbackground="#cccccc",
    )
    capture_box.pack(fill="x", pady=8)
    hint_var = tk.StringVar()
    ttk.Label(frame, textvariable=hint_var, foreground="#555").pack(anchor="w")

    # 記録できないキー（Win+D など OS が先に使うもの）は、チェックと一覧で指定する
    manual = ttk.LabelFrame(frame, text="手で指定（押しても記録できないキーの場合）", padding=8)
    manual.pack(fill="x", pady=(10, 0))
    mod_vars = {m: tk.BooleanVar() for m in MODIFIER_ORDER}
    labels = {"ctrl": "Ctrl", "alt": alt_label, "shift": "Shift", "win": win_label}
    for m in MODIFIER_ORDER:
        ttk.Checkbutton(manual, text=labels[m], variable=mod_vars[m], command=lambda: update_preview()).pack(side="left")
    ttk.Label(manual, text="＋").pack(side="left", padx=4)
    key_cb = ttk.Combobox(manual, values=KEY_CHOICES, width=14)
    key_cb.pack(side="left")
    key_cb.bind("<<ComboboxSelected>>", lambda e: update_preview())
    key_cb.bind("<KeyRelease>", lambda e: update_preview())

    preview_var = tk.StringVar()
    ttk.Label(frame, textvariable=preview_var).pack(anchor="w", pady=(8, 0))

    def current_spec() -> str:
        return combo_spec([m for m, v in mod_vars.items() if v.get()], key_cb.get().strip().lower(), mac)

    def update_preview() -> None:
        spec = current_spec()
        shown = " + ".join(p.capitalize() if len(p) > 1 else p.upper() for p in spec.split("+")) if spec else "（未入力）"
        capture_box.configure(text=shown)
        if spec and not is_valid_combo(spec):
            preview_var.set(f"設定される値: {spec}  ⚠ このキーは使えません")
        else:
            preview_var.set(f"設定される値: {spec or '（なし）'}")

    def set_spec(spec: str) -> None:
        mods, key = split_spec(spec)
        for m, v in mod_vars.items():
            v.set(m in mods)
        key_cb.set(key)
        update_preview()

    def on_combo(spec: str, _time: int) -> None:
        set_spec(spec)
        hint_var.set("登録しました。押し直すと変更できます。よければ「OK」を押してください。")

    capture = KeyCapture(on_combo, mac=mac)
    capture.on_unknown = lambda keysym: hint_var.set(f"「{keysym}」キーは登録できません。")
    bind_capture(capture_box, capture)

    def focus_in(_e=None) -> None:
        recording["active"] = True
        hint_var.set("キーを押してください…")

    def focus_out(_e=None) -> None:
        recording["active"] = False
        hint_var.set("上の枠をクリックしてからキーを押してください。")

    capture_box.bind("<FocusIn>", focus_in, add="+")
    capture_box.bind("<FocusOut>", focus_out, add="+")
    capture_box.bind("<Button-1>", lambda e: capture_box.focus_set())

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(12, 0))

    def ok() -> None:
        spec = current_spec()
        if not spec or not is_valid_combo(spec):
            hint_var.set("キーの組み合わせを入力してください。")
            return
        result[0] = spec
        close()

    def close() -> None:
        recording["active"] = False
        dlg.grab_release()
        dlg.destroy()

    def on_window_close() -> None:
        if "alt" in capture.held:  # Alt+F4 を記録しようとしている
            return
        close()

    ttk.Button(buttons, text="キャンセル", command=close).pack(side="right")
    ttk.Button(buttons, text="OK", command=ok).pack(side="right", padx=6)
    ttk.Button(buttons, text="クリア", command=lambda: set_spec("")).pack(side="left")
    dlg.protocol("WM_DELETE_WINDOW", on_window_close)

    set_spec(initial if initial and is_valid_combo(initial) else "")
    dlg.wait_visibility()
    dlg.grab_set()
    capture_box.focus_force()
    focus_in()
    dlg.wait_window()
    return result[0]
