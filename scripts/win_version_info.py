"""Windows の exe に入れるバージョン情報（エクスプローラーのプロパティ → 詳細に出る）を書く.

PyInstaller の --version-file に渡すファイルを作る。バージョンは mouse_remap.__version__ から取る。
使い方: python scripts/win_version_info.py 出力ファイル exe名 説明
"""

import re
import sys
from pathlib import Path
from typing import Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mouse_remap import __version__  # noqa: E402


def version_tuple(version: str) -> Tuple[int, int, int, int]:
    """"0.1.0" → (0, 1, 0, 0)。数字でない部分（rc など）は捨てる。"""
    nums = [int(n) for n in re.findall(r"\d+", version)[:4]]
    return tuple(nums + [0] * (4 - len(nums)))  # type: ignore[return-value]


def render(version: str, exe_name: str, description: str) -> str:
    vt = version_tuple(version)
    strings = {
        "CompanyName": "mouse-remap",
        "FileDescription": description,
        "FileVersion": version,
        "InternalName": exe_name.rsplit(".", 1)[0],
        "OriginalFilename": exe_name,
        "ProductName": "mouse-remap",
        "ProductVersion": version,
    }
    table = ",\n          ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings.items())
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={vt},
    prodvers={vt},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '041104B0',
        [
          {table},
        ],
      ),
    ]),
    VarFileInfo([VarStruct('Translation', [0x0411, 1200])]),
  ],
)
"""


def main(argv) -> int:
    out, exe_name, description = argv
    Path(out).write_text(render(__version__, exe_name, description), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
