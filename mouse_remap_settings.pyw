"""mouse-remap の設定画面を開く（ダブルクリックで起動）."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mouse_remap.cli import main  # noqa: E402

sys.exit(main(sys.argv[1:] + ["gui"]))
