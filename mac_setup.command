#!/bin/bash
# mouse-remap: 必要なライブラリを入れて設定画面を開く（ダブルクリックで実行）
cd "$(dirname "$0")" || exit 1
python3 -m pip install --user -r requirements.txt || { echo "ライブラリのインストールに失敗しました"; read -r; exit 1; }
python3 -m mouse_remap gui
