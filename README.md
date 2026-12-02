# Go2 UWB リモコン追尾

UWB リモコンの測距と方位から、PC が進む向きと速さを計算して、Unitree Go2 をリモコンの方へ歩かせます。
障害物は、実機では Go2 本体の障害物回避が判断し、シミュレーションでは PC が LiDAR の点群で判断します。操作はブラウザのページ（<http://localhost:8810>）でします。

> **声で指示するページ（声 → LLM → LTL → 監督制御）は main から外しました。** ブランチ `backup/main-with-voice-page` に残っています（[声のページ（旧）](#声のページ旧)）。

## 目次

- [Linux PC で直接動かす（Docker なし）](#linux-pc-で直接動かすdocker-なし)
- [シミュレーションで試す](#シミュレーションで試す)
- [実機と有線でつなぐ（Linux PC）](#実機と有線でつなぐlinux-pc)
- [UWB リモコン追尾（実機）](#uwb-リモコン追尾実機)
- [テスト](#テスト)
- [詳しい説明](#詳しい説明)
- [声の操作（「来て」「止まって」）](#声の操作来て止まって)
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
| `follow` | 実機で追尾のページを開く |
| `test` | テスト（`-m "not slow"`） |

ページは <http://localhost:8810> です（`env.txt` の `GO2_UI_PORT` で変えられます）。
偽の Go2 は localhost・ROS ドメイン 73 で動き、実機のドメイン 0 とは分けます。
`check`・`sensors`・`follow` は、`GO2_IFACE` が無いと起動しません。

実機の `follow` は、移動してよいかを Go2 本体の障害物回避サービスに任せます（`GO2_OBSTACLE_AUTHORITY=go2`）。
PC は LiDAR の点群で移動を止めません。ページの LiDAR 点群は確認用です。
起動するときに本体の回避機能がオンかを確かめ（SwitchGet）、API 操作モードに切り替えます（UseRemoteCommandFromApi）。終わるときに解除します。
移動は `/api/obstacles_avoid/request` へ送り、立つ指令と StopMove は Sport API（`/api/sport/request`）で送ります。
本体の回避機能が無効・未対応・無応答なら起動をやめ、ふつうの Move には切り替えません。
UWB の途切れ・ブラウザとの通信断・停止ボタン・処理の異常で止めるのは、PC の側でもします。
`sensors` は診断用で、PC の判定（`GO2_OBSTACLE_AUTHORITY=pc`）を出します。

## シミュレーションで試す

シミュレーションでは、にせ UWB リモコンが追尾のページと同じプロセスで動きます。ページの地図をクリック・ドラッグすると、リモコンが動きます。
障害物の判定には PC の LiDAR の点群を使います。初めから箱と椅子が置いてあり、追尾のページはよけて進みます。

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
- 前の版の `env.txt` に `CLAUDE_CODE_OAUTH_TOKEN`・`OPENROUTER_API_KEY` などの LLM の行が残っていたら、消してください。compose が、その値もコンテナに渡します。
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
- Gazebo の画面：<http://localhost:6080/vnc.html?autoconnect=1>

ページでは、次の順に操作します。

1. 「Go2 を立たせる」を押します。立つと、公式の歩き方 ClassicWalk に切り替えます（[docs/classic_walk.md](docs/classic_walk.md)）。
2. 地図をクリックかドラッグして、リモコンを Go2 から 2 m ほど離れた所に置きます。
3. 「リモコン追尾を開始」を押します。Go2 はリモコンの方を向いて歩き、約 1 m 手前で止まります。
4. 止めるときは、画面上部の「歩行・旋回を止める」を押します。

声でも操作できます。立たせたあと「来て」で追尾を始め、「止まって」で止めます（[声の操作](#声の操作来て止まって)）。

追尾の画面には、Go2 の前のカメラの映像も出ます。

- Gazebo：起動するときに `GO2_SIM_CAMERA=1` を付けると、前のカメラ（480×270・5 Hz）が付きます。
  描画の分だけシミュレーションが遅くなります（手元の Mac で RTF 0.78 → 0.6 程度）。偽の Go2 には映像がありません。
  ```bash
  GO2_SIM_CAMERA=1 SIM_KIND=gazebo docker compose --profile gazebo up -d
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
周囲を空けてから <http://localhost:8810> の「Go2 を立たせる」を押します。
Go2 は StandUp → BalanceStand のあと、公式の歩き方 ClassicWalk に切り替えます。追尾の間も、いつも ClassicWalk で歩きます（[docs/classic_walk.md](docs/classic_walk.md)）。
立ったことと地図上のリモコン位置を確認してから「リモコン追尾を開始」を押してください。
画面上部の「歩行・旋回を止める」は、立った姿勢を保つ通常停止（StopMove）です。
Go2 の速度データで停止を確認します。
止まらない場合や接続が切れた場合は、純正リモコンで非常停止してください。
追尾のプログラムを終えるとき（Ctrl+C）や、ブラウザとの接続が切れたときにも停止指令を送ります。
追尾用リモコンの準備は [Unitree の取扱説明書](https://marketing.unitree.com/article/en/Go2/Companion_Remote_Control.html) を参照してください。
位置図は追尾開始前から表示されます。意図したリモコンだけを少し動かし、青い点と距離・方向が
対応するか目視で確認できます。青い点は Go2 の UWB 測距と方位から求めた推定位置です。
UWB チャンネルはリモコンの個体識別子ではありません。

Go2 はリモコンの方を向き、約 1 m 手前で止まります。前進は最大 0.4 m/s です。後ろ・横へは動きません。
PC が UWB の距離と方位から移動指令を計算し、障害物による移動可否は Go2 本体の回避サービスが判断します。
画面の LiDAR 点群は確認用です。本体の回避サービスが無効か応答しない場合は起動を中止します。
UWB の測位が途切れると停止して待ちます。**この追尾は実機未検証です。**

前のカメラの映像は、Go2 の動画サービス（videohub の GetImageSample）から JPEG を取り出して表示します。
画面を開いている間だけ取りに行きます。**まだ実機で試していません。**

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
ページの JavaScript（声の区切り・送り方・「来て」で始めてよいか）のテストは、Docker のイメージに node が無いので、ホストの node（22 以上）で流します：`node --test tests/js/`。CI は無いので、ページの JavaScript を変えたら手で流します。
`env.txt` が無いと、compose はコンテナの中で `env.txt` を空にするために、ホストに空の `env.txt` を作ります（git には入りません）。
遅いテスト（`slow`。`tests/test_stt.py` の書き起こし）は本物の Whisper のモデルを使い、初回はモデルをインターネットから落とします。流すときは `-m slow tests` にします。

## 詳しい説明

| ドキュメント | 中身 |
|---|---|
| [docs/simulation.md](docs/simulation.md) | 偽の Go2 と Gazebo で追尾を試す（箱の足し方、Gazebo の起動と待ち時間、controller のパッチ、転んだとき） |
| [docs/real_robot.md](docs/real_robot.md) | 実機の Go2 を有線でつなぐ（用意するもの、確かめ、安全の注意、困ったとき、未確認のこと） |
| [docs/follow_voice.md](docs/follow_voice.md) | 声の操作（「来て」「止まって」）の使い方、言葉と決め方、設定、シミュレーションで測った速さ、実機で確かめていないこと |
| [docs/classic_walk.md](docs/classic_walk.md) | いつも公式の ClassicWalk（階段も歩ける歩き方）で歩く。いつ送るか、実機で確かめていないこと |
| [nl_control/README.md](nl_control/README.md) | `go2_nl_control`（動作の一覧・監督器・LiDAR の判定。追尾のページも使う）と、文字で指示する元のプログラム |
| [docs/reference/gazebo_feasibility_jazzy.md](docs/reference/gazebo_feasibility_jazzy.md) | Gazebo（ROS 2 Jazzy）の構成を決めた試しの記録。Go2 のモデルの LiDAR の取り付け |
| [docs/reference/gazebo_turn_fix.md](docs/reference/gazebo_turn_fix.md) | controller のパッチ 0001・0002 の記録（その場で回ると転ぶ件） |
| [docs/reference/gazebo_objects_e2e.md](docs/reference/gazebo_objects_e2e.md) | controller のパッチ 0003〜0005 の根拠（声のページで測った記録） |
| [docs/reference/whisper_models.md](docs/reference/whisper_models.md) | 書き起こしのモデルの比較（`WHISPER_MODEL` の既定が `small` の理由） |

## 声の操作（「来て」「止まって」）

追尾のページは、開いたらすぐ PC のマイクを聞きます。スイッチはありません（最初の 1 回だけ、マイクの許可を聞かれます）。
「来て」で追尾を始め、「止まって」で止めます。止めるボタンと純正リモコンは、いつでも使えます。
文字にするのは PC の Whisper（`voice_ltl/stt.py`）です。言い終わりから動き出す・止まるまで約 2 秒、CPU が混んでいると 3 秒ほどです（偽の Go2 のシミュレーションで測った数。偽の Go2 は足音を出しません）。
`env.txt` に `FOLLOW_VOICE=0` と書くと切れます。**実機ではまだ試していません。**
使い方、言葉と決め方、測った数は [docs/follow_voice.md](docs/follow_voice.md)。

- モデルの大きさは `env.txt` の `WHISPER_MODEL` で決めます（既定は `small`。`base` にすると約 0.7〜0.9 秒速くなります）。
- モデルは、追尾のページを初めて起動したときにインターネットから落とします（読み終わるまで、声では操作できません）。そのあとはネットが要りません。
- Docker では、モデルを Docker のボリューム `hf-cache` に置きます。
- Linux PC（Docker なし）では、`setup_local.sh` が落としておきます。`../.models/whisper` があれば、そのモデルを使います。既定で CPU を使うので（`WHISPER_DEVICE=cpu`）、CUDA 12 を入れる必要はありません。

## 声のページ（旧）

声で指示するページ（声 → LLM（Claude か Codex）→ LTL → 監督制御 → Go2）は、main から外しました。
コードと、そのドキュメント・記録（仕組み、設計書、話せること、準備、Gazebo での確かめなど）は、ブランチ `backup/main-with-voice-page` にそのまま残っています。

```bash
git switch backup/main-with-voice-page
docker compose build                          # 切り替えたら、イメージを作り直す
```

- イメージの名前（`go2-voice-ltl:dev`）は main と同じです。main で作ったイメージには、声のページの依存（pitct・flloat・Graphviz・Claude と Codex の CLI）がありません。切り替えたら `docker compose build` で作り直します。main の追尾のページは、どちらのイメージでも動きます。
- そのブランチでは、`env.txt` に LLM の値（`LLM_BACKEND`・`CLAUDE_CODE_OAUTH_TOKEN` など）が要ります。書き方は、そのブランチの `docs/setup.md` にあります。
- Docker のボリューム `codex-home`（Codex のログイン）は、声のページだけが使います。

前の main から移るときは、前の `app` のコンテナが残っていると 8810 番をふさぎます。一度だけ次を実行します。

```bash
docker compose --profile fake --profile gazebo down --remove-orphans
```
