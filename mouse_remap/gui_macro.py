"""設定画面の「マクロ」タブ（Keychron Launcher のマクロ画面を参考にした作り）.

- 左: マクロの一覧（新規・名前の変更・削除・書き出し・読み込み）
- 右: 手順の一覧。「記録」でキー操作をそのまま記録できる（待ち時間: 入れない / 押したとおり / 一定）
- 手順は追加・編集・並べ替え・削除ができる（キー、文字入力、待ち時間、そのほかの動作）

マクロは設定ファイルの [macros] に 名前 = ["手順", ...] の形で保存し、ボタンには "macro:名前" で割り当てる。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from . import actions
from .keyrecord import KeyCapture, ask_keystroke, bind_capture, recording

SEP = " — "
EXPORT_KIND = "mouse-remap-macros"
DELAY_NONE, DELAY_RECORDED, DELAY_FIXED = "none", "recorded", "fixed"


# --- 画面に依存しない部分 ----------------------------------------------------------


def step_label(spec: str, presets: Dict[str, str]) -> str:
    """手順の一覧での表示。"""
    low = spec.strip().lower()
    if low.startswith("wait:"):
        return f"[待つ]　{low[5:].strip()} ミリ秒"
    if low.startswith("text:"):
        return f"[文字入力]　{spec.split(':', 1)[1]}"
    if low.startswith("run:"):
        return f"[実行]　{spec.split(':', 1)[1].strip()}"
    if low.startswith(("mouse:", "scroll:", "zoom:")):
        return f"[マウス]　{low}"
    if low in presets:
        return f"[動作]　{low}{SEP}{presets[low]}"
    return f"[キー]　{low}"


def unique_name(base: str, existing: List[str]) -> str:
    if base not in existing:
        return base
    i = 2
    while f"{base} ({i})" in existing:
        i += 1
    return f"{base} ({i})"


def new_macro_name(existing: List[str]) -> str:
    i = 1
    while f"マクロ{i}" in existing:
        i += 1
    return f"マクロ{i}"


def check_macro_name(name: str, existing: List[str]) -> Optional[str]:
    """名前に問題があれば理由を返す。"""
    if not name:
        return "名前を入力してください。"
    if len(name) > 40:
        return "名前は 40 文字までです。"
    if SEP.strip() in name or '"' in name or "\n" in name:
        return "名前に「—」や「\"」は使えません。"
    if name in existing:
        return "同じ名前のマクロがあります。"
    return None


def macro_refs(data: Dict[str, Any], name: str) -> int:
    """ボタンなどで "macro:名前" が使われている数。"""
    target = f"macro:{name}"
    count = 0

    def walk(value: Any) -> None:
        nonlocal count
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, str) and value.strip() == target:
            count += 1

    for key in ("buttons", "thumbwheel", "app", "device", "elecom"):
        walk(data.get(key))
    return count


def rename_macro_refs(data: Dict[str, Any], old: str, new: Optional[str]) -> None:
    """"macro:old" を "macro:new" に書き換える。new が None（削除）なら、
    アプリの設定では消して共通の設定を使い、それ以外では native（標準の動作）にする。"""
    target = f"macro:{old}"

    def walk(table: Dict[str, Any], in_app: bool) -> None:
        for key in list(table):
            value = table[key]
            if isinstance(value, dict):
                walk(value, in_app or key == "app")
            elif isinstance(value, str) and value.strip() == target:
                if new is not None:
                    table[key] = f"macro:{new}"
                elif in_app:
                    del table[key]
                else:
                    table[key] = "native"

    for key in ("buttons", "thumbwheel", "app", "device", "elecom"):
        if isinstance(data.get(key), dict):
            walk(data[key], key == "app")


def export_macros(macros: Dict[str, List[str]]) -> str:
    return json.dumps({"kind": EXPORT_KIND, "version": 1, "macros": macros}, ensure_ascii=False, indent=2)


def import_macros(text: str, existing: Dict[str, List[str]]) -> tuple:
    """書き出したファイルを読み込む。(追加した名前の一覧, 読み込めなかった理由の一覧)。

    同じ名前があるときは「名前 (2)」のように別の名前で追加する。
    """
    try:
        payload = json.loads(text)
    except ValueError as e:
        raise ValueError(f"マクロのファイルではありません: {e}") from None
    if not isinstance(payload, dict) or payload.get("kind") != EXPORT_KIND or not isinstance(payload.get("macros"), dict):
        raise ValueError("mouse-remap で書き出したマクロのファイルではありません")
    added: List[str] = []
    errors: List[str] = []
    for name, steps in payload["macros"].items():
        if not isinstance(steps, list):
            errors.append(f"{name}: 手順の形式が正しくありません")
            continue
        try:
            actions.parse_macro_steps(name, steps)
        except ValueError as e:
            errors.append(f"{name}: {e}")
            continue
        new_name = unique_name(str(name), list(existing))
        existing[new_name] = [str(s) for s in steps]
        added.append(new_name)
    return added, errors


def recorded_steps(combos: List[tuple], mode: str, fixed_ms: int) -> List[str]:
    """記録した (組み合わせ, 時刻ms) の並びを手順にする。mode で待ち時間の入れ方を変える。"""
    steps: List[str] = []
    prev_time: Optional[int] = None
    for spec, time_ms in combos:
        if prev_time is not None:
            if mode == DELAY_FIXED and fixed_ms > 0:
                steps.append(f"wait:{fixed_ms}")
            elif mode == DELAY_RECORDED:
                gap = int(round(max(0, time_ms - prev_time) / 10.0)) * 10
                gap = min(gap, actions.MAX_WAIT_MS)
                if gap >= 10:
                    steps.append(f"wait:{gap}")
        steps.append(spec)
        prev_time = time_ms
    return steps


# --- 画面 ---------------------------------------------------------------------------


def build_macro_tab(
    parent,
    data: Dict[str, Any],
    presets: Dict[str, str],
    action_choices: Callable[[], List[str]],
    on_change: Callable[[Optional[str], Optional[str]], None],
    mac: bool = actions.IS_MAC,
):
    """マクロタブを作る。on_change(旧名, 新名) はマクロの追加（旧名 None）・名前の変更・削除（新名 None）のときに呼ぶ。"""
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    macros: Dict[str, List[str]] = data.setdefault("macros", {})
    state: Dict[str, Any] = {"selected": None, "recording": False, "combos": [], "insert_at": 0}

    outer = ttk.Frame(parent, padding=10)
    outer.pack(fill="both", expand=True)
    ttk.Label(
        outer,
        text=(
            "複数の操作を順番に実行するマクロを作れます。ボタンに割り当てるには、"
            "「ボタンの割り当て」タブの一覧で「macro:名前」を選びます。"
        ),
        wraplength=820,
        foreground="#555",
    ).pack(anchor="w", pady=(0, 8))
    body = ttk.Frame(outer)
    body.pack(fill="both", expand=True)

    # --- 左: マクロの一覧 ---
    left = ttk.LabelFrame(body, text="マクロ", padding=8)
    left.pack(side="left", fill="y")
    macro_list = tk.Listbox(left, height=16, width=22, exportselection=False, activestyle="none")
    macro_list.pack(fill="y", expand=True)
    left_buttons = ttk.Frame(left)
    left_buttons.pack(fill="x", pady=(6, 0))

    # --- 右: 手順 ---
    right = ttk.LabelFrame(body, text="手順", padding=8)
    right.pack(side="left", fill="both", expand=True, padx=(10, 0))

    record_row = ttk.Frame(right)
    record_row.pack(fill="x")
    record_btn = ttk.Button(record_row, text="● 記録開始", width=14)
    record_btn.pack(side="left")
    capture_box = tk.Label(
        record_row,
        text="「記録開始」の後に押したキーが手順になります",
        relief="solid",
        borderwidth=1,
        bg="white",
        takefocus=1,
        highlightthickness=3,
        highlightcolor="#e5483b",
        highlightbackground="#cccccc",
        anchor="w",
        padx=8,
        pady=6,
    )
    capture_box.pack(side="left", fill="x", expand=True, padx=(8, 0))

    delay_row = ttk.Frame(right)
    delay_row.pack(fill="x", pady=(6, 4))
    ttk.Label(delay_row, text="記録するときの待ち時間:").pack(side="left")
    delay_mode = tk.StringVar(value=DELAY_NONE)
    fixed_ms = tk.IntVar(value=50)
    for value, text in ((DELAY_NONE, "入れない"), (DELAY_RECORDED, "押したとおり"), (DELAY_FIXED, "一定")):
        ttk.Radiobutton(delay_row, text=text, variable=delay_mode, value=value).pack(side="left", padx=(6, 0))
    ttk.Spinbox(delay_row, from_=0, to=5000, increment=10, textvariable=fixed_ms, width=6).pack(side="left", padx=(4, 0))
    ttk.Label(delay_row, text="ミリ秒").pack(side="left", padx=(2, 0))

    steps_frame = ttk.Frame(right)
    steps_frame.pack(fill="both", expand=True)
    step_list = tk.Listbox(steps_frame, height=14, exportselection=False, activestyle="none")
    step_scroll = ttk.Scrollbar(steps_frame, orient="vertical", command=step_list.yview)
    step_list.configure(yscrollcommand=step_scroll.set)
    step_list.pack(side="left", fill="both", expand=True)
    step_scroll.pack(side="left", fill="y")
    step_buttons = ttk.Frame(steps_frame)
    step_buttons.pack(side="left", fill="y", padx=(8, 0))

    status_var = tk.StringVar()
    ttk.Label(right, textvariable=status_var, foreground="#555", wraplength=520).pack(anchor="w", pady=(6, 0))

    # --- 表示の更新 ---
    def names() -> List[str]:
        return list(macros)

    def refresh_macros(select: Optional[str] = None) -> None:
        macro_list.delete(0, "end")
        for name in names():
            macro_list.insert("end", name)
        if select in macros:
            i = names().index(select)
            macro_list.selection_clear(0, "end")
            macro_list.selection_set(i)
            macro_list.see(i)
        state["selected"] = select if select in macros else None
        refresh_steps()

    def refresh_steps(select: Optional[int] = None) -> None:
        step_list.delete(0, "end")
        name = state["selected"]
        enabled = name is not None
        for child in list(step_buttons.winfo_children()) + [record_btn]:
            child.state(["!disabled"] if enabled else ["disabled"])
        if not enabled:
            right.configure(text="手順")
            status_var.set("左の一覧でマクロを選ぶか、「新規」で作ってください。" if not macros else "")
            return
        right.configure(text=f"「{name}」の手順")
        for spec in macros[name]:
            step_list.insert("end", step_label(spec, presets))
        if select is not None and macros[name]:
            select = max(0, min(select, len(macros[name]) - 1))
            step_list.selection_set(select)
            step_list.see(select)
        status_var.set(
            f"{len(macros[name])} 個の手順" if macros[name] else "手順がありません。「記録開始」か右のボタンで追加してください。"
        )

    def selected_step() -> Optional[int]:
        sel = step_list.curselection()
        return int(sel[0]) if sel else None

    def insert_steps(new_steps: List[str]) -> None:
        name = state["selected"]
        if name is None or not new_steps:
            return
        at = selected_step()
        at = len(macros[name]) if at is None else at + 1
        macros[name][at:at] = new_steps
        refresh_steps(at + len(new_steps) - 1)

    # --- マクロの一覧の操作 ---
    def on_select_macro(_event=None) -> None:
        stop_recording()
        sel = macro_list.curselection()
        state["selected"] = names()[int(sel[0])] if sel else None
        refresh_steps()

    macro_list.bind("<<ListboxSelect>>", on_select_macro)

    def ask_name(title: str, initial: str, exclude: Optional[str] = None) -> Optional[str]:
        while True:
            name = simpledialog.askstring(title, "マクロの名前:", initialvalue=initial, parent=parent)
            if name is None:
                return None
            name = name.strip()
            problem = check_macro_name(name, [n for n in names() if n != exclude])
            if problem is None:
                return name
            messagebox.showerror(title, problem, parent=parent)
            initial = name

    def new_macro() -> None:
        name = ask_name("新しいマクロ", new_macro_name(names()))
        if name is None:
            return
        macros[name] = []
        refresh_macros(name)
        on_change(None, name)

    def rename_macro() -> None:
        old = state["selected"]
        if old is None:
            return
        new = ask_name("名前の変更", old, exclude=old)
        if new is None or new == old:
            return
        items = [(new if k == old else k, v) for k, v in macros.items()]
        macros.clear()
        macros.update(items)
        on_change(old, new)
        refresh_macros(new)

    def delete_macro() -> None:
        name = state["selected"]
        if name is None:
            return
        used = macro_refs(data, name)
        message = f"マクロ「{name}」を削除しますか？"
        if used:
            message += f"\n{used} か所で使われています。それらは標準の動作（アプリごとの設定では共通の設定）に戻ります。"
        if not messagebox.askyesno("マクロの削除", message, parent=parent):
            return
        del macros[name]
        on_change(name, None)
        refresh_macros(None)

    def export_file() -> None:
        if not macros:
            messagebox.showinfo("書き出し", "書き出すマクロがありません。", parent=parent)
            return
        path = filedialog.asksaveasfilename(
            parent=parent, title="マクロを書き出す", defaultextension=".json",
            initialfile="mouse-remap-macros.json", filetypes=[("マクロ", "*.json")],
        )
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(export_macros(macros))
            status_var.set(f"{len(macros)} 個のマクロを書き出しました。")

    def import_file() -> None:
        path = filedialog.askopenfilename(parent=parent, title="マクロを読み込む", filetypes=[("マクロ", "*.json")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                added, errors = import_macros(f.read(), macros)
        except (OSError, ValueError) as e:
            messagebox.showerror("読み込み", str(e), parent=parent)
            return
        for name in added:
            on_change(None, name)
        refresh_macros(added[0] if added else state["selected"])
        text = f"{len(added)} 個のマクロを読み込みました。"
        if errors:
            text += "\n読み込めなかったもの:\n" + "\n".join(errors)
        messagebox.showinfo("読み込み", text, parent=parent)

    for text, command in (
        ("新規", new_macro),
        ("名前を変更…", rename_macro),
        ("削除", delete_macro),
        ("書き出し…", export_file),
        ("読み込み…", import_file),
    ):
        ttk.Button(left_buttons, text=text, command=command).pack(fill="x", pady=1)

    # --- 記録 ---
    def on_combo(spec: str, time_ms: int) -> None:
        if state["recording"]:
            state["combos"].append((spec, time_ms))
            pending = recorded_steps(state["combos"], delay_mode.get(), int(fixed_ms.get() or 0))
            capture_box.configure(text="記録中: " + "  ".join(s for s in pending if not s.startswith("wait:"))[-60:])

    capture = KeyCapture(on_combo, mac=mac)
    capture.on_unknown = lambda keysym: status_var.set(f"「{keysym}」キーは記録できません。")
    bind_capture(capture_box, capture)

    def start_recording() -> None:
        if state["selected"] is None:
            return
        state["recording"] = True
        state["combos"] = []
        recording["active"] = True
        record_btn.configure(text="■ 記録終了")
        capture_box.configure(text="記録中: キーを押してください（終わったら「記録終了」）")
        capture_box.focus_force()

    def stop_recording() -> None:
        if not state["recording"]:
            return
        state["recording"] = False
        recording["active"] = False
        record_btn.configure(text="● 記録開始")
        capture_box.configure(text="「記録開始」の後に押したキーが手順になります")
        try:
            mode_ms = int(fixed_ms.get() or 0)
        except (ValueError, tk.TclError):
            mode_ms = 0
        insert_steps(recorded_steps(state["combos"], delay_mode.get(), mode_ms))
        state["combos"] = []

    record_btn.configure(command=lambda: stop_recording() if state["recording"] else start_recording())
    capture_box.bind("<Button-1>", lambda e: capture_box.focus_set() if state["recording"] else start_recording())
    capture_box.bind("<FocusOut>", lambda e: stop_recording(), add="+")

    # --- 手順の操作 ---
    def ask_action(initial: Optional[str] = None) -> Optional[str]:
        """プリセットやマウス操作などを選ぶ（直接入力もできる）。"""
        result: List[Optional[str]] = [None]
        dlg = tk.Toplevel(parent)
        dlg.title("動作を選ぶ")
        dlg.transient(parent)
        frame = ttk.Frame(dlg, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="一覧から選ぶか、直接入力してください（例: mouse:left、scroll:down:3、run:notepad）。",
        ).pack(anchor="w")
        values = [c for c in action_choices() if not c.startswith(("native", "macro:"))]
        cb = ttk.Combobox(frame, values=values, width=56)
        cb.pack(anchor="w", pady=8)
        if initial:
            low = initial.strip().lower()
            cb.set(f"{low}{SEP}{presets[low]}" if low in presets else initial)
        error_var = tk.StringVar()
        ttk.Label(frame, textvariable=error_var, foreground="#c00").pack(anchor="w")

        def ok() -> None:
            text = cb.get().strip()
            spec = text.split(SEP, 1)[0].strip() if SEP in text else text
            try:
                action = actions.parse_action(spec, mac, in_macro=True)
                if action is actions.NATIVE:
                    raise ValueError("マクロの中では native は使えません")
            except ValueError as e:
                error_var.set(str(e))
                return
            result[0] = spec
            dlg.destroy()

        row = ttk.Frame(frame)
        row.pack(fill="x")
        ttk.Button(row, text="キャンセル", command=dlg.destroy).pack(side="right")
        ttk.Button(row, text="OK", command=ok).pack(side="right", padx=6)
        cb.bind("<Return>", lambda e: ok())
        dlg.wait_visibility()
        dlg.grab_set()
        cb.focus_set()
        dlg.wait_window()
        return result[0]

    def ask_text(initial: str = "") -> Optional[str]:
        text = simpledialog.askstring("文字入力", "入力する文字:", initialvalue=initial, parent=parent)
        return f"text:{text}" if text else None

    def ask_wait(initial: int = 100) -> Optional[str]:
        ms = simpledialog.askinteger(
            "待ち時間", "待つ時間（ミリ秒。1000 = 1 秒）:", initialvalue=initial,
            minvalue=0, maxvalue=actions.MAX_WAIT_MS, parent=parent,
        )
        return None if ms is None else f"wait:{ms}"

    def add_key() -> None:
        spec = ask_keystroke(parent, mac=mac)
        if spec:
            insert_steps([spec])

    def add_text() -> None:
        spec = ask_text()
        if spec:
            insert_steps([spec])

    def add_wait() -> None:
        spec = ask_wait()
        if spec:
            insert_steps([spec])

    def add_action() -> None:
        spec = ask_action()
        if spec:
            insert_steps([spec])

    def edit_step(_event=None) -> None:
        name, i = state["selected"], selected_step()
        if name is None or i is None:
            return
        spec = macros[name][i]
        low = spec.strip().lower()
        if low.startswith("wait:"):
            try:
                new = ask_wait(int(low[5:]))
            except ValueError:
                new = ask_wait()
        elif low.startswith("text:"):
            new = ask_text(spec.split(":", 1)[1])
        elif ":" in low or low in presets:
            new = ask_action(spec)
        else:
            new = ask_keystroke(parent, spec, mac=mac)
        if new:
            macros[name][i] = new
            refresh_steps(i)

    def move(delta: int) -> None:
        name, i = state["selected"], selected_step()
        if name is None or i is None:
            return
        j = i + delta
        steps = macros[name]
        if 0 <= j < len(steps):
            steps[i], steps[j] = steps[j], steps[i]
            refresh_steps(j)

    def delete_step() -> None:
        name, i = state["selected"], selected_step()
        if name is None or i is None:
            return
        del macros[name][i]
        refresh_steps(i)

    def clear_steps() -> None:
        name = state["selected"]
        if name is None or not macros[name]:
            return
        if messagebox.askyesno("すべて消去", f"「{name}」の手順をすべて消しますか？", parent=parent):
            macros[name].clear()
            refresh_steps()

    for text, command in (
        ("キーを追加…", add_key),
        ("文字入力を追加…", add_text),
        ("待ち時間を追加…", add_wait),
        ("ほかの動作を追加…", add_action),
        (None, None),
        ("編集…", edit_step),
        ("↑ 上へ", lambda: move(-1)),
        ("↓ 下へ", lambda: move(1)),
        ("削除", delete_step),
        ("すべて消去", clear_steps),
    ):
        if text is None:
            ttk.Separator(step_buttons).pack(fill="x", pady=6)
        else:
            ttk.Button(step_buttons, text=text, command=command).pack(fill="x", pady=1)
    step_list.bind("<Double-Button-1>", edit_step)
    step_list.bind("<Delete>", lambda e: delete_step())

    refresh_macros(next(iter(macros), None))
    return {"refresh": lambda: refresh_macros(state["selected"]), "stop_recording": stop_recording}
