"""mouse-remap を常駐させる（コンソール画面を出さずに起動するためのファイル）."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mouse_remap.cli import main  # noqa: E402

sys.exit(main(sys.argv[1:] + ["run"]))
