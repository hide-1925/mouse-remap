# mouse-remap

Logi Options+ が使えないときのための、Logitech（ロジクール）マウスのボタン割り当てツールです。
MX Master 3 / 3S / 4 で、Options+ の主な機能（ボタンの割り当て、ジェスチャー、サムホイール、
SmartShift、ポインター速度、アプリごとの割り当て、キー操作の登録、マクロ）を代わりに設定します。

- **インターネット接続もログインも不要**です（Options+ が「読み込み中」のまま止まる原因になりやすい通信を一切しません）
- Logi Bolt レシーバー / Unifying レシーバー / Bluetooth 接続のどれでも使えます
- Windows と Mac に対応しています（Linux でもおおむね動きます）

> ⚠ 会社の PC で使う前に、社内ルールで許可されているか情報システム部門に確認してください。
> このツールはマウスに設定を書き込み、キー操作を送るだけで、通信やシステム設定の変更はしません。

## できること / できないこと

| 機能 | 対応 |
| --- | --- |
| ボタンの割り当て（戻る・進む・ミドル・ジェスチャー・モードシフトなど） | ○ |
| ジェスチャーボタン（押しながら上下左右に動かす） | ○ |
| サムホイールの割り当て（タブ切り替え・音量など）、向きの反転 | ○ |
| SmartShift（ラチェット/フリースピンの自動切り替え、感度） | ○ |
| スクロール方向の反転、なめらかスクロール | ○ |
| ポインターの速さ（DPI） | ○ |
| キー操作の登録（割り当てたいキーを押して登録） | ○ |
| マクロ（複数の操作を順番に実行。キー操作の記録、待ち時間、文字入力など） | ○ |
| アプリごとの設定（Excel だけ戻る/進むを元に戻す/やり直しに、など） | ○ |
| マウスごとの設定（MX Master 3 と 4 で別の割り当て） | ○ |
| Logi Flow、Actions Ring、ハプティックの振動、ファームウェア更新、ペアリング | × |

## 準備：Options+ を止める

Options+ が裏で動いていると、ボタンの設定を取り合って正しく動きません。
Options+ を終了するか、アンインストールしてください（起動時に Options+ が動いているとログに警告が出ます）。

## インストール（Windows）

### A. Python を使う方法（おすすめ）

