import struct
import unittest

from mouse_remap import engine as engine_mod
from mouse_remap.config import parse_config_text
from mouse_remap.engine import Engine
from mouse_remap.hidpp import Bus, Device

from .fakes import FakeChannel, FakeClock, FakeMouse, RecordingOutput

CONFIG = """
[general]
gesture_threshold = 50

[buttons]
back = "ctrl+c"
forward = "native"
middle = "mouse:middle"

[buttons.gesture]
click = "task_view"
up = "task_view"
down = "show_desktop"
left = "desktop_left"
right = "desktop_right"

[thumbwheel]
mode = "actions"
up = "prev_tab"
down = "next_tab"
step = 10

[smartshift]
mode = "ratchet"

[wheel]
invert = true

[pointer]
dpi = 1630

[device."MX Master 4".buttons]
back = "copy"
"""


def make(config=CONFIG, receiver=True, mouse=None, number=2):
    mouse = mouse or FakeMouse()
    clock = FakeClock()
    out = RecordingOutput()
    eng = Engine(parse_config_text(config, mac=False), out, clock=clock)
    ch = FakeChannel(receiver, {number: mouse})
    eng.add_channel(ch, receiver, "Bolt" if receiver else "BT")
    eng.step(0)
    return eng, ch, mouse, out, clock


def C1B04(mouse):
    return mouse.index_of(0x1B04)


class SetupTest(unittest.TestCase):
    def test_applies_profile_on_receiver(self):
        eng, ch, mouse, out, clock = make()
        md = eng.channels[1].devices[2]
        self.assertTrue(md.active)
        self.assertEqual(md.name, "MX Master 3S")
        # ジェスチャーボタンは raw XY 付きで横取り、戻るボタンは横取りのみ
        self.assertEqual(mouse.reporting[0x00C3], 0x11)
        self.assertEqual(mouse.reporting[0x0053], 0x01)
        self.assertEqual(mouse.reporting[0x0052], 0x01)
        self.assertEqual(mouse.reporting[0x0056], 0x00)  # native
        self.assertEqual(mouse.reporting[0x00C4], 0x00)
        self.assertEqual(mouse.thumbwheel, [1, 0])
        self.assertEqual(mouse.smartshift[:2], [2, 255])
        self.assertEqual(mouse.wheel_mode, 0x06)  # 高解像度 + 反転
        self.assertEqual(mouse.dpi, 1650)  # 一覧の中で最も近い値
        # レシーバーの接続通知（wireless ビット）を有効にした
        self.assertEqual(ch.registers[0x00], [0, 1, 0])
        self.assertEqual(md.battery, (80, False))

    def test_bluetooth_device(self):
        eng, ch, mouse, out, clock = make(receiver=False, number=0xFF)
        md = eng.channels[1].devices[0xFF]
        self.assertTrue(md.active)
        # BT は応答のデバイス番号が 0x00 で返るが、イベントは処理できる
        ch.emit((bytes([0x11, 0x00, C1B04(mouse), 0x00]) + struct.pack(">H", 0x0053)).ljust(20, b"\x00"))
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:c")])

    def test_device_override_by_name(self):
        eng, ch, mouse, out, clock = make(mouse=FakeMouse("MX Master 4"))
        ch.buttons(2, 0x0053)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:c")])  # copy = ctrl+c

    def test_previously_diverted_controls_are_restored(self):
        mouse = FakeMouse()
        mouse.reporting[0x00C4] = 0x01  # 以前のソフトが横取りしたまま
        make(mouse=mouse)
        self.assertEqual(mouse.reporting[0x00C4], 0x00)


class ButtonTest(unittest.TestCase):
    def setUp(self):
        self.eng, self.ch, self.mouse, self.out, self.clock = make()

    def test_key_combo_is_held_while_pressed(self):
        self.ch.buttons(2, 0x0053)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("down", "ctrl"), ("down", "char:c")])
        self.ch.buttons(2)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("up", "char:c"), ("up", "ctrl")])

    def test_mouse_button_drag(self):
        self.ch.buttons(2, 0x0052)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("mdown", "middle")])
        self.ch.buttons(2)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("mup", "middle")])

    def test_two_buttons_at_once(self):
        self.ch.buttons(2, 0x0053)
        self.ch.buttons(2, 0x0053, 0x0052)
        self.ch.buttons(2, 0x0052)
        self.ch.buttons(2)
        self.eng.step(0)
        self.assertEqual(
            self.out.take(),
            [
                ("down", "ctrl"),
                ("down", "char:c"),
                ("mdown", "middle"),
                ("up", "char:c"),
                ("up", "ctrl"),
                ("mup", "middle"),
            ],
        )

    def test_gesture_click(self):
        self.ch.buttons(2, 0x00C3)
        self.ch.raw_xy(2, 3, -4)  # しきい値未満
        self.ch.buttons(2)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("down", "cmd"), ("down", "tab"), ("up", "tab"), ("up", "cmd")])

    def test_gesture_directions(self):
        cases = {
            (0, -60): [("down", "cmd"), ("down", "tab"), ("up", "tab"), ("up", "cmd")],  # 上
            (0, 60): [("down", "cmd"), ("down", "char:d"), ("up", "char:d"), ("up", "cmd")],  # 下
            (-60, 10): [
                ("down", "ctrl"),
                ("down", "cmd"),
                ("down", "left"),
                ("up", "left"),
                ("up", "cmd"),
                ("up", "ctrl"),
            ],
            (70, -20): [
                ("down", "ctrl"),
                ("down", "cmd"),
                ("down", "right"),
                ("up", "right"),
                ("up", "cmd"),
                ("up", "ctrl"),
            ],
        }
        for (dx, dy), expected in cases.items():
            with self.subTest(dx=dx, dy=dy):
                self.ch.buttons(2, 0x00C3)
                # 少しずつ動かしても 1 回だけ発火し、離してもクリックにならない
                for _ in range(10):
                    self.ch.raw_xy(2, dx // 10, dy // 10)
                self.ch.buttons(2)
                self.eng.step(0)
                self.assertEqual(self.out.take(), expected)

    def test_native_button_events_fall_back_to_native_behaviour(self):
        # 標準の動作のボタンは横取りしていないので、通常は通知が来ない
        self.assertNotIn(0x0056, self.eng.channels[1].devices[2].diverted)
        # 切り替えが間に合わずに通知が来た場合は、本来のボタン操作を代わりに送る
        self.ch.buttons(2, 0x0056)
        self.ch.buttons(2)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("mdown", "forward"), ("mup", "forward")])

    def test_thumbwheel_actions(self):
        self.ch.thumbwheel(2, -6, status=1)
        self.ch.thumbwheel(2, -6)  # 合計 -12 → 上 1 回
        self.ch.thumbwheel(2, 15)  # 残り -2 + 15 = +13 → 下 1 回
        self.eng.step(0)
        self.assertEqual(
            self.out.take(),
            [
                ("down", "ctrl"),
                ("down", "shift"),
                ("down", "tab"),
                ("up", "tab"),
                ("up", "shift"),
                ("up", "ctrl"),
                ("down", "ctrl"),
                ("down", "tab"),
                ("up", "tab"),
                ("up", "ctrl"),
            ],
        )

    def test_keys_released_on_disconnect(self):
        self.ch.buttons(2, 0x0053)
        self.eng.step(0)
        self.out.take()
        self.ch.connection(2, False)
        self.eng.step(0)
        self.assertEqual(self.out.take(), [("up", "char:c"), ("up", "ctrl")])
        self.assertFalse(self.eng.channels[1].devices[2].active)


