# 偽の Go2 と Gazebo で追尾を試す

コマンドだけなら [README](../README.md#シミュレーションで試す) にあります。

追尾のページ（`voice_ltl/follow.py`）は、シミュレーションでは、にせ UWB リモコン（`sim/fake_uwb.py`）を同じプロセスで動かします。ページの地図をクリック・ドラッグすると、リモコンが動きます。
障害物は PC が LiDAR の点群で見て、よける向きを選びます（実機では Go2 本体の障害物回避に任せます。[real_robot.md](real_robot.md)）。

## 偽の Go2 で試す

Linux PC（Docker なし）：

```bash
bash scripts/run_local.sh follow-fake    # 偽の Go2 と追尾のページ。Ctrl+C で両方終わる
```

Mac（Docker）：

```bash
docker compose --profile fake up         # 追尾のページ（follow）と、偽の Go2（sim）を起動
```

1. ブラウザで <http://localhost:8810> を開きます。ボタンの上に「UWB 追尾・シミュレーション」と出ます。
   - ポートを変えたいとき、Docker では `GO2_UI_PORT` を渡します（例：`GO2_UI_PORT=8811 docker compose --profile fake up`）。シェルの環境変数でも、compose.yaml と同じ場所に置いた `.env` の `GO2_UI_PORT=8811` でも構いません。ホスト側は 127.0.0.1 だけに公開します。
   - Linux PC（Docker なし）では、`env.txt` の `GO2_UI_PORT=` で変えます。
2. 「Go2 を立たせる」を押します。偽の Go2 は伏せから始まります。StandUp → BalanceStand → ClassicWalk を送り、「Go2 が立ちました」と出ます（[classic_walk.md](classic_walk.md)）。
3. 地図をクリックかドラッグして、リモコンを置きます。白い丸がリモコンの本当の位置、青い点が UWB の測距と方位から求めた推定位置です。
4. 「リモコン追尾を開始」を押します。Go2 はリモコンの方を向いて歩き、約 1 m 手前で止まります。リモコンを動かすと、ついて行きます。

**箱と椅子：** 偽の Go2 にも Gazebo にも、初めから箱（`box_1`、(2.5, 1.5)）と椅子（`chair_1`、(2.5, −1.5)）が置いてあります。座標は odom（最初の位置が原点、x は最初の前、y は左）なので、最初の向きから見て、箱は左前、椅子は右前です。

- 箱と椅子は LiDAR に写るので、地図に障害物の点として出ます（赤：Go2 から 0.9 m 以内、橙：1.5 m 以内、灰：それより遠い）。
- リモコンを箱の向こうに置くと、追尾のページは空いている向きを選んで回り込みます（「障害物を左によけて、リモコンへ向かっています」など）。緑の矢印が、進もうとしている向きです。
- 体の中心から 0.5 m より近くに物があると前へは進まず、その場で向きを変えます（「前に障害物があるため、向きを変えています」）。回り込める向きが無ければ止まります（「回り込める道が見つかりません。止まっています」）。

**箱を足す・どける：** 偽の Go2 と Gazebo は `/sim/obstacles` で箱を出し入れします（`front`・`back`・`clear`）。Docker のときは、次のように送ります。

```bash
docker compose run --rm --no-deps follow ros2 topic pub --once /sim/obstacles std_msgs/msg/String '{data: "{\"cmd\":\"front\"}"}'
```

箱は Go2 の今の位置から 1.2 m 前（`back` なら後ろ）に出ます。`clear` でどけるのは、こうして足した箱だけです（`box_1`・`chair_1` は残ります）。

止め方は 3 つあります。

- 画面上部の「歩行・旋回を止める」（StopMove を送り、Go2 の速度で止まったかを確かめます。立ったまま）
- 端末で Ctrl+C
- `docker compose --profile fake down`（全部止める）

`--profile fake` を付けずに `docker compose up` だけだと、追尾のページだけが起動し、5 秒で「Go2 が見つかりません」で止まります。

## Gazebo で試す

物理シミュレーション（Gazebo Harmonic）の中の Go2 を、実機と同じ窓口（`/api/sport/request`・`/sportmodestate`・`/utlidar/cloud`）で動かします。追尾のページ（follow）は ROS 2 Humble、gazebo のコンテナは ROS 2 Jazzy です。にせ UWB リモコンは、偽の Go2 のときと同じく、追尾のページの中で動きます。

**起動と止め方**

```bash
docker compose --profile gazebo build gazebo             # 初回だけ（Gazebo と controller のビルドで時間がかかります）。イメージは go2-voice-ltl-gazebo:patch-0005
SIM_KIND=gazebo docker compose --profile gazebo up -d    # Gazebo と追尾のページ（follow）を一度に起動
docker compose logs -f follow                            # 「UWB 追尾のページ: http://localhost:8810」が出たら開く
docker compose --profile gazebo down                     # 全部止める
```

- 追尾のページは、Gazebo の Go2 が用意できるまで最長 90 秒待ってから、ページを開きます（`SIM_KIND=gazebo` のときの既定。Gazebo が用意できるまでは、数秒から 40 秒ほど）。待つ秒数は `GO2_WAIT_READY_S` で変えられます（例：`GO2_WAIT_READY_S=150 SIM_KIND=gazebo docker compose --profile gazebo up -d`）。
  - compose では、`GO2_WAIT_READY_S` はシェルの環境変数か `.env` から取ります。`env.txt` に書いても効きません（`env.txt` の値が効くのは `run_local.sh` と `compose.robot.yaml` です）。
- 90 秒待っても見つからなければ、追尾のページは「Go2 が見つかりません」で止まります（`docker compose ps` で follow が出ていない）。Gazebo のログ（`docker compose logs gazebo`）を確かめてから、もう一度 `SIM_KIND=gazebo docker compose --profile gazebo up -d` を実行してください。
- 念のための別の方法：2 段に分けて起動することもできます。先に `docker compose --profile gazebo up -d gazebo` で Gazebo だけを起動し、Go2 と controller が用意できるまで 40 秒ほど待ってから、`SIM_KIND=gazebo docker compose --profile gazebo up -d follow` で追尾のページを起動します。
- 追尾のページ：<http://localhost:8810>。使い方は偽の Go2 と同じです。
- Gazebo の画面：<http://localhost:6080/vnc.html?autoconnect=1>（noVNC）。GPU が無いのでソフトウェアで描き、カクつきます。右下の % が実時間に対する速さ（real-time factor）です。この Mac では 0.68〜0.88 でした（`/clock` の進み ÷ 実際の時間。[gazebo_turn_fix.md](reference/gazebo_turn_fix.md)）。
- 追尾のページが Gazebo を見つけるときに、標準エラーに `serdata.cpp:384` のエラーが出ますが、データは届いています（Humble と Jazzy で、ノードの名前を伝える型が違うため）。
- `SIM_KIND=gazebo` は、Go2 を待つ秒数の既定を 90 秒にするだけです。動かし方は偽の Go2 と同じです。
- 起動するときに `GO2_SIM_CAMERA=1` を付けると、Go2 の前のカメラ（480×270・5 Hz）が付き、追尾のページに映像が出ます（例：`GO2_SIM_CAMERA=1 SIM_KIND=gazebo docker compose --profile gazebo up -d`）。描画の分だけシミュレーションが遅くなります（手元の Mac で RTF 0.78 → 0.6 程度）。

**箱と椅子**

Gazebo を起動すると、橋渡しが箱 `box_1`（50 cm 角）を (2.5, 1.5) に、椅子 `chair_1`（座面 45 cm、背もたれつき）を (2.5, −1.5) に置きます。箱の足し方は偽の Go2 と同じです（`/sim/obstacles`）。

**Gazebo で本当に動くものと、ふりのもの**

| 指令 | Gazebo での扱い |
|---|---|
| 立つ（StandUp → BalanceStand） | 本当に立つ |
| ClassicWalk | ふり：止まって少し待ち、`/sportmodestate` の立ち・歩き（1013・1015）を 2010 にする。歩き方は変えない（[classic_walk.md](classic_walk.md)）。Gazebo の Go2 は階段を登れません |
| 前進・旋回（Move・StopMove） | 本当に歩く・回る。追尾のページは LiDAR の点群で箱を見て、よける向きを選ぶ |
| 伏せる・おすわり・ジェスチャー | 追尾のページは送りません（橋渡しは、伏せは本当に、おすわりは伏せで代用し、ジェスチャーは立ったまま待つだけで受けます） |

Gazebo のログには、ふりのとき「（Gazebo では再現なし）」などと出ます。

**転んだとき**

- 立っているはずの Go2 が Gazebo の中で転ぶと（胴の |roll| か |pitch| が 1.0 rad を超えるか、胴の高さが 0.15 m 未満）、橋渡しは `error_code` を 1001（伏せ）にして、速度を 0 にします。Gazebo のログに「（Gazebo で転びました）」と出ます。追尾のページからは Go2 が伏せたように見え、追尾は「Go2 を立たせてから追尾を開始してください」で止まります。
- 起き上がらせる仕組みはありません。転んだ後は StopMove のほかの指令を断るので、`docker compose --profile gazebo restart gazebo` で Gazebo を起動し直してください（Go2 は伏せた姿勢で出直します）。そのあと、ページの「Go2 を立たせる」からやり直します。

**「Go2 を立たせる」の後も伏せたままのとき**

- 2026-11-11、Mac が重いとき（ほかの Gazebo が CPU を 310 % 使い、RTF 0.4〜0.6）に、立つ指令がすぐ終わったことになり、その後の前進・旋回が終わらずに止まりました（声のページのころのことです）。Go2 は伏せたまま（胴の高さ 0.15 m）で、`error_code` は 1013 でした。
- 原因：橋渡しは controller の状態を確かめず、見積もりの時刻で command を送っていました（2・2 の後、伏せの 1.8 秒 + 0.2 秒で 4）。controller の伏せ（fixed down）が見積もりより長くかかり、伏せが終わる前に届いた 4 が、残っていた 2 を上書きしました。伏せは 4 を無視するので、controller は伏せのまま動きません。
- 今の橋渡しは、controller が `/rosout` に出す `Switched from <a> to <b>` をすべて受け、確かめた状態からだけ次の command を送ります（脱力・伏せからは 2、立つからは 4）。伏せ・立つに入った知らせからは 2.0 秒（シミュレーションの時間）たってから送ります（伏せ・立つは入って 1.8 秒は次へ行かないため）。2.8 秒たっても切り替わりの知らせが来なければ送り直します（待つ時間は送り直すたびに倍。送るのは合わせて 3 回まで。だめならあきらめてノートに書きます）。
- 知らせが遅れて届くときは、知らせに付いたログの時刻（`Log.stamp`）で、送り直した command がどの状態に届いたかを見て、そこから続けます。遅れを測った後は、送り直す前にその分も待ちます。StandUp などが来る前の切り替え（ほかの送り手）は、確かめた状態にするだけで何も送りません。
- controller が脱力・伏せの間は、立ち・歩きの `error_code`（1002・1013・1015）を返しません。Gazebo が遅くて（RTF がおよそ 0.5 より遅いと）、立ち上がりが追尾のページの待ち時間（StandUp の後 3 秒・BalanceStand の後 1 秒・ClassicWalk の後 2 秒）に間に合わないと、ページに「Go2 を立たせてから追尾を開始してください」と出ます。橋渡しは立ち上がりを続けているので、Gazebo のログに「controller の切り替え: … → fixed stand」か「… → trotting」が出てから、もう一度「Go2 を立たせる」を押してください。立っていれば ClassicWalk だけを送り、Standing Lock（1002）なら BalanceStand から続けます。
- Gazebo のログ（`docker compose logs gazebo`）には「controller の切り替え: fixed down → fixed stand」が出ます。待たせているときは「controller が fixed down のままなので、error_code は 1001 にしておきます…」、送り直すときは「…送り直します」、知らせが遅れているときは「command 2 は、controller が … に切り替わった後に届きました（/rosout の知らせが … 秒遅れています）…」、3 回でもだめなときは「…切り替わりません…。Gazebo を起動し直してください」、行き来が止まらないときは「…へ進まず、3 回戻りました…」と出ます。
- 前の橋渡しで伏せたまま止まった Gazebo は、`docker compose --profile gazebo restart gazebo` で起動し直せば直ります（controller が脱力から出直します）。

**回ると転ぶ件・揺れる件（controller のパッチ）**

そのままの unitree_guide controller（[legubiao/quadruped_ros2_control](https://github.com/legubiao/quadruped_ros2_control)）には、Gazebo の Go2 を転ばせる誤りがあり、ビルドのときに `docker/patches/` の 5 つのパッチを名前の順に当てて直しています（upstream は書き換えません）。

- 0001・0002：その場で 90 度回ると数秒で横に倒れていました。状態推定（Estimator）が胴の座標と世界の座標を混ぜていたのが原因です（記録は [docs/reference/gazebo_turn_fix.md](reference/gazebo_turn_fix.md)）。
- 0003：状態推定が、速度にかけたローパスの値をカルマンフィルタに書き戻していて（元の unitree_guide は書き戻しません）、推定の速さが約 0.14 秒遅れて小さく出ていました。0.22 m/s で歩き出すたびに胴が 0.6〜0.85 m/s まで出て、横の揺れ（roll）が育ち、歩き出し・旋回の終わり・角で転んでいました。
- 0004：歩くに入った最初の周期に足踏みを始めると、最長 0.225 秒、4 本の足がすべて浮くことがありました（立った後の最初の旋回で胴が落ちました）。4 本着いた状態から始めます。
- 0003・0004 の後、箱の一周は 2 組 10 回のうち 9 回転ばずに終わり（どちらの組も 3 回以上続けて）、旋回中の roll（95 %）は 0.23〜0.43 rad から 0.01〜0.05 rad に下がりました（記録は [docs/reference/gazebo_objects_e2e.md](reference/gazebo_objects_e2e.md) の「第 5 部」）。
- 0005：歩き方の周期（どの足を着き、どの足を振り出すか）を実際の時間で数えていたので、Gazebo が CPU 不足で止まると、止まった分だけ足の運びが先へ飛び、胴が跳ね上がって転ぶことがありました（0003・0004 の後の 10 回のうち 1 回）。周期を controller の時間（Gazebo ではシミュレーションの時間）で数えます。
  - Gazebo をわざと止めながら一周させると、0005 の前は 3 回とも転び、0005 の後は 3 回とも転びませんでした。0005 の後の組は一周 5/5・椅子 3/3 です（記録は同じファイルの「第 6 部」）。
- イメージは `go2-voice-ltl-gazebo:patch-0005` です。前のイメージは、作った Mac では残してあります：0001〜0004 の `go2-voice-ltl-gazebo:patch-0004`、0001・0002 の `go2-voice-ltl-gazebo:patch-0002`（前の `go2-voice-ltl-gazebo:dev` と同じイメージ）。`GO2_GAZEBO_IMAGE=go2-voice-ltl-gazebo:patch-0004 SIM_KIND=gazebo docker compose --profile gazebo up -d`（または `GO2_GAZEBO_IMAGE=go2-voice-ltl-gazebo:patch-0002 …`）で前のイメージで動きます。
  - **そのイメージがある Mac でだけ使えます。** このリポジトリの Dockerfile からは 0001〜0005 のイメージしか作れません。`GO2_GAZEBO_IMAGE` を付けたまま `docker compose --profile gazebo build` を流すと（イメージが無いときの `up` も）、0001〜0005 のイメージが付けたタグの名前で作られてしまいます。付けたまま `build` しないでください。
- Gazebo が CPU 不足で止まると、そのぶん動きが遅れます（0005 の後は、わざと止めた試験でも転びませんでした）。ほかのアプリ（音楽・写真の解析など）を止め、CPU に余裕を残すと速く進みます。

上の一周と椅子の記録は、声のページのころに測ったものです（声のページは、main のコミット `d84df3d` に残っています。README の「声のページ（旧）」）。

**Gazebo の結果は、実機の保証になりません**

脚を動かす中身が違います。実機の Go2 は本体の中の Unitree のソフトが歩かせますが、Gazebo では別のオープンソースの制御（unitree_guide controller）が歩かせます。窓口（トピック・`api_id`・`error_code`）は同じでも、歩き方・揺れ・止まるまでに進む距離・回る速さは違います。障害物も、実機では Go2 本体が判断し、Gazebo では PC が LiDAR の点群で判断します。Gazebo で確かめられるのは、追尾の指令の流れと、LiDAR で箱をよけることです。実機では [real_robot.md](real_robot.md) の手順で、立つ・止まるから確かめてください。
