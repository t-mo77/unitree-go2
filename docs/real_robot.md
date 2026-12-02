# 実機の Go2 を有線でつなぐ

コマンドだけなら [README](../README.md#実機と有線でつなぐlinux-pc) にあります。

実機の Go2 と、もう Linux が入っている PC を LAN ケーブルでつなぎ、UWB リモコン追尾のページ（`voice_ltl/follow.py`）で動かす手順です。その PC のブラウザで操作します（`http://localhost:8810`）。

**この手順は、まだ実機で通していません。** コマンドと設定は、このリポジトリのコードと Unitree の公式の資料（各所にリンク）で確かめたものです。実機で確かめていないことには「（実機で未確認）」と書きます。わかっていないことは [§9](#9-未確認のこと) にまとめました。

> **Mac からは実機につながりません。** Go2 とは DDS（CycloneDDS）で話し、DDS は相手を UDP のマルチキャストで見つけます。Mac の Docker Desktop はコンテナを Linux の VM の中で動かします。`network_mode: host` にしても TCP・UDP の層でつなぐだけで、コンテナは Mac の差し口に直接は届きません（Docker の [Host network driver](https://docs.docker.com/engine/network/drivers/host/#docker-desktop) の Limitations）。そのため Go2 のマルチキャストがコンテナに届かず、Go2 が見つかりません。Unitree も Mac・Windows での開発には対応していません（[Quick Start](https://support.unitree.com/home/en/developer/Quick_start)）。Mac では偽の Go2 と Gazebo を使い、実機は Linux の PC で動かします。

## 1. 用意するもの

| もの | 内容 |
|---|---|
| Go2 | **Go2 EDU**。公式の機種表では、二次開発ができるのは EDU だけで、Ethernet（RJ45）の差し口も EDU にしかありません（AIR・PRO には無い。[About Go2](https://support.unitree.com/home/en/developer/about_Go2)）。 |
| Go2 のソフトの版 | Unitree のアプリで確かめて、書き留めます。V1.1.6 で運動の窓口が改められました（[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0)。V1.1.6 より前は [High-Level Motion Service](https://support.unitree.com/home/en/developer/sports_services)）。V2.0 の文書には、追尾のページが使う動作（StandUp・BalanceStand・StopMove・Move・ClassicWalk）、非常停止の Damp、姿勢の `error_code` の表が載っています。`api_id` の番号は V2.0 の文書には無く、公式 `unitree_sdk2_python` の `sport_api.py` と同じ番号を使っています（ClassicWalk は V1.1.6 から。[classic_walk.md](classic_walk.md)）。どの版で動くかは実機で未確認です。 |
| Go2 のほかの窓口 | 障害物回避のサービス（`/api/obstacles_avoid/request`・`/response`）：SwitchGet（1002）で回避がオンかを確かめ、UseRemoteCommandFromApi（1004）で API 操作モードに切り替え、Move（1003）で動かします（`voice_ltl/onboard_avoidance.py`）。動画のサービス（`/api/videohub/request`・`/response`）：GetImageSample（1001）で前のカメラの画像を取ります（`voice_ltl/camera.py`）。どちらも実機で未確認です。 |
| UWB 追従用リモコン | Go2 とペアリング済みのもの。追尾のページは `/uwbstate` の距離と方位を使います。準備は [Unitree の取扱説明書](https://marketing.unitree.com/article/en/Go2/Companion_Remote_Control.html) を見ます。 |
| PC | 画面つきの、Ubuntu 22.04 + ROS 2 Humble が入った PC（x86_64 か arm64）。公式 [unitree_ros2](https://github.com/unitreerobotics/unitree_ros2) をビルドした `~/unitree_ros2/cyclonedds_ws/install` も要ります（[§2](#2-pc-で確かめること)）。ほかに、ブラウザと有線の差し口が要ります。ROS 2 の無い PC では、Docker Engine で動かす道もあります（[§4](#4-アプリを-pc-で用意する)。実機では未確認）。 |
| LAN ケーブル | 1 本。PC に有線の差し口が無ければ USB の有線 LAN アダプター（名前は `enx…` のようになります。公式 Quick Start の例もこれです）。 |
| Unitree のリモコン | 必ず手に持ちます（[§7](#7-安全の注意)）。 |

## 2. PC で確かめること

PC にもう入っているものを使います。入れ直したり、消したりはしません。

1. **ROS 2 と unitree_ros2：** `scripts/run_local.sh` は次の 2 つを読みます。どちらかが無ければ、公式 unitree_ros2 の手順で用意します。RMW は Humble の `rmw_cyclonedds_cpp`（`ros-humble-rmw-cyclonedds-cpp`）を使います。

   ```bash
   ls /opt/ros/humble/setup.bash ~/unitree_ros2/cyclonedds_ws/install/setup.bash
   ```
2. **PC の ROS 2 の設定：** `run_local.sh` は、`~/.bashrc` の `ROS_DOMAIN_ID`・`RMW_IMPLEMENTATION`・`CYCLONEDDS_URI` を使わず、[§5](#5-dds-の設定run_localsh-が決めます) の値で上書きします。ただし、PC で動いている ROS 2 のノード（Unitree の例の `sport_mode_ctrl` など）は、同じ DDS の相手として見えます。`/api/sport/request` に送るプログラムが PC で動いていると、追尾は起動を断ります。動かす前に止めておきます。
3. **有線の設定がもうあるか：** 前に Unitree の手順で Go2 とつないだことがある PC なら、[§3](#3-pc-の有線の設定) の設定がもうあるかもしれません。[§3](#3-pc-の有線の設定) の手順 4 で確かめて、合っていれば作り直しません。

## 3. PC の有線の設定

Go2 の中の計算機は `192.168.123.161` です。PC の有線の差し口を、同じ `192.168.123.0/24` の別の番号に固定します（[Quick Start](https://support.unitree.com/home/en/developer/Quick_start)・[unitree_ros2](https://github.com/unitreerobotics/unitree_ros2)）。

1. Go2 の電源を入れ、LAN ケーブルで Go2 EDU の RJ45 と PC をつなぎます。
2. 差し口の名前を確かめます。ケーブルを挿すと `UP` になる差し口です（例：`enp3s0`）。

   ```bash
   ip -br link
   ```
3. その差し口を固定の番号にします。GUI なら「設定 → ネットワーク → 有線 → ⚙ → IPv4」で、方式を「手動」、アドレス `192.168.123.99`、ネットマスク `255.255.255.0`、ゲートウェイは空にして「適用」します（公式 unitree_ros2 の手順と同じ値）。コマンドなら（NetworkManager の場合）：

   ```bash
   sudo nmcli connection add type ethernet ifname enp3s0 con-name go2 ipv4.method manual ipv4.addresses 192.168.123.99/24 ipv4.never-default yes ipv6.method disabled
   sudo nmcli connection up go2
   ```

   - `.161` は Go2 本体なので使いません。公式の例は `.99`（unitree_ros2）と `.222`（unitree_sdk2 の Quick Start）です。すでに `192.168.123.x/24`（`.161` 以外）がついていれば、変える必要はありません。
   - 有線にゲートウェイを付けません（`ipv4.never-default yes`）。インターネットへの道を Wi-Fi に残すためです。有線にゲートウェイがあると、インターネットへの通信が Go2 のほうへ向かいます。
   - 公式は、設定の後に PC を再起動してから試すよう勧めています。
4. つながったか確かめます。

   ```bash
   ping -c 3 192.168.123.161     # 返事が来る
   ip -br addr show enp3s0       # 192.168.123.99/24 が出る
   ip route get 1.1.1.1          # dev がインターネット側（Wi-Fi など）の差し口で、有線ではない
   ```

## 4. アプリを PC で用意する

1. このフォルダを PC にコピーします（`git clone https://github.com/t-mo77/unitree-go2.git` でも構いません）。
2. アプリの Python の依存を、専用の `.venv` に入れます。初回だけです（システムの Python には入れません）。

   ```bash
   bash scripts/setup_local.sh
   ```
3. 設定ファイルを作ります。`env.txt` は git に入れません。人にも渡しません。

   ```bash
   cp env.txt.example env.txt
   ```
4. `env.txt` の `GO2_IFACE=` に、[§3](#3-pc-の有線の設定) の差し口の名前（例：`enp3s0`）を書きます。
   - `ROS_DOMAIN_ID` は書きません。Go2 は 0 番です（unitree_sdk2 の例も `ChannelFactory::Instance()->Init(0, …)`）。
   - `CYCLONEDDS_URI` と `RMW_IMPLEMENTATION` も書きません。`run_local.sh` が決めます（[§5](#5-dds-の設定run_localsh-が決めます)）。
   - ページのポートを変えるときは `GO2_UI_PORT=<ポート>` も書きます（空なら 8810）。

### Go2 本体の障害物回避に任せる

`run_local.sh follow` は、いつも `GO2_OBSTACLE_AUTHORITY=go2` で動きます（`env.txt` に別の値を書いても `go2` です）。
PC の LiDAR の点群で止める判定は使いません。移動は本体の `/api/obstacles_avoid/request`（Move: 1003、x/y/yaw/mode=0）へ送ります。
起動時に SwitchGet で本体の回避機能がオンであることを確かめ、UseRemoteCommandFromApi(True) で API 操作に切り替えます。
終了時はゼロ速度と Sport の StopMove を送り、UseRemoteCommandFromApi(False) で API 操作を解除します。
実行中は API 操作モードなので、リモコンの通常の移動入力との優先関係は、Sport の Move を使うときと同じとは限りません。本体側の非常停止の手段を確かめておきます。
回避サービスが無効・拒否・無応答なら起動をやめます。ふつうの Sport の Move には切り替えません。
UWB の途切れ・ブラウザとの通信断・処理の異常・停止ボタンで止めるのは、PC の側にも残ります。
リモコンに近づけないまま回り続けると（210 度ほど）、追尾をやめます。
これは全方向や段差での衝突回避を保証するものではありません。
ページはボタンの上に「UWB 追尾・障害物判定は Go2 本体」と出し、点群は「LiDAR 点群（参考）」として出します。

### ROS 2 の無い PC で Docker を使うとき（`compose.robot.yaml`）

**実機ではまだ試していません。** `compose.robot.yaml` は、追尾のページを `run_local.sh follow` と同じ設定（`SIM=0`・`GO2_OBSTACLE_AUTHORITY=go2`・`GO2_LIDAR_PROFILE=go2`）で、コンテナの中の Ubuntu 22.04 + ROS 2 Humble で動かします。`network_mode: host` なので、コンテナから PC の差し口が見えます。PC の Linux が 22.04 でなくても、PC に ROS 2 が入っていなくても動きます。

1. **Docker Engine：**

   ```bash
   docker version
   docker compose version
   docker context show
   ```

   - `docker context show` が `default` なら Docker Engine です。`desktop-linux` なら Docker Desktop で、Linux 版も VM の中でコンテナを動かすので、`network_mode: host` でも PC の差し口が見えません（[Docker の説明](https://docs.docker.com/desktop/setup/install/linux/)）。`docker context use default` で Docker Engine に切り替えます（Docker Engine が入っていなければ、次の手順で入れます）。
   - Docker が無ければ、公式の [Install Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)（ほかの distro は同じ場所の各ページ）で入れます。`sudo` なしで使うには [Linux post-installation steps](https://docs.docker.com/engine/install/linux-postinstall/) に従います。
2. 上の 1・3・4 と同じく、このフォルダと `env.txt`（`GO2_IFACE`）を用意します。`setup_local.sh` は要りません。
3. イメージを作ります。初回は時間がかかります。

   ```bash
   docker compose -f compose.robot.yaml build
   ```

   Dockerfile は arm64 と x86_64 の両方を考えて書いてありますが、このリポジトリの記録にあるのは arm64 の Mac でのビルドだけです（x86_64 は未確認）。
4. `run_local.sh` の代わりに、次のように動かします。

   ```bash
   docker compose -f compose.robot.yaml run --rm --no-deps follow python3 -m voice_ltl.robot_check                                 # check
   docker compose -f compose.robot.yaml run --rm --no-deps -e GO2_OBSTACLE_AUTHORITY=pc follow python3 -m voice_ltl.sensor_check  # sensors
   docker compose -f compose.robot.yaml run --rm --no-deps follow ros2 topic list --no-daemon --spin-time 3                     # ROS 2 の道具
   docker compose -f compose.robot.yaml up                                                                                       # follow
   ```

- コンテナの DDS の設定は、どのコマンドの前にも読む `~/unitree_ros2/setup.sh`（中身は `docker/unitree_setup.sh`）が決めます。`RMW_IMPLEMENTATION` は `rmw_cyclonedds_cpp`、`CYCLONEDDS_URI` は `env.txt` の `GO2_IFACE` から [§5](#5-dds-の設定run_localsh-が決めます) と同じ XML を作ります。`ROS_DOMAIN_ID` は決めません（0 番）。
- コンテナは PC の `~/.bashrc` を読みません。ただし `network_mode: host` なので、PC で動いている ROS 2 のノードは見えます（[§2](#2-pc-で確かめること) の 2）。
- `-f compose.robot.yaml` を忘れると、シミュレーション用の `compose.yaml`（`SIM=1`・bridge のネットワーク）で動き、Go2 は見えません（`robot_check` は「SIM=1 で動いています」と出します）。
- ページのポートは `env.txt` の `GO2_UI_PORT` で決めます（`.env` やシェルの変数は使いません）。
- `env.txt` があるフォルダで `docker compose config` を実行しないでください（`env.txt` の中身が画面に出ます）。設定の文法だけ確かめたいときは、出力を捨てます：`docker compose -f compose.robot.yaml config > /dev/null`

## 5. DDS の設定（run_local.sh が決めます）

`run_local.sh`（中身は `voice_ltl/local.py`）は、モードごとに次の値を決めてから起動します。`RMW_IMPLEMENTATION` は、どのモードでも `rmw_cyclonedds_cpp` です。

| 値 | `follow`・`check`・`sensors`（実機） | `follow-fake`・`test`（シミュレーション） |
|---|---|---|
| `SIM` | `0` | `1` |
| `ROS_DOMAIN_ID` | `0`（Go2 と同じ） | `73` |
| `CYCLONEDDS_URI` | `<CycloneDDS><Domain><General><Interfaces><NetworkInterface name="<GO2_IFACE>" priority="default" multicast="default"/></Interfaces></General></Domain></CycloneDDS>` | `lo` だけ（127.0.0.1、マルチキャストなし） |
| `GO2_OBSTACLE_AUTHORITY` | `follow` はいつも `go2`、`sensors` はいつも `pc`、`check` は `go2`（`env.txt` で変えられる） | `pc` |
| `GO2_LIDAR_PROFILE` | `go2`（Go2 のモデルの LiDAR の取り付け。`env.txt` で変えられる） | `simulation` |
| `GO2_IFACE` | 要る（空なら起動しない） | 使わない |

XML は公式 unitree_ros2 の `setup.sh` と同じで、差し口の名前だけを `GO2_IFACE` から入れます。Go2 の CycloneDDS は 0.10.2 です（公式）。PC の Humble の `rmw_cyclonedds_cpp` をそのまま使います（公式の手順でも、Humble では CycloneDDS のビルドを飛ばせます）。

シミュレーションから実機へ切り替えるときに変わるのは、モードだけです。コードは同じです。

| | シミュレーション | 実機 |
|---|---|---|
| 起動 | `bash scripts/run_local.sh follow-fake`・`docker compose --profile fake up`・`SIM_KIND=gazebo docker compose --profile gazebo up -d` | `bash scripts/run_local.sh follow`（Docker なら `docker compose -f compose.robot.yaml up`） |
| ページの表示（ボタンの上） | 「UWB 追尾・シミュレーション」 | 「UWB 追尾・障害物判定は Go2 本体」 |
| UWB リモコン | にせ（地図をクリック・ドラッグで動かす） | 本物（`/uwbstate`） |
| 障害物 | PC が LiDAR の点群で見て、よける向きを選ぶ | Go2 本体の障害物回避 |
| 前のカメラ | Gazebo を `GO2_SIM_CAMERA=1` で起動したときだけ | Go2 の動画サービス（実機で未確認） |
| ページの待ち受け | 127.0.0.1:`GO2_UI_PORT`（compose では、Docker がホストの 127.0.0.1:`GO2_UI_PORT` に公開） | 127.0.0.1:`GO2_UI_PORT` |
| Go2 を待つ秒数 | 5 秒（`SIM_KIND=gazebo` では 90 秒） | 5 秒（変えるときは `env.txt` に `GO2_WAIT_READY_S=`） |

## 6. 動かす前の確かめ（この順に）

手順 1〜5 は、追尾を起動する前にします。どれも Go2 には何も送りません。

1. **ping：** `ping -c 3 192.168.123.161` で返事が来ること（[§3](#3-pc-の有線の設定) の手順 4）。
2. **まとめて確かめる（`robot_check`）：**

   ```bash
   bash scripts/run_local.sh check
   ```

   1 行ずつ［OK］［注意］［だめ］が出ます。［だめ］には直し方が付きます。最後が「全部 OK です。追尾（bash scripts/run_local.sh follow）を起動できます。」なら次へ進みます（終了コードは、［だめ］が無ければ 0、あれば 1）。見ることは次のとおりです。

   | 見ること | ［OK］になる条件 |
   |---|---|
   | 設定 | 実機向け（`SIM=0`）で動いている・`GO2_IFACE` がある・`ROS_DOMAIN_ID` が 0 か空・RMW が CycloneDDS・`CYCLONEDDS_URI` が `GO2_IFACE` の差し口を指す（URI の中身は出しません） |
   | 差し口 | その名前の差し口があり、オンで、リンクがあり（ケーブルと Go2 の電源）、マルチキャストができ、`192.168.123.0/24` の IPv4（`.161` 以外）がついている |
   | `/sportmodestate` | 5 秒（`--seconds` で変えられる）の間に届いた回数と、最後の `error_code` と姿勢 |
   | `/utlidar/cloud` | 5 秒の間に届いた回数。障害物の判定を Go2 本体に任せる設定（`GO2_OBSTACLE_AUTHORITY=go2`）では、届かなくても［注意］です |
   | `/api/sport/request` | 受け手（Go2 の運動の制御）がいて、ほかの送り手がいない。指令を送っていない待機中の DDS の送り手は、［注意］として数を出します |

   設定と差し口に［だめ］があれば、ROS 2 を起動せずに終わります。トピックの確かめを偽の Go2 で 4 秒流したときは、次のようでした（実機の回数は違います）。

   ```
   ［OK］ /sportmodestate：4 秒で 195 回（49 Hz）
   ［OK］ error_code 1004（伏せ）
   ［OK］ /utlidar/cloud：4 秒で 40 回（10 Hz）
   ［OK］ /api/sport/request の受け手（Go2 の運動の制御）：1
   ［OK］ /api/sport/request のほかの送り手：なし
   ```
3. **ROS 2 で見る：** 端末で `run_local.sh` と同じ設定にしてから、ROS 2 の道具を使います（`enp3s0` は `env.txt` の `GO2_IFACE` と同じ名前にします）。

   ```bash
   source /opt/ros/humble/setup.bash
   source ~/unitree_ros2/cyclonedds_ws/install/setup.bash
   export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
   export ROS_DOMAIN_ID=0
   export CYCLONEDDS_URI='<CycloneDDS><Domain><General><Interfaces><NetworkInterface name="enp3s0" priority="default" multicast="default"/></Interfaces></General></Domain></CycloneDDS>'
   ```

   ```bash
   ros2 topic list --no-daemon --spin-time 3
   ros2 topic echo --once /sportmodestate
   ros2 topic echo --once --no-arr /utlidar/cloud
   ```

   - `topic list`：`/sportmodestate`・`/utlidar/cloud`・`/api/sport/request` が出れば、Go2 が見えています（公式の文書には、ほかに `/lf/sportmodestate`・`/lowstate`・`/wirelesscontroller` なども載っています。[ROS2 Services](https://support.unitree.com/home/en/developer/ROS2_service)）。`/parameter_events` と `/rosout` しか出なければ、Go2 が見えていません（[§8](#8-困ったとき)）。
   - `echo --once /sportmodestate`：`error_code`・`imu_state`・`position` などが 1 通出て終わります。
   - `echo --once --no-arr /utlidar/cloud`：点の並びを省いて 1 通出ます。`frame_id: utlidar_lidar` です（公式）。
4. **姿勢の値（`error_code`）を確かめる（必須）：** 追尾のページは `/sportmodestate` の `error_code` で Go2 の姿勢を知ります。対応は `nl_control/go2_nl_control/actions.py` の `_ERROR_CODE_TO_STATE` で、公式の表（[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0)）から作ったものです（実機では未確認）。リモコンで Go2 を「立つ → 座る → 立つ → 伏せる」の順にして、そのたびに値を見ます（手順 3 と同じ設定の端末で）。

   ```bash
   ros2 topic echo /sportmodestate --field error_code
   ```

   **error_code の表：**

   | 姿勢 | 表の値 |
   |---|---|
   | 立つ（歩ける立ち方） | 1013（歩いている間は 1015。100・1016・1017・2010 も立ち） |
   | 座る（おすわり） | 1007 |
   | 伏せる | 1001・1004・2006 |

   - 2010 は ClassicWalk に入っている間の値です。追尾のページは立たせるたびに ClassicWalk にするので、立っている間は 2010 になるはずです（実機で未確認。[classic_walk.md](classic_walk.md)）。
   - 1002 は StandUp の直後の「歩けない立ち方」（Standing Lock）なので、わざと「不明」にしています。
   - 追尾のページは、伏せ（1001・1004・2006）と Standing Lock（1002）からだけ立たせます（1002 からは BalanceStand から続けます）。おすわりや表にない値のときは「リモコンで Go2 を伏せさせてから立たせてください」と出ます。
   - 表と違う値が出たら、そのときの姿勢と値を書き留めて知らせてください。
5. **LiDAR を確かめる：** 実機の追尾は、移動してよいかを Go2 本体に任せるので、PC の LiDAR の判定では止まりません。それでも、ページの地図の障害物（LiDAR 点群）は、この取り付けの値で描きます。Go2 をリモコンで立たせ、前と後ろを 1 m 以上空けてから、次を実行します。

   ```bash
   bash scripts/run_local.sh sensors
   ```

   `sensors` は、Go2 のモデルの LiDAR の取り付け（x=0.28945 m、z=−0.046825 m、pitch=2.8782 rad。`voice_ltl/perception_config.py` の `go2`）と、床の平面の除去を使います。床は、傾き・高さ・広がり・支える点の数を確かめられたときだけ除きます。配線や壁を一律には無視しません。
   `前方 なし — ｜ 後方 なし —` のような 1 行が 0.5 秒ごとに出ます。Ctrl+C で終わります。距離は胴の中心（前足と後ろ足の真ん中）から測った値です。高さ 20〜40 cm ほどの箱を Go2 の正面（真後ろ）に置いて、次のとおりになるか見ます。

   | 箱の手前の面の位置（胴の中心から） | 出るはずの表示 |
   |---|---|
   | 前 0.4 m（頭の先から数 cm） | `前方 あり 0.40 m` 前後 |
   | 前 0.8 m | `前方 なし 0.80 m` 前後 |
   | 後ろ 0.4 m（お尻から数 cm） | `後方 あり 0.40 m` 前後 |
   | 後ろ 0.8 m | `後方 なし 0.80 m` 前後 |
   | 何も置かない | `前方 なし — ｜ 後方 なし —` |

   0.5 m より近いと「あり」、0.7 m より遠くなると「なし」に戻ります（その間は前の判定のまま）。0.4 m の次に 0.8 m を試すと、「あり」から「なし」に戻るのも確かめられます。左側の配線も判定の範囲に入れば、障害物として残ります。

   - **前が合わないとき**（箱を置いても「なし」、何も無いのに「あり」、距離が大きくずれる）：LiDAR の取り付けの値が合っていません。`--lidar-x`（前後のずれ [m]）・`--lidar-z`（高さのずれ [m]）・`--lidar-pitch`（y 軸まわりの傾き [rad]）で値を変えて試します。`run_local.sh` はこのオプションを渡さないので、手順 3 と同じ設定の端末で、このフォルダから流します。

     ```bash
     export PYTHONPATH="$PWD:$PWD/nl_control"
     GO2_LIDAR_PROFILE=go2 GO2_OBSTACLE_AUTHORITY=pc .venv/bin/python -m voice_ltl.sensor_check --lidar-x 0.29 --lidar-z -0.05 --lidar-pitch 2.88
     ```

     Docker なら `docker compose -f compose.robot.yaml run --rm --no-deps -e GO2_OBSTACLE_AUTHORITY=pc follow python3 -m voice_ltl.sensor_check --lidar-x …` です。
     既定の値は、Unitree の Go2 のモデル（`go2_description`）の LiDAR の取り付け（頭の下に上下逆さ）です（[docs/reference/gazebo_feasibility_jazzy.md](reference/gazebo_feasibility_jazzy.md)）。何も無いのに「あり」で床が映っているなら、`z_min` を上げます。
     合う値が見つかったら、`voice_ltl/perception_config.py` の `go2` の値（`lidar_x`・`lidar_z`・`lidar_pitch`）に書きます。`sensors` と追尾は、この値を使います。書いたら、もう一度 `bash scripts/run_local.sh sensors` で確かめます。`tests/test_real_ground.py` が今の `lidar_pitch` を見ているので、一緒に直します。
   - **後ろが見えないとき：** 実機の LiDAR は頭の下にあるので、真後ろは胴体の陰になるかもしれません。追尾は前進と旋回だけで、後ろ・横へは動きません。後ろが見えなくても、追尾の動きには関わりません。
   - **rviz2 で点群を見たいとき：** PC に ROS 2 Humble があるので、`sudo apt install ros-humble-rviz2` で入れて使えます。手順 3 と同じ設定の端末で `rviz2` を起動し、Fixed Frame を `utlidar_lidar` にして `/utlidar/cloud` を PointCloud2 で表示します。Docker のイメージには rviz2 が入っていません。

   `sensors` は `/api/sport/request` の送り手として見えるので、動かしたまま追尾を起動すると「別のプログラム」として断られます。終わってから手順 6 に進みます。
6. **起動して、ページで Go2 の様子を見る：** Go2 はリモコンで伏せさせておきます。

   ```bash
   bash scripts/run_local.sh follow
   ```

   ログに `UWB 追尾のページ: http://localhost:8810` が出たら、PC のブラウザで開きます（ほかの PC からは開けません。127.0.0.1 だけで待ち受けます）。まだ何も押さずに、次を見ます。

   - ボタンの上に「UWB 追尾・障害物判定は Go2 本体」と出る。
   - 地図に Go2（矢印）とリモコン（青い点）が出る。意図したリモコンだけを少し動かすと、青い点と「距離・相対方向」が変わる。
   - 起動のとき、Go2 が 5 秒で見つからなければ「Go2 が見つかりません …」、ほかの送り手がいれば「… 別のプログラムがあります」、本体の回避がオフなら「Go2本体の障害物回避が無効です。…」で止まります（[§8](#8-困ったとき)）。

   見えたら「Go2 を立たせる」を押します。StandUp → BalanceStand → ClassicWalk を送り、「Go2 が立ちました」と出ます。2 秒たっても ClassicWalk（2010）にならなければ、「… ClassicWalk に入りませんでした（Go2 のソフトが V1.1.6 より前かもしれません）」が付きます（追尾は止めません）。そのあと [§7](#7-安全の注意) に従って「リモコン追尾を開始」を押します。

## 7. 安全の注意

- **伏せから始めます。** リモコンで Go2 を伏せさせてから（`error_code` が 1001・1004・2006 のどれか）追尾を起動します。最初に押すのは「Go2 を立たせる」です。
- 前方 1 m と周りを空けてください。人・物・段差から離した、平らな床で動かします。
- Unitree のリモコンを持った人が、必ずそばにいてください。
- **少しずつ：** 最初は「Go2 を立たせる」と「歩行・旋回を止める」だけで動きを確かめます。次に「リモコン追尾を開始」を押し、UWB リモコンを持った人がゆっくり離れます。Go2 はリモコンの約 1 m 手前で止まり、前進は最大 0.4 m/s です。
- **すぐ止める：**
  1. ページの「歩行・旋回を止める」：StopMove を送り、Go2 の速度データで止まったかを確かめます（その場で止まり、立ったまま）。確かめられなければ「Go2 の停止を確認できません。純正リモコンで非常停止してください」と出ます。
  2. 追尾の端末で Ctrl+C：StopMove を 3 回送り、本体の API 操作モードを解除してから終わります。
  3. **Unitree のリモコン：** このアプリとは別に、Go2 に直接届きます。このアプリは、リモコンを効かなくする指令（SwitchJoystick）を送りません。ただし追尾の間は本体の API 操作モード（UseRemoteCommandFromApi）なので、リモコンの移動の入力が今までどおり効くかは実機で未確認です。いちばん強い止め方はダンピング（公式の Damp：全関節が止まりダンピング状態になる、非常停止用。[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0)）です。リモコンのボタンの組み合わせは、Go2 の取扱説明書で確かめておきます（「L2 長押し + B」と書いた資料もありますが、公式の文書ではまだ確かめていません）。立っているときにダンピングにすると、脚の力が抜けて体が床に落ちます（実機で未確認）。
- **ひとりでに止まるとき：** UWB の測位が途切れると、その場で止まって待ちます。ブラウザとの通信が 3 秒途切れるか、ブラウザを閉じると、追尾をやめて StopMove を送ります。
- **ケーブルが抜けたとき・PC が止まったとき：** 公式によると、Go2 は最後の Move を 1 秒保ちます（V2.0 の Move の説明）。追尾は `/sportmodestate` が 0.5 秒途切れると止めようとしますが、ケーブルが抜けていると StopMove も届きません。リモコンで止めます（実機で未確認）。
- **この追尾は実機で未確認です。**

## 8. 困ったとき

実機では、指令を送っていない native DDS の送り手も、いくつか見えることがあります。`check`（`robot_check`）は受けている指令も見て、待機中の DDS の送り手は［注意］として出します。
Go2 本体に障害物の判定を任せるときは、Go2 の中が出す Sport の指令を PC の競合とは分け、回避 API のほかの指令を見ます。Sport API の側では、起動の後に増えた送り手やほかの ROS のノードを断ります。
回避 API の SwitchGet（1002）は Go2 からも周期的に届く状態の照会なので、競合に入れません。回避 API では、送り手の数ではなく、実際の移動・設定の変更などの操作の要求を見ます。Sport API の 1002（BalanceStand）は別の命令なので、この例外に入りません。
追尾の間にほかの操作の指令を受けると、「… 制御を停止します」と出して止まります。これは同時の操作を安全にまとめる仕組みではありません。アプリ・リモコン・ほかのプログラムで同時に操作しないでください。

| 様子 | 確かめること |
|---|---|
| `ping 192.168.123.161` が返らない | ケーブル、Go2 の電源（起動し切るまで待つ）、差し口の IPv4（`ip -br addr`）。設定の後に PC を再起動したか（公式の勧め）。AIR・PRO には有線の差し口がありません |
| 「env.txtのGO2_IFACEに有線LAN名を設定してください。」 | `env.txt` の `GO2_IFACE=` に差し口の名前を書きます（[§4](#4-アプリを-pc-で用意する)） |
| ping は返るのに、`ros2 topic list` に `/parameter_events`・`/rosout` しか出ない／「Go2 が見つかりません」 | **差し口の取り違え：** `env.txt` の `GO2_IFACE` が、`ip -br addr` で `192.168.123.x` がついた差し口と同じ名前か。**ドメイン：** ROS 2 の道具を使う端末の `ROS_DOMAIN_ID` が 0 か（[§6](#6-動かす前の確かめこの順に) の手順 3）。**Docker のとき：** `-f compose.robot.yaml` で起動したか（無いと bridge のネットワークで、Go2 は見えません）。`robot_check` の［だめ］を順に直します |
| 差し口は合っているのに見えない（マルチキャスト） | `ip link show enp3s0` に `MULTICAST` があるか（無ければ `sudo ip link set enp3s0 multicast on`）。間にスイッチやハブを挟んでいれば、直結で試します |
| ファイアウォール | `sudo ufw status` が `active` なら、Go2 の網からの受信を許します：`sudo ufw allow in on enp3s0 from 192.168.123.0/24`。ほかのファイアウォール（`firewalld` など）も同じように、有線の差し口からの UDP を通します |
| `docker context show` が `desktop-linux` | Docker Desktop です。`docker context use default` で Docker Engine に切り替えます（[§4](#4-アプリを-pc-で用意する) の Docker を使うとき） |
| `/sportmodestate` は届くのに `/utlidar/cloud` が届かない | `ros2 topic list` に `/utlidar/cloud` があるか、`ros2 topic hz /utlidar/cloud` で届く速さを見ます（Ctrl+C で終わります）。届かなければ、Go2 のソフトの版と一緒に書き留めて知らせてください（実機で未確認）。追尾の動きは本体に任せるので止まりませんが、ページの点群は出ません |
| 「`/api/sport/request` に指令を送っている別のプログラムがあります」 | 追尾・`sensors`・PC で動いている ROS 2 のプログラム（Unitree の例など）を終了します。どれも動かしていないのに見えるなら、`robot_check` の送り手の数を書き留めて知らせてください。Go2 の側に送り手が見えるなら、今のままでは追尾は起動できません（実機で未確認） |
| 「Go2本体の障害物回避が無効です。…」 | Unitree のアプリで、Go2 本体の障害物回避をオンにしてから起動します |
| 「Go2の障害物回避サービスに接続できません。…」／「Go2本体の障害物回避サービスが応答しません …」 | 回避のサービスに要求と応答が届いていません。Go2 のソフトの版を書き留めて知らせてください（実機で未確認） |
| `robot_check` で「受け手がいません」 | Unitree のアプリの「デバイス → サービスの状態」で、運動の制御のサービス（`mcf`。V1.1.6 より前は `sport_mode`）が止まっていないか。公式 Quick Start は、低レベル制御の例のためにこれを止める手順を書いていますが、このアプリは高レベルの窓口を使うので、止めてはいけません |
| 「UWB リモコンの測位が届いていません」／「UWB リモコンを見失いました。止まって待っています」 | UWB 追従用リモコンがペアリング済みで電源が入っているか。Unitree の標準追尾を解除したか。地図の青い点が出ているか |
| 姿勢が「不明」／「リモコンで Go2 を伏せさせてから立たせてください」 | [§6](#6-動かす前の確かめこの順に) の手順 4 の表と、実際の `error_code` を比べます |
| 「ClassicWalk に入りませんでした …」 | Go2 のソフトが V1.1.6 より前かもしれません（[classic_walk.md](classic_walk.md)）。追尾はそのまま続けられます |
| 時刻 | アプリは Go2 の時刻（メッセージの stamp）を使わず、受け取ったときの PC の時計で数えます（`voice_ltl/ros_link.py`）。PC と Go2 の時計を合わせる必要はありません |

## 9. 未確認のこと

- **実機の LiDAR：** 取り付けの値（`lidar_x`・`lidar_z`・`lidar_pitch`）と、前方・後方の物が見えるかは未確認です（[§6](#6-動かす前の確かめこの順に) の手順 5）。
- **実機の `error_code`：** 姿勢と `error_code` の対応、ClassicWalk の間の 2010 が実機に合うかは未確認です（[§6](#6-動かす前の確かめこの順に) の手順 4、[classic_walk.md](classic_walk.md)）。
- **実機との有線の接続：** この手順（固定の IPv4・`GO2_IFACE`・`robot_check`）は、実機で通していません。`robot_check` のトピックの確かめは偽の Go2 でだけ流し、設定と差し口の確かめはテストの値でだけ確かめました。Go2 のソフトの版（V1.1.6 の前と後）でこのアプリの `api_id` が通るか、Go2 の側に `/api/sport/request` の送り手が見えないか、リモコンのダンピングのボタン、ケーブルが抜けたときの動き、x86_64 の PC でのイメージのビルドも未確認です。
- **追尾：** UWB の測距と方位、本体の障害物回避（SwitchGet・UseRemoteCommandFromApi・回避の Move）、API 操作モードの間のリモコンの効き方、前のカメラ（videohub）は、実機で試していません。
- **`compose.robot.yaml`：** Docker で動かす道は、実機で試していません。