class ReconnectTest(unittest.TestCase):
    def test_reconfigure_after_wake(self):
        eng, ch, mouse, out, clock = make()
        mouse.reset_runtime_config()
        # 0x1D4B: status=1, request=1（設定し直してほしい）
        ch.mouse_event(2, 0x1D4B, 0, bytes([1, 1, 1]))
        eng.step(0)
        self.assertEqual(mouse.reporting[0x00C3], 0)  # まだ待機中
        clock.advance(engine_mod.RECONNECT_DELAY)
        eng.step(0)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)

    def test_receiver_connection_notification(self):
        eng, ch, mouse, out, clock = make()
        ch.online[2] = False
        ch.connection(2, False)
        eng.step(0)
        self.assertFalse(eng.channels[1].devices[2].active)
        mouse.reset_runtime_config()
        ch.online[2] = True
        ch.connection(2, True)
        eng.step(0)
        clock.advance(engine_mod.RECONNECT_DELAY)
        eng.step(0)
        self.assertTrue(eng.channels[1].devices[2].active)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)

    def _sleep_and_wake(self, eng, ch, mouse, clock, wpid=b"\x34\x40"):
        ch.online[2] = False
        ch.connection(2, False, wpid)
        eng.step(0)
        mouse.reset_runtime_config()
        ch.online[2] = True
        mouse.requests.clear()
        ch.connection(2, True, wpid)
        eng.step(0)
        clock.advance(engine_mod.RECONNECT_DELAY)
        eng.step(0)

    def test_wake_reuses_what_was_read_before(self):
        eng, ch, mouse, out, clock = make()
        self._sleep_and_wake(eng, ch, mouse, clock)  # 最初の通知でマウスの種類を覚える（全部読み直す）
        self._sleep_and_wake(eng, ch, mouse, clock)
        md = eng.channels[1].devices[2]
        self.assertTrue(md.active)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)
        # 名前やボタンの一覧は読み直さない（復帰してすぐボタンを使えるように）
        get_info = [r for r in mouse.requests if r[2] == C1B04(mouse) and r[3] >> 4 == 1]
        self.assertEqual(get_info, [])
        self.assertFalse([r for r in mouse.requests if r[2] == mouse.index_of(0x0005)])
        self.assertLess(len(mouse.requests), 20)

    def test_other_mouse_in_same_slot_is_read_again(self):
        eng, ch, mouse, out, clock = make()
        self._sleep_and_wake(eng, ch, mouse, clock)
        ch.devices[2] = other = FakeMouse("MX Master 4")
        self._sleep_and_wake(eng, ch, other, clock, wpid=b"\x99\x40")
        self.assertEqual(eng.channels[1].devices[2].name, "MX Master 4")

    def test_changed_feature_table_is_read_again(self):
        eng, ch, mouse, out, clock = make()
        self._sleep_and_wake(eng, ch, mouse, clock)
        # ファームウェアの更新で機能の番号が変わった
        mouse.features[0x1B04], mouse.features[0x2201] = mouse.features[0x2201], mouse.features[0x1B04]
        self._sleep_and_wake(eng, ch, mouse, clock)
        md = eng.channels[1].devices[2]
        self.assertTrue(md.active)
        self.assertEqual(md.device.feature_index(0x1B04), mouse.index_of(0x1B04))
        self.assertEqual(mouse.reporting[0x00C3], 0x11)

    def test_wake_retries_until_mouse_answers(self):
        eng, ch, mouse, out, clock = make()
        ch.online[2] = False
        ch.connection(2, False)
        eng.step(0)
        mouse.reset_runtime_config()
        ch.connection(2, True)  # 通知は来たが、まだ応答できない
        eng.step(0)
        clock.advance(engine_mod.RECONNECT_DELAY)
        eng.step(0)
        self.assertFalse(eng.channels[1].devices[2].active)
        ch.online[2] = True
        clock.advance(engine_mod.RECONNECT_RETRIES[0])
        eng.step(0)
        self.assertTrue(eng.channels[1].devices[2].active)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)

    def test_wake_gives_up_after_retries(self):
        eng, ch, mouse, out, clock = make()
        ch.online[2] = False
        ch.connection(2, True)
        for _ in range(len(engine_mod.RECONNECT_RETRIES) + 2):
            clock.advance(10)
            eng.step(0)
        self.assertEqual(eng._scheduled, {})
        self.assertEqual(eng._retries, {})

    def test_dropped_receiver_is_searched_for_soon(self):
        eng, ch, mouse, out, clock = make()
        eng._rescan_now.clear()
        ch.on_dead()
        eng.step(0)
        self.assertEqual(eng.channels, {})
        self.assertTrue(eng._rescan_now.is_set())
        self.assertGreater(eng._fast_rescan_until, engine_mod.time.monotonic())

    def test_status_names_the_running_copy(self):
        import json
        import tempfile
        from pathlib import Path

        eng, ch, mouse, out, clock = make()
        with tempfile.TemporaryDirectory() as tmp:
            eng.status_path = Path(tmp) / "status.json"
            eng.identity = {"command": "x run", "stamp": "abc"}
            eng._write_status_now()
            data = json.loads(eng.status_path.read_text("utf-8"))
        self.assertEqual(data["process"], {"command": "x run", "stamp": "abc"})

    def test_health_check_reapplies_lost_settings(self):
        eng, ch, mouse, out, clock = make()
        mouse.reset_runtime_config()
        clock.advance(engine_mod.HEALTH_INTERVAL)
        eng._health_check()
        eng.step(0)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)

    def test_health_check_marks_sleeping_device(self):
        eng, ch, mouse, out, clock = make()
        ch.online[2] = False
        clock.advance(engine_mod.HEALTH_INTERVAL)
        eng._health_check()
        self.assertFalse(eng.channels[1].devices[2].active)

    def test_event_from_unknown_slot_triggers_setup(self):
        mouse = FakeMouse()
        eng, ch, _, out, clock = make(mouse=mouse)
        ch.devices[3] = FakeMouse("MX Master 4")
        ch.online[3] = True
        ch.buttons(3, 0x00C3)
        eng.step(0)
        clock.advance(engine_mod.RECONNECT_DELAY)
        eng.step(0)
        self.assertTrue(eng.channels[1].devices[3].active)
        self.assertEqual(eng.channels[1].devices[3].name, "MX Master 4")

    def test_shutdown_restores_native_behaviour(self):
        eng, ch, mouse, out, clock = make()
        eng.shutdown()
        self.assertTrue(all(v == 0 for v in mouse.reporting.values()))
        self.assertEqual(mouse.thumbwheel, [0, 0])
        self.assertTrue(ch.closed)

    def test_channel_death_drops_devices(self):
        eng, ch, mouse, out, clock = make()
        ch.on_dead()
        eng.step(0)
        self.assertEqual(eng.channels, {})

    def test_reload_applies_new_config(self):
        eng, ch, mouse, out, clock = make()
        eng.config = parse_config_text("[buttons]\nforward = 'paste'\n", mac=False)
        for c in eng.channels.values():
            for md in c.devices.values():
                eng._schedule(c.id, md.number, 0.0)
        eng.step(0)
        self.assertEqual(mouse.reporting[0x00C3], 0x00)  # ジェスチャー設定がなくなった
        self.assertEqual(mouse.reporting[0x0056], 0x01)


