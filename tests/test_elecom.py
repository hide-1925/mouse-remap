import unittest

from mouse_remap.config import ConfigError, parse_config_text
from mouse_remap.engine import Engine
from mouse_remap import winmouse as wm

from .fakes import FakeClock, RecordingOutput

MX = 1  # Raw Input のデバイスのハンドル
HUGE = 2
TARGETS = {HUGE}

MIDDLE_DOWN, MIDDLE_UP, X1_DOWN, X1_UP, X2_DOWN = 0x0010, 0x0020, 0x0040, 0x0080, 0x0100


def xbutton(which):
    return which << 16


def hwheel(delta):
    return (delta & 0xFFFF) << 16


class Core:
    def __init__(self, rules=None):
        self.posted = []
        self.clock = FakeClock()
        self.core = wm.HookCore(self.posted.append, lambda h: h in TARGETS, clock=self.clock)
        self.core.set_rules(rules or {})

    def raw(self, device, flags=0, data=0, dx=0, dy=0):
        self.core.on_raw(device, flags, data, dx, dy)

    def hook(self, message, data=0, flags=0):
        return self.core.on_hook(message, data, flags)


class PathTest(unittest.TestCase):
    def test_vendor_from_usb_bluetooth_and_ble_paths(self):
        usb = r"\\?\HID#VID_056E&PID_0156&MI_00#7&2a1b&0&0000#{378de44c-56ef-11d1-bc8c-00a0c91405dd}"
        bt = r"\\?\HID#{00001124-0000-1000-8000-00805f9b34fb}_VID&0002056e_PID&0156&Col01#8&1#{378de44c}"
        ble = r"\\?\HID#{00001812-0000-1000-8000-00805f9b34fb}_Dev_VID&02056e_PID&0156_REV&0001#9&1#{378de44c}"
        for path in (usb, bt, ble):
            self.assertEqual(wm.vendor_id_from_path(path), 0x056E, path)
            self.assertEqual(wm.product_id_from_path(path), 0x0156, path)
        self.assertEqual(wm.vendor_id_from_path(r"\\?\HID#VID_046D&PID_C548&MI_02"), 0x046D)
        self.assertIsNone(wm.vendor_id_from_path(r"\\?\ACPI#PNP0F13#4&1"))

    def test_hook_events(self):
        self.assertEqual(wm.hook_event(wm.WM_MBUTTONDOWN, 0), (wm.MIDDLE, "down"))
        self.assertEqual(wm.hook_event(wm.WM_XBUTTONUP, xbutton(1)), (wm.BACK, "up"))
        self.assertEqual(wm.hook_event(wm.WM_XBUTTONDOWN, xbutton(2)), (wm.FORWARD, "down"))
        self.assertEqual(wm.hook_event(wm.WM_MOUSEHWHEEL, hwheel(120)), (wm.TILT_RIGHT, "tilt"))
        self.assertEqual(wm.hook_event(wm.WM_MOUSEHWHEEL, hwheel(-120)), (wm.TILT_LEFT, "tilt"))
        self.assertIsNone(wm.hook_event(0x0201, 0))  # 左クリックは対象外


