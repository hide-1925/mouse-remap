import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mouse_remap import service
from mouse_remap.gui import status_message


class IdentityTest(unittest.TestCase):
    def test_same_copy_matches(self):
        mine = service.identity()
        self.assertIsNone(service.running_mismatch({"process": dict(mine, pid=1)}, mine))

    def test_old_version_without_identity(self):
        mine = service.identity()
        self.assertIn("前のバージョン", service.running_mismatch({"devices": []}, mine))

    def test_other_folder(self):
        mine = service.identity()
        other = dict(mine, command="C:\\old\\pythonw.exe C:\\old\\mouse_remap_run.pyw")
        self.assertIn("別の場所", service.running_mismatch({"process": other}, mine))

    def test_files_updated_after_start(self):
        mine = service.identity()
        other = dict(mine, stamp="000000000000")
        self.assertIn("更新する前", service.running_mismatch({"process": other}, mine))

    def test_no_status_means_unknown(self):
        self.assertIsNone(service.running_mismatch(None, service.identity()))

    def test_stamp_follows_file_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "mouse_remap"
            pkg.mkdir()
            (pkg / "a.py").write_text("x = 1\n", "utf-8")
            with mock.patch.object(service, "ROOT_DIR", Path(tmp)):
                first = service.code_stamp()
                self.assertEqual(first, service.code_stamp())
                (pkg / "a.py").write_text("x = 2\n", "utf-8")
                self.assertNotEqual(first, service.code_stamp())

    def test_console_exe_registers_window_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            console = Path(tmp) / "mouse-remap.exe"
            gui = Path(tmp) / "mouse-remap-gui.exe"
            console.write_bytes(b"")
            gui.write_bytes(b"")
            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
                sys, "executable", str(console)
            ), mock.patch.object(service, "IS_WINDOWS", True):
                self.assertEqual(service.run_command(), [str(gui), "run"])
                self.assertEqual(service.run_command(windowless=False), [str(console), "run"])


class StatusMessageTest(unittest.TestCase):
    def test_messages(self):
        self.assertIn("動いていません", status_message(None, False, None))
        self.assertIn("常駐を再起動", status_message({}, True, "前のバージョンの mouse-remap が常駐しています"))
        self.assertIn("見つかりません", status_message({"devices": []}, True, None))
        msg = status_message({"devices": [{"name": "MX Master 3S", "active": True, "battery": 80}]}, True, None)
        self.assertEqual(msg, "起動中：MX Master 3S（接続中・電池 80%）")


@unittest.skipIf(sys.platform.startswith("win") or sys.platform == "darwin", "Linux の自動起動ファイルで確かめる")
class AutostartLinuxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_on_off(self):
        self.assertIsNone(service.autostart_command())
        self.assertFalse(service.autostart_enabled())
        service.set_autostart(True)
        self.assertTrue(service.autostart_enabled())
        self.assertTrue(service.autostart_is_this_copy())
        self.assertFalse(service.sync_autostart())
        service.set_autostart(False)
        self.assertFalse(service.autostart_enabled())

    def test_sync_points_autostart_at_this_copy(self):
        path = service._linux_desktop_path()
        path.parent.mkdir(parents=True)
        path.write_text("[Desktop Entry]\nExec=/old/python /old/mouse_remap_run.pyw\n", "utf-8")
        self.assertFalse(service.autostart_is_this_copy())
        self.assertTrue(service.sync_autostart())
        self.assertTrue(service.autostart_is_this_copy())

    def test_sync_leaves_autostart_off(self):
        self.assertFalse(service.sync_autostart())
        self.assertIsNone(service.autostart_command())
