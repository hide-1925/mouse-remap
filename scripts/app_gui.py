"""PyInstaller 用の入口（ウィンドウ版: 引数なしで設定画面、`run` で常駐）."""

import sys

from mouse_remap.cli import main

sys.exit(main(sys.argv[1:] or ["gui"]))
