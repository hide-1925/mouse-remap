import tempfile
import unittest
from pathlib import Path

from mouse_remap import actions
from mouse_remap.actions import NATIVE, KeyCombo, MouseButton, NoAction, Scroll, Zoom, parse_action
from mouse_remap.config import (
    ConfigError,
    default_config_text,
    dump_toml,
    load_config,
    parse_config_text,
)
from mouse_remap.gui import action_to_display, button_names, display_to_action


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

    def test_gesture_without_click_swallows_click(self):
        cfg = parse_config_text('[buttons.gesture]\nup = "copy"\n', mac=False)
        b = cfg.profile_for("x").buttons[0x00C3]
        self.assertTrue(b.diverted)
        self.assertIsInstance(b.click, NoAction)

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


if __name__ == "__main__":
    unittest.main()
