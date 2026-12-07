import json
import unittest

from mouse_remap import actions
from mouse_remap.gui import action_choices, action_to_display, display_to_action
from mouse_remap.gui_macro import (
    DELAY_FIXED,
    DELAY_NONE,
    DELAY_RECORDED,
    check_macro_name,
    export_macros,
    import_macros,
    macro_refs,
    new_macro_name,
    recorded_steps,
    rename_macro_refs,
    step_label,
)
from mouse_remap.keyrecord import KeyCapture, combo_spec, is_valid_combo, key_name, modifier_of, split_spec


def record(events, mac=False, windows=False):
    got = []
    cap = KeyCapture(lambda spec, t: got.append(spec), mac=mac, windows=windows)
    t = 0
    for kind, keysym, *rest in events:
        t += 100
        keycode = rest[0] if rest else 0
        (cap.press if kind == "p" else cap.release)(keysym, keycode, t)
    return got


class KeyNameTest(unittest.TestCase):
    def test_modifiers(self):
        self.assertEqual(modifier_of("Control_R"), "ctrl")
        self.assertEqual(modifier_of("Win_L"), "win")
        self.assertEqual(modifier_of("Meta_L", mac=True), "win")  # Mac の Command
        self.assertEqual(modifier_of("Meta_L", mac=False), "alt")
        self.assertIsNone(modifier_of("a"))

    def test_keys(self):
        self.assertEqual(key_name("T"), "t")
        self.assertEqual(key_name("F5"), "f5")
        self.assertEqual(key_name("Return"), "enter")
        self.assertEqual(key_name("Prior"), "page_up")
        self.assertEqual(key_name("comma"), ",")
        self.assertEqual(key_name("plus"), "plus")
        self.assertEqual(key_name("KP_7"), "7")
        self.assertIsNone(key_name("Kanji"))
        self.assertIsNone(key_name("F24"))
        # Windows で Shift+1 は "!" になるので、仮想キーコードから 1 に戻す
        self.assertEqual(key_name("exclam", 0x31, shift=True, windows=True), "1")
        self.assertEqual(key_name("exclam", 0x31, shift=True, windows=False), "!")

    def test_combo_spec_order_and_mac_name(self):
        self.assertEqual(combo_spec({"shift", "ctrl"}, "t", mac=False), "ctrl+shift+t")
        self.assertEqual(combo_spec({"win", "shift"}, "4", mac=True), "shift+cmd+4")
        self.assertEqual(combo_spec({"ctrl", "win"}, "left", mac=False), "ctrl+win+left")
        self.assertEqual(combo_spec({"ctrl"}, None, mac=False), "ctrl")

    def test_split_spec(self):
        self.assertEqual(split_spec("Ctrl+Shift+T"), ({"ctrl", "shift"}, "t"))
        self.assertEqual(split_spec("cmd+c"), ({"win"}, "c"))
        self.assertEqual(split_spec("copy"), (set(), ""))
        self.assertEqual(split_spec("text:abc"), (set(), ""))
        self.assertEqual(split_spec(None), (set(), ""))

    def test_is_valid_combo(self):
        self.assertTrue(is_valid_combo("ctrl+shift+t"))
        self.assertTrue(is_valid_combo("ctrl"))
        self.assertFalse(is_valid_combo("copy"))
        self.assertFalse(is_valid_combo("ctrl+kanji"))
        self.assertFalse(is_valid_combo(""))


class KeyCaptureTest(unittest.TestCase):
    def test_combo_emitted_on_key_press(self):
        got = record([("p", "Control_L"), ("p", "Shift_L"), ("p", "T"), ("r", "T"), ("r", "Shift_L"), ("r", "Control_L")])
        self.assertEqual(got, ["ctrl+shift+t"])

    def test_several_keys_while_holding_modifier(self):
        got = record([("p", "Control_L"), ("p", "c"), ("r", "c"), ("p", "v"), ("r", "v"), ("r", "Control_L")])
        self.assertEqual(got, ["ctrl+c", "ctrl+v"])

    def test_modifier_alone(self):
        got = record([("p", "Control_L"), ("p", "Shift_L"), ("r", "Control_L"), ("r", "Shift_L"), ("p", "a"), ("r", "a")])
        self.assertEqual(got, ["ctrl+shift", "a"])

    def test_auto_repeat_ignored(self):
        cap_events = []
        cap = KeyCapture(lambda spec, t: cap_events.append(spec), mac=False, windows=False)
        cap.press("a", 0, 100)
        cap.press("a", 0, 130)  # Windows / Mac の自動リピート（離さずに押下が続く）
        cap.release("a", 0, 160)
        cap.press("a", 0, 160)  # X11 の自動リピート（同じ時刻に離して押す）
        cap.release("a", 0, 300)
        cap.press("a", 0, 500)  # 押し直し
        self.assertEqual(cap_events, ["a", "a"])

    def test_unknown_key_reported(self):
        unknown = []
        cap = KeyCapture(lambda spec, t: None, mac=False, windows=False)
        cap.on_unknown = unknown.append
        cap.press("Kanji", 0, 1)
        self.assertEqual(unknown, ["Kanji"])