class MonitorTest(unittest.TestCase):
    def test_monitor_diverts_everything_but_left_right(self):
        mouse = FakeMouse()
        clock = FakeClock()
        eng = Engine(parse_config_text("", mac=False), RecordingOutput(), clock=clock)
        lines = []
        eng.monitor = lines.append
        ch = FakeChannel(True, {1: mouse})
        eng.add_channel(ch, True, "Bolt")
        eng.step(0)
        self.assertEqual(mouse.reporting[0x0050], 0)
        self.assertEqual(mouse.reporting[0x00C4], 0x01)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)
        ch.buttons(1, 0x00C3)
        ch.raw_xy(1, 5, 7)
        ch.buttons(1)
        ch.thumbwheel(1, 3)
        eng.step(0)
        self.assertIn("gesture", lines[0])
        self.assertIn("x=5, y=7", lines[1])
        self.assertIn("+3", lines[2])


class BusTest(unittest.TestCase):
    def test_offline_slot_raises_unreachable(self):
        from mouse_remap.hidpp import DeviceUnreachable

        ch = FakeChannel(True, {})
        bus = Bus(ch.write, lambda r: None)
        ch.start(bus.feed, lambda: None)
        with self.assertRaises(DeviceUnreachable):
            Device(bus, 4).ping()

    def test_notifications_are_not_taken_as_replies(self):
        notes = []
        mouse = FakeMouse()
        ch = FakeChannel(True, {1: mouse})
        bus = Bus(ch.write, notes.append)
        ch.start(bus.feed, lambda: None)
        ch.buttons(1, 0x00C3)
        dev = Device(bus, 1)
        self.assertEqual(dev.ping(), (4, 5))
        self.assertEqual(len(notes), 1)

    def test_dpi_list_with_range(self):
        mouse = FakeMouse()
        ch = FakeChannel(True, {1: mouse})
        bus = Bus(ch.write, lambda r: None)
        ch.start(bus.feed, lambda: None)
        values = Device(bus, 1).dpi_list()
        self.assertEqual(values[0], 200)
        self.assertEqual(values[1], 250)
        self.assertEqual(values[-1], 4000)

    def test_write_error_is_unreachable(self):
        from mouse_remap.hidpp import DeviceUnreachable

        def broken(_):
            raise OSError("gone")

        bus = Bus(broken, lambda r: None)
        with self.assertRaises(DeviceUnreachable):
            Device(bus, 0xFF).ping()


