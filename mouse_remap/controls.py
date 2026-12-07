"""マウスのボタン（コントロール ID = CID）の名前表."""

from __future__ import annotations

from typing import Dict, Optional, Tuple

# CID: (設定ファイルで使う名前, 表示名)
KNOWN_CONTROLS: Dict[int, Tuple[str, str]] = {
    0x0050: ("left", "左クリック"),
    0x0051: ("right", "右クリック"),
    0x0052: ("middle", "ミドルボタン（ホイール押し込み）"),
    0x0053: ("back", "戻るボタン（親指・後ろ）"),
    0x0056: ("forward", "進むボタン（親指・前）"),
    0x005B: ("tilt_left", "ホイール左チルト"),
    0x005D: ("tilt_right", "ホイール右チルト"),
    0x00C3: ("gesture", "ジェスチャーボタン（親指の付け根）"),
    0x00C4: ("shift", "モードシフトボタン（ホイールの後ろ）"),
    0x00D7: ("virtual_gesture", "仮想ジェスチャーボタン"),
    0x00FD: ("dpi_switch", "DPI 切り替えボタン"),
    0x01A0: ("haptic", "ハプティック センス パネル（MX Master 4）"),
}

# 設定ファイルで使える別名
ALIASES: Dict[str, int] = {
    "smartshift": 0x00C4,
    "smart_shift": 0x00C4,
    "mode_shift": 0x00C4,
    "thumb": 0x00C3,
    "thumb_button": 0x00C3,
    "wheel_click": 0x0052,
    "actions_ring": 0x01A0,
}

_NAME_TO_CID: Dict[str, int] = {name: cid for cid, (name, _) in KNOWN_CONTROLS.items()}
_NAME_TO_CID.update(ALIASES)


def cid_from_name(name: str) -> Optional[int]:
    """'gesture' や '0x00C3' のような表記を CID に変換する。不明なら None。"""
    key = name.strip().lower()
    if key in _NAME_TO_CID:
        return _NAME_TO_CID[key]
    try:
        return int(key, 16) if key.startswith("0x") else int(key)
    except ValueError:
        return None


def cid_key(cid: int) -> str:
    """設定ファイルに書くときの名前。"""
    if cid in KNOWN_CONTROLS:
        return KNOWN_CONTROLS[cid][0]
    return f"0x{cid:04X}"


def cid_label(cid: int) -> str:
    if cid in KNOWN_CONTROLS:
        return KNOWN_CONTROLS[cid][1]
    return f"不明なボタン 0x{cid:04X}"