class HookCoreTest(unittest.TestCase):
    """Raw Input でエレコムのマウスからの操作だけを見分けて止める。"""

    def test_target_button_is_blocked_and_posted(self):
        c = Core({wm.BACK: (True, False)})
        c.raw(HUGE, X1_DOWN)
        self.assertTrue(c.hook(wm.WM_XBUTTONDOWN, xbutton(1)))
        c.raw(HUGE, X1_UP)
        self.assertTrue(c.hook(wm.WM_XBUTTONUP, xbutton(1)))
        self.assertEqual(c.posted, [("elecom", "down", wm.BACK), ("elecom", "up", wm.BACK)])

    def test_other_mouse_passes(self):
        c = Core({wm.BACK: (True, False)})
        c.raw(MX, X1_DOWN)
        self.assertFalse(c.hook(wm.WM_XBUTTONDOWN, xbutton(1)))
        c.raw(MX, X1_UP)
        self.assertFalse(c.hook(wm.WM_XBUTTONUP, xbutton(1)))
        self.assertEqual(c.posted, [])

    def test_injected_passes_and_uses_up_its_raw_input(self):
        c = Core({wm.MIDDLE: (True, False)})
        c.raw(0, MIDDLE_DOWN)  # mouse-remap が送ったミドルクリック
        self.assertFalse(c.hook(wm.WM_MBUTTONDOWN, 0, flags=wm.LLMHF_INJECTED))
        self.assertFalse(c.hook(wm.WM_MBUTTONDOWN, 0))  # Raw Input がない操作は通す
        self.assertEqual(c.posted, [])

    def test_native_buttons_are_not_blocked(self):
        c = Core({wm.BACK: (False, False)})
        c.raw(HUGE, X1_DOWN)
        self.assertFalse(c.hook(wm.WM_XBUTTONDOWN, xbutton(1)))
        self.assertEqual(c.posted, [])

    def test_old_raw_input_is_not_used(self):
        c = Core({wm.BACK: (True, False)})
        c.raw(HUGE, X1_DOWN)
        c.clock.advance(1.0)
        self.assertFalse(c.hook(wm.WM_XBUTTONDOWN, xbutton(1)))

    def test_release_is_blocked_even_if_rules_change_while_held(self):
        c = Core({wm.BACK: (True, False)})
        c.raw(HUGE, X1_DOWN)
        self.assertTrue(c.hook(wm.WM_XBUTTONDOWN, xbutton(1)))
        c.core.set_rules({})  # 押している間にアプリが変わった
        c.raw(HUGE, X1_UP)
        self.assertTrue(c.hook(wm.WM_XBUTTONUP, xbutton(1)))

    def test_gesture_stops_the_cursor_and_counts_raw_movement(self):
        c = Core({wm.MIDDLE: (True, True)})
        self.assertFalse(c.hook(wm.WM_MOUSEMOVE))
        c.raw(HUGE, MIDDLE_DOWN)
        self.assertTrue(c.hook(wm.WM_MBUTTONDOWN))
        c.raw(HUGE, dx=30, dy=-4)
        self.assertTrue(c.hook(wm.WM_MOUSEMOVE))
        self.assertFalse(c.hook(wm.WM_MOUSEMOVE, flags=wm.LLMHF_INJECTED))
        c.raw(MX, dx=100)  # ほかのマウスの移動は数えない
        c.raw(HUGE, MIDDLE_UP)
        self.assertTrue(c.hook(wm.WM_MBUTTONUP))
        self.assertFalse(c.hook(wm.WM_MOUSEMOVE))
        self.assertEqual(
            c.posted,
            [("elecom", "down", wm.MIDDLE), ("elecom", "move", 30, -4), ("elecom", "up", wm.MIDDLE)],
        )

    def test_click_only_button_lets_the_cursor_move(self):
        c = Core({wm.MIDDLE: (True, False)})
        c.raw(HUGE, MIDDLE_DOWN)
        self.assertTrue(c.hook(wm.WM_MBUTTONDOWN))
        self.assertFalse(c.hook(wm.WM_MOUSEMOVE))

    def test_tilt(self):
        c = Core({wm.TILT_LEFT: (True, False)})
        c.raw(HUGE, wm.RI_MOUSE_HWHEEL, data=(-120) & 0xFFFF)
        self.assertTrue(c.hook(wm.WM_MOUSEHWHEEL, hwheel(-120)))
        c.raw(HUGE, wm.RI_MOUSE_HWHEEL, data=120)  # 右は「標準の動作」
        self.assertFalse(c.hook(wm.WM_MOUSEHWHEEL, hwheel(120)))
        c.raw(MX, wm.RI_MOUSE_HWHEEL, data=(-120) & 0xFFFF)  # MX Master のサムホイール
        self.assertFalse(c.hook(wm.WM_MOUSEHWHEEL, hwheel(-120)))
        self.assertEqual(c.posted, [("elecom", "tilt", wm.TILT_LEFT)])

    def test_observe_reports_without_blocking(self):
        c = Core()
        c.core.set_rules({}, observe=True)
        c.raw(HUGE, X2_DOWN)
        self.assertFalse(c.hook(wm.WM_XBUTTONDOWN, xbutton(2)))
        c.raw(HUGE, 0x0200)
        self.assertFalse(c.hook(wm.WM_XBUTTONUP, xbutton(2)))
        self.assertEqual(c.posted, [("elecom", "down", wm.FORWARD), ("elecom", "up", wm.FORWARD)])