if __name__ == "__main__":
    unittest.main()


class RunLoopTest(unittest.TestCase):
    def test_run_loop_discovers_handles_events_and_stops(self):
        import threading
        import time as _time
        import types

        mouse = FakeMouse()
        fake = FakeChannel(True, {1: mouse})
        info = types.SimpleNamespace(key=("bolt",), is_receiver=True, label="Bolt")
        out = RecordingOutput()
        stop_flag = []
        eng = Engine(
            parse_config_text(CONFIG, mac=False),
            out,
            discover=lambda: [info],
            open_channel=lambda i: fake,
        )
        eng.stop_requested = lambda: bool(stop_flag)
        t = threading.Thread(target=eng.run)
        t.start()
        deadline = _time.time() + 5
        while mouse.reporting[0x00C3] != 0x11 and _time.time() < deadline:
            _time.sleep(0.02)
        self.assertEqual(mouse.reporting[0x00C3], 0x11)
        fake.buttons(1, 0x0053)
        fake.buttons(1)
        deadline = _time.time() + 5
        while len(out.log) < 4 and _time.time() < deadline:
            _time.sleep(0.02)
        self.assertEqual(out.log[:2], [("down", "ctrl"), ("down", "char:c")])
        stop_flag.append(1)
        t.join(timeout=engine_mod.CONFIG_POLL_INTERVAL + 3)
        self.assertFalse(t.is_alive())
        self.assertEqual(mouse.reporting[0x00C3], 0)  # 終了時に元に戻した
        self.assertEqual(len(eng.channels), 0)


MACRO_CONFIG = """
[macros]
"署名" = ["text:お疲れさまです", "enter", "wait:150", "save"]

[buttons]
back = "macro:署名"
"""


class MacroTest(unittest.TestCase):
    def test_macro_runs_step_by_step_on_the_main_loop(self):
        eng, ch, mouse, out, clock = make(MACRO_CONFIG)
        self.assertEqual(mouse.reporting[0x0053], 0x01)  # マクロを割り当てたボタンは横取り
        ch.buttons(2, 0x0053)
        ch.buttons(2)
        eng.step(0)
        # 押した瞬間に 1 手順目。待ち時間の間もメインループ（ボタンの処理）は止まらない
        self.assertEqual(out.take(), [("type", "お疲れさまです")])
        clock.advance(0.02)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "enter"), ("up", "enter")])
        clock.advance(0.02)
        eng.step(0)  # wait:150 が始まる
        clock.advance(0.1)
        eng.step(0)
        self.assertEqual(out.take(), [])
        self.assertAlmostEqual(eng._macro_wait(1.0), 0.05)  # 次の手順の時刻までだけ待つ
        clock.advance(0.05)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:s"), ("up", "char:s"), ("up", "ctrl")])
        clock.advance(1)
        eng.step(0)
        self.assertEqual(out.take(), [])  # 離しても何もしない（押しっぱなしにならない）
        self.assertEqual(eng._macro_wait(1.0), 1.0)

    def test_presses_queue_macros_in_order(self):
        eng, ch, mouse, out, clock = make(MACRO_CONFIG)
        for _ in range(2):
            ch.buttons(2, 0x0053)
            ch.buttons(2)
        eng.step(0)
        for _ in range(40):
            clock.advance(0.05)
            eng.step(0)
        events = [e for e in out.take() if e[0] == "type" or e == ("up", "ctrl")]
        # 2 回押すと 2 回実行。2 回目は 1 回目が最後まで終わってから始まる
        self.assertEqual(events, [("type", "お疲れさまです"), ("up", "ctrl")] * 2)
        self.assertEqual(len(eng._macros), 0)

    def test_engine_stops_macro_on_failed_step(self):
        eng, ch, mouse, out, clock = make('[macros]\nx = ["text:a", "ctrl+c", "text:b"]\n[buttons]\nback = "macro:x"\n')

        def broken(key):
            raise ValueError("このOSでは使えないキーです")

        out.key_down = broken
        ch.buttons(2, 0x0053)
        ch.buttons(2)
        with self.assertLogs("mouse_remap.engine", "WARNING"):
            for _ in range(5):
                eng.step(0)
                clock.advance(0.05)
        self.assertEqual([e for e in out.take() if e[0] == "type"], [("type", "a")])

    def test_failed_step_stops_macro(self):
        from mouse_remap.actions import parse_macro_steps

        class Broken(RecordingOutput):
            def key_down(self, key):
                raise ValueError("このOSでは使えないキーです")

        out = Broken()
        with self.assertLogs("mouse_remap.actions", "WARNING") as logs:
            parse_macro_steps("x", ["text:a", "ctrl+c", "text:b"], mac=False).trigger(out)
        self.assertEqual(out.take(), [("type", "a"), ("sleep", 20)])
        self.assertIn("2 番目", logs.output[0])


