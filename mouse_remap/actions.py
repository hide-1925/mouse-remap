"""ボタンに割り当てる「動作」の解釈と実行.

設定ファイルでは動作を文字列で書く:
  native            … 変更しない（マウス本来の動作）
  none              … 何もしない（ボタンを無効化）
  ctrl+c            … キーの組み合わせ（win / cmd / ctrl / alt / shift ...）
  copy, task_view   … プリセット（OS に合わせたショートカットに変換）
  mouse:middle      … マウスボタン（left/right/middle/back/forward/double）
  scroll:left       … スクロール（up/down/left/right、:3 のように量も指定可）
  zoom:in           … Ctrl（Mac は Cmd）+ ホイールでズーム
  run:notepad.exe   … コマンドを実行
  text:こんにちは   … 文字列を入力
  macro:名前        … [macros] に書いたマクロ（複数の動作を順番に実行）
  wait:200          … 200 ミリ秒待つ（マクロの中だけ）
"""

from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")


# --- 出力先（キー送出など） ---------------------------------------------------


class Output:
    """実際にキーやマウス操作を送るもの。テストでは記録用の実装に差し替える。"""

    def key_down(self, key: str) -> None:
        raise NotImplementedError

    def key_up(self, key: str) -> None:
        raise NotImplementedError

    def mouse_down(self, button: str) -> None:
        raise NotImplementedError

    def mouse_up(self, button: str) -> None:
        raise NotImplementedError

    def scroll(self, dx: int, dy: int) -> None:
        raise NotImplementedError

    def type_text(self, text: str) -> None:
        raise NotImplementedError

    def run(self, command: str) -> None:
        kwargs = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        subprocess.Popen(command, shell=True, **kwargs)  # noqa: S602 - 利用者自身の設定

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def run_job(self, job: Callable[[], None]) -> None:
        """マクロなど時間のかかる処理を実行する。ここではその場で実行（実際の出力では別スレッド）。"""
        job()


# --- キー名 -------------------------------------------------------------------

MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "option": "alt",
    "opt": "alt",
    "win": "cmd",
    "windows": "cmd",
    "cmd": "cmd",
    "command": "cmd",
    "super": "cmd",
    "meta": "cmd",
}

SPECIAL_KEYS = {
    "enter": "enter",
    "return": "enter",
    "esc": "esc",
    "escape": "esc",
    "tab": "tab",
    "space": "space",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "ins": "insert",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "page_up": "page_up",
    "pgup": "page_up",
    "pagedown": "page_down",
    "page_down": "page_down",
    "pgdn": "page_down",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "capslock": "caps_lock",
    "caps_lock": "caps_lock",
    "printscreen": "print_screen",
    "print_screen": "print_screen",
    "prtsc": "print_screen",
    "menu": "menu",
    "apps": "menu",
    "pause": "pause",
    "numlock": "num_lock",
    "scrolllock": "scroll_lock",
    "volume_up": "media_volume_up",
    "volume_down": "media_volume_down",
    "mute": "media_volume_mute",
    "volume_mute": "media_volume_mute",
    "play_pause": "media_play_pause",
    "media_play_pause": "media_play_pause",
    "next_track": "media_next",
    "media_next": "media_next",
    "prev_track": "media_previous",
    "media_previous": "media_previous",
    "plus": "char:+",
    "minus": "char:-",
}
for _i in range(1, 21):
    SPECIAL_KEYS[f"f{_i}"] = f"f{_i}"

MOUSE_BUTTONS = ("left", "right", "middle", "back", "forward", "double")


def normalize_key(name: str) -> str:
    """キー名を内部表記へ。修飾キーは 'ctrl' など、文字キーは 'char:c'。"""
    k = name.strip().lower()
    if k in MODIFIER_ALIASES:
        return MODIFIER_ALIASES[k]
    if k in SPECIAL_KEYS:
        return SPECIAL_KEYS[k]
    if len(name.strip()) == 1:
        return "char:" + name.strip().lower()
    raise ValueError(f"不明なキー名です: {name!r}")