ELECOM_CONFIG = """
[buttons]
back = "ctrl+c"

[elecom.buttons]
back = "undo"
forward = "native"
tilt_left = "prev_tab"

[elecom.buttons.middle]
up = "new_tab"
down = "close_tab"

[elecom.app."chrome.exe".buttons]
back = "prev_tab"
middle = { gestures = false }
"""


class FakeHook:
    def __init__(self, post):
        self.post = post
        self.rules = None
        self.observe = None
        self.closed = False

    def set_rules(self, rules, observe=False):
        self.rules, self.observe = rules, observe

    def close(self):
        self.closed = True


def make_engine(config=ELECOM_CONFIG):
    out = RecordingOutput()
    clock = FakeClock()
    eng = Engine(parse_config_text(config, mac=False), out, clock=clock)
    hooks = []

    def factory(post):
        hooks.append(FakeHook(post))
        return hooks[-1]

    eng.elecom_factory = factory
    eng._sync_elecom()
    return eng, out, clock, hooks


def send(eng, *event):
    eng.events.put(("elecom",) + event)
    eng.step(0)


class ElecomConfigTest(unittest.TestCase):
    def test_separate_from_the_logitech_buttons(self):
        cfg = parse_config_text(ELECOM_CONFIG, mac=False)
        self.assertEqual(cfg.elecom_profile().buttons[wm.BACK].click.text, "undo")
        self.assertEqual(cfg.profile_for("MX Master 3S").buttons[wm.BACK].click.text, "ctrl+c")
        chrome = cfg.elecom_profile("chrome.exe")
        self.assertEqual(chrome.buttons[wm.BACK].click.text, "prev_tab")
        self.assertFalse(chrome.buttons[wm.MIDDLE].has_gestures)
        self.assertEqual(cfg.elecom_dpi(), 1500)
        self.assertTrue(cfg.has_elecom())

    def test_no_elecom_section(self):
        self.assertFalse(parse_config_text("[buttons]\nback = \"copy\"\n", mac=False).has_elecom())
        self.assertFalse(parse_config_text("[elecom.buttons]\nback = \"native\"\n", mac=False).has_elecom())

    def test_errors(self):
        for text in (
            '[elecom.buttons]\ngesture = "copy"\n',
            '[elecom.buttons]\nback = "nope"\n',
            '[elecom]\ncolor = "red"\n',
            '[elecom]\ndpi = 5\n',
            '[elecom.app."x.exe".thumbwheel]\nmode = "actions"\n',
        ):
            with self.assertRaises(ConfigError, msg=text):
                parse_config_text(text, mac=False)