APP_CONFIG = """
[buttons]
back = "ctrl+c"
forward = "native"
shift = "native"

[buttons.gesture]
click = "task_view"
up = "task_view"
down = "show_desktop"

[thumbwheel]
mode = "native"
up = "prev_tab"
down = "next_tab"
step = 10

[app."EXCEL.EXE".buttons]
back = "undo"
forward = "redo"
shift = "copy"

[app."EXCEL.EXE".buttons.gesture]
up = "paste"

[app."chrome.exe".thumbwheel]
mode = "actions"

[app."notepad.exe".buttons]
back = "native"
"""


def make_app(app=None, provider=None):
    mouse = FakeMouse()
    clock = FakeClock()
    out = RecordingOutput()
    eng = Engine(parse_config_text(APP_CONFIG, mac=False), out, clock=clock)
    eng.current_app = app
    eng.app_provider = provider
    ch = FakeChannel(True, {1: mouse})
    eng.add_channel(ch, True, "Bolt")
    eng.step(0)
    return eng, ch, mouse, out


def reporting_writes(mouse):
    """setCidReporting（関数 3）の書き込み回数。"""
    idx = mouse.index_of(0x1B04)
    return sum(1 for r in mouse.requests if r[2] == idx and r[3] >> 4 == 3)


class PerAppTest(unittest.TestCase):
    def test_setup_uses_current_app(self):
        eng, ch, mouse, out = make_app("excel.exe")
        self.assertEqual(mouse.reporting[0x0056], 0x01)  # Excel では forward も横取り
        self.assertEqual(mouse.reporting[0x00C4], 0x01)
        ch.buttons(1, 0x0053)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:z"), ("up", "char:z"), ("up", "ctrl")])

    def test_switching_apps_changes_diversion(self):
        eng, ch, mouse, out = make_app("explorer.exe")
        # forward と shift は Excel でだけ割り当てているが、標準の動作を代わりに出せるので、
        # どのアプリでも横取りしたままにする（切り替えのたびにマウスへ書き込まない）
        self.assertEqual(mouse.reporting[0x0056], 0x01)
        self.assertEqual(mouse.reporting[0x00C4], 0x01)
        self.assertEqual(mouse.thumbwheel[0], 0)
        eng.events.put(("app", "EXCEL.EXE"))
        eng.step(0)
        self.assertEqual(mouse.reporting[0x0056], 0x01)
        self.assertEqual(mouse.reporting[0x00C4], 0x01)
        eng.events.put(("app", "chrome.exe"))
        eng.step(0)
        self.assertEqual(mouse.reporting[0x0056], 0x01)
        self.assertEqual(mouse.thumbwheel[0], 1)  # Chrome ではサムホイールを横取り
        ch.thumbwheel(1, -12, status=1)
        eng.step(0)
        self.assertEqual(
            out.take(),
            [("down", "ctrl"), ("down", "shift"), ("down", "tab"), ("up", "tab"), ("up", "shift"), ("up", "ctrl")],
        )
        eng.events.put(("app", "notepad.exe"))
        eng.step(0)
        self.assertEqual(mouse.thumbwheel[0], 0)
        self.assertEqual(mouse.reporting[0x0053], 0x01)  # メモ帳では標準の動作だが、横取りしたまま代わりに出す
        self.assertEqual(mouse.reporting[0x00C3], 0x11)  # 書いていないジェスチャーは共通の設定
        ch.buttons(1, 0x0053)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("mdown", "back"), ("mup", "back")])

    def test_switching_between_apps_writes_nothing_to_the_mouse(self):
        eng, ch, mouse, out = make_app("explorer.exe")
        before = reporting_writes(mouse)
        for app in ("EXCEL.EXE", "explorer.exe", "notepad.exe", "EXCEL.EXE", "Teams.exe"):
            eng.events.put(("app", app))
            eng.step(0)
        self.assertEqual(reporting_writes(mouse), before)

    def test_native_buttons_are_sent_in_place_of_the_mouse(self):
        eng, ch, mouse, out = make_app("explorer.exe")
        ch.buttons(1, 0x0056)  # 共通の設定では forward は標準の動作
        eng.step(0)
        self.assertEqual(out.take(), [("mdown", "forward")])
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("mup", "forward")])

    def test_apps_without_settings_cause_no_writes(self):
        eng, ch, mouse, out = make_app("explorer.exe")
        before = reporting_writes(mouse)
        for app in ("Teams.exe", "OUTLOOK.EXE", "explorer.exe"):
            eng.events.put(("app", app))
            eng.step(0)
        self.assertEqual(reporting_writes(mouse), before)

    def test_unspecified_buttons_and_directions_inherit_common(self):
        eng, ch, mouse, out = make_app("EXCEL.EXE")
        cases = [
            ((0, -60), [("down", "ctrl"), ("down", "char:v"), ("up", "char:v"), ("up", "ctrl")]),  # Excel の up
            ((0, 60), [("down", "cmd"), ("down", "char:d"), ("up", "char:d"), ("up", "cmd")]),  # 共通の down
            ((0, 0), [("down", "cmd"), ("down", "tab"), ("up", "tab"), ("up", "cmd")]),  # 共通の click
        ]
        for (dx, dy), expected in cases:
            with self.subTest(dx=dx, dy=dy):
                ch.buttons(1, 0x00C3)
                if dx or dy:
                    ch.raw_xy(1, dx, dy)
                ch.buttons(1)
                eng.step(0)
                self.assertEqual(out.take(), expected)

    def test_app_checked_at_press_time(self):
        current = ["explorer.exe"]
        eng, ch, mouse, out = make_app("explorer.exe", provider=lambda: current[0])
        current[0] = "EXCEL.EXE"  # 切り替え直後（監視スレッドが気づく前）に押した
        ch.buttons(1, 0x0053)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:z")])
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("up", "char:z"), ("up", "ctrl")])
        # Excel でだけ割り当てた forward も、切り替え直後の 1 回目から効く（前から横取りしている）
        current[0] = "explorer.exe"
        eng.events.put(("app", "explorer.exe"))
        eng.step(0)
        current[0] = "EXCEL.EXE"
        ch.buttons(1, 0x0056)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:y"), ("up", "char:y"), ("up", "ctrl")])

    def test_gesture_only_button_still_clicks(self):
        config = APP_CONFIG.replace('[app."notepad.exe".buttons]\nback = "native"', '[app."notepad.exe".buttons.back]\nclick = "native"\nup = "copy"')
        eng = Engine(parse_config_text(config, mac=False), RecordingOutput(), clock=FakeClock())
        eng.current_app = "notepad.exe"
        mouse = FakeMouse()
        ch = FakeChannel(True, {1: mouse})
        eng.add_channel(ch, True, "Bolt")
        eng.step(0)
        ch.buttons(1, 0x0053)  # 動かさずに離した = ふつうの「戻る」
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(eng.output.take(), [("mdown", "back"), ("mup", "back")])

    def test_gesture_keeps_binding_from_press_time(self):
        eng, ch, mouse, out = make_app("EXCEL.EXE")
        ch.buttons(1, 0x00C3)
        eng.events.put(("app", "chrome.exe"))  # ジェスチャー中に前面のアプリが変わった
        eng.step(0)
        ch.raw_xy(1, 0, -60)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:v"), ("up", "char:v"), ("up", "ctrl")])
        self.assertEqual(mouse.thumbwheel[0], 1)

    def test_native_shift_button_toggles_ratchet_as_fallback(self):
        current = ["EXCEL.EXE"]
        eng, ch, mouse, out = make_app("EXCEL.EXE", provider=lambda: current[0])
        mouse.smartshift = [2, 10, 50]
        current[0] = "chrome.exe"  # Chrome ではモードシフトボタンは標準の動作
        ch.buttons(1, 0x00C4)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [])
        self.assertEqual(mouse.smartshift[0], 1)  # フリースピンに切り替えた
        self.assertEqual(mouse.reporting[0x00C4], 0x01)

    def test_status_reports_current_app(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            eng, ch, mouse, out = make_app("excel.exe")
            eng.status_path = Path(d) / "status.json"
            eng.events.put(("app", "chrome.exe"))
            eng.step(0)
            status = json.loads(eng.status_path.read_text("utf-8"))
            self.assertEqual(status["app"], "chrome.exe")
            self.assertEqual(status["app_settings"], "chrome.exe")
            eng.events.put(("app", "excel.exe"))
            eng.step(0)
            eng.clock.advance(engine_mod.STATUS_MIN_INTERVAL)  # 状態ファイルは 1 秒に 1 回まで
            eng.step(0)
            status = json.loads(eng.status_path.read_text("utf-8"))
            self.assertEqual(status["recent_apps"][:2], ["excel.exe", "chrome.exe"])


class RecordingDisplay:
    def __init__(self):
        self.shown = []

    def show(self, text, final):
        self.shown.append((text, final))

    def hide(self):
        self.shown.append(("hide", True))


DIAGONAL_CONFIG = CONFIG.replace('right = "desktop_right"', 'right = "desktop_right"\nup_right = "new_tab"')


class GestureDirectionTest(unittest.TestCase):
    """斜めを含む 8 方向。斜めは割り当てたときだけ使い、なければ近い上下左右になる。"""

    def test_direction_function(self):
        everything = ["up", "down", "left", "right", "up_left", "up_right", "down_left", "down_right"]
        cases = {
            (60, 0): "right", (60, -60): "up_right", (0, -60): "up", (-60, -60): "up_left",
            (-60, 0): "left", (-60, 60): "down_left", (0, 60): "down", (60, 60): "down_right",
            (60, -20): "right", (20, -60): "up",  # 22.5 度より軸に近い
        }
        for (dx, dy), expected in cases.items():
            with self.subTest(dx=dx, dy=dy):
                self.assertEqual(engine_mod.gesture_direction(dx, dy, everything), expected)
        # 斜めの割り当てがなければ、近い上下左右
        self.assertEqual(engine_mod.gesture_direction(60, -50, ["up", "right"]), "right")
        self.assertEqual(engine_mod.gesture_direction(50, -60, ["up", "right"]), "up")
        self.assertEqual(engine_mod.gesture_direction(60, -55, ["up_right"]), "up_right")

    def gesture(self, eng, ch, *moves):
        ch.buttons(2, 0x00C3)
        for dx, dy in moves:
            ch.raw_xy(2, dx, dy)
        eng.step(0)

    def test_diagonal_action(self):
        eng, ch, mouse, out, clock = make(DIAGONAL_CONFIG)
        self.gesture(eng, ch, (40, -40), (20, -20))
        self.assertEqual(out.take(), [])  # 離すまでは何もしない
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:t"), ("up", "char:t"), ("up", "ctrl")])

    def test_unassigned_diagonal_uses_nearest_direction(self):
        eng, ch, mouse, out, clock = make(DIAGONAL_CONFIG)
        self.gesture(eng, ch, (-60, -50))  # 左上には割り当てがない → 左
        ch.buttons(2)
        eng.step(0)
        self.assertEqual([e for e in out.take() if e[0] == "down"], [("down", "ctrl"), ("down", "cmd"), ("down", "left")])

    def test_moving_back_cancels(self):
        eng, ch, mouse, out, clock = make()
        self.gesture(eng, ch, (80, 0), (-78, 2))
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(out.take(), [])  # ジェスチャーもクリックもしない

    def test_display_shows_direction_and_command(self):
        eng, ch, mouse, out, clock = make(DIAGONAL_CONFIG)
        display = RecordingDisplay()
        eng.gesture_display = display
        self.gesture(eng, ch, (10, 0))  # しきい値未満は出さない
        self.assertEqual(display.shown, [])
        self.gesture(eng, ch, (50, 0), (5, 0), (50, -50))
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(
            display.shown,
            [("→  右のデスクトップへ", False), ("↗  新しいタブ", False), ("↗  新しいタブ", True)],
        )

    def test_display_cancel_and_unassigned(self):
        eng, ch, mouse, out, clock = make(CONFIG.replace('left = "desktop_left"\n', ""))
        display = RecordingDisplay()
        eng.gesture_display = display
        self.gesture(eng, ch, (-60, 0))
        self.gesture(eng, ch, (55, 0))
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(display.shown, [("←  割り当てなし", False), ("×  キャンセル", False), ("×  キャンセル", True)])

    def test_display_can_be_turned_off(self):
        eng, ch, mouse, out, clock = make(CONFIG.replace("gesture_threshold = 50", "gesture_threshold = 50\nshow_gesture = false"))
        display = RecordingDisplay()
        eng.gesture_display = display
        self.gesture(eng, ch, (0, -80))
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(display.shown, [])
        self.assertEqual(out.take(), [("down", "cmd"), ("down", "tab"), ("up", "tab"), ("up", "cmd")])

    def test_threshold_is_the_common_setting(self):
        eng, ch, mouse, out, clock = make(CONFIG.replace("gesture_threshold = 50", "gesture_threshold = 200"))
        self.gesture(eng, ch, (0, -150))  # 200 未満なのでクリック
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "cmd"), ("down", "tab"), ("up", "tab"), ("up", "cmd")])
        self.gesture(eng, ch, (0, 210))
        ch.buttons(2)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "cmd"), ("down", "char:d"), ("up", "char:d"), ("up", "cmd")])


