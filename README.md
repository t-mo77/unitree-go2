# 声で指示 → LTL → 監督制御 → Go2

声で話すと、LLM（Claude か Codex）が指示を LTL の式に翻訳し、監督制御が安全な動作の列を計算して、Unitree Go2 を動かします。仕組みは [docs/overview.md](docs/overview.md)、設計は [docs/design.md](docs/design.md) にあります。

## 目次

- [Linux PCで直接動かす（Dockerなし）](#linux-pcで直接動かすdockerなし)
- [1. 準備（Mac）](#1-準備mac)
- [2. 偽の Go2 で動かす](#2-偽の-go2-で動かす)
- [3. Gazebo で動かす](#3-gazebo-で動かす)
- [4. 実機の Go2 で動かす（有線・Linux の PC）](#4-実機の-go2-で動かす有線linux-の-pc)
- [5. テスト](#5-テスト)
- [6. 見守り（倒れた人に気づいて家族に知らせる）](#6-見守り倒れた人に気づいて家族に知らせる)
- [詳しい説明](#詳しい説明)

## Linux PCで直接動かす（Dockerなし）

Ubuntu 22.04・ROS 2 Humbleと `~/unitree_ros2/cyclonedds_ws/install` があるPCでは、
Dockerを使わずに起動できます。アプリのPython依存は専用の `.venv` に入れます。
このPCでは既存のROS 2・Unitreeメッセージ・Graphviz・Codex CLIを使います。

```bash
cd ~/student_ws/unitree-go2
bash scripts/setup_local.sh                   # 初回。準備済みなら不要
# env.txtがなければ env.txt.example から作り、LLM_BACKEND=codex / GO2_IFACE=enp3s0 を設定
bash scripts/run_local.sh fake                # 偽Go2とWeb画面。Ctrl+Cで両方終了
```

ページは <http://localhost:8810>。偽Go2はlocalhost・ROSドメイン73で動き、
実機のドメイン0とは分離します。CodexはこのPCのログインを利用します。
モデルは既存の `../.models/whisper` があれば再利用します。
文字起こしは既定でCPUを使うため、CUDA 12の追加導入は不要です。

実機に切り替えるときは偽Go2をCtrl+Cで終了してから、有線LANを接続し、
リモコンを持った人がそばにいる状態で、次の順に確認します。

```bash
bash scripts/run_local.sh check               # 実機の接続確認。動作指令は送らない
bash scripts/run_local.sh sensors             # LiDAR確認。Ctrl+Cで終了
bash scripts/run_local.sh robot               # 実機のWeb操作
```

実機の準備は [docs/real_robot.md](docs/real_robot.md) の姿勢・LiDARの確認にも従います。
Linux直接実行の実機モードは、移動可否をGo2本体の障害物回避サービスに任せます。
PCはLiDAR点群から移動を禁止しません。画面の「Go2判断」は、PCが障害物なしと判断した意味ではありません。
起動時に本体の回避機能がONであることを確認し、API操作モードへ切り替えます。
アプリの実行中はAPI操作モードを使い、終了時に解除します。
移動は `/api/obstacles_avoid/request` へ送り、姿勢変更は従来のSport APIを使います。
本体回避機能が無効・未対応・無応答なら起動を中止し、通常Moveへは切り替えません。
`sensors` は診断専用でPC判定を表示するため、実機操作モードの停止条件とは異なります。
通信断・明示的停止・処理異常・動作完了/タイムアウトの管理はPC側にも残します。
既存の有線IPv4が `192.168.123.x/24` なら、`.99` に変更する必要はありません。
テストは `bash scripts/run_local.sh test`。

### UWB リモコン追尾

UWB リモコンの測距と方位から、このプログラムが Go2 の移動を制御します。
通常の実機モード（`robot`）を終了し、Unitree アプリかリモコンで標準追尾を解除してから起動します。

```bash
bash scripts/run_local.sh follow
```

Go2 本体の障害物回避をオンにし、ペアリング済みの UWB 追従用リモコンを身につけます。
周囲を空け、<http://localhost:8810> で地図上のリモコン位置を確かめてから「追尾開始」を押します。
伏せ・おすわりなら立ち上がってから追尾を始めます。
「止まる」は、追尾を止め（StopMove）、止まったことを確かめてから伏せます。非常停止ではありません。
Go2 の速度データで停止を確認します。
位置地図の「歩行状態」には Go2 が返す状態名とコードが出ます。追尾を終了し、Go2 を立たせて静止したら、上部の「歩行モード変更」で ClassicWalk を有効・解除できます。follow の初期設定は ClassicWalk です。切り替えが確認できた設定を、今回の起動中の追尾に使います。
止まらない場合や接続が切れた場合は純正リモコンで非常停止してください。
サーバー終了時やブラウザとの接続が切れたときにも停止指令を送ります。
既定では、Go2 はリモコンを持った人の横 1 m・少し前（0.4 m、`FOLLOW_LEAD` で 0〜1 m）に並び、人の速さに合わせて歩きます。人の進む向きはリモコンの動きから推定し、
高齢者の歩く速さ（0.2〜0.8 m/s ほど）に合わせています。
UWB の位置は人が止まっていても揺れるので、位置は直近 1.5 秒の中央値にし、人が歩いている
（0.15 m/s 以上で 1 秒続く）ときだけ向きを少しずつ更新します。引き返したとき（120° 以上）は一気に向きを変え、近い側に並び直します。
人が止まっている間は、位置が 0.4 m 以上動かない限り、並ぶ位置を動かしません。
人が歩き出すまでは、追尾を始めたときの Go2 から人へ向かう向きを仮に使います。
横に並ぶとき・回り込むときの Go2 は、前進 0.6 m/s・横歩き 0.2 m/s・旋回 0.6 rad/s まで、加速は 0.4 m/s² までと穏やかに動き、人に 0.7 m より近づく向きには動きません。
離れているときは向きを変えて回り込み、横に着いたら人と同じ向きで、速さを合わせて前・横に歩きます。
人が止まって Go2 が横に着くと、Go2 は人の方を向いて待ちます。画面の前のカメラの映像で人を確認できます。
人が歩き出すと、また並んで歩きます。
並ぶ側は、左右のうち Go2 に近いほうです（人のまわりを回り込まないため）。一度決めた側は、反対側が 0.5 m 以上近くなるまで変えません。
`FOLLOW_SIDE` で位置を選べます（`auto`：近い側・既定、`left`：左横、`right`：右横、`behind`：後ろからついていく）。
例：`FOLLOW_SIDE=right bash scripts/run_local.sh follow`（実機の compose では env.txt に書きます）。
進む方向が見つからないまま 1.5 周回ると、追尾を中止して止まります（0.3 m 動くか目標に近づけば数え直します）。
地図の緑の × が、並ぼうとしている位置です。
位置地図の「追尾設定」は、追尾を止めてから適用します。追尾する位置、前進・横歩き・旋回の上限、停止と再開の距離、並走する位置、UWB のならし方などを調整できます。
「旋回しながら前進できる方位差」は目標への接近時、「斜め歩きの角度の上限」は並走中に前進と横歩きを同時にするときの設定です。並走の「方向転換を確認する時間」は、歩き出しを確認する時間とは別で、歩行中に一定角度以上変わった向きが続いたときに反映します（既定は 0 秒）。

声でも操作できます。ボタンを押さなくても、話すだけで反応します。画面右上のマイクのボタンで聞き取りのオン・オフを切り替えます。
ブラウザは、音の大きさで話し始めと終わりを見つけ、その区間（最長 5 秒、0.8 秒黙ると区切り）だけをサーバーへ送ります。
ブラウザの決まりで、ページを開いたあと一度クリックするまでは聞き取りが始まりません。
書き起こしは音声アプリと同じ faster-whisper（`WHISPER_MODEL`、既定 small）で、起動時に裏で読み込みます。

- 「止まって」「待て」「ストップ」「おすわり」「休憩」「おしまい」など：追尾を止め、止まったことを確かめてから座ります（後ろを空けてください）。
- 「動いて」「こっち来て」「おいで」「ついてきて」「歩こう」「行くよ」「出発」など：座っていれば立ち上がり、伏せていれば立って、追尾を始めます。
- 両方の言葉があれば止めます。20 文字より長い文は指示とみなしません。
追尾用リモコンの準備は [Unitree の取扱説明書](https://marketing.unitree.com/article/en/Go2/Companion_Remote_Control.html) を参照してください。
位置図は追尾開始前から表示されます。意図したリモコンだけを少し動かし、青い点と距離・方向が
対応するか目視で確認できます。青い点は Go2 の UWB 測距と方位から求めた推定位置です。
UWB チャンネルはリモコンの個体識別子ではありません。

`FOLLOW_SIDE=behind` では、Go2 はリモコンの方を向き、約 1 m 手前で止まります。前進は最大 0.4 m/s です。
PC が UWB の距離と方位から移動指令を計算し、実機では Go2 本体の回避サービスに送ります。
PC が受け取る LiDAR 点群は専用パネルで 3D 表示で確認できます。ドラッグで視点を回せ、「斜め上から・真上から・横から」と表示半径を切り替えられます。
位置地図と 3D パネルの赤いマスは、判定高さに点が入った 5 cm 四方の障害物マスです。`/utlidar/cloud` と Go2 の位置・向きから地図に重ね、近傍のマスは最後に見えてから最大 1 秒間保持します。位置・向きが届かないときは最新の点群からマスを作ります。
点の色は高さ（Go2 の胴の中心を 0 m とする）で、障害物とみなす高さ（既定 -0.25〜0.40 m）より上の点は薄く表示します。表示は 1.5 m の高さまでです。
「障害物設定」では、追尾停止中に LiDAR の取り付け補正、高さの上下限、機体中心からの追加除外半径を調整できます。補正と除外は表示と PC 側の判定に反映されます。
実機の PC 回避は、初期値を保存していないときは OFF です。ON にすると、画面に描く同じ障害物マスを使って左右の空きを調べ、通れる方向へ回り込みます。直接の進路が空いたら追尾目標へ向かいます。通れる方向が見つからないときや点群が途切れたときは、停止して待ちます。実機の Go2 本体の回避は常に有効です。
実機の Go2 用 LiDAR 設定では、パネルの点群からこの機体で採取した左前の反射範囲を除きます。
本体の回避サービスが無効か応答しない場合は起動を中止します。
追尾動作中に UWB の測位が一時的に途切れた場合は、最後に測れた位置を使って低速（移動は最大 0.20 m/s）で追尾を続けます。最後の正常な測位から 1 秒を超えたら停止して待ち、測位が戻ったら追尾を再開します。追尾の開始には正常な測位が必要です。**この追尾は実機未検証です。**

「追尾設定」と「障害物設定」の **適用** は今回の起動中だけの変更です。**初期値として保存** を押すと、その設定を適用し、次回の起動や **初期値に戻す** でも使います。保存した追尾設定は `FOLLOW_SIDE`・`FOLLOW_LEAD` より優先されます。
保存先はリポジトリ内の `.follow-settings/real.json`・`.follow-settings/gazebo.json`・`.follow-settings/fake.json` です。同じ環境でも場所や機体ごとに分けたければ、`env.txt` に `FOLLOW_SETTINGS_PROFILE=lab` などと設定すると、たとえば実機では `real-lab.json` を使います。

追尾の最大速度は位置地図の「追尾設定」で指定します。実機では本体の歩行モードと障害物回避によって実際の速度が変わります。位置地図には Go2 の実測速度と、並走中は目標位置との差も表示します。

#### 倒れの確かめ（追尾中に倒れたら声をかけ、返事が無ければ家族に連絡）

人の横に並んで追尾しているとき（`FOLLOW_SIDE` が auto・left・right）に、人が立ち止まって Go2 が人の方を向くと、
3 秒後に前のカメラで写真を撮り、AI に「倒れていそうか」を聞きます（止まっている間は 20 秒ごとに撮り直します）。

1. 倒れていそうなら、Go2 が「大丈夫ですか？ 聞こえたら、返事をしてください。」と声を出し、15 秒返事を聞きます。
2. 返事（ページのマイクで聞き取った文）を AI が判断します。
   - 「大丈夫」なら連絡しません。
   - 助けが要る返事、または「助けて」「救急車」「動けない」などは、すぐに家族へ連絡します。
   - 返事が無いときは、もう 1 枚撮り、まだ倒れていそうなら連絡します。
3. 連絡したら「ご家族に連絡しました。」と声を出します。**連絡は今はモックです**（ログに「ここで家族にメールを送ります（モック）」と出るだけ）。

- 返事を待つ 15 秒の間は、声の「止まって」「待って」を追尾を止める合図として受け付けません（倒れた人の「待って、助けて」で見守りが消えないように）。止めるときは画面のボタンを使います。
- 返事は、画面右上のマイクがオンのときだけ聞き取ります。オフなら「返事なし」として撮り直しに進みます。画面の欄から文で返事を入れて試すこともできます。
- 声は、実機では Go2 のスピーカーと、このページを開いている機器の両方から出します。Go2 本体で音が途切れる場合は、追尾画面を開いた PC のスピーカーを使えます。「この機器で声かけを試す」を押すと、追尾を開始する前に同じ音声を確認できます。PC だけで鳴らす場合は `env.txt` に `FALL_VOICE=page` を設定します。シミュレーションの既定はページの機器です。
- 写真と、返事を書き起こした文が OpenRouter（とその先の AI の会社）に送られます。録音そのものは送らず、残しません。
- 偽の Go2 では、カメラが描いた絵（倒れている人・立っている人・誰もいない部屋）と `watch_samples/` の写真を返し、欄の中で選べます。Gazebo と実機では偽の AI（`WATCH_VISION=fake`）は使えません。

設定（`env.txt`。AI の設定 `WATCH_VISION`・`VISION_MODEL`・`OPENROUTER_API_KEY` は家の中の見守りと共用）：

| 名前 | 既定 | 意味 |
|---|---|---|
| `FALL_CHECK` | `1` | `0` で倒れの確かめを切る |
| `FALL_SETTLE_S` | `3` | 止まって人の方を向いてから撮るまで [秒] |
| `FALL_RECHECK_S` | `20` | 止まっている間に撮り直す間隔 [秒] |
| `FALL_SUSPECT` | `0.4` | 声をかける、倒れている見込みの下限 |
| `FALL_MIN_CONFIDENCE` | `0.6` | 返事が無いとき、撮り直して連絡する見込みの下限 |
| `FALL_REPLY_S` | `15` | 返事を待つ [秒] |
| `FALL_VOICE` | 実機 `go2,page`・シミュレーション `page` | 声を出す先 |
| `FALL_GO2_TRANSPORT` | `dds` | Go2 本体に声を送る方式。直接配信は `webrtc` |

Go2 へ WebRTC で声を直接流す場合は、Linux PC の `.venv` に
`unitree-webrtc-connect==2.3.0` とその依存ライブラリを入れます（Linux の PortAudio 開発パッケージも必要です）。
`env.txt` に `FALL_GO2_TRANSPORT=webrtc` と機体固有の `UNITREE_AES_128_KEY` を設定してから follow を起動します。
有線の既定接続先は `192.168.123.161` です。違う場合は `FALL_GO2_IP` を指定します。
追尾画面でも声を出す場合は `FALL_VOICE=go2,page` を使います。
接続直後に9秒の無音を送り、接続中は同じ音声トラックを使います。
`bash scripts/run_local.sh say-check` も同じ設定を読み、追尾を開始せずに Go2 本体の声かけを確認できます。
[WebRTC ドライバーの設定とキー取得](https://github.com/legion1581/unitree_webrtc_connect#aes-128-key-data23-g1--151--go2--1115--all-r1)

班の PC（実機）で確かめる順番：

```bash
bash scripts/run_local.sh say-check      # 1. Go2 のスピーカーから「大丈夫ですか？…」が聞こえるか（返事の code がすべて 0 か）
bash scripts/run_local.sh watch-photo    # 2. 前のカメラの写真を AI が判断できるか（1 枚ごとに課金）
bash scripts/run_local.sh follow         # 3. 追尾を始め、立ち止まってみる（倒れる役は床に横になる）
```

3 では、欄に写真と AI の答え、声かけ、連絡（モック）が出るかを見ます。Docker なら `docker compose -f compose.robot.yaml run --rm --no-deps app python3 -m voice_ltl.say_check` のように実行します。

声のファイル（`voice_ltl/sounds/`）は Open JTalk で作りました。声は HTS Voice「NIT ATR503 M001」（Nagoya Institute of Technology、CC BY 3.0）です。作り直し方は `voice_ltl/sounds/README.md` にあります。

#### シミュレーションで追尾を試す

シミュレーションでは、にせ UWB リモコンが
同じプロセスで動き、画面の地図をクリック・ドラッグするとリモコンが動きます。
Gazebo では追尾画面を起動すると、リモコンを持った人型モデルが現れます。位置地図の「歩いて移動」で地図上の目的地をクリックすると、選んだ速さでそこへ向かいます。「円を周回」では、クリックした地点を中心とする半径 10 m の円まで歩き、反時計回りに周回し続けます。人の歩行速度の初期値は 1.3 m/s です。「位置を変更」ではクリック・ドラッグで置き直せます。「人を停止」は人の移動だけを止めます。Go2 はこの人型モデルの位置をリモコンの測位として受け取ります。
速度を変えて並走を試すときは、「人の歩行速度」と追尾設定の「最大前進速度」を調整し、地図の人と Go2 の実測速度・並走目標との差を見比べられます。Gazebo では `follow` からの速度指令を従来の前進 0.4 m/s で切り詰めずに送ります。指定した速度までシミュレータの機体が実際に出せるかは、歩行制御と姿勢によります。
シミュレーションでも UWB の距離と方位で追尾します。Gazebo では PC 側の点群による回避が初期状態で ON です。「障害物設定」で切り替えられます。点群で空いている方向に回り込み、通れる方向がないときや点群が届かないときは止まって待ちます。
「追尾開始」を押します（立ち上がってから追尾を始めます）。

```bash
bash scripts/run_local.sh follow-fake                                  # Linux 直接（偽 Go2）
docker compose stop app                                                # Mac：操作画面のアプリを止めてから
docker compose --profile fake --profile follow up sim follow           # Mac：偽 Go2
SIM_KIND=gazebo docker compose --profile follow up -d follow           # Mac：Gazebo を起動済みのとき
```

追尾の画面には Go2 の前のカメラの映像も出ます。

- Gazebo：起動するときに `GO2_SIM_CAMERA=1` を付けると、前のカメラ（480×270・5 Hz）が付きます。
  描画の分だけシミュレーションが遅くなります（手元の Mac で RTF 0.78 → 0.6 程度）。偽の Go2 には映像がありません。
  ```bash
  GO2_SIM_CAMERA=1 SIM_KIND=gazebo docker compose --profile gazebo up -d gazebo
  ```
- 実機：Go2 の動画サービス（videohub の GetImageSample）から JPEG を取り出して表示します。
  画面を開いている間だけ取りに行きます。実機で映ることを確かめています。

## 1. 準備（Mac）

Docker Desktop を起動してから：

```bash
cp env.txt.example env.txt                                       # env.txt は git に入れない・人に渡さない
claude setup-token                                               # Claude のとき。出たトークンを自分で env.txt の CLAUDE_CODE_OAUTH_TOKEN= に書く
docker compose run --rm --no-deps app codex login --device-auth  # Codex のとき（env.txt は LLM_BACKEND=codex）
docker compose build
```

`env.txt` があるフォルダで `docker compose config` を実行しないでください（トークンが画面に出ます）。詳しくは [docs/setup.md](docs/setup.md)。

## 2. 偽の Go2 で動かす

```bash
docker compose --profile fake up      # アプリと偽の Go2
docker compose --profile fake down    # 全部止める
```

1. <http://localhost:8810> を開き、「マイクを使う」を押します。
2. スペースを押している間話して、離します（例：「立って挨拶して」）。
3. 止めるときは「止まって」と言うか、画面の「止める」を押します。

詳しくは [docs/simulation.md](docs/simulation.md)、話せることは [docs/vocabulary.md](docs/vocabulary.md)。

## 3. Gazebo で動かす

```bash
docker compose --profile gazebo build gazebo             # 初回だけ（時間がかかります）
SIM_KIND=gazebo docker compose --profile gazebo up -d    # Gazebo とアプリ
docker compose logs -f app                               # 「ページ: http://localhost:8810」が出たら開く
docker compose --profile gazebo down                     # 全部止める
```

- 操作画面：<http://localhost:8810>
- Gazebo の画面：<http://localhost:6080/vnc.html?autoconnect=1>

LLM と声を使わずに、式から動かすとき：

```bash
docker compose --profile gazebo up -d gazebo
SIM_KIND=gazebo docker compose run --rm app python3 -m voice_ltl.run_formula "F(moved_forward & X F(turned_left & X F lying))"
```

詳しくは [docs/simulation.md](docs/simulation.md#gazebo-で動かす)。

## 4. 実機の Go2 で動かす（有線・Linux の PC）

Go2 EDU と、Linux の入った PC を LAN ケーブルでつなぎます。Mac からは実機につながりません。**この手順は、まだ実機で通していません。**

- 前方 1 m と周りを空けてください。
- リモコンを持った人が、必ずそばにいてください。
- Go2 はリモコンで伏せさせてから始めます。

有線の差し口（例：`enp3s0`）を `192.168.123.99/24` に固定します（ゲートウェイは付けない。NetworkManager のとき）：

```bash
ip -br link                                                      # 差し口の名前
sudo nmcli connection add type ethernet ifname enp3s0 con-name go2 ipv4.method manual ipv4.addresses 192.168.123.99/24 ipv4.never-default yes ipv6.method disabled
sudo nmcli connection up go2
ping -c 3 192.168.123.161                                        # Go2 から返事が来る
```

`env.txt` に `GO2_IFACE=enp3s0` を書いてから（`ROS_DOMAIN_ID` は書かない）：

```bash
docker compose -f compose.robot.yaml build
docker compose -f compose.robot.yaml run --rm --no-deps app python3 -m voice_ltl.robot_check                     # つながったか（全部 OK になるまで直す）
docker compose -f compose.robot.yaml run --rm --no-deps app ros2 topic echo /sportmodestate --field error_code  # 姿勢の値（リモコンで立つ・座る・伏せる）
docker compose -f compose.robot.yaml run --rm --no-deps app python3 -m voice_ltl.sensor_check                    # LiDAR（Ctrl+C で終わる）
docker compose -f compose.robot.yaml up                                                                          # 起動。PC のブラウザで http://localhost:8810
```

止めるときは、画面の「止める」、「止まって」、端末の Ctrl+C、Unitree のリモコン。

用意するもの、値の見方、安全の注意、うまくいかないときは [docs/real_robot.md](docs/real_robot.md)。

## 5. テスト

```bash
docker compose run --rm --no-deps app python3 -m pytest -q -m "not slow" tests nl_control/tests
```

## 6. 見守り（倒れた人に気づいて家族に知らせる）

Go2 がその場で左に回りながら前のカメラで写真を撮り、画像を読める AI に「床に倒れている人がいるか」を聞きます。倒れていそうなら 30 秒後に撮り直して確かめ、まだ倒れていれば画面とログに「ここで家族にメールを送ります（モック）」と出します。設計は [docs/superpowers/specs/2026-12-02-fall-alert-design.md](docs/superpowers/specs/2026-12-02-fall-alert-design.md)。

偽の Go2 で試す（声の操作と同じサーバーで、画面は `/watch`）：

```bash
docker compose --profile fake up -d      # Windows（PowerShell）でも Mac・Linux でも同じ
docker compose --profile fake down       # 全部止める
```

<http://localhost:8810/watch> を開き「見守りを始める」を押します。偽のカメラは「倒れている人」の絵から始まるので、約 30 秒後に連絡（モック）が 1 件出ます。画面の下で、写す絵を「立っている人」「誰もいない部屋」に替えられます。

- 自分で撮った写真は `watch_samples/` に置くと、偽のカメラで選べます（git に入りません。**人が写った写真をリポジトリに入れないでください**）。偽の AI は画像の名前で答えます（`fallen` で始まると「倒れている」）。
- 声の操作の「止める」・「止まって」で、見守りも止まります。声の指示を実行している間は、見守りは Go2 を動かしません。
- Windows で clone するときは、改行を変えない設定にします（`git clone -c core.autocrlf=false <URL>`）。シェルスクリプトが CRLF になると、コンテナが起動しません。`cp` は PowerShell では `Copy-Item` です。

本物の AI（OpenRouter）を使うときは、`env.txt` に書いてから起動し直します（項目の説明は `env.txt.example`）：

```
WATCH_VISION=openrouter
OPENROUTER_API_KEY=（自分のキー）
VISION_MODEL=                            # 空なら google/gemini-3-flash-preview
```

- **家の中の写真が OpenRouter（とその先の AI の会社）に送られます。** 写真はファイルには残しません。
- 費用の目安：1 枚約 0.2 円。既定（見回し 1 回で 4 枚、60 秒おき）で 1 時間に約 35 円。間隔は `WATCH_INTERVAL_S` で変えられます。

写真だけを AI に送って答えを一覧にする（指示文の確かめ用。1 枚ごとに課金）：

```bash
docker compose run --rm --no-deps app python3 -m voice_ltl.watch_check watch_samples/a.jpg watch_samples/b.png
```

実機の前カメラから取得した1枚を、Go2 を動かさずに OpenRouter に送って確かめる（Linux 直接実行）:

```bash
bash scripts/run_local.sh watch-photo
```

`OPENROUTER_API_KEY` は `env.txt` または `.env` で設定できます。写真はファイルに保存せず、判定を端末に表示します。

実機（班の Linux PC）で確かめる。**まだ実機で試していません。** 安全の約束は [docs/real_robot.md](docs/real_robot.md) のとおりです（前方 1 m と周りを空ける、リモコンを持った人がそばにいる）。

1. `env.txt` を本物の AI にします（Gazebo と実機では偽の AI は使えず、「見守りを始める」が断られます）。
2. `docker compose -f compose.robot.yaml up`（Docker なしなら `bash scripts/run_local.sh robot`）で起動します。ログに「見守り: http://localhost:8810/watch」と出ます（「見守りは使えません」と出たら、見守りを作れていません）。始めたあとに「カメラから写真が来ません」と出たら、実機のカメラから写真が届いていません。
3. <http://localhost:8810/watch> で「見守りを始める」を押し、最初の写真が出るか（実機のカメラ）、Go2 が左に 3 回回って 4 枚撮るかを見ます。

## 詳しい説明

| ドキュメント | 中身 |
|---|---|
| [docs/overview.md](docs/overview.md) | これは何か・仕組み |
| [docs/setup.md](docs/setup.md) | 準備の詳しい説明（LLM のログイン、`env.txt`、書き起こしのモデル、テスト） |
| [docs/simulation.md](docs/simulation.md) | 偽の Go2 と Gazebo（ページ、物、`run_formula`、controller のパッチ、転んだとき） |
| [docs/vocabulary.md](docs/vocabulary.md) | 話せること、物を使う指示、単語帳と状態遷移図の足し方 |
| [docs/real_robot.md](docs/real_robot.md) | 実機の Go2 を有線でつなぐ（用意するもの、確かめ、安全の注意、困ったとき） |
| [docs/classic_walk.md](docs/classic_walk.md) | ClassicWalk の切り替えと Go2 が返す歩行状態 |
| [docs/unknowns.md](docs/unknowns.md) | わかっていないこと |
| [docs/design.md](docs/design.md) | 設計書 |