class MacroHelpersTest(unittest.TestCase):
    def test_recorded_steps_delay_modes(self):
        combos = [("ctrl+c", 1000), ("alt+tab", 1234), ("ctrl+v", 1600)]
        self.assertEqual(recorded_steps(combos, DELAY_NONE, 50), ["ctrl+c", "alt+tab", "ctrl+v"])
        self.assertEqual(
            recorded_steps(combos, DELAY_RECORDED, 50), ["ctrl+c", "wait:230", "alt+tab", "wait:370", "ctrl+v"]
        )
        self.assertEqual(recorded_steps(combos, DELAY_FIXED, 80), ["ctrl+c", "wait:80", "alt+tab", "wait:80", "ctrl+v"])
        self.assertEqual(recorded_steps([], DELAY_RECORDED, 0), [])

    def test_step_label(self):
        presets = dict(actions.preset_choices(mac=False))
        self.assertIn("ctrl+c", step_label("ctrl+c", presets))
        self.assertIn("250 ミリ秒", step_label("wait:250", presets))
        self.assertIn("お疲れさまです", step_label("text:お疲れさまです", presets))
        self.assertIn("コピー", step_label("copy", presets))

    def test_names(self):
        self.assertEqual(new_macro_name(["マクロ1", "マクロ2"]), "マクロ3")
        self.assertIsNone(check_macro_name("署名", ["コピー"]))
        self.assertIsNotNone(check_macro_name("", []))
        self.assertIsNotNone(check_macro_name("署名", ["署名"]))
        self.assertIsNotNone(check_macro_name('a"b', []))

    def test_rename_and_delete_refs(self):
        data = {
            "buttons": {"back": "macro:署名", "gesture": {"up": "macro:署名", "down": "copy"}},
            "thumbwheel": {"up": "macro:署名"},
            "app": {"EXCEL.EXE": {"buttons": {"forward": "macro:署名", "back": "undo"}}},
            "macros": {"署名": ["text:a"]},
        }
        self.assertEqual(macro_refs(data, "署名"), 4)
        rename_macro_refs(data, "署名", "メール署名")
        self.assertEqual(data["buttons"]["back"], "macro:メール署名")
        self.assertEqual(data["buttons"]["gesture"]["up"], "macro:メール署名")
        self.assertEqual(data["app"]["EXCEL.EXE"]["buttons"]["forward"], "macro:メール署名")
        rename_macro_refs(data, "メール署名", None)
        self.assertEqual(data["buttons"]["back"], "native")  # 共通の設定は標準の動作に
        self.assertEqual(data["thumbwheel"]["up"], "native")
        self.assertEqual(data["app"]["EXCEL.EXE"]["buttons"], {"back": "undo"})  # アプリの設定は共通に戻す
        self.assertEqual(data["macros"], {"署名": ["text:a"]})  # マクロの定義そのものは触らない

    def test_export_import(self):
        text = export_macros({"署名": ["text:a", "enter"], "壊れ": ["ctrl+c"]})
        payload = json.loads(text)
        payload["macros"]["壊れ"] = ["macro:x"]
        existing = {"署名": ["copy"]}
        added, errors = import_macros(json.dumps(payload), existing)
        self.assertEqual(added, ["署名 (2)"])
        self.assertEqual(existing["署名 (2)"], ["text:a", "enter"])
        self.assertEqual(len(errors), 1)
        with self.assertRaises(ValueError):
            import_macros('{"macros": {}}', {})
        with self.assertRaises(ValueError):
            import_macros("not json", {})

    def test_macro_choices_round_trip(self):
        presets = dict(actions.preset_choices(mac=False))
        values = action_choices(presets, {"macros": {"署名": ["text:a"]}})
        shown = [v for v in values if v.startswith("macro:")]
        self.assertEqual(shown, [action_to_display("macro:署名", presets)])
        self.assertEqual(display_to_action(shown[0]), "macro:署名")


if __name__ == "__main__":
    unittest.main()