class GestureDistanceTest(unittest.TestCase):
    """ジェスチャーの距離は mm で、マウスの DPI で移動量に直す（カーソルの速さには関係しない）。"""

    def make(self, dpi_line):
        config = CONFIG.replace("gesture_threshold = 50", "gesture_distance = 2.0").replace("dpi = 1630", dpi_line)
        return make(config)

    def press(self, eng, ch, dy):
        ch.buttons(2, 0x00C3)
        ch.raw_xy(2, 0, dy)
        ch.buttons(2)
        eng.step(0)

    def test_distance_uses_dpi_set_by_config(self):
        eng, ch, mouse, out, clock = self.make("dpi = 1630")  # 一覧から 1650 になる → 2 mm = 約 130
        self.assertEqual(eng.channels[1].devices[2].dpi, 1650)
        self.press(eng, ch, -120)
        self.assertEqual(out.take()[1], ("down", "tab"))  # まだクリック（タスクビュー）
        self.press(eng, ch, 140)
        self.assertEqual(out.take()[1], ("down", "char:d"))  # 下へのジェスチャー

    def test_distance_uses_dpi_read_from_mouse(self):
        mouse = FakeMouse()
        mouse.dpi = 4000
        config = CONFIG.replace("gesture_threshold = 50", "gesture_distance = 2.0").replace("dpi = 1630", "dpi = 0")
        eng, ch, mouse, out, clock = make(config, mouse=mouse)
        self.assertEqual(eng.channels[1].devices[2].dpi, 4000)  # 2 mm = 約 315
        self.press(eng, ch, 300)
        self.assertEqual(out.take()[1], ("down", "tab"))
        self.press(eng, ch, 330)
        self.assertEqual(out.take()[1], ("down", "char:d"))