# --- 動作 ---------------------------------------------------------------------


class Action:
    """ボタンを押した/離したときの動作。"""

    #: True ならボタンを押している間だけ有効（キーやマウスボタンの押しっぱなし）
    holdable = False
    text = ""

    def press(self, out: Output) -> None:
        pass

    def release(self, out: Output) -> None:
        pass

    def trigger(self, out: Output) -> None:
        self.press(out)
        self.release(out)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.text}>"


class NoAction(Action):
    text = "none"


class KeyCombo(Action):
    holdable = True

    def __init__(self, keys: List[str], text: str = ""):
        self.keys = keys
        self.text = text or "+".join(keys)

    def press(self, out: Output) -> None:
        for k in self.keys:
            out.key_down(k)

    def release(self, out: Output) -> None:
        for k in reversed(self.keys):
            out.key_up(k)


class MouseButton(Action):
    holdable = True

    def __init__(self, button: str):
        self.button = button
        self.text = f"mouse:{button}"

    def press(self, out: Output) -> None:
        if self.button == "double":
            for _ in range(2):
                out.mouse_down("left")
                out.mouse_up("left")
        else:
            out.mouse_down(self.button)

    def release(self, out: Output) -> None:
        if self.button != "double":
            out.mouse_up(self.button)


class Scroll(Action):
    def __init__(self, dx: int, dy: int, text: str = ""):
        self.dx, self.dy = dx, dy
        self.text = text

    def press(self, out: Output) -> None:
        out.scroll(self.dx, self.dy)


class Zoom(Action):
    def __init__(self, direction: int, text: str = ""):
        self.direction = direction
        self.text = text

    def press(self, out: Output) -> None:
        mod = "cmd" if IS_MAC else "ctrl"
        out.key_down(mod)
        try:
            out.scroll(0, self.direction)
        finally:
            out.key_up(mod)


class RunCommand(Action):
    def __init__(self, command: str):
        self.command = command
        self.text = f"run:{command}"

    def press(self, out: Output) -> None:
        out.run(self.command)


class TypeText(Action):
    def __init__(self, value: str):
        self.value = value
        self.text = f"text:{value}"

    def press(self, out: Output) -> None:
        out.type_text(self.value)


class Wait(Action):
    """マクロの中で待つ。"""

    def __init__(self, ms: int):
        self.ms = ms
        self.text = f"wait:{ms}"

    def press(self, out: Output) -> None:
        out.sleep(self.ms / 1000)


MACRO_STEP_GAP = 0.02  # マクロの動作と動作の間の最小の間隔（速すぎると取りこぼすアプリがあるため）
MAX_WAIT_MS = 60000
MACRO_MAX_STEPS = 500


class Macro(Action):
    """複数の動作を順番に実行する。押すたびに最後まで 1 回実行する（押しっぱなしにはならない）。"""

    def __init__(self, name: str, steps: List[Action]):
        self.name = name
        self.steps = steps
        self.text = f"macro:{name}"

    def press(self, out: Output) -> None:
        out.run_job(lambda: self.run(out))

    def run(self, out: Output) -> None:
        for i, step in enumerate(self.steps):
            try:
                step.trigger(out)
            except Exception as e:
                log.warning("マクロ「%s」の %d 番目（%s）で止まりました: %s", self.name, i + 1, step.text, e)
                return
            if not isinstance(step, Wait) and i + 1 < len(self.steps):
                out.sleep(MACRO_STEP_GAP)


# --- プリセット ---------------------------------------------------------------

