# いつも ClassicWalk で歩く

Go2 は、いつも Unitree の公式の歩き方 `ClassicWalk` で歩きます。このアプリが作った歩き方ではありません。このアプリは Go2 を `ClassicWalk` にしてから、いつもどおり Move を送るだけです。段の上り下りは Go2 自身がします。

## 公式の説明

[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0) から（Go2 EDU、ソフト V1.1.6 以上。V1.1.6 は 2025-05-12 に出ました）：

- `ClassicWalk(true)` で入ります。`false` でやめると、Agile（`error_code` 100）になります。
- AI の classic gait です。複雑な地面に強く、階段・砂利・芝生・滑りやすい床を歩けます。歩く姿勢は安定しています。
- 入っている間、`/sportmodestate` の `error_code` は 2010（Classic）です。
- 階段を降りることは、公式の説明には書いてありません。

ほかの出どころ：

- `api_id` 2049 と `parameter` の形（`{"data": true}`）は、公式の `unitree_sdk2` の `sport_api.hpp`（`ROBOT_SPORT_API_ID_CLASSICWALK`）と同じです。SDK に入ったのは 2025-05-21 で、版 2.0.0 からです。
- [About Go2](https://support.unitree.com/home/en/developer/about_Go2) によると、登れる段は約 16 cm（AIR は約 15 cm）、坂は 40°（AIR は 30°）までです。

## いつ送るか

| とき | 送るもの |
|---|---|
| 「立つ」（伏せから） | StandUp → BalanceStand → `ClassicWalk(true)`。送った後に 3 秒・1 秒・2 秒待つ |
| 「立ち上がる」（おすわりから） | RiseSit → `ClassicWalk(true)`。3 秒・2 秒待つ |
| 新しい指示のとき、Go2 が立っているのに `error_code` が 2010 でない | 計画を作る前に `ClassicWalk(true)` を送り、2 秒待つ |
| 追従のページの「立つ」 | 上の「立つ」と同じ 3 つ |

- 3 つ目は、たとえば次の Go2 です。待つ間、ページには「Go2 の姿勢が決まるのを待っています」と出ます。ログには「歩き方が ClassicWalk でない（error_code 1013）ので、ClassicWalk にします」と出ます。
  - 電源を入れて自分で立った Go2
  - リモコンで立たせた Go2（立ち固め 1002 のときは、BalanceStand の後に送ります）
- `ClassicWalk(false)` は送りません。ふだんの歩き方に戻す言葉もありません。
- ソフトが V1.1.6 より前の Go2 は、2049 を受け付けずに 1013 のままです。そのときも計画は動きます。指示のたびに 1 回送って、2 秒待つだけです。
- `scripts/keyboard_velocity.py` と `scripts/demo_script.py` は、このアプリとは別の道具なので送りません。

## 偽の Go2 と Gazebo

- 偽の Go2（`sim/sim_core.py`）と Gazebo の橋渡し（`gazebo/bridge_core.py`）は、立っているときの `ClassicWalk` を受け付けます。
- 変えるのは `/sportmodestate` の `error_code` だけで、実機の表に合わせます。立ち・歩きの 1013・1015 を 2010 にします（`{"data": false}` なら 100）。歩き方は変わりません。
- Gazebo の Go2 は、階段を登れません。平らな床を前提に歩く `unitree_guide` controller で動いているからです。

## 実機で確かめていないこと

1. 伏せて立ち直した後や、座って立ち上がった後も `ClassicWalk` のままか。このアプリは、どちらの後も送り直します。
2. 挨拶・ダンスなどのジェスチャーの後も 2010 のままか。100 などに変わると、次の指示のときに送り直します。ただ、同じ指示の中でジェスチャーの後に歩くと、`ClassicWalk` でないまま歩きます。
3. Go2 本体の障害物よけを通した Move（`GO2_OBSTACLE_AUTHORITY=go2`、既定）でも、`ClassicWalk` のまま歩くか。
4. 切り替えにかかる時間。このアプリは 2 秒待ちます。
5. 追従のページの UWB の追尾（UTrack）が、`ClassicWalk` のまま動くか。
6. 階段の前で止まらないか。
   - `GO2_OBSTACLE_AUTHORITY=pc` のとき、このアプリの LiDAR の確かめは段を前の物と見て、待ちます。
   - `go2` のときは、Go2 本体の障害物よけしだいです。
