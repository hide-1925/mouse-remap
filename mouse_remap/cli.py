"""コマンドライン: run（常駐） / list（一覧） / monitor（ボタン確認） / gui（設定画面） / config."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import queue
import signal
import subprocess
import threading
import sys
import time
from pathlib import Path
from typing import List, Optional

from . import __version__
from .config import (
    ConfigError,
    config_dir,
    default_config_path,
    export_config,
    import_config,
    load_config,
    write_default_config,
)
from . import service

log = logging.getLogger("mouse_remap")


def setup_logging(verbose: bool, to_file: bool = True) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    # pythonw で起動したときは None。設定画面から常駐を起動したときは、画面には出さない
    if sys.stderr is not None and not os.environ.get(service.BACKGROUND_ENV):
        h = logging.StreamHandler()
        h.setFormatter(fmt)
        root.addHandler(h)
    if to_file:
        try:
            config_dir().mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                service.log_path(), maxBytes=1024 * 1024, backupCount=2, encoding="utf-8"
            )
        except OSError:
            return
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        # ファイルへの書き込みは別スレッドで。ボタンの処理がディスクの書き込み（ウイルス対策ソフトの検査など）を待たないように
        global _log_listener
        q: "queue.SimpleQueue[logging.LogRecord]" = queue.SimpleQueue()
        _log_listener = logging.handlers.QueueListener(q, fh)
        _log_listener.start()
        root.addHandler(logging.handlers.QueueHandler(q))


_log_listener: Optional[logging.handlers.QueueListener] = None


def stop_logging() -> None:
    """ログをファイルに書き終えてから戻る。"""
    global _log_listener
    if _log_listener is None:
        return
    root = logging.getLogger()
    for h in root.handlers[:]:
        if isinstance(h, logging.handlers.QueueHandler) and h.queue is _log_listener.queue:
            root.removeHandler(h)
    _log_listener.stop()
    for h in _log_listener.handlers:
        h.close()
    _log_listener = None


def _open_engine(config_path: Path, status: bool = True):
    from .actions import PynputOutput
    from .engine import Engine
    from .transport import Channel, discover

    config = load_config(config_path)

    def open_channel(info):
        ch = Channel(info)
        ch.open()
        return ch

    return Engine(
        config,
        PynputOutput(),
        config_path=config_path,
        status_path=(config_dir() / "status.json") if status else None,
        discover=discover,
        open_channel=open_channel,
    )


def _warn_options_plus() -> None:
    """Logi Options+ が動いていると設定を取り合うので知らせる。"""
    names = ("logioptionsplus_agent", "logioptionsplus", "LogiOptionsPlus", "logi_options_plus")
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=5).stdout
        else:
            out = subprocess.run(["ps", "-axo", "comm"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return
    low = out.lower()
    if any(n.lower() in low for n in names):
        log.warning(
            "Logi Options+ が動いています。ボタン設定を取り合うことがあるので、"
            "Options+ を終了（またはアンインストール）してから使ってください。"
        )


def cmd_run(args) -> int:
    lock = service.SingleInstance()
    if not lock.acquire():
        log.error("mouse-remap はすでに起動しています。")
        return 1
    service.clear_stale_stop_request()
    _warn_options_plus()
    try:
        engine = _open_engine(args.config)
    except ConfigError as e:
        log.error("%s", e)
        return 2
    log.info("mouse-remap ver %s を起動しました", __version__)
    log.info("設定ファイル: %s", args.config)
    engine.stop_requested = service.consume_stop_request
    engine.identity = service.identity()
    try:
        service.keep_responsive()
    except Exception as e:  # 失敗しても動作には関係ない
        log.debug("優先度の設定に失敗: %s", e)
    from .foreground import get_foreground_app
    from .gesture_display import create_display

    engine.app_provider = get_foreground_app
    from .winmouse import create_hook

    engine.elecom_factory = create_hook  # [elecom] に割り当てがあるときだけ使う（Windows）
    display = create_display()  # Windows のみ。表示するかは設定（show_gesture）で決める
    if display is not None:
        engine.gesture_display = display
    if engine.config.app_names():
        log.info("アプリごとの設定: %s", ", ".join(engine.config.app_names()))
    signal.signal(signal.SIGINT, lambda *_: engine.stop())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: engine.stop())
    engine.run()
    lock.release()
    return 0


def cmd_monitor(args) -> int:
    lock = service.SingleInstance()
    if not lock.acquire():
        log.error("mouse-remap が動いています。先に `stop` で終了してから monitor を使ってください。")
        return 1
    try:
        engine = _open_engine(args.config, status=False)
    except ConfigError as e:
        log.error("%s", e)
        return 2
    engine.config_path = None  # 監視中は設定を読み込み直さない
    engine.monitor = lambda msg: print(msg, flush=True)
    from .winmouse import create_hook

    engine.elecom_factory = create_hook  # エレコムのマウスのボタンも表示する（Windows）
    print("ボタンを押したり、ジェスチャーボタンを押しながらマウスを動かしたりしてください。")
    print("表示された名前（例: gesture, haptic, 0x01A0）を設定ファイルの [buttons] に書けます。Ctrl+C で終了。")
    signal.signal(signal.SIGINT, lambda *_: engine.stop())
    engine.run()
    return 0


def probe_path() -> Path:
    return config_dir() / "elecom-probe.txt"


def cmd_probe(args) -> int:
    from .elecom_probe import run_probe

    lines: List[str] = []

    def emit(line: str) -> None:
        lines.append(line)
        print(line, flush=True)

    print("エレコムのマウスの各ボタン（Fn1〜Fn3 やチルトも）を、1 つずつゆっくり押してください。")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    run_probe(args.seconds, emit, stop)
    try:
        probe_path().parent.mkdir(parents=True, exist_ok=True)
        probe_path().write_text("\n".join(lines) + "\n", "utf-8")
        print(f"\n結果を保存しました: {probe_path()}")
    except OSError as e:
        print(f"結果を保存できませんでした: {e}")
    return 0


def cmd_list(args) -> int:
    from .controls import cid_key, cid_label
    from .hidpp import Bus, Device, Feature, HidppError, RECEIVER_INDEX
    from .transport import Channel, discover

    _print_elecom()
    infos = discover()
    if not infos:
        print("Logitech のレシーバー/マウスが見つかりませんでした。")
        print("  - Bolt/Unifying レシーバーが挿さっているか、Bluetooth で接続済みか確認してください。")
        return 1
    for info in infos:
        print(f"■ {info.label}  (PID {info.pid:04X})")
        ch = Channel(info)
        try:
            ch.open()
        except Exception as e:
            print(f"   開けませんでした: {e}")
            continue
        bus = Bus(ch.write, lambda r: None)
        ch.start(bus.feed, lambda: None)
        numbers = range(1, 7) if info.is_receiver else [RECEIVER_INDEX]
        found = False
        for n in numbers:
            dev = Device(bus, n)
            try:
                major, minor = dev.ping(timeout=1.0)
            except HidppError:
                continue
            if major < 2:
                continue
            found = True
            try:
                _print_device(dev, n, info.is_receiver, cid_key, cid_label, Feature, HidppError)
            except HidppError as e:
                print(f"   （読み取り中にエラー: {e}）")
        if not found:
            print("   接続中のマウスがありません（マウスを動かして起こしてから、もう一度試してください）")
        ch.close()
    return 0


def _print_elecom() -> None:
    """エレコムのマウス（HID++ ではなく、Windows のマウスの操作を横取りして割り当てる）。"""
    from .config import ELECOM_BUTTONS
    from .controls import cid_from_name, cid_label
    from .winmouse import ELECOM_VID

    try:
        import hid

        infos = hid.enumerate(ELECOM_VID, 0)
    except Exception:
        return
    names = sorted({(i.get("product_string") or "").strip() or f"PID {i['product_id']:04X}" for i in infos})
    if not names:
        return
    print("■ エレコムのマウス: " + "、".join(names))
    if not sys.platform.startswith("win"):
        print("   ボタンの割り当ては Windows だけで使えます")
    else:
        print("   設定ファイルの [elecom.buttons] で変えられるボタン:")
        for key in ELECOM_BUTTONS:
            print(f"       {key:<16} {cid_label(cid_from_name(key))}")
    print()


def _print_device(dev, n, via_receiver, cid_key, cid_label, Feature, HidppError) -> None:
    name = dev.name() if dev.has(Feature.DEVICE_NAME) else "(名前不明)"
    slot = f"スロット {n}" if via_receiver else "Bluetooth"
    print(f"   ● {name}  [{slot}]")
    try:
        battery = dev.battery()
        if battery:
            print(f"     バッテリー: {battery[0]}%{'（充電中）' if battery[1] else ''}")
    except HidppError:
        pass
    if dev.has(Feature.REPROG_CONTROLS_V4):
        print("     ボタン（設定ファイルでの名前 / 番号 / 説明）:")
        for c in dev.controls():
            marks = []
            if not c.divertable:
                marks.append("割り当て不可")
            if c.raw_xy:
                marks.append("ジェスチャー可")
            extra = f"  ({', '.join(marks)})" if marks else ""
            print(f"       {cid_key(c.cid):<16} 0x{c.cid:04X}  {cid_label(c.cid)}{extra}")
    else:
        print("     このデバイスはボタンの割り当てに対応していません")
    print(f"     サムホイール: {'あり' if dev.has(Feature.THUMB_WHEEL) else 'なし'}")
    try:
        ss = dev.get_smartshift()
        if ss:
            mode = "フリースピン固定" if ss.mode == 1 else ("常にラチェット" if ss.threshold >= 255 else f"SmartShift（しきい値 {ss.threshold}）")
            print(f"     SmartShift: {mode}")
    except HidppError:
        pass
    try:
        dpi = dev.get_dpi()
        if dpi:
            choices = dev.dpi_list()
            rng = f"（{choices[0]}〜{choices[-1]}）" if choices else ""
            print(f"     DPI: {dpi}{rng}")
    except HidppError:
        pass


def cmd_config(args) -> int:
    path: Path = args.config
    if not path.exists():
        write_default_config(path)
        print(f"設定ファイルを作成しました: {path}")
    else:
        print(path)
    if args.open:
        open_in_editor(path)
    return 0


def cmd_export(args) -> int:
    dest: Path = args.dest or Path.cwd()
    try:
        written = export_config(args.config, dest)
    except ConfigError as e:
        print(f"エラー: いまの設定ファイルに誤りがあるため書き出せません: {e}")
        return 2
    except OSError as e:
        print(f"エラー: 書き出せませんでした: {e}")
        return 1
    print(f"設定を書き出しました: {written}")
    return 0


def cmd_import(args) -> int:
    src: Path = args.src
    if not src.is_file():
        print(f"エラー: ファイルが見つかりません: {src}")
        return 1
    try:
        backup = import_config(src, args.config)
    except ConfigError as e:
        print(f"エラー: 読み込めません（いまの設定は変更していません）: {e}")
        return 2
    except OSError as e:
        print(f"エラー: 読み込めませんでした: {e}")
        return 1
    print(f"設定を読み込みました: {args.config}")
    if backup is not None:
        print(f"前の設定は {backup} に残してあります。")
    if service.is_running():
        print("常駐中の mouse-remap が数秒以内に新しい設定を使います。")
    return 0


def open_in_editor(path: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-t", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def cmd_check(args) -> int:
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"エラー: {e}")
        return 2
    print("設定ファイルに問題はありません。")
    if cfg.app_names():
        print("アプリごとの設定: " + ", ".join(cfg.app_names()))
    return 0


def _wait_started(timeout: float = 10.0) -> int:
    """起動した常駐が、このコピーとして動き出すのを待つ。動かなければ、その理由を出す。"""
    mine = service.identity()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.2)
        status = service.read_status()
        if service.is_running() and status is not None and service.running_mismatch(status, mine) is None:
            break
    if service.is_running():
        print("mouse-remap を起動しました（ログ: %s）" % service.log_path())
        return 0
    print("mouse-remap を起動できませんでした。")
    details = service.start_failure_details()
    if details:
        print(details)
    print("ログ: %s\n      %s" % (service.start_log_path(), service.log_path()))
    return 1


def cmd_start(args) -> int:
    if service.is_running():
        print("mouse-remap はすでに起動しています。")
        mismatch = service.running_mismatch(service.read_status(), service.identity())
        if mismatch:
            print(f"注意: {mismatch}。切り替えるには: python -m mouse_remap restart")
        return 0
    service.start_background()
    return _wait_started()


def cmd_restart(args) -> int:
    if not service.restart_background():
        print("動いている mouse-remap を終了できませんでした。")
        return 1
    return _wait_started()


def cmd_stop(args) -> int:
    if not service.is_running():
        print("mouse-remap は起動していません。")
        return 0
    if service.request_stop():
        print("mouse-remap を終了しました。")
        return 0
    print("終了を確認できませんでした。")
    return 1


def cmd_autostart(args) -> int:
    if args.state == "on":
        service.set_autostart(True)
        print("ログイン時に自動で起動するように設定しました。")
    elif args.state == "off":
        service.set_autostart(False)
        print("自動起動を解除しました。")
    else:
        registered = service.autostart_command()
        if registered is None:
            print("自動起動: オフ")
        elif service.autostart_blocked():
            print("自動起動: オフ（Windows のスタートアップの設定でオフになっています。on で戻せます）")
        else:
            print("自動起動: オン")
        if registered is not None and not service.autostart_is_this_copy():
            print(f"  登録されているのは別の場所の mouse-remap です: {registered}")
            print("  このフォルダーのものに変えるには: python -m mouse_remap autostart on")
    return 0


def cmd_gui(args) -> int:
    from .gui import run_gui

    return run_gui(args.config)


def _safe_stdio() -> None:
    """表示できない文字があっても落ちないようにする（英語版 Windows でリダイレクトした場合など）。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: Optional[List[str]] = None) -> int:
    _safe_stdio()
    parser = argparse.ArgumentParser(
        prog="mouse_remap",
        description="Logitech MX Master などのボタン割り当てツール（Logi Options+ の代わり）",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, default=default_config_path(), help="設定ファイルの場所")
    parser.add_argument("-v", "--verbose", action="store_true", help="詳しいログを出す")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="常駐して割り当てを有効にする（既定）")
    sub.add_parser("list", help="接続中のマウスと、割り当てできるボタンを表示する")
    sub.add_parser("monitor", help="押したボタンの名前を表示する（設定を作るとき用）")
    sub.add_parser("gui", help="設定画面を開く")
    sub.add_parser("start", help="常駐をバックグラウンドで開始する")
    sub.add_parser("stop", help="常駐を終了する（横取りしたボタンは元に戻る）")
    sub.add_parser("restart", help="常駐を起動し直す（更新したあとや、別の場所の mouse-remap から切り替えるとき）")
    p = sub.add_parser("autostart", help="ログイン時の自動起動を設定する")
    p.add_argument("state", nargs="?", choices=["on", "off", "status"], default="status")
    p = sub.add_parser("config", help="設定ファイルの場所を表示する（なければ作る）")
    p.add_argument("--open", action="store_true", help="エディターで開く")
    sub.add_parser("check", help="設定ファイルの書き方を確認する")
    p = sub.add_parser("export", help="設定ファイルを書き出す（バックアップや別の PC への移行用）")
    p.add_argument("dest", type=Path, nargs="?", help="書き出し先のファイルかフォルダー（省略すると今のフォルダー）")
    p = sub.add_parser("import", help="書き出した設定ファイルを読み込む（いまの設定は .bak に残る）")
    p.add_argument("src", type=Path, help="読み込むファイル")
    p = sub.add_parser("probe", help="エレコムのマウスから Windows に何が届くか調べる（Fn ボタンの調査用）")
    p.add_argument("--seconds", type=float, default=30, help="調べる時間（秒）")
    args = parser.parse_args(argv)
    command = args.command or "run"

    setup_logging(args.verbose, to_file=command == "run")
    handlers = {
        "run": cmd_run,
        "list": cmd_list,
        "monitor": cmd_monitor,
        "gui": cmd_gui,
        "start": cmd_start,
        "stop": cmd_stop,
        "restart": cmd_restart,
        "autostart": cmd_autostart,
        "config": cmd_config,
        "check": cmd_check,
        "export": cmd_export,
        "import": cmd_import,
        "probe": cmd_probe,
    }
    try:
        return handlers[command](args)
    except ImportError as e:
        log.error("必要なライブラリがありません: %s\n  pip install -r requirements.txt を実行してください。", e)
        return 3
    except Exception:
        if command != "run":
            raise
        # 常駐は画面がないので、黙って止まらないよう必ずログに残す
        log.exception("常駐が思わぬエラーで止まりました（このログを送ってもらえれば直します）")
        return 4
    finally:
        stop_logging()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
