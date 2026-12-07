import tempfile
import unittest
from pathlib import Path

from mouse_remap import actions
from mouse_remap.actions import NATIVE, KeyCombo, MouseButton, NoAction, Scroll, Zoom, parse_action
from mouse_remap.config import (
    ConfigError,
    default_config_text,
    dump_toml,
    export_config,
    import_config,
    load_config,
    parse_config_text,
)
from mouse_remap.gui import (
    gestures_off,
    gestures_switch_value,
    current_dpi,
    gesture_distance_mm,
    action_to_display,
    app_candidates,
    button_names,
    button_value,
    display_to_action,
    inherit_display,
    merge_buttons,
    merge_table,
)


class ActionTest(unittest.TestCase):
    def test_key_combos(self):
        a = parse_action("Ctrl+Shift+T", mac=False)
        self.assertIsInstance(a, KeyCombo)
        self.assertEqual(a.keys, ["ctrl", "shift", "char:t"])
        self.assertEqual(parse_action("win+tab", mac=False).keys, ["cmd", "tab"])
        self.assertEqual(parse_action("alt+f4", mac=False).keys, ["alt", "f4"])
        self.assertEqual(parse_action("ctrl+plus", mac=False).keys, ["ctrl", "char:+"])

    def test_presets_follow_os(self):
        self.assertEqual(parse_action("copy", mac=False).keys, ["ctrl", "char:c"])
        self.assertEqual(parse_action("copy", mac=True).keys, ["cmd", "char:c"])
        self.assertEqual(parse_action("task_view", mac=True).keys, ["ctrl", "up"])
        self.assertIsInstance(parse_action("zoom_in", mac=False), Zoom)

    def test_special_actions(self):
        self.assertIs(parse_action("native"), NATIVE)
        self.assertIs(parse_action(""), NATIVE)
        self.assertIsInstance(parse_action("none"), NoAction)
        self.assertIsInstance(parse_action("mouse:back"), MouseButton)
        s = parse_action("scroll:left:3")
        self.assertIsInstance(s, Scroll)
        self.assertEqual((s.dx, s.dy), (-3, 0))
        self.assertEqual(parse_action("run:notepad.exe C:\\a.txt").command, "notepad.exe C:\\a.txt")
        self.assertEqual(parse_action("text:お疲れさまです").value, "お疲れさまです")

    def test_errors(self):
        for bad in ("ctrl+nosuchkey", "mouse:sixth", "scroll:diagonal", "zoom:sideways", "run:"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_action(bad)

    def test_all_presets_parse_on_both_os(self):
        for name in actions.PRESETS:
            for mac in (False, True):
                parse_action(name, mac=mac)


class ConfigTest(unittest.TestCase):
    def test_default_config_is_valid(self):
        for mac in (False, True):
            cfg = parse_config_text(default_config_text(mac), mac=mac)
            p = cfg.profile_for("MX Master 3S")
            self.assertTrue(p.buttons[0x00C3].has_gestures)
            self.assertFalse(p.buttons[0x0053].diverted)
            self.assertFalse(p.thumbwheel.divert)
            self.assertEqual(p.smartshift.mode, "keep")
            self.assertEqual(p.dpi, 0)

    def test_button_names_and_hex(self):
        cfg = parse_config_text('[buttons]\nsmartshift = "middle_click"\n"0x01A0" = "copy"\n', mac=False)
        p = cfg.profile_for("x")
        self.assertIn(0x00C4, p.buttons)
        self.assertIn(0x01A0, p.buttons)

    def test_gesture_without_click_keeps_native_click(self):
        cfg = parse_config_text('[buttons.gesture]\nup = "copy"\n[buttons.back]\ndown = "paste"\n', mac=False)
        for cid in (0x00C3, 0x0053):
            b = cfg.profile_for("x").buttons[cid]
            self.assertTrue(b.diverted)
            self.assertIs(b.click, NATIVE)  # 動かさずに離したら、マウス本来のクリックを代わりに送る

    def test_errors_are_reported_with_location(self):
        cases = {
            '[buttons]\nback = "ctrl+zzz"\n': "buttons.back",
            '[buttons]\nnosuch = "copy"\n': "buttons.nosuch",
            '[buttons.gesture]\nsideways = "copy"\n': "buttons.gesture.sideways",
            '[smartshift]\nmode = "fast"\n': "smartshift.mode",
            '[smartshift]\nsensitivity = 99\n': "smartshift.sensitivity",
            '[pointer]\ndpi = "fast"\n': "pointer.dpi",
            '[device."MX"]\nbuttons = { back = "ctrl+zzz" }\n': "buttons.back",
            "[buttons\n": "書式",
        }
        for text, where in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(ConfigError) as ctx:
                    parse_config_text(text, mac=False)
                self.assertIn(where, str(ctx.exception))

    def test_device_override(self):
        text = '[buttons]\nback = "copy"\n[device."master 4".buttons]\nback = "paste"\n'
        cfg = parse_config_text(text, mac=False)
        self.assertEqual(cfg.profile_for("MX Master 3S").buttons[0x0053].click.keys, ["ctrl", "char:c"])
        self.assertEqual(cfg.profile_for("MX Master 4").buttons[0x0053].click.keys, ["ctrl", "char:v"])

    def test_load_creates_default(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "config.toml"
            load_config(path, mac=False)
            self.assertTrue(path.exists())

    def test_dump_toml_round_trip(self):
        data = {
            "general": {"gesture_threshold": 40},
            "buttons": {"back": "ctrl+c", "gesture": {"click": "task_view", "up": 'text:"quoted"'}},
            "wheel": {"invert": True},
            "device": {"MX Master 4": {"buttons": {"back": "paste"}}},
        }
        text = dump_toml(data, "# header")
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib
        self.assertEqual(tomllib.loads(text), data)
        parse_config_text(text, mac=False)


class AppConfigTest(unittest.TestCase):
    TEXT = """
[buttons]
back = "copy"
smartshift = "middle_click"

[buttons.gesture]
click = "task_view"
up = "task_view"
down = "show_desktop"

[thumbwheel]
mode = "native"
up = "prev_tab"
down = "next_tab"

[app."EXCEL.EXE".buttons]
forward = "redo"
shift = "native"

[app."EXCEL.EXE".buttons.gesture]
up = "paste"
down = "native"

[app."Google Chrome".thumbwheel]
mode = "actions"

[device."MX Master 4".buttons]
back = "undo"

[device."MX Master 4".app."EXCEL.EXE".buttons]
middle = "zoom_in"
"""

    def setUp(self):
        self.cfg = parse_config_text(self.TEXT, mac=False)

    def test_app_inherits_per_button_and_direction(self):
        p = self.cfg.profile_for("MX Master 3S", "EXCEL.EXE")
        self.assertEqual(p.buttons[0x0053].click.keys, ["ctrl", "char:c"])  # 共通のまま
        self.assertEqual(p.buttons[0x0056].click.keys, ["ctrl", "char:y"])  # Excel 用
        self.assertIs(p.buttons[0x00C4].click, NATIVE)  # 別名（smartshift）で書いた共通設定を上書き
        g = p.buttons[0x00C3]
        self.assertEqual(g.click.text, "task_view")
        self.assertEqual(g.gestures["up"].text, "paste")
        self.assertNotIn("down", g.gestures)  # native で明示的に消した

    def test_app_name_matching(self):
        for name in ("EXCEL.EXE", "excel.exe", "Excel"):
            self.assertEqual(self.cfg.matching_app("MX Master 3S", name), "EXCEL.EXE")
        self.assertIsNone(self.cfg.matching_app("MX Master 3S", "excelsior.exe"))
        self.assertIsNone(self.cfg.matching_app("MX Master 3S", None))
        self.assertTrue(self.cfg.profile_for("x", "google chrome").thumbwheel.divert)
        self.assertFalse(self.cfg.profile_for("x", "notepad.exe").thumbwheel.divert)

    def test_device_and_app_combine(self):
        p = self.cfg.profile_for("MX Master 4", "EXCEL.EXE")
        self.assertEqual(p.buttons[0x0053].click.text, "undo")  # マウスの上書き
        self.assertEqual(p.buttons[0x0056].click.text, "redo")  # 共通のアプリ設定
        self.assertEqual(p.buttons[0x0052].click.text, "zoom_in")  # マウス用のアプリ設定
        self.assertNotIn(0x0052, self.cfg.profile_for("MX Master 3S", "EXCEL.EXE").buttons)
        self.assertEqual(self.cfg.app_names(), ["EXCEL.EXE", "Google Chrome"])

    def test_profiles_are_cached_per_matching_app(self):
        a = self.cfg.profile_for("MX Master 3S", "notepad.exe")
        b = self.cfg.profile_for("MX Master 3S", "Teams.exe")
        self.assertIs(a, b)
        self.assertIs(self.cfg.profile_for("MX Master 3S", "excel"), self.cfg.profile_for("MX Master 3S", "EXCEL.EXE"))

    def test_app_errors(self):
        cases = {
            '[app."x".smartshift]\nmode = "ratchet"\n': "app.x.smartshift",
            '[app."x".thumbwheel]\ninvert = true\n': "app.x.thumbwheel.invert",
            '[app."x".buttons]\nback = "ctrl+zzz"\n': "buttons.back",
            '[app]\nx = "copy"\n': "app.x",
            '[device."MX".app."y".pointer]\ndpi = 800\n': "device.MX.app.y.pointer",
        }
        for text, where in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(ConfigError) as ctx:
                    parse_config_text(text, mac=False)
                self.assertIn(where, str(ctx.exception))

    def test_dump_round_trip_with_apps(self):
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib
        data = tomllib.loads(self.TEXT)
        text = dump_toml(data)
        self.assertEqual(tomllib.loads(text), data)


class MacroConfigTest(unittest.TestCase):
    def test_macro_used_by_common_app_and_thumbwheel(self):
        cfg = parse_config_text(
            """
[macros]
"署名" = ["text:お疲れさまです", "wait:100", "enter"]
[app."EXCEL.EXE".buttons]
forward = "macro:署名"
[thumbwheel]
mode = "actions"
up = "macro:署名"
""",
            mac=False,
        )
        p = cfg.profile_for("MX Master 3", "excel.exe")
        self.assertEqual([s.text for s in p.buttons[0x0056].click.steps], ["text:お疲れさまです", "wait:100", "enter"])
        self.assertEqual(p.thumbwheel.up.text, "macro:署名")

    def test_macro_errors(self):
        cases = {
            '[buttons]\nback = "macro:nope"': "nope",
            '[macros]\nx = ["macro:x"]': "別のマクロ",
            "[macros]\nx = []": "空",
            '[macros]\nx = "ctrl+c"': "一覧",
            '[macros]\nx = ["ctrl+c", "wait:abc"]': "2 番目",
            '[macros]\nx = ["wait:999999"]': "ミリ秒",
            '[buttons]\nback = "wait:100"': "マクロの中だけ",
            '[buttons]\nback = ["ctrl+c", "ctrl+v"]': "[macros]",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(ConfigError) as cm:
                    parse_config_text(text, mac=False)
                self.assertIn(message, str(cm.exception))

    def test_macros_round_trip_through_dump(self):
        data = {"macros": {"短い": ["text:a", "enter"], "長い": ["ctrl+c", "wait:100", "alt+tab", "wait:300", "ctrl+v"]}}
        cfg = parse_config_text(dump_toml(data), mac=False)
        self.assertEqual(cfg.data["macros"], data["macros"])


class GuiHelpersTest(unittest.TestCase):
    def test_display_round_trip(self):
        presets = dict(actions.preset_choices(mac=False))
        shown = action_to_display("copy", presets)
        self.assertTrue(shown.startswith("copy — コピー"))
        self.assertEqual(display_to_action(shown), "copy")
        self.assertEqual(display_to_action(action_to_display("ctrl+shift+t", presets)), "ctrl+shift+t")
        self.assertEqual(display_to_action(action_to_display(None, presets)), "native")

    def test_button_names_include_device_controls(self):
        devices = [
            {
                "controls": [
                    {"cid": 0x0050, "key": "left", "divertable": True, "gesture": False},
                    {"cid": 0x01A0, "key": "haptic", "divertable": True, "gesture": False},
                    {"cid": 0x0053, "key": "back", "divertable": True, "gesture": True},
                ]
            }
        ]
        names = dict(button_names({"buttons": {"smartshift": "copy", "0x0123": {"up": "copy"}}}, devices))
        self.assertNotIn("left", names)
        self.assertIn("haptic", names)
        self.assertTrue(names["back"])
        self.assertTrue(names["gesture"])
        self.assertIn("shift", names)
        self.assertTrue(names["0x0123"])

    def test_button_names_include_app_only_buttons(self):
        data = {"app": {"EXCEL.EXE": {"buttons": {"0x01A0": "copy"}}}}
        self.assertIn("haptic", dict(button_names(data, [])))

    def test_inherit_display_means_unset(self):
        presets = dict(actions.preset_choices(mac=False))
        shown = inherit_display("copy", presets)
        self.assertIn("copy — コピー", shown)
        self.assertIsNone(display_to_action(shown))

    def test_button_value_reads_aliases_and_strings(self):
        table = {"smartshift": "copy", "gesture": {"click": "paste", "up": "undo"}}
        self.assertEqual(button_value(table, "shift", "click"), "copy")
        self.assertIsNone(button_value(table, "shift", "up"))
        self.assertEqual(button_value(table, "gesture", "up"), "undo")
        self.assertIsNone(button_value(table, "gesture", "down"))
        self.assertIsNone(button_value(table, "back", "click"))

    def test_merge_buttons_drops_inherited_and_keeps_hand_written(self):
        old = {"smartshift": "copy", "0x0123": "paste", "back": "undo"}
        screen = {
            "shift": {"click": None},
            "back": {"click": "redo"},
            "gesture": {"click": None, "up": "copy", "down": None, "left": None, "right": None},
            "forward": {"click": None},
        }
        self.assertEqual(merge_buttons(old, screen), {"back": "redo", "gesture": {"up": "copy"}, "0x0123": "paste"})

    def test_merge_table(self):
        self.assertEqual(
            merge_table({"mode": "actions", "step": 30}, {"mode": None, "up": "copy"}),
            {"up": "copy", "step": 30},
        )

    def test_active_app_tracker(self):
        from mouse_remap.foreground import ActiveAppTracker

        seq = iter([("Python", 10), ("EXCEL.EXE", 20), ("EXCEL.EXE", 20), ("Python", 10), ("EXCEL.EXE", 20), None, ("chrome.exe", 30)])
        tracker = ActiveAppTracker(lambda: next(seq), own_pid=10)
        got = [tracker.poll() for _ in range(7)]
        # 自分（設定画面）は覚えるだけ。ほかのアプリに切り替わった瞬間だけ名前を返す（戻ってきて再び選んだときも）
        self.assertEqual(got, [None, "EXCEL.EXE", None, None, "EXCEL.EXE", None, "chrome.exe"])
        self.assertEqual(tracker.history, ["chrome.exe", "EXCEL.EXE"])
        self.assertEqual(tracker.own_names, {"python"})

    def test_shell_windows_are_not_candidates(self):
        from mouse_remap.gui import is_candidate_app

        self.assertTrue(is_candidate_app("EXCEL.EXE"))
        self.assertFalse(is_candidate_app("SearchHost.exe"))
        self.assertFalse(is_candidate_app("mouse-remap-gui.exe"))
        self.assertFalse(is_candidate_app("Python", ["python"]))

    def test_app_candidates(self):
        self.assertEqual(
            app_candidates(["EXCEL.EXE", "python.exe"], ["excel", "chrome.exe", "mouse-remap.exe"], ["python.exe"]),
            ["EXCEL.EXE", "chrome.exe"],
        )

    def test_gui_style_app_table_round_trips(self):
        data = {"buttons": {"back": "copy"}, "app": {"電卓": {"buttons": {"back": "undo"}}, "Microsoft Excel": {}}}
        cfg = parse_config_text(dump_toml(data))
        self.assertEqual(cfg.app_names(), ["電卓", "Microsoft Excel"])
        self.assertEqual(cfg.profile_for("MX Master 3", "電卓").buttons[0x0053].click.text, "undo")


if __name__ == "__main__":
    unittest.main()


class GestureConfigTest(unittest.TestCase):
    def test_diagonals_and_display_setting(self):
        config = parse_config_text(
            '[general]\nshow_gesture = false\n[buttons.gesture]\nup_right = "new_tab"\ndown_left = "close_tab"\n', mac=False
        )
        profile = config.profile_for("MX Master 3S")
        self.assertFalse(profile.show_gesture)
        self.assertEqual(sorted(profile.buttons[0x00C3].gestures), ["down_left", "up_right"])
        self.assertTrue(parse_config_text("", mac=False).profile_for("x").show_gesture)

    def test_gestures_off_per_app(self):
        config = parse_config_text(
            '[buttons.middle]\nup = "copy"\n[app."acad.exe".buttons.middle]\ngestures = false\n', mac=False
        )
        self.assertTrue(config.profile_for("MX", "chrome.exe").buttons[0x0052].has_gestures)
        middle = config.profile_for("MX", "acad.exe").buttons[0x0052]
        self.assertFalse(middle.has_gestures)
        self.assertFalse(middle.diverted)  # クリックも標準のままなら、横取りもしない

    def test_gestures_switch_must_be_true_or_false(self):
        with self.assertRaises(ConfigError):
            parse_config_text('[buttons.middle]\ngestures = "off"\n', mac=False)

    def test_unknown_direction_lists_diagonals(self):
        with self.assertRaises(ConfigError) as ctx:
            parse_config_text('[buttons.gesture]\nupright = "copy"\n', mac=False)
        self.assertIn("up_right", str(ctx.exception))

    def test_gui_switch_values(self):
        self.assertIsNone(gestures_off({"middle": "native"}, "middle"))
        self.assertTrue(gestures_off({"middle": {"gestures": False}}, "middle"))
        self.assertFalse(gestures_off({"middle": {"gestures": True}}, "middle"))
        # 共通の設定
        self.assertFalse(gestures_switch_value(True, False, app_mode=False))
        self.assertIsNone(gestures_switch_value(False, False, app_mode=False))
        # アプリの設定: 共通と同じなら書かない
        self.assertIsNone(gestures_switch_value(True, True, app_mode=True))
        self.assertFalse(gestures_switch_value(True, False, app_mode=True))
        self.assertTrue(gestures_switch_value(False, True, app_mode=True))

    def test_gesture_distance(self):
        profile = parse_config_text("[general]\ngesture_distance = 2.5\n", mac=False).profile_for("x")
        self.assertEqual(profile.gesture_distance, 2.5)
        self.assertIsNone(parse_config_text("", mac=False).profile_for("x").gesture_distance)
        self.assertEqual(parse_config_text(default_config_text(False), mac=False).profile_for("x").gesture_distance, 1.5)
        for bad in ("0", "50", '"2mm"', "true"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                parse_config_text(f"[general]\ngesture_distance = {bad}\n", mac=False)

    def test_gui_distance_from_old_setting(self):
        self.assertEqual(gesture_distance_mm({"gesture_distance": 2}, 4000), 2.0)
        self.assertEqual(gesture_distance_mm({"gesture_threshold": 50}, 1000), 1.3)  # 古い形式は DPI で直す
        self.assertEqual(gesture_distance_mm({"gesture_threshold": 160}, 4000), 1.0)
        self.assertEqual(gesture_distance_mm({}, 0), 1.3)
        self.assertEqual(current_dpi([{"dpi": None}, {"dpi": 1600}], 800), 1600)
        self.assertEqual(current_dpi([], 800), 800)
        self.assertEqual(current_dpi([], 0), 1000)

    def test_button_names_see_diagonals(self):
        self.assertTrue(dict(button_names({"buttons": {"0x0123": {"down_left": "copy"}}}, []))["0x0123"])

    def test_merge_buttons_writes_gestures_switch(self):
        screen = {"middle": {"click": None, "up": None, "gestures": False}}
        self.assertEqual(merge_buttons({}, screen), {"middle": {"gestures": False}})


class ExportImportTest(unittest.TestCase):
    """設定の書き出しと読み込み（バックアップや別の PC への移行用）."""

    GOOD = '[buttons]\nback = "ctrl+c"\n'
    BAD = '[buttons]\nback = "macro:nope"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.config = self.dir / "conf" / "config.toml"

    def test_export_copies_file_with_comments(self):
        self.config.parent.mkdir()
        self.config.write_text("# メモ\n" + self.GOOD, encoding="utf-8")
        out = export_config(self.config, self.dir / "out.toml")
        self.assertEqual(out, self.dir / "out.toml")
        self.assertEqual(out.read_text(encoding="utf-8"), "# メモ\n" + self.GOOD)

    def test_export_to_folder_uses_dated_name(self):
        self.config.parent.mkdir()
        self.config.write_text(self.GOOD, encoding="utf-8")
        out = export_config(self.config, self.dir)
        self.assertEqual(out.parent, self.dir)
        self.assertTrue(out.name.startswith("mouse-remap-config-") and out.name.endswith(".toml"), out.name)

    def test_export_without_config_writes_default(self):
        out = export_config(self.config, self.dir / "out.toml")
        parse_config_text(out.read_text(encoding="utf-8"))
        self.assertFalse(self.config.exists())

    def test_export_refuses_broken_config(self):
        self.config.parent.mkdir()
        self.config.write_text(self.BAD, encoding="utf-8")
        with self.assertRaises(ConfigError):
            export_config(self.config, self.dir / "out.toml")
        self.assertFalse((self.dir / "out.toml").exists())

    def test_import_replaces_and_keeps_backup(self):
        self.config.parent.mkdir()
        self.config.write_text("# 前の設定\n", encoding="utf-8")
        src = self.dir / "new.toml"
        src.write_text(self.GOOD, encoding="utf-8")
        backup = import_config(src, self.config)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)
        self.assertEqual(backup, self.config.with_suffix(".bak"))
        self.assertEqual(backup.read_text(encoding="utf-8"), "# 前の設定\n")

    def test_import_creates_missing_config(self):
        src = self.dir / "new.toml"
        src.write_text(self.GOOD, encoding="utf-8")
        self.assertIsNone(import_config(src, self.config))
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)

    def test_import_accepts_bom(self):
        src = self.dir / "notepad.toml"
        src.write_bytes(b"\xef\xbb\xbf" + self.GOOD.encode("utf-8"))
        import_config(src, self.config)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)  # BOM は外して保存
        load_config(self.config)

    def test_import_rejects_bad_file_without_touching_config(self):
        self.config.parent.mkdir()
        self.config.write_text(self.GOOD, encoding="utf-8")
        for name, data in (("bad.toml", self.BAD.encode("utf-8")), ("broken.toml", b"[buttons\n"), ("sjis.toml", "# 設定\n".encode("cp932"))):
            src = self.dir / name
            src.write_bytes(data)
            with self.subTest(name=name), self.assertRaises(ConfigError):
                import_config(src, self.config)
            self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)
            self.assertFalse(self.config.with_suffix(".bak").exists())

    def test_export_then_import_round_trip(self):
        self.config.parent.mkdir()
        self.config.write_text(default_config_text(mac=False), encoding="utf-8")
        out = export_config(self.config, self.dir / "out.toml")
        other = self.dir / "other" / "config.toml"
        import_config(out, other)
        self.assertEqual(other.read_text(encoding="utf-8"), self.config.read_text(encoding="utf-8"))

    def test_cli_export_and_import(self):
        import contextlib
        import io

        from mouse_remap import cli

        def run(*argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["--config", str(self.config), *argv])
            return code, buf.getvalue()

        self.config.parent.mkdir()
        self.config.write_text(self.GOOD, encoding="utf-8")
        code, out = run("export", str(self.dir / "out.toml"))
        self.assertEqual(code, 0, out)
        self.assertIn("書き出しました", out)

        (self.dir / "bad.toml").write_text(self.BAD, encoding="utf-8")
        code, out = run("import", str(self.dir / "bad.toml"))
        self.assertEqual(code, 2, out)
        self.assertIn("いまの設定は変更していません", out)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)

        code, out = run("import", str(self.dir / "missing.toml"))
        self.assertEqual(code, 1, out)

        self.config.write_text("# 別の設定\n", encoding="utf-8")
        code, out = run("import", str(self.dir / "out.toml"))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.config.read_text(encoding="utf-8"), self.GOOD)
        self.assertIn(".bak", out)

        self.config.write_text(self.BAD, encoding="utf-8")
        code, out = run("export", str(self.dir / "out2.toml"))
        self.assertEqual(code, 2, out)