1. Python 3.9 以上が入っていなければ、[python.org](https://www.python.org/downloads/) からインストールします
   （社内のソフトウェア配布ツールで入れられる場合はそちらを使ってください）。
2. このフォルダーの **`windows_setup.bat`** をダブルクリックします。
   必要なライブラリ（hidapi、pynput）が入り、設定画面が開きます。
3. 設定画面の **「常駐を開始」** を押すと割り当てが有効になります。
   初めて押したときに「自動で常駐を開始しますか？」と聞かれるので、**「はい」** を選ぶと、
   次からは Windows にサインインしただけで動きます（Windows の「スタートアップ アプリ」に `mouse-remap` として登録されます）。
   あとから変えるときは、**「サインイン時に自動で開始（スタートアップ）」** のチェックを使います。

常駐プログラムは、設定画面を閉じても裏で動き続けます。

2 回目以降は **`mouse_remap_settings.pyw`** をダブルクリックすると設定画面が開きます。

### B. exe を使う方法（Python が入れられない場合）

GitHub の Actions タブ → 最新の `test-and-build` → Artifacts の **mouse-remap-windows** をダウンロードします。

- `mouse-remap-gui.exe` … ダブルクリックで設定画面（「常駐を開始」で割り当てが有効に）
- `mouse-remap.exe` … コマンド版（`mouse-remap.exe list` など）

署名のない exe なので、会社のセキュリティソフトに止められることがあります。その場合は A の方法を使ってください。

## インストール（Mac）

1. `mac_setup.command` をダブルクリックします（ライブラリが入り、設定画面が開きます）。
   Python を使わない場合は、GitHub の Actions の Artifacts から **mouse-remap-macos**（`mouse-remap-app.zip`）を
   ダウンロードして展開します。署名のないアプリなので、初回は右クリック →「開く」で起動してください。
2. 初回はキー操作を送るための許可が必要です。
   **システム設定 → プライバシーとセキュリティ** の **「アクセシビリティ」** と **「入力監視」** で、
   使っているターミナル（または Python）を許可してください。

## 使い方

### 設定画面

`mouse_remap_settings.pyw`（Mac は `python3 -m mouse_remap gui`）で開きます。

- 各ボタンの動作を一覧から選ぶか、**「キー登録…」** を押して割り当てたいキーの組み合わせを実際に押します
  （`ctrl+shift+t` のように直接入力もできます）
- 「保存して反映」を押すと、動いている常駐プログラムが数秒以内に新しい設定を読み込みます
- 上部に接続中のマウスとバッテリー残量が表示されます
- 新しいバージョンに入れ替えたあとは、**「常駐を再起動」** を押します。
  前のバージョンや別のフォルダーの mouse-remap が動いたままのときは、上部に ⚠ でお知らせします
  （自動起動の登録も、設定画面を開いたフォルダーのものに自動で切り替わります）
- 「設定するアプリ」で、すべてのアプリ共通の割り当てと、アプリごとの割り当てを切り替えます（次の節）

### アプリごとの設定

Options+ の「アプリ固有の設定」と同じように、使っているアプリによって割り当てを変えられます。

1. 設定画面の **「アプリを追加…」** を押します。**直前に使っていたアプリが自動で入ります**
   - 違うアプリにしたいときは、この画面を開いたまま、そのアプリのウィンドウを一度クリックします。
     クリックしたアプリが自動で読み込まれるので、設定画面に戻って「追加」を押します
   - 一覧には、実際に前面で使ったアプリだけが出ます。開いているだけのアプリも出したいときは
     「バックグラウンドのアプリも一覧に出す」にチェックを入れます
2. そのアプリで変えたいボタンだけ動作を選びます
3. **「↩ 共通の設定を使う」のままのボタン（ジェスチャーは方向ごと）には、「すべてのアプリ（共通）」の割り当てが使われます**
4. 「保存して反映」を押します。前面のアプリが切り替わると、割り当ても自動で切り替わります

- アプリごとに変えられるのはボタン（ジェスチャーを含む）とサムホイールです。
  スクロールホイール（SmartShift・反転）、DPI、ジェスチャーの感度はマウス本体の設定なので、全アプリ共通です
- アプリの名前は、Windows では実行ファイル名（例: `EXCEL.EXE`、`chrome.exe`、`ms-teams.exe`）、
  Mac ではアプリ名（例: `Microsoft Excel`、`Google Chrome`）です。大文字・小文字と末尾の `.exe` は区別しません
- 「このアプリの設定を削除」で、そのアプリも共通の割り当てに戻ります

### キー操作の登録

各ボタンの横の **「キー登録…」** を押すと、登録画面が開きます。割り当てたいキー（例: Ctrl + Shift + T）を押すと、そのまま登録されます。

- Ctrl や Shift だけを押して離すと、そのキーだけを登録できます
- Win + D や Alt + Tab のように、押すと OS が先に反応して記録できないキーは、下の「手で指定」のチェックとキーの一覧で指定します
- Mac の Command は `cmd`、Option は `alt` として登録されます

### マクロ

**「マクロ」タブ**で、複数の操作を順番に実行するマクロを作れます（Keychron Launcher のマクロ画面を参考にしています）。

1. 「新規」でマクロを作り、名前を付けます
2. **「● 記録開始」** を押してからキーを押すと、押した順に手順として記録されます。終わったら「■ 記録終了」を押します
   - 記録するときの待ち時間は「入れない」「押したとおり（押した間隔をそのまま記録）」「一定（指定したミリ秒）」から選べます
3. 右のボタンで手順を追加・修正します
   - 「キーを追加…」「文字入力を追加…」「待ち時間を追加…」「ほかの動作を追加…」（プリセット、マウス操作、コマンドの実行など）
   - 選んだ手順の後ろに追加されます。ダブルクリックで編集、「↑ 上へ」「↓ 下へ」で並べ替えができます
4. 「ボタンの割り当て」タブで、ボタンの動作に **`macro:名前`** を選び、「保存して反映」を押します

- マクロはボタンを押したときに最後まで 1 回実行されます（押しっぱなしにはなりません）。何度も押すと、押した回数だけ順番に実行されます
- 手順と手順の間には、取りこぼしを防ぐため 20 ミリ秒の間隔が自動で入ります。うまく動かないときは待ち時間を足してください
- 「書き出し…」「読み込み…」で、マクロをファイルに保存して別の PC に持っていけます
- マクロの名前を変えると、そのマクロを使っているボタンの割り当ても自動で書き換わります

### 設定の書き出し・読み込み（バックアップ・別の PC への移行）

設定画面の左下の **「設定を書き出す…」** で、いまの設定（ボタンの割り当て、アプリごとの設定、マクロをすべて含む）を 1 つのファイル（`mouse-remap-config-日付.toml`）に保存できます。

- 別の PC やセキュリティソフトの入れ直し後は、**「設定を読み込む…」** でそのファイルを選ぶと、設定が置き換わります
- 読み込む前にファイルの中身を確認し、誤りがあれば何も変更しません
- 置き換える前の設定は、設定ファイルと同じ場所の `config.bak` に残ります（元に戻すときは、これを読み込みます）
- 画面で保存していない変更も、書き出すファイルには含まれます。読み込むと、画面で保存していない変更は消えます

コマンドでも同じことができます。

```
python -m mouse_remap export                  # 今のフォルダーに mouse-remap-config-日付.toml を作る
python -m mouse_remap export D:\backup\mouse.toml
python -m mouse_remap import D:\backup\mouse.toml
```

### 設定ファイル

設定画面の代わりに、設定ファイルを直接編集することもできます（保存すると自動で反映されます）。

- Windows: `%APPDATA%\mouse-remap\config.toml`
- Mac: `~/Library/Application Support/mouse-remap/config.toml`

```toml
[general]
gesture_threshold = 50   # ジェスチャーと判定するまでの移動量

[buttons]
back = "copy"            # 戻るボタン → コピー
forward = "paste"        # 進むボタン → 貼り付け
middle = "native"        # ホイール押し込み → そのまま
shift = "native"         # ホイール後ろのボタン → そのまま

[buttons.gesture]        # ジェスチャーボタン
click = "task_view"      # 押して離す
up = "task_view"         # 押しながら上へ
down = "show_desktop"    # 押しながら下へ
left = "desktop_left"
right = "desktop_right"

[thumbwheel]
mode = "actions"         # native = 横スクロール（標準） / actions = 下の動作
up = "prev_tab"
down = "next_tab"

[smartshift]
mode = "smartshift"      # keep / smartshift / ratchet / freespin
sensitivity = 12         # 1〜50

[pointer]
dpi = 1600               # 0 = 変更しない

# アプリごとの設定。書かなかったボタン・方向には上の共通の設定が使われる
[app."EXCEL.EXE".buttons]
back = "undo"            # Excel では戻る → 元に戻す
forward = "redo"         # 進む → やり直し（middle や shift は共通のまま）

[app."EXCEL.EXE".buttons.gesture]
left = "prev_tab"        # 押しながら左だけ変える（click/up/down/right は共通のまま）

[app."chrome.exe".thumbwheel]
mode = "actions"         # Chrome ではサムホイールでタブ切り替え
up = "prev_tab"
down = "next_tab"

# マクロ（複数の操作を順番に実行）。ボタンには "macro:名前" で割り当てる
[macros]
"コピーして隣へ貼り付け" = ["ctrl+c", "wait:100", "alt+tab", "wait:300", "ctrl+v"]
"署名" = ["text:お疲れさまです。", "enter", "text:よろしくお願いいたします。"]

[app."OUTLOOK.EXE".buttons]
forward = "macro:署名"

# マウスごとの上書き（名前の一部で指定）
[device."MX Master 4".buttons]
back = "undo"
```

ジェスチャーの方向は `click` / `up` / `down` / `left` / `right` の 5 つです。
戻る・進むボタンなどでも、マウスが対応していれば同じ書き方でジェスチャーを使えます。

設定は「共通 → `[device."マウス名"]` → `[app."アプリ名"]`」の順に重ねて使われます。
アプリ名に `.` が入るときは `[app."EXCEL.EXE"]` のように `"` で囲んでください。
アプリの設定で `native` と書くと、共通の設定に関係なく、そのアプリではマウス本来の動作になります。
特定のマウスだけのアプリ設定は `[device."MX Master 4".app."EXCEL.EXE".buttons]` のように書けます
（設定画面では編集できませんが、保存しても消えません）。

### ボタンの名前

| 名前 | ボタン |
| --- | --- |
| `gesture` | ジェスチャーボタン（親指の付け根） |
| `back` / `forward` | 戻る / 進むボタン（親指） |
| `middle` | ホイールの押し込み |
| `shift` | モードシフトボタン（ホイールの後ろ。標準ではラチェット切り替え） |
| `haptic` | MX Master 4 のハプティック センス パネル（下記の `monitor` で確認してください） |
| `0x01A0` など | 番号でも指定できます |

MX Master 4 など、ボタンの名前がわからないときは次のコマンドで確かめられます。

```bash
python -m mouse_remap list
```

```bash
python -m mouse_remap monitor
```

`list` は接続中のマウスと割り当てできるボタンの一覧を表示し、`monitor` は押したボタンの名前を表示します
（`monitor` は常駐を止めてから使ってください）。Windows では `windows_list_buttons.bat` でも `list` を実行できます。

### 動作の書き方

| 書き方 | 意味 |
| --- | --- |
| `native` | 変更しない（マウス本来の動作） |
| `none` | 何もしない（ボタンを無効化） |
| `ctrl+c`、`win+shift+s`、`alt+f4` | キーの組み合わせ（`win` と `cmd` は同じキー） |
| `mouse:middle` | マウスボタン（`left` `right` `middle` `back` `forward` `double`） |
| `scroll:left`、`scroll:up:3` | スクロール（方向と量） |
| `zoom:in` / `zoom:out` | Ctrl（Mac は Cmd）＋ホイールで拡大・縮小 |
| `run:notepad.exe` | コマンドを実行 |
| `text:お疲れさまです` | 文字列を入力 |
| `macro:名前` | `[macros]` に書いたマクロを実行 |
| `wait:200` | 200 ミリ秒待つ（マクロの手順の中だけで使えます） |

キーの組み合わせとマウスボタンは、ボタンを押している間だけ押しっぱなしになります（ドラッグにも使えます）。
マクロの手順には、`native` と `macro:` 以外の書き方をすべて使えます（マクロの中で別のマクロは呼べません）。

**プリセット**（Windows と Mac で自動的に適切なショートカットに変わります）:

| プリセット | Windows | Mac |
| --- | --- | --- |
| `task_view` | Win+Tab | Mission Control (Ctrl+↑) |
| `show_desktop` | Win+D | F11 |
| `desktop_left` / `desktop_right` | Ctrl+Win+←/→ | Ctrl+←/→ |
| `app_switch` | Alt+Tab | Cmd+Tab |
| `app_expose` | Win+Tab | Ctrl+↓ |
| `search` | Win+S | Cmd+Space |
| `copy` `paste` `cut` `undo` `redo` `select_all` `save` `find` | Ctrl+… | Cmd+… |
| `browser_back` / `browser_forward` | Alt+←/→ | Cmd+[ / ] |
| `refresh` | F5 | Cmd+R |
| `new_tab` `close_tab` `reopen_tab` `next_tab` `prev_tab` | Ctrl+T / W / Shift+T / Tab / Shift+Tab | Cmd+T / W / Shift+T, Ctrl+Tab / Shift+Tab |
| `zoom_in` `zoom_out` `zoom_reset` | Ctrl+ホイール, Ctrl+0 | Cmd+ホイール, Cmd+0 |
| `screenshot` | Win+Shift+S | Cmd+Shift+4 |
| `lock` | Win+L | Ctrl+Cmd+Q |
| `emoji` | Win+. | Ctrl+Cmd+Space |
| `volume_up` `volume_down` `mute` `play_pause` `next_track` `prev_track` | メディアキー | メディアキー |
| `left_click` `right_click` `middle_click` `double_click` `back_button` `forward_button` | マウスボタン | マウスボタン |
| `scroll_left` `scroll_right` `scroll_up` `scroll_down` | スクロール | スクロール |

### コマンド一覧

| コマンド | 内容 |
| --- | --- |
| `python -m mouse_remap gui` | 設定画面を開く |
| `python -m mouse_remap start` / `stop` | 常駐を開始 / 終了 |
| `python -m mouse_remap restart` | 常駐を起動し直す（更新したあと） |
| `python -m mouse_remap run` | 常駐（このウィンドウで動かす。Ctrl+C で終了） |
| `python -m mouse_remap autostart on` / `off` | ログイン時の自動起動（Windows ではスタートアップ） |
| `python -m mouse_remap list` | マウスとボタンの一覧 |
| `python -m mouse_remap monitor` | 押したボタンの名前を表示 |
| `python -m mouse_remap check` | 設定ファイルの書き方を確認 |
| `python -m mouse_remap config --open` | 設定ファイルをエディターで開く |
| `python -m mouse_remap export [ファイルかフォルダー]` | 設定を書き出す（バックアップ・移行用） |
| `python -m mouse_remap import <ファイル>` | 書き出した設定を読み込む（前の設定は `config.bak` に残る） |

`--config <ファイル>` で別の設定ファイルを、`-v` で詳しいログを使えます（例: `python -m mouse_remap -v run`）。

## 困ったとき

- **ボタンが効かなくなった**：常駐を止めると、横取りしていたボタンは自動で元に戻ります。
  常駐が強制終了した場合などで戻らないときは、マウスの電源を一度切って入れ直してください。
- **何も起きない**：`python -m mouse_remap list` でマウスが見えるか確認してください。
  マウスがスリープしていると見えないので、動かしてから実行します。
- **たまに効かない・遅れる**：まず設定画面の上部に ⚠ が出ていないか見てください。前のバージョンが動いたままなら「常駐を再起動」で直ります。
  マウスがスリープから起きた直後は、設定を書き込み直すまでの一瞬だけ標準の動作になります。
  ジェスチャーボタンの「クリック」は、動かしたかどうかを見てから決めるので、指を離したときに動きます。
  押してから動作するまでに 50 ミリ秒以上かかったときは、ログに「◯◯ を押してから動作するまで △△ ms かかりました（その間の処理: …）」と
  原因と一緒に残ります。困ったときはこの行を見てください。
- **Logi Options+ と一緒に動かさない**：Options+ が動いていると、同じボタンの設定を取り合って効いたり効かなかったりします。
  ログの最初に「Logi Options+ が動いています」と出ていたら、タスクマネージャーで `logioptionsplus` で始まるものを終了してください。
- **スリープ復帰後に効かない**：復帰を検知して自動で設定し直します。PC のスリープからの復帰では、数秒かかることがあります
  （通知が届かなかった場合でも、30 秒以内に気づいて設定し直します）。
- **自動で起動しない（Windows）**：タスクマネージャーの「スタートアップ アプリ」や「設定 → アプリ → スタートアップ」で
  `mouse-remap` がオフになっていないか確認してください。設定画面のチェックを入れ直すとオンに戻ります。
- **一部のアプリでだけ効かない（Windows）**：管理者権限で動いているアプリには、通常の権限のプログラムからキー操作を送れません（Windows の仕様）。
- **アプリごとの設定に切り替わらない**：ログ（下記）に「◯◯ 用の割り当てに切り替えました」と出るか確認してください。
  出ない場合は、設定画面の「アプリを追加…」でそのアプリをクリックしたときに読み込まれる名前と、設定したアプリ名が同じか確認してください。
  なお、アプリを切り替えてから 0.3 秒ほどの間は、ボタンによっては前のアプリの動作になることがあります。
- **ログ**：`%APPDATA%\mouse-remap\mouse-remap.log`（Mac は `~/Library/Application Support/mouse-remap/mouse-remap.log`）

## 仕組み

Logitech のマウスは、HID++ という通信方式でボタンの動きを変えられます。Options+ も同じ方式を使っています。

1. 割り当てを変えたいボタンを「横取り（divert）」に設定すると、そのボタンは通常のクリックを送らなくなり、
   代わりに「押された / 離された」という通知を送ってくるようになります
2. ジェスチャーボタンは、押している間のマウスの動きも通知として受け取り、方向を判定します
3. 通知を受け取ったら、設定に書かれたキー操作やマウス操作を OS に送ります
4. 前面のアプリを 0.3 秒ごとに確認し、アプリごとの設定があれば、横取りするボタンを付け替えます
   （戻る・進む・ホイール押し込み・モードシフトは、どれかのアプリで割り当てていれば横取りしたままにし、
   `native` のアプリではマウス本来の動作を代わりに送ります。アプリを切り替えるたびにマウスへ書き込まないので、切り替え直後でもすぐ効きます）

横取りの設定はマウスの電源を切るか、このツールが終了すると元に戻ります（マウス本体に恒久的な変更は残しません）。
SmartShift、スクロール方向、DPI はマウス本体の設定を変更するので、元に戻すときは設定画面で戻してください。

## 開発

```bash
python -m pip install -r requirements.txt
```

```bash
python -m unittest discover -s tests -t .
```

テストは実機の代わりに偽のマウス（`tests/fakes.py`）を使います。
GitHub Actions で Windows / Mac / Linux のテストと、Windows・Mac 向けの実行ファイルの作成を行います。
