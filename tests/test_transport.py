"""transport.py を偽の hidapi モジュールで確認する（Windows / macOS の列挙のされ方を真似る）."""

import queue
import time
import types
import unittest
from unittest import mock

from mouse_remap import transport


class FakeHandle:
    def __init__(self, path, registry):
        self.path = path
        self.registry = registry
        self.inbox: "queue.Queue[list]" = queue.Queue()
        self.writes = []
        self.closed = False

    def open_path(self, path):
        self.path = path
        self.registry[path] = self

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def read(self, n, timeout_ms):
        if self.closed:
            raise IOError("closed")
        try:
            item = self.inbox.get(timeout=timeout_ms / 1000)
        except queue.Empty:
            return []
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def fake_hid(entries):
    registry = {}
    module = types.SimpleNamespace()
    module.enumerate = lambda vid, pid: list(entries)
    module.device = lambda: FakeHandle(None, registry)
    module.registry = registry
    return module


def entry(path, pid, usage_page, usage, interface=2, serial="", product="USB Receiver"):
    return {
        "path": path,
        "vendor_id": 0x046D,
        "product_id": pid,
        "usage_page": usage_page,
        "usage": usage,
        "interface_number": interface,
        "serial_number": serial,
        "product_string": product,
    }


WINDOWS_BOLT = [
    entry(b"bolt-col01", 0xC548, 0xFF00, 0x0001),
    entry(b"bolt-col02", 0xC548, 0xFF00, 0x0002),
    entry(b"bolt-kbd", 0xC548, 0x0001, 0x0006, interface=0),
    entry(b"bolt-mouse", 0xC548, 0x0001, 0x0002, interface=1),
]
MAC_BLE = [
    entry(b"ble", 0xB034, 0x0001, 0x0002, interface=-1, product="MX Master 3S"),
    entry(b"ble", 0xB034, 0xFF43, 0x0202, interface=-1, product="MX Master 3S"),
]


class TransportTest(unittest.TestCase):
    def test_windows_receiver_collections_are_grouped(self):
        hid = fake_hid(WINDOWS_BOLT)
        with mock.patch.object(transport, "_import_hid", return_value=hid):
            infos = transport.discover()
            self.assertEqual(len(infos), 1)
            info = infos[0]
            self.assertTrue(info.is_receiver)
            self.assertEqual(info.label, "Logi Bolt レシーバー")
            self.assertEqual(info.paths, {b"bolt-col01": [True, False], b"bolt-col02": [False, True]})

            ch = transport.Channel(info)
            ch.open()
            self.assertTrue(ch.supports_short)
            ch.write(bytes([0x10, 0xFF, 0x81, 0x00, 0, 0, 0]))
            ch.write(bytes([0x11, 0x01, 0x00, 0x1B]).ljust(20, b"\0"))
            self.assertEqual(len(hid.registry[b"bolt-col01"].writes), 1)
            self.assertEqual(len(hid.registry[b"bolt-col02"].writes), 1)
            self.assertEqual(hid.registry[b"bolt-col01"].writes[0][0], 0x10)

            got = queue.Queue()
            dead = []
            ch.start(got.put, lambda: dead.append(1))
            hid.registry[b"bolt-col02"].inbox.put([0x11, 1, 2, 3])
            hid.registry[b"bolt-col01"].inbox.put([0x10, 1, 0x41, 0])
            received = {got.get(timeout=2)[0], got.get(timeout=2)[0]}
            self.assertEqual(received, {0x10, 0x11})
            hid.registry[b"bolt-col01"].inbox.put(IOError("unplugged"))
            deadline = time.time() + 2
            while not dead and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(dead)
            ch.close()

    def test_mac_bluetooth_is_long_only(self):
        hid = fake_hid(MAC_BLE)
        with mock.patch.object(transport, "_import_hid", return_value=hid):
            infos = transport.discover()
            self.assertEqual(len(infos), 1)
            info = infos[0]
            self.assertFalse(info.is_receiver)
            self.assertEqual(info.label, "MX Master 3S")
            ch = transport.Channel(info)
            ch.open()
            self.assertFalse(ch.supports_short)
            with self.assertRaises(IOError):
                ch.write(bytes([0x10, 0xFF, 0x81, 0, 0, 0, 0]))
            ch.write(bytes([0x11, 0xFF, 0x00, 0x1B]).ljust(20, b"\0"))
            ch.close()

    def test_engine_skips_receiver_registers_without_short_collection(self):
        from mouse_remap.config import parse_config_text
        from mouse_remap.engine import Engine

        from .fakes import FakeChannel, FakeClock, FakeMouse, RecordingOutput

        ch = FakeChannel(True, {1: FakeMouse()}, supports_short=False)
        eng = Engine(parse_config_text("", mac=False), RecordingOutput(), clock=FakeClock())
        eng.add_channel(ch, True, "Bolt")
        self.assertFalse(any(w[0] == 0x10 for w in ch.written))


if __name__ == "__main__":
    unittest.main()
