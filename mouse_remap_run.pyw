"""mouse-remap を常駐させる（コンソール画面を出さずに起動するためのファイル）."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _save_start_error() -> None:
    """読み込みの段階で止まったときに、そのエラーを設定フォルダーに残す（画面がないので）。"""
    import traceback

    if sys.platform.startswith("win"):
        base = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "mouse-remap")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support/mouse-remap")
    else:
        base = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "mouse-remap")
    try:
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, "mouse-remap-start.log"), "a", encoding="utf-8") as f:
            f.write(f"Python {sys.version.split()[0]} ({sys.executable})\n")
            traceback.print_exc(file=f)
    except OSError:
        pass


try:
    from mouse_remap.cli import main
except Exception:
    _save_start_error()
    raise SystemExit(5)

sys.exit(main(sys.argv[1:] + ["run"]))
