import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mouse_remap import cli, service
from mouse_remap.gui import start_failure_message, status_message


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


def _config_env(test):
    """設定フォルダーを一時フォルダーにする（どの OS でも）。"""
    tmp = tempfile.mkdtemp()
    # Windows では、終わりかけの子プロセスがファイルをまだ開いていることがある
    test.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
    patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp, "APPDATA": tmp, "HOME": tmp})
    patcher.start()
    test.addCleanup(patcher.stop)
    if sys.platform == "darwin":
        home = mock.patch.object(Path, "home", return_value=Path(tmp))
        home.start()
        test.addCleanup(home.stop)
    return Path(tmp)


class StartFailureTest(unittest.TestCase):
    """常駐が動き出さなかったときに、黙って終わらず理由を残す。"""

    def setUp(self):
        _config_env(self)
        service.config_dir().mkdir(parents=True, exist_ok=True)

    def test_details_prefer_start_log(self):
        service.log_path().write_text("old line\n", "utf-8")
        service.start_log_path().write_text("Traceback (most recent call last):\n\nModuleNotFoundError: x\n", "utf-8")
        self.assertEqual(service.start_failure_details(), "Traceback (most recent call last):\nModuleNotFoundError: x")

    def test_details_fall_back_to_log(self):
        service.start_log_path().write_text("", "utf-8")
        service.log_path().write_text("".join(f"line {i}\n" for i in range(20)), "utf-8")
        details = service.start_failure_details().splitlines()
        self.assertEqual(details, [f"line {i}" for i in range(12, 20)])

    def test_dialog_names_the_files(self):
        service.start_log_path().write_text("boom\n", "utf-8")
        msg = start_failure_message()
        self.assertIn("boom", msg)
        self.assertIn(str(service.start_log_path()), msg)
        self.assertIn(str(service.log_path()), msg)

    def test_start_background_keeps_early_errors(self):
        cmd = [sys.executable, "-c", "import os, sys; sys.stderr.write('early boom ' + os.environ['MOUSE_REMAP_BACKGROUND'])"]
        with mock.patch.object(service, "run_command", return_value=cmd):
            service.start_background()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and "early boom" not in service.start_failure_details():
            time.sleep(0.05)
        self.assertEqual(service.start_failure_details(), "early boom 1")

    def test_launcher_saves_import_errors(self):
        # パッケージのないところに起動用ファイルだけ置くと、読み込みで止まる
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp) / "mouse_remap_run.pyw"
            shutil.copy(service.RUN_LAUNCHER, launcher)
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            done = subprocess.run([sys.executable, "-I", str(launcher)], env=env, capture_output=True, cwd=tmp)
        self.assertEqual(done.returncode, 5)
        text = service.start_log_path().read_text("utf-8")
        self.assertIn("No module named 'mouse_remap'", text)


class RunCrashLogTest(unittest.TestCase):
    def setUp(self):
        _config_env(self)
        root = logging.getLogger()
        saved = (root.handlers[:], root.level)

        def restore():
            for h in root.handlers[:]:
                if h not in saved[0]:
                    root.removeHandler(h)
                    h.close()
            root.setLevel(saved[1])

        self.addCleanup(restore)

    def test_unexpected_error_is_logged(self):
        with mock.patch.dict(os.environ, {service.BACKGROUND_ENV: "1"}), mock.patch.object(
            cli, "cmd_run", side_effect=RuntimeError("kaboom")
        ):
            self.assertEqual(cli.main(["run"]), 4)
        for h in logging.getLogger().handlers:
            h.flush()
        text = service.log_path().read_text("utf-8")
        self.assertIn("思わぬエラー", text)
        self.assertIn("RuntimeError: kaboom", text)

    def test_background_does_not_write_to_screen(self):
        root = logging.getLogger()
        before = [h for h in root.handlers if type(h) is logging.StreamHandler]
        with mock.patch.dict(os.environ, {service.BACKGROUND_ENV: "1"}):
            cli.setup_logging(False, to_file=False)
        self.assertEqual([h for h in root.handlers if type(h) is logging.StreamHandler], before)
        with mock.patch.dict(os.environ, {service.BACKGROUND_ENV: ""}):
            cli.setup_logging(False, to_file=False)
        self.assertEqual(len([h for h in root.handlers if type(h) is logging.StreamHandler]), len(before) + 1)