CAD_CONFIG = """
[buttons.middle]
click = "native"
up = "copy"
down = "paste"

[app."cad.exe".buttons.middle]
gestures = false
"""


class GesturesOffTest(unittest.TestCase):
    """CAD などで、ホイールを押したままドラッグできるように、アプリごとにジェスチャーを切れる。"""

    def make(self, app):
        mouse = FakeMouse()
        out = RecordingOutput()
        eng = Engine(parse_config_text(CAD_CONFIG, mac=False), out, clock=FakeClock())
        eng.current_app = app
        ch = FakeChannel(True, {1: mouse})
        eng.add_channel(ch, True, "Bolt")
        eng.step(0)
        return eng, ch, mouse, out

    def test_cad_app_drags_with_middle_button(self):
        eng, ch, mouse, out = self.make("CAD.EXE")
        # 横取りはするが、ポインターの動き（raw XY）は横取りしない → カーソルが動く
        self.assertEqual(mouse.reporting[0x0052], 0x01)
        ch.buttons(1, 0x0052)
        eng.step(0)
        self.assertEqual(out.take(), [("mdown", "middle")])  # 押している間、ホイールボタンを押したまま
        ch.raw_xy(1, 300, 0)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("mup", "middle")])

    def test_other_apps_keep_gestures(self):
        eng, ch, mouse, out = self.make("chrome.exe")
        self.assertEqual(mouse.reporting[0x0052], 0x11)  # raw XY も横取り
        ch.buttons(1, 0x0052)
        ch.raw_xy(1, 0, -80)
        ch.buttons(1)
        eng.step(0)
        self.assertEqual(out.take(), [("down", "ctrl"), ("down", "char:c"), ("up", "char:c"), ("up", "ctrl")])

    def test_switching_into_cad_rewrites_raw_xy(self):
        eng, ch, mouse, out = self.make("chrome.exe")
        eng.set_app("cad.exe")
        eng.step(0)
        self.assertEqual(mouse.reporting[0x0052], 0x01)
        eng.set_app("chrome.exe")
        eng.step(0)
        self.assertEqual(mouse.reporting[0x0052], 0x11)