# 名前: (表示名, Windows での動作, Mac での動作)
PRESETS: Dict[str, Tuple[str, str, str]] = {
    "native": ("標準の動作（変更しない）", "native", "native"),
    "none": ("何もしない（無効化）", "none", "none"),
    "task_view": ("タスクビュー / Mission Control", "win+tab", "ctrl+up"),
    "show_desktop": ("デスクトップを表示", "win+d", "f11"),
    "desktop_left": ("左のデスクトップへ", "ctrl+win+left", "ctrl+left"),
    "desktop_right": ("右のデスクトップへ", "ctrl+win+right", "ctrl+right"),
    "app_switch": ("アプリ切り替え", "alt+tab", "cmd+tab"),
    "app_expose": ("アプリのウィンドウ一覧", "win+tab", "ctrl+down"),
    "search": ("検索 / Spotlight", "win+s", "cmd+space"),
    "copy": ("コピー", "ctrl+c", "cmd+c"),
    "paste": ("貼り付け", "ctrl+v", "cmd+v"),
    "cut": ("切り取り", "ctrl+x", "cmd+x"),
    "undo": ("元に戻す", "ctrl+z", "cmd+z"),
    "redo": ("やり直し", "ctrl+y", "cmd+shift+z"),
    "select_all": ("すべて選択", "ctrl+a", "cmd+a"),
    "save": ("保存", "ctrl+s", "cmd+s"),
    "find": ("検索（ページ内）", "ctrl+f", "cmd+f"),
    "browser_back": ("ブラウザで戻る", "alt+left", "cmd+["),
    "browser_forward": ("ブラウザで進む", "alt+right", "cmd+]"),
    "refresh": ("再読み込み", "f5", "cmd+r"),
    "new_tab": ("新しいタブ", "ctrl+t", "cmd+t"),
    "close_tab": ("タブを閉じる", "ctrl+w", "cmd+w"),
    "reopen_tab": ("閉じたタブを開き直す", "ctrl+shift+t", "cmd+shift+t"),
    "next_tab": ("次のタブ", "ctrl+tab", "ctrl+tab"),
    "prev_tab": ("前のタブ", "ctrl+shift+tab", "ctrl+shift+tab"),
    "zoom_in": ("拡大", "zoom:in", "zoom:in"),
    "zoom_out": ("縮小", "zoom:out", "zoom:out"),
    "zoom_reset": ("拡大率を戻す", "ctrl+0", "cmd+0"),
    "screenshot": ("スクリーンショット（範囲指定）", "win+shift+s", "cmd+shift+4"),
    "lock": ("画面をロック", "win+l", "ctrl+cmd+q"),
    "emoji": ("絵文字パネル", "win+.", "ctrl+cmd+space"),
    "volume_up": ("音量を上げる", "volume_up", "volume_up"),
    "volume_down": ("音量を下げる", "volume_down", "volume_down"),
    "mute": ("ミュート", "mute", "mute"),
    "play_pause": ("再生 / 一時停止", "play_pause", "play_pause"),
    "next_track": ("次の曲", "next_track", "next_track"),
    "prev_track": ("前の曲", "prev_track", "prev_track"),
    "left_click": ("左クリック", "mouse:left", "mouse:left"),
    "right_click": ("右クリック", "mouse:right", "mouse:right"),
    "middle_click": ("ミドルクリック", "mouse:middle", "mouse:middle"),
    "double_click": ("ダブルクリック", "mouse:double", "mouse:double"),
    "back_button": ("戻る（マウスボタン4）", "mouse:back", "mouse:back"),
    "forward_button": ("進む（マウスボタン5）", "mouse:forward", "mouse:forward"),
    "scroll_left": ("左へスクロール", "scroll:left", "scroll:left"),
    "scroll_right": ("右へスクロール", "scroll:right", "scroll:right"),
    "scroll_up": ("上へスクロール", "scroll:up", "scroll:up"),
    "scroll_down": ("下へスクロール", "scroll:down", "scroll:down"),
}


class _Native:
    """「変更しない」を表す印。この動作のボタンは横取り（divert）しない。"""

    text = "native"

    def __repr__(self) -> str:
        return "<native>"


NATIVE = _Native()