class ElecomEngineTest(unittest.TestCase):
    def test_rules_follow_the_app(self):
        eng, _out, _clock, hooks = make_engine()
        self.assertEqual(len(hooks), 1)
        rules = hooks[0].rules
        self.assertEqual(rules[wm.BACK], (True, False))
        self.assertEqual(rules[wm.FORWARD], (False, False))  # 標準の動作は止めない
        self.assertEqual(rules[wm.MIDDLE], (True, True))
        eng.set_app("chrome.exe")
        self.assertEqual(hooks[0].rules[wm.MIDDLE], (False, False))  # Chrome ではジェスチャーを切った
        self.assertEqual(hooks[0].rules[wm.BACK], (True, False))

    def test_click(self):
        eng, out, _clock, _hooks = make_engine()
        send(eng, "down", wm.BACK)
        send(eng, "up", wm.BACK)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:z"), ("up", "char:z"), ("up", "ctrl")])

    def test_gesture_uses_the_assumed_dpi(self):
        eng, out, _clock, _hooks = make_engine("[general]\ngesture_distance = 2\n" + ELECOM_CONFIG)
        send(eng, "down", wm.MIDDLE)
        send(eng, "move", 0, -100)  # 2 mm は 1500 DPI で約 118 カウント。まだ足りない
        send(eng, "move", 0, -30)
        send(eng, "up", wm.MIDDLE)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:t"), ("up", "char:t"), ("up", "ctrl")])

    def test_gesture_button_click_sends_middle_click(self):
        eng, out, _clock, _hooks = make_engine()
        send(eng, "down", wm.MIDDLE)
        send(eng, "up", wm.MIDDLE)
        self.assertEqual(out.take(), [("mdown", "middle"), ("mup", "middle")])

    def test_tilt_fires_once_while_held(self):
        eng, out, clock, _hooks = make_engine()
        for _ in range(4):
            send(eng, "tilt", wm.TILT_LEFT)
            clock.advance(0.05)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "shift"), ("down", "tab"),
                                      ("up", "tab"), ("up", "shift"), ("up", "ctrl")])
        clock.advance(1.0)
        send(eng, "tilt", wm.TILT_LEFT)
        self.assertEqual(len(out.take()), 6)

    def test_native_tilt_is_sent_back_as_scroll(self):
        eng, out, _clock, _hooks = make_engine()
        send(eng, "tilt", wm.TILT_RIGHT)
        self.assertEqual(out.take(), [("scroll", 1, 0)])

    def test_press_log_names_the_elecom_profile(self):
        eng, _out, _clock, _hooks = make_engine()
        eng.set_app("chrome.exe")
        with self.assertLogs("mouse_remap.engine", "INFO") as cm:
            send(eng, "down", wm.BACK)
        self.assertTrue(any("エレコムのマウス: back → prev_tab [chrome.exe 用 の割り当て]" in m for m in cm.output),
                        cm.output)

    def test_hook_starts_and_stops_with_the_settings(self):
        out = RecordingOutput()
        eng = Engine(parse_config_text("[buttons]\nback = \"copy\"\n", mac=False), out, clock=FakeClock())
        hooks = []
        eng.elecom_factory = lambda post: hooks.append(FakeHook(post)) or hooks[-1]
        eng._sync_elecom()
        self.assertEqual(hooks, [])  # [elecom] の割り当てがなければ横取りしない
        eng.config = parse_config_text(ELECOM_CONFIG, mac=False)
        eng.reload()
        self.assertEqual(len(hooks), 1)
        eng.config = parse_config_text("[buttons]\nback = \"copy\"\n", mac=False)
        eng.reload()
        self.assertTrue(hooks[0].closed)
        self.assertIsNone(eng.elecom_hook)

    def test_status_lists_elecom_devices(self):
        eng, _out, _clock, _hooks = make_engine()
        send(eng, "devices", ["HUGE PLUS"])
        self.assertEqual(eng.elecom_devices, ["HUGE PLUS"])


if __name__ == "__main__":
    unittest.main()


class ElecomGuiHelperTest(unittest.TestCase):
    def test_selector_only_on_windows_or_with_settings(self):
        from mouse_remap import gui

        self.assertTrue(gui.show_mouse_selector({}, windows=True))
        self.assertFalse(gui.show_mouse_selector({}, windows=False))
        self.assertTrue(gui.show_mouse_selector({"elecom": {}}, windows=False))

    def test_gesture_rows_for_buttons_not_tilt(self):
        from mouse_remap import gui

        names = dict(gui.elecom_button_names())
        self.assertTrue(names["middle"])
        self.assertFalse(names["tilt_left"])

    def test_untouched_elecom_section_is_not_saved(self):
        from mouse_remap import gui

        data = {"buttons": {"back": "copy"}, "elecom": {"buttons": {"back": "native", "middle": {"click": "native"}}}}
        self.assertNotIn("elecom", gui.cleaned_for_save(data))
        data["elecom"]["buttons"]["back"] = "undo"
        self.assertIn("elecom", gui.cleaned_for_save(data))
        data = {"elecom": {"buttons": {"back": "native"}, "app": {"chrome.exe": {"buttons": {"back": "prev_tab"}}}}}
        self.assertEqual(gui.cleaned_for_save(data)["elecom"], data["elecom"])

    def test_macro_rename_reaches_elecom(self):
        from mouse_remap.gui_macro import rename_macro_refs

        data = {"elecom": {"buttons": {"back": "macro:a"}, "app": {"x.exe": {"buttons": {"forward": "macro:a"}}}}}
        rename_macro_refs(data, "a", None)
        self.assertEqual(data["elecom"]["buttons"]["back"], "native")
        self.assertNotIn("forward", data["elecom"]["app"]["x.exe"]["buttons"])
