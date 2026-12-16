# Go2 UWB リモコン追尾と見守り

UWB リモコンの測距と方位から、PC が進む向きと速さを計算して、Unitree Go2 をリモコンを持った人の横に並ばせて歩かせます。
障害物は、実機では Go2 本体の障害物回避が判断し、シミュレーションでは PC が LiDAR の点群で判断します。操作はブラウザのページ（<http://localhost:8810>）でします。
同じページで、声の操作（「止まって」「こっち来て」など）と、追尾中の倒れの確かめも使えます。家族は、その様子を見守りの画面（<http://localhost:8810/watch>）で見られます。

> **声で指示するページ（声 → LLM → LTL → 監督制御）は main から外しました。** [声のページ（旧）](#声のページ旧) を見てください。

## 目次

- [Linux PC で直接動かす（Docker なし）](#linux-pc-で直接動かすdocker-なし)
- [シミュレーションで試す](#シミュレーションで試す)
- [実機と有線でつなぐ（Linux PC）](#実機と有線でつなぐlinux-pc)
- [UWB リモコン追尾（実機）](#uwb-リモコン追尾実機)
  - [声の操作](#声の操作)
  - [倒れの確かめ（追尾中に倒れたら声をかけ、返事が無ければ家族に連絡）](#倒れの確かめ追尾中に倒れたら声をかけ返事が無ければ家族に連絡)
- [見守り（家族が見る、追尾中の様子）](#見守り家族が見る追尾中の様子)
- [テスト](#テスト)
- [詳しい説明](#詳しい説明)
- [声のページ（旧）](#声のページ旧)

## Linux PC で直接動かす（Docker なし）

Ubuntu 22.04・ROS 2 Humble と `~/unitree_ros2/cyclonedds_ws/install` がある PC では、Docker を使わずに起動できます。
アプリの Python の依存は、専用の `.venv` に入れます。ROS 2 と Unitree のメッセージは、この PC にあるものを使います。

```bash
cd ~/student_ws/unitree-go2
bash scripts/setup_local.sh                   # 初回。準備済みなら不要
```

`setup_local.sh` は最後に、声の操作で使う Whisper のモデルも落とします（初回はネットにつないでおきます）。

`env.txt` がなければ `env.txt.example` から作ります。実機につなぐときは、`GO2_IFACE=` に有線の差し口の名前（例：`enp3s0`）を書きます。

```bash
cp env.txt.example env.txt                    # env.txt は git に入れない・人に渡さない
```

起動は `bash scripts/run_local.sh <モード>` です。

| モード | すること |
|---|---|
| なし・`follow-fake` | 偽の Go2 とにせ UWB リモコンで、追尾のページを開く。Ctrl+C で両方終わる |
| `check` | 実機との接続を確かめる（`robot_check`）。Go2 には何も送らない |
| `sensors` | 実機の LiDAR を確かめる（`sensor_check`）。Ctrl+C で終わる |
| `follow` | 実機で追尾のページを開く（見守りの `/watch` も） |
| `watch-photo` | 実機の前のカメラの写真 1 枚を AI に判断させる（Go2 は動かさない。1 枚ごとに課金） |
| `say-check` | Go2 のスピーカーから「大丈夫ですか？」が鳴るかを確かめる |
| `test` | テスト（`-m "not slow"`） |

ページは <http://localhost:8810> です（`env.txt` の `GO2_UI_PORT` で変えられます）。
偽の Go2 は localhost・ROS ドメイン 73 で動き、実機のドメイン 0 とは分けます。
`check`・`sensors`・`follow` は、`GO2_IFACE` が無いと起動しません。
前の版の `fake`・`robot`（声のページ）は、もうありません。

実機の `follow` は、移動してよいかを Go2 本体の障害物回避サービスに任せます（`GO2_OBSTACLE_AUTHORITY=go2`）。
PC 側の点群による回避は、初期値を保存していなければ OFF です（ページの「障害物設定」で ON にできます。[UWB リモコン追尾（実機）](#uwb-リモコン追尾実機)）。
起動するときに本体の回避機能がオンかを確かめ（SwitchGet）、API 操作モードに切り替えます（UseRemoteCommandFromApi）。終わるときに解除します。
移動は `/api/obstacles_avoid/request` へ送り、立つ指令と StopMove は Sport API（`/api/sport/request`）で送ります。
本体の回避機能が無効・未対応・無応答なら起動をやめ、ふつうの Move には切り替えません。
UWB の途切れ・ブラウザとの通信断・停止ボタン・処理の異常で止めるのは、PC の側でもします。
`sensors` は診断用で、PC の判定（`GO2_OBSTACLE_AUTHORITY=pc`）を出します。

## シミュレーションで試す

シミュレーションでは、にせ UWB リモコンが追尾のページと同じプロセスで動きます。ページの地図をクリック・ドラッグすると、リモコンが動きます。
シミュレーションでも UWB の距離と方位で追尾します。偽の Go2 には、初めから箱と椅子が置いてあります。
Gazebo では PC 側の点群による回避が初期状態で ON です（偽の Go2 では OFF。「障害物設定」で切り替えられます）。点群で空いている方向に回り込み、通れる方向がないときや点群が届かないときは止まって待ちます。

Gazebo では追尾画面を起動すると、リモコンを持った人型モデルが現れます。位置地図の「歩いて移動」で地図上の目的地をクリックすると、選んだ速さでそこへ向かいます。「円を周回」では、クリックした地点を中心とする半径 10 m の円まで歩き、反時計回りに周回し続けます。人の歩行速度の初期値は 1.3 m/s です。「位置を変更」ではクリック・ドラッグで置き直せます。「人を停止」は人の移動だけを止めます。Go2 はこの人型モデルの位置をリモコンの測位として受け取ります。
速度を変えて並走を試すときは、「人の歩行速度」と追尾設定の「最大前進速度」を調整し、地図の人と Go2 の実測速度・並走目標との差を見比べられます。Gazebo では `follow` からの速度指令を従来の前進 0.4 m/s で切り詰めずに送ります。指定した速度までシミュレータの機体が実際に出せるかは、歩行制御と姿勢によります。

カメラによる並走補助を使うには、COCO 用 YOLOv8 の ONNX（入力 640×640、出力に NMS を含めないもの）を `out/yolov8n.onnx` に置き、`follow` を起動します。モデルを別の場所に置く場合は `FOLLOW_YOLO_MODEL` にコンテナから読めるパスを指定できます。遠距離では UWB で追尾し、約 3 m 以内（待機中は 4 m まで）で、映像の人物と UWB の方位を照合します。映像で相手を確認できたら、その動きも並走の停止・再出発の判定に使い、待機中はカメラを相手に向けます。画像や人物が確認できないときは UWB に戻ります。

Linux PC（Docker なし）：

```bash
bash scripts/run_local.sh follow-fake
```

Mac（Docker Desktop）では、先に一度だけ準備します。

```bash
cp env.txt.example env.txt                    # env.txt は git に入れない・人に渡さない
docker compose build
```

- `env.txt` があるフォルダで `docker compose config` を実行しないでください。`env.txt` の中身が画面に出ます（前の版の `env.txt` には、トークンが残っているかもしれません）。
- 前の版の `env.txt` に `CLAUDE_CODE_OAUTH_TOKEN`・`LLM_BACKEND` などの LLM の行が残っていたら、消してください。compose が、その値もコンテナに渡します（`OPENROUTER_API_KEY` は見守りと倒れの確かめで使います）。
- コンテナの中の `/work/env.txt` は空です。compose が `env.txt` を読んで環境変数として渡し、ファイルは `/dev/null` で覆います。

偽の Go2：

```bash
docker compose --profile fake up      # 追尾のページと偽の Go2
docker compose --profile fake down    # 全部止める
```

Gazebo：

```bash
docker compose --profile gazebo build gazebo             # 初回だけ（時間がかかります）
SIM_KIND=gazebo docker compose --profile gazebo up -d    # Gazebo と追尾のページ
docker compose logs -f follow                            # 「UWB 追尾のページ: http://localhost:8810」が出たら開く
docker compose --profile gazebo down                     # 全部止める
```

- 追尾のページ：<http://localhost:8810>
- 見守り：<http://localhost:8810/watch>（追尾のページの上の「見守り」からも開けます）
- Gazebo の画面：<http://localhost:6080/vnc.html?autoconnect=1>

ページでは、地図をクリックかドラッグしてリモコンを Go2 から 2 m ほど離れた所に置き、「追尾開始」を押します（伏せ・おすわりなら立ち上がってから追尾を始めます）。
「止まる」は、追尾を止め、止まったことを確かめてから伏せます。

追尾の画面には Go2 の前のカメラの映像も出ます。

- Gazebo：起動するときに `GO2_SIM_CAMERA=1` を付けると、前のカメラ（480×270・5 Hz）が付きます。
  描画の分だけシミュレーションが遅くなります（手元の Mac で RTF 0.78 → 0.6 程度）。
  ```bash
  GO2_SIM_CAMERA=1 SIM_KIND=gazebo docker compose --profile gazebo up -d
  ```
- 偽の Go2：映像はありません。倒れの確かめが有効（既定）なら、描いた絵（倒れている人・立っている人・誰もいない部屋）と `watch_samples/` の写真を返し、欄の中で選べます。

前の版から移るときは、前の `app` のコンテナが残っていると 8810 番をふさぎます。一度だけ次を実行します。

```bash
docker compose --profile fake --profile gazebo down --remove-orphans
```

箱の足し方、Gazebo の待ち時間、転んだときは [docs/simulation.md](docs/simulation.md)。

## 実機と有線でつなぐ（Linux PC）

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

既存の有線の IPv4 が `192.168.123.x/24`（`.161` 以外）なら、`.99` に変える必要はありません。

`env.txt` に `GO2_IFACE=enp3s0` を書いてから（`ROS_DOMAIN_ID` は書かない）、この順に確かめます。

```bash
bash scripts/run_local.sh check               # つながったか（全部 OK になるまで直す）。Go2 には何も送らない
bash scripts/run_local.sh sensors             # LiDAR（Go2 をリモコンで立たせて見る）。Ctrl+C で終わる
```

PC に ROS 2 が無いときは、Docker（`compose.robot.yaml`）でも動かせます。**こちらは実機でまだ試していません。**

```bash
docker compose -f compose.robot.yaml build
docker compose -f compose.robot.yaml run --rm --no-deps follow python3 -m voice_ltl.robot_check                                 # check
docker compose -f compose.robot.yaml run --rm --no-deps -e GO2_OBSTACLE_AUTHORITY=pc follow python3 -m voice_ltl.sensor_check  # sensors
docker compose -f compose.robot.yaml up                                                                                       # follow
```

用意するもの、値の見方、安全の注意、うまくいかないときは [docs/real_robot.md](docs/real_robot.md)。

## UWB リモコン追尾（実機）

UWB リモコンの測距と方位から、このプログラムが Go2 の移動を制御します。
Unitree アプリかリモコンで標準追尾を解除してから起動します。

```bash
bash scripts/run_local.sh follow
```

Go2 本体の障害物回避をオンにし、ペアリング済みの UWB 追従用リモコンを身につけます。
周囲を空け、<http://localhost:8810> で地図上のリモコン位置を確かめてから「追尾開始」を押します。
伏せ・おすわりなら立ち上がってから追尾を始めます。立つと、公式の歩き方 ClassicWalk に切り替え、追尾の間もいつも ClassicWalk で歩きます（[docs/classic_walk.md](docs/classic_walk.md)）。
「止まる」は、追尾を止め（StopMove）、止まったことを確かめてから伏せます。非常停止ではありません。
Go2 の速度データで停止を確認します。
位置地図の「歩行状態」には Go2 が返す状態名とコードが出ます。追尾を終了し、Go2 を立たせて静止したら、上部の「歩行モード変更」で ClassicWalk を有効・解除できます。follow の初期設定は ClassicWalk です。切り替えが確認できた設定を、今回の起動中の追尾に使います。
止まらない場合や接続が切れた場合は純正リモコンで非常停止してください。
追尾のプログラムを終えるとき（Ctrl+C）や、ブラウザとの接続が切れたときにも停止指令を送ります。

既定では、Go2 はリモコンを持った人の横 1 m・少し前（0.4 m、`FOLLOW_LEAD` で 0〜1 m）に並び、人の速さに合わせて歩きます。人の進む向きはリモコンの動きから推定し、
高齢者の歩く速さ（0.2〜0.8 m/s ほど）に合わせています。
UWB の位置は人が止まっていても揺れるので、位置は直近 1.5 秒の中央値にし、人が歩いている
（0.15 m/s 以上で 1 秒続く）ときだけ向きを少しずつ更新します。引き返したとき（120° 以上）は一気に向きを変え、近い側に並び直します。
人が止まっている間は、位置が 0.4 m 以上動かない限り、並ぶ位置を動かしません。
人が歩き出すまでは、追尾を始めたときの Go2 から人へ向かう向きを仮に使います。
人の横に並んで歩く（並走）ときの Go2 は、前進 1.2 m/s（人の速さ＋0.3 m/s がそれより遅ければそちら）まで、横の位置から離れていて急いで向かう（回り込み）ときは、人の速さを足して前進 1.5 m/s まで、それぞれ横歩き 0.2 m/s・旋回 0.6 rad/s まで、加速は 0.4 m/s² までと穏やかに動き、人に 0.7 m より近づく向きには動きません。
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

追尾の最大速度は位置地図の「追尾設定」で指定します。横に並ぶ追尾では、並走中の前進の速さを「人の速さ＋上乗せ（既定 0.3 m/s）」までにし、「並走の最大前進速度」（既定 1.2 m/s）は超えません。横の位置から離れているときは、早く並走に入れるよう、人の速さを足して「回り込みの最大前進速度」（既定 1.5 m/s）まで速く歩きます。歩いている人の位置は、測位をならした分の遅れを補って求めます。人が止まったと分かるまでに 2 秒ほどかかるので、その間に横の位置より前へ行き過ぎたときは、後ろへ下がらず、行き過ぎが 1.5 m までならその場で人の方を向いて待ちます。人の歩き出しは、止まっていた位置から直近 0.5 秒の測位が離れたら（1 m 先で 0.35 m、遠いほど大きく）、長い時間の速さを待たずに判断します。続けて動かなければ取り消します。0 にすると使いません。実機では本体の歩行モードと障害物回避によって実際の速度が変わります。位置地図には Go2 の実測速度と、並走中は目標位置との差も表示します。

前のカメラの映像は、Go2 の動画サービス（videohub の GetImageSample）から JPEG を取り出して表示します。
画面を開いている間だけ取りに行きます。実機で映ることを確かめています。

### 声の操作

ボタンを押さなくても、話すだけで反応します。画面右上のマイクのボタンで聞き取りのオン・オフを切り替えます。
ブラウザは、音の大きさで話し始めと終わりを見つけ、その区間だけを PC へ送ります。PC の Whisper（faster-whisper。`WHISPER_MODEL`、既定 small）が文字にします。
ブラウザの決まりで、ページを開いたあと一度クリックするまでは聞き取りが始まりません。

- 「止まって」「待て」「ストップ」「おすわり」「休憩」「おしまい」など：追尾を止め、止まったことを確かめてから座ります（後ろを空けてください）。
- 「動いて」「こっち来て」「おいで」「ついてきて」「歩こう」「行くよ」「出発」など：座っていれば立ち上がり、伏せていれば立って、追尾を始めます。
- 両方の言葉があれば止めます。20 文字より長い文は指示とみなしません。
- 止めるボタンと純正リモコンは、いつでも使えます。**実機ではまだ試していません。**

モデルは、追尾のページを初めて起動したときにインターネットから落とします（Docker ではボリューム `hf-cache` に置きます）。
読み終わるまでは、声では操作できません。
`env.txt` の `FOLLOW_VOICE=0` で声の操作を切れます。
言葉と決め方、区切り方、設定、測った速さは [docs/follow_voice.md](docs/follow_voice.md)。

### 倒れの確かめ（追尾中に倒れたら声をかけ、返事が無ければ家族に連絡）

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

設定（`env.txt`。AI の設定 `WATCH_VISION`・`VISION_MODEL`・`OPENROUTER_API_KEY` は「見守り」の節と共用）：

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

3 では、欄に写真と AI の答え、声かけ、連絡（モック）が出るかを見ます。Docker なら `docker compose -f compose.robot.yaml run --rm --no-deps follow python3 -m voice_ltl.say_check` のように実行します。

声のファイル（`voice_ltl/sounds/`）は Open JTalk で作りました。声は HTS Voice「NIT ATR503 M001」（Nagoya Institute of Technology、CC BY 3.0）です。作り直し方は `voice_ltl/sounds/README.md` にあります。

## 見守り（家族が見る、追尾中の様子）

見守りの画面 <http://localhost:8810/watch> は、追尾の見た目を家族向けに変えたものです（追尾のページの上の「見守り」からも開けます）。家族が心配になったときに開く画面として作っています。

- **追尾のページの「見守り」は、追尾のページの上に重ねて開きます**（ページは移りません）。追尾は追尾のページの接続が続いている間だけ動き、ページを離れると止まるためです。重ねている間も、追尾・声の操作・声かけは続きます。「追尾に戻る」・Esc・ブラウザの戻るで、追尾のページに戻ります。追尾の接続が切れたときは、知らせが見えるように、重ねた画面を自動で閉じます。

- **追尾が始まると、自動で見守ります。** 画面に始める・止めるボタンはありません。追尾のページの「追尾開始」や「こっち来て」で始まり、「止まる」や「止まって」で終わります。
- 写真を撮って確かめるのは、[倒れの確かめ](#倒れの確かめ追尾中に倒れたら声をかけ返事が無ければ家族に連絡) と同じときです。人が立ち止まって Go2 が人の方を向いてから 3 秒後に撮り、止まっている間は 20 秒ごとに撮り直します（`FALL_SETTLE_S`・`FALL_RECHECK_S`）。人の横に並ぶ追尾（`FOLLOW_SIDE` が auto・left・right）のときだけ動きます。

画面はパソコンでもスマホでも、窓 1 枚に収まります（ページは送らず、カメラは残りの高さに合わせて縮み、記録は枠の中だけで送ります）。

- **いまの様子**：上に、いまの状態を一文で出します（「一緒に歩いています」「立ち止まっています」「倒れているかもしれません（Go2 が声をかけて、返事を待っています）」「いまは一緒に歩いていません」など）。最後に確かめた結果（「14:33 に確かめ、変わった様子はありませんでした」）も添えます。その下に、追尾のカメラの映像を出します（追尾のページと同じく、0.2 秒ごとに新しいコマに替えます）。映像の枠の色は、緑が追尾中、黄色が声かけ・撮り直しの最中、赤が知らせ、灰色が追尾していないときです。
- **知らせ**：倒れの確かめが家族に知らせると（返事が無い・撮り直しても倒れていそう・「助けて」と聞こえた）、上が赤い知らせに替わり、使った写真と AI の見立て、まずすることを出します。「様子を確認しました」を押すと、追尾のページの知らせも確認済みになります（逆も同じ）。
- **見守りの記録**：追尾の始まりと終わり、立ち止まって確かめた結果（写真 1 枚つき）、声かけ、返事、撮り直し、知らせ、確認を、新しい順に日ごとに並べます。続いた「変わりなし」は 1 行にまとめ、いちばん新しいものだけ写真を出します。写真を押すと大きく開きます。
- 記録と写真は PC のメモリーだけに置き、起動し直すと消えます（記録は 1500 件、写真は新しいものから 96 枚まで。知らせに使った写真は消しません）。
- 家族が外から見ることは、まだできません（ページはこの PC の `localhost` からだけ開けます）。
- 倒れの確かめを切っている（`FALL_CHECK=0`）か使えないとき（Gazebo・実機で偽の AI）は、「いまは見守りが使えません」と出ます。

偽の Go2 で試す：

```bash
docker compose --profile fake up -d      # Windows（PowerShell）でも Mac・Linux でも同じ
docker compose --profile fake down       # 全部止める
```

1. <http://localhost:8810> で「追尾開始」を押し、<http://localhost:8810/watch> を開きます。上が「一緒に歩いています」か「立ち止まっています」になります。
2. 偽の人が立ち止まると、3 秒後に確かめた結果が記録に並びます。偽のカメラは「立っている人」の絵から始まるので、「変わった様子はありません」になります。
3. 右上の「この画面について」の「開発用の表示」で、写す絵を「倒れている人」に替えると、声かけ → 撮り直し → 知らせ（モック）まで進みます。

- 自分で撮った写真は `watch_samples/` に置くと、偽のカメラで選べます（git に入りません。**人が写った写真をリポジトリに入れないでください**）。偽の AI は画像の名前で答えます（`fallen` で始まると「倒れている」）。
- Windows で clone するときは、改行を変えない設定にします（`git clone -c core.autocrlf=false <URL>`）。シェルスクリプトが CRLF になると、コンテナが起動しません。`cp` は PowerShell では `Copy-Item` です。

本物の AI（OpenRouter）を使うときは、`env.txt` に書いてから起動し直します（項目の説明は `env.txt.example`）：

```
WATCH_VISION=openrouter
OPENROUTER_API_KEY=（自分のキー）
VISION_MODEL=                            # 空なら google/gemini-3-flash-preview
```

- **追尾中の写真が OpenRouter（とその先の AI の会社）に送られます。** 写真はファイルには残しません。
- 費用の目安：1 枚約 0.2 円。歩いている間は撮りません。立ち止まっている間は 20 秒ごとに 1 枚なので、止まりっぱなしで 1 時間に約 36 円です。

写真だけを AI に送って答えを一覧にする（指示文の確かめ用。1 枚ごとに課金）：

```bash
docker compose run --rm --no-deps follow python3 -m voice_ltl.watch_check watch_samples/a.jpg watch_samples/b.png
```

実機の前カメラから取得した 1 枚を、Go2 を動かさずに OpenRouter に送って確かめる（Linux 直接実行）:

```bash
bash scripts/run_local.sh watch-photo
```

`OPENROUTER_API_KEY` は `env.txt` または `.env` で設定できます。写真はファイルに保存せず、判定を端末に表示します。

実機（班の Linux PC）で確かめるときは、[倒れの確かめ](#倒れの確かめ追尾中に倒れたら声をかけ返事が無ければ家族に連絡) の順番で追尾を始め、<http://localhost:8810/watch> で「いまの様子」に実機のカメラの映像が出るか、立ち止まったときの結果が記録に並ぶかを見ます。**この画面は、まだ実機で試していません。**

> 前の見守り（追尾していない Go2 がその場で回って 4 枚撮る「部屋の見回し」。設計は [docs/superpowers/specs/2026-12-02-fall-alert-design.md](docs/superpowers/specs/2026-12-02-fall-alert-design.md)）は、画面から外しました。サーバーの仕組みと `/api/watch/start`・`/api/watch/stop`・`/api/watch/now` は残っています（`WATCH_INTERVAL_S`・`WATCH_CONFIRM_S`・`WATCH_SUSPECT`・`WATCH_MIN_CONFIDENCE` はこの見回しの設定です）。

## テスト

Linux PC（Docker なし）：

```bash
bash scripts/run_local.sh test
```

Docker：

```bash
docker compose run --rm --no-deps follow python3 -m pytest -q -m "not slow" tests nl_control/tests
```

`-m "not slow"` は遅いテストを除きます。普段はこれで足ります。
ページの JavaScript のテストは、Docker のイメージに node が無いので、ホストの node（22 以上）で流します：`node --test tests/js/`。CI は無いので、ページの JavaScript を変えたら手で流します。
`env.txt` が無いと、compose はコンテナの中で `env.txt` を空にするために、ホストに空の `env.txt` を作ります（git には入りません）。
遅いテスト（`slow`。`tests/test_stt.py` の書き起こし）は本物の Whisper のモデルを使い、初回はモデルをインターネットから落とします。流すときは `-m slow tests` にします。

## 詳しい説明

| ドキュメント | 中身 |
|---|---|
| [docs/simulation.md](docs/simulation.md) | 偽の Go2 と Gazebo で追尾を試す（箱の足し方、Gazebo の起動と待ち時間、controller のパッチ、転んだとき） |
| [docs/real_robot.md](docs/real_robot.md) | 実機の Go2 を有線でつなぐ（用意するもの、確かめ、安全の注意、困ったとき、未確認のこと） |
| [docs/follow_voice.md](docs/follow_voice.md) | 声の操作の使い方、言葉と決め方、区切り方、設定、測った速さ、実機で確かめていないこと |
| [docs/classic_walk.md](docs/classic_walk.md) | ClassicWalk の切り替えと Go2 が返す歩行状態。いつ送るか、実機で確かめていないこと |
| [docs/superpowers/specs/2026-12-02-fall-alert-design.md](docs/superpowers/specs/2026-12-02-fall-alert-design.md) | 前の見守り（部屋の見回し）の設計（声のページのころに書いたもの） |
| [docs/superpowers/specs/2026-12-09-follow-fall-check-design.md](docs/superpowers/specs/2026-12-09-follow-fall-check-design.md) | 追尾中の倒れの確かめの設計 |
| [nl_control/README.md](nl_control/README.md) | `go2_nl_control`（動作の一覧・実行器・LiDAR の判定。追尾のページと見守りの旋回も使う）と、文字で指示する元のプログラム |
| [docs/reference/gazebo_feasibility_jazzy.md](docs/reference/gazebo_feasibility_jazzy.md) | Gazebo（ROS 2 Jazzy）の構成を決めた試しの記録。Go2 のモデルの LiDAR の取り付け |
| [docs/reference/gazebo_turn_fix.md](docs/reference/gazebo_turn_fix.md) | controller のパッチ 0001・0002 の記録（その場で回ると転ぶ件） |
| [docs/reference/gazebo_objects_e2e.md](docs/reference/gazebo_objects_e2e.md) | controller のパッチ 0003〜0005 の根拠（声のページで測った記録） |
| [docs/reference/whisper_models.md](docs/reference/whisper_models.md) | 書き起こしのモデルの比較（`WHISPER_MODEL` の既定が `small` の理由） |

## 声のページ（旧）

声で指示するページ（声 → LLM（Claude か Codex）→ LTL → 監督制御 → Go2）は、main から外しました。
声のページがある最後の main は `d84df3d`（PR #13 のマージ）です。コードと、そのドキュメント・記録（仕組み、設計書、話せること、準備、Gazebo での確かめなど）は、そこにそのまま残っています。
ブランチ `backup/main-with-voice-page` にも、それより前の版が残っています（見守り・横に並ぶ追尾・倒れの確かめが入る前）。

```bash
git switch -c voice-page d84df3d
docker compose build                          # 切り替えたら、イメージを作り直す
```

- イメージの名前（`go2-voice-ltl:dev`）は main と同じです。main で作ったイメージには、声のページの依存（pitct・flloat・Graphviz・Claude と Codex の CLI）がありません。切り替えたら `docker compose build` で作り直します。main の追尾のページは、どちらのイメージでも動きます。
- そこでは、`env.txt` に LLM の値（`LLM_BACKEND`・`CLAUDE_CODE_OAUTH_TOKEN` など）が要ります。書き方は、そこの `docs/setup.md` にあります。
- Docker のボリューム `codex-home`（Codex のログイン）は、声のページだけが使います。