def parse_action(
    spec: Optional[str],
    mac: Optional[bool] = None,
    _presets: bool = True,
    macros: Optional[Dict[str, "Macro"]] = None,
    in_macro: bool = False,
):
    """文字列を Action（または NATIVE）に変換する。書式が誤っていれば ValueError。

    macros: 使えるマクロ（名前 → Macro）。in_macro: マクロの手順として解釈する（wait: が使える）。
    """
    if mac is None:
        mac = IS_MAC
    if spec is None:
        return NATIVE
    s = str(spec).strip()
    low = s.lower()
    if low.startswith("macro:"):
        name = s.split(":", 1)[1].strip()
        if in_macro:
            raise ValueError("マクロの中で別のマクロは使えません")
        if not macros or name not in macros:
            raise ValueError(f"マクロ「{name}」が [macros] にありません")
        return macros[name]
    if low.startswith("wait:"):
        if not in_macro:
            raise ValueError("wait: はマクロの中だけで使えます")
        try:
            ms = int(low.split(":", 1)[1].strip())
        except ValueError:
            raise ValueError("wait: の後はミリ秒の数字です（例: wait:200）") from None
        if not 0 <= ms <= MAX_WAIT_MS:
            raise ValueError(f"wait: は 0〜{MAX_WAIT_MS} ミリ秒です")
        return Wait(ms)
    if low in ("", "native", "default"):
        return NATIVE
    if low in ("none", "disable", "disabled", "nothing"):
        return NoAction()
    if _presets and low in PRESETS:
        label, win, macspec = PRESETS[low]
        action = parse_action(macspec if mac else win, mac, _presets=False, in_macro=in_macro)
        if isinstance(action, Action):
            action.text = low
        return action
    if low.startswith("mouse:"):
        button = low.split(":", 1)[1].strip()
        if button not in MOUSE_BUTTONS:
            raise ValueError(f"不明なマウスボタンです: {button!r}（{', '.join(MOUSE_BUTTONS)}）")
        return MouseButton(button)
    if low.startswith("scroll:"):
        parts = low.split(":")
        direction = parts[1].strip()
        amount = int(parts[2]) if len(parts) > 2 and parts[2].strip() else 1
        vectors = {"up": (0, 1), "down": (0, -1), "left": (-1, 0), "right": (1, 0)}
        if direction not in vectors:
            raise ValueError(f"不明なスクロール方向です: {direction!r}")
        vx, vy = vectors[direction]
        return Scroll(vx * amount, vy * amount, text=low)
    if low.startswith("zoom:"):
        direction = low.split(":", 1)[1].strip()
        if direction not in ("in", "out"):
            raise ValueError("zoom: の後は in か out です")
        return Zoom(1 if direction == "in" else -1, text=low)
    if low.startswith("run:"):
        command = s.split(":", 1)[1].strip()
        if not command:
            raise ValueError("run: の後に実行するコマンドを書いてください")
        return RunCommand(command)
    if low.startswith("text:"):
        return TypeText(s.split(":", 1)[1])
    # キーの組み合わせ。'+' キー自体は "plus" と書く
    keys = [normalize_key(p) for p in s.split("+")]
    return KeyCombo(keys, text=low)


def parse_macro_steps(name: str, steps: List[str], mac: Optional[bool] = None) -> Macro:
    """[macros] の 1 つを Macro に。手順に誤りがあれば ValueError（何番目かを含む）。"""
    if not steps:
        raise ValueError("手順が空です")
    if len(steps) > MACRO_MAX_STEPS:
        raise ValueError(f"手順は {MACRO_MAX_STEPS} 個までです")
    parsed: List[Action] = []
    for i, spec in enumerate(steps):
        try:
            if not isinstance(spec, str):
                raise ValueError("手順は文字列で書いてください")
            action = parse_action(spec, mac, in_macro=True)
            if action is NATIVE:
                raise ValueError("マクロの中では native は使えません")
        except ValueError as e:
            raise ValueError(f"{i + 1} 番目（{spec!r}）: {e}") from None
        parsed.append(action)
    return Macro(name, parsed)