class PressLogTest(unittest.TestCase):
    """押したボタンで何をしたかがログに残る（「反応しない」ときに、届いていたかを見るため）。"""

    def press(self, eng, ch, *steps):
        with self.assertLogs("mouse_remap.engine", "INFO") as logs:
            for step in steps:
                step()
                eng.step(0)
        return [line.split(":", 2)[2] for line in logs.output]

    def test_key_action_and_profile(self):
        eng, ch, mouse, out = make_app("msedge.exe")
        lines = self.press(eng, ch, lambda: ch.buttons(1, 0x0053), lambda: ch.buttons(1))
        self.assertEqual(lines, ["MX Master 3S: back → ctrl+c [共通（msedge.exe） の割り当て]"])
        eng.set_app("EXCEL.EXE")
        lines = self.press(eng, ch, lambda: ch.buttons(1, 0x0053), lambda: ch.buttons(1))
        self.assertEqual(lines, ["MX Master 3S: back → undo [EXCEL.EXE 用 の割り当て]"])

    def test_native_button(self):
        eng, ch, mouse, out = make_app("notepad.exe")
        lines = self.press(eng, ch, lambda: ch.buttons(1, 0x0053), lambda: ch.buttons(1))
        self.assertEqual(lines, ["MX Master 3S: back → 標準の動作（mouse:back） [notepad.exe 用 の割り当て]"])

    def test_gesture_direction_without_action(self):
        eng, ch, mouse, out = make_app()
        lines = self.press(
            eng, ch, lambda: ch.buttons(1, 0x00C3), lambda: ch.raw_xy(1, -60, 4), lambda: ch.buttons(1)
        )
        self.assertEqual(
            lines, ["MX Master 3S: gesture を押しながら左へ動かした（移動 x=-60, y=+4）→ 何もしない（この向きの割り当てなし） [共通 の割り当て]"]
        )
        self.assertEqual(out.take(), [])

    def test_gesture_click_shows_movement(self):
        eng, ch, mouse, out = make_app()
        lines = self.press(eng, ch, lambda: ch.buttons(1, 0x00C3), lambda: ch.raw_xy(1, 12, -3), lambda: ch.buttons(1))
        self.assertEqual(lines, ["MX Master 3S: gesture をクリック（移動 x=+12, y=-3）→ task_view [共通 の割り当て]"])

    def test_switch_to_common_names_the_app(self):
        eng, ch, mouse, out = make_app("EXCEL.EXE")
        with self.assertLogs("mouse_remap.engine", "INFO") as logs:
            eng.set_app("msedge.exe")
        self.assertIn("共通（msedge.exe） の割り当てに切り替えました", logs.output[0])


class PressDelayLogTest(unittest.TestCase):
    def _press_received_earlier(self, eng, ch, seconds):
        ch.buttons(2, 0x0053)
        kind, cid, report, received = eng.events.get_nowait()
        eng.events.put((kind, cid, report, received - seconds))

    def test_slow_press_is_logged_with_cause(self):
        eng, ch, mouse, out, clock = make()
        now = engine_mod.time.perf_counter()
        eng._slow_work.append(("アプリ切り替えでのマウスへの書き込み", now - 0.15, now - 0.02))
        self._press_received_earlier(eng, ch, 0.2)
        with self.assertLogs("mouse_remap.engine", "INFO") as logs:
            eng.step(0)
        slow = [line for line in logs.output if "を押してから動作するまで" in line]
        self.assertEqual(len(slow), 1)
        self.assertIn("back を押してから動作するまで", slow[0])
        self.assertIn("アプリ切り替えでのマウスへの書き込み 130 ms", slow[0])
        self.assertEqual(out.take()[:2], [("down", "ctrl"), ("down", "char:c")])

    def test_quick_press_is_not_logged(self):
        eng, ch, mouse, out, clock = make()
        ch.buttons(2, 0x0053)
        with self.assertLogs("mouse_remap.engine", "INFO") as logs:
            eng.step(0)
        self.assertFalse([line for line in logs.output if "を押してから動作するまで" in line])


class ForegroundCacheTest(unittest.TestCase):
    def test_same_window_is_not_looked_up_again(self):
        import ctypes
        from ctypes import wintypes
        from unittest import mock

        from mouse_remap import foreground

        state = {"hwnd": 100, "pid": 7}

        class User32:
            def GetForegroundWindow(self):
                return state["hwnd"]

            def GetWindowThreadProcessId(self, hwnd, pid_ref):
                pid_ref._obj.value = state["pid"]
                return 1

        lookups = []

        def lookup(hwnd):
            lookups.append(hwnd)
            return ("EXCEL.EXE" if hwnd == 100 else "chrome.exe", state["pid"])

        win = (ctypes, wintypes, User32(), None, None)
        with mock.patch.object(foreground, "_win32", return_value=win), mock.patch.object(
            foreground, "_windows_foreground_lookup", side_effect=lookup
        ), mock.patch.object(foreground, "_last_foreground", None):
            for _ in range(5):
                self.assertEqual(foreground._windows_foreground_info(), ("EXCEL.EXE", 7))
            state.update(hwnd=200, pid=9)
            self.assertEqual(foreground._windows_foreground_info(), ("chrome.exe", 9))
        self.assertEqual(lookups, [100, 200])
