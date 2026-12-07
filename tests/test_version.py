import importlib.util
import unittest
from pathlib import Path

from mouse_remap import __version__, gui, service

ROOT = Path(__file__).resolve().parent.parent


def _load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VersionTest(unittest.TestCase):
    def test_version_is_set(self):
        self.assertEqual(__version__, "0.1.0")

    def test_pyproject_takes_version_from_package(self):
        text = (ROOT / "pyproject.toml").read_text("utf-8")
        self.assertIn('dynamic = ["version"]', text)
        self.assertIn('version = {attr = "mouse_remap.__version__"}', text)

    def test_settings_window_shows_version(self):
        self.assertIn(f"ver {__version__}", gui.window_title())
        self.assertEqual(gui.VERSION_LABEL, f"ver {__version__}")

    def test_old_resident_version_is_named(self):
        mine = service.identity()
        old = dict(mine, stamp="000000000000", version="0.0.9")
        self.assertIn("ver 0.0.9", service.running_mismatch({"process": old}, mine))


class WindowsVersionInfoTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_script("win_version_info")

    def test_version_tuple(self):
        self.assertEqual(self.mod.version_tuple("0.1.0"), (0, 1, 0, 0))
        self.assertEqual(self.mod.version_tuple("1.2"), (1, 2, 0, 0))
        self.assertEqual(self.mod.version_tuple("1.2.3rc4"), (1, 2, 3, 4))

    def test_render_is_a_valid_expression(self):
        text = self.mod.render("0.1.0", "mouse-remap-gui.exe", "mouse-remap settings")
        seen = {}

        def record(name):
            def f(*args, **kwargs):
                seen.setdefault(name, []).append((args, kwargs))
                return (name, args, kwargs)

            return f

        names = ["VSVersionInfo", "FixedFileInfo", "StringFileInfo", "StringTable", "StringStruct", "VarFileInfo", "VarStruct"]
        eval(text, {n: record(n) for n in names})
        self.assertEqual(seen["FixedFileInfo"][0][1]["filevers"], (0, 1, 0, 0))
        strings = dict(args for args, _ in seen["StringStruct"])
        self.assertEqual(strings["ProductVersion"], "0.1.0")
        self.assertEqual(strings["OriginalFilename"], "mouse-remap-gui.exe")
        self.assertEqual(strings["InternalName"], "mouse-remap-gui")


if __name__ == "__main__":
    unittest.main()