def preset_choices(mac: Optional[bool] = None) -> List[Tuple[str, str]]:
    """GUI 用: (設定値, 表示名) の一覧。"""
    if mac is None:
        mac = IS_MAC
    result = []
    for name, (label, win, macspec) in PRESETS.items():
        shortcut = macspec if mac else win
        hint = "" if shortcut in (name, "native", "none") or ":" in shortcut else f"  [{shortcut}]"
        result.append((name, label + hint))
    return result


# --- pynput を使った実装 --------------------------------------------------------


class PynputOutput(Output):
    """pynput でキー/マウス操作を送る（Windows / Mac / Linux(X11)）。"""

    def __init__(self) -> None:
        from pynput import keyboard, mouse

        self._keyboard = keyboard
        self._kb = keyboard.Controller()
        self._mouse = mouse.Controller()
        self._buttons = {
            "left": mouse.Button.left,
            "right": mouse.Button.right,
            "middle": mouse.Button.middle,
        }
        for name, attr in (("back", "x1"), ("forward", "x2")):
            button = getattr(mouse.Button, attr, None)
            if button is None:  # Mac/Linux では button8/button9
                button = getattr(mouse.Button, "button8" if name == "back" else "button9", None)
            if button is not None:
                self._buttons[name] = button
        self._jobs: "queue.Queue[Callable[[], None]]" = queue.Queue(maxsize=20)
        threading.Thread(target=self._job_loop, daemon=True).start()

    def run_job(self, job: Callable[[], None]) -> None:
        """マクロは別スレッドで順番に実行する（待ち時間の間もボタンの処理を止めないため）。"""
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            log.warning("マクロの実行待ちが多すぎるため、今回の分は実行しません")

    def _job_loop(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                job()
            except Exception as e:  # pragma: no cover - Macro.run で記録済み
                log.warning("マクロの実行に失敗しました: %s", e)

    def _resolve(self, key: str):
        kb = self._keyboard
        if key.startswith("char:"):
            ch = key[5:]
            if IS_WINDOWS and ch.isascii() and ch.isalnum():
                # 仮想キーコードで送る（Ctrl などと組み合わせても確実に効く）
                return kb.KeyCode.from_vk(ord(ch.upper()))
            return kb.KeyCode.from_char(ch)
        resolved = getattr(kb.Key, key, None)
        if resolved is None:
            raise ValueError(f"このOSでは使えないキーです: {key}")
        return resolved

    def key_down(self, key: str) -> None:
        self._kb.press(self._resolve(key))

    def key_up(self, key: str) -> None:
        self._kb.release(self._resolve(key))

    def mouse_down(self, button: str) -> None:
        if button not in self._buttons and IS_MAC:
            return _mac_other_button(button, True)
        if button not in self._buttons:
            raise ValueError(f"このOSでは使えないマウスボタンです: {button}")
        self._mouse.press(self._buttons[button])

    def mouse_up(self, button: str) -> None:
        if button not in self._buttons and IS_MAC:
            return _mac_other_button(button, False)
        if button not in self._buttons:
            raise ValueError(f"このOSでは使えないマウスボタンです: {button}")
        self._mouse.release(self._buttons[button])

    def scroll(self, dx: int, dy: int) -> None:
        self._mouse.scroll(dx, dy)

    def type_text(self, text: str) -> None:
        self._kb.type(text)


def _mac_other_button(button: str, down: bool) -> None:
    """macOS で戻る/進むボタン（ボタン番号 3/4）を送る。pynput では送れないため Quartz を直接使う。"""
    import Quartz  # pynput が依存している pyobjc に含まれる

    number = {"back": 3, "forward": 4}.get(button)
    if number is None:
        raise ValueError(f"このOSでは使えないマウスボタンです: {button}")
    pos = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    kind = Quartz.kCGEventOtherMouseDown if down else Quartz.kCGEventOtherMouseUp
    event = Quartz.CGEventCreateMouseEvent(None, kind, pos, number)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
