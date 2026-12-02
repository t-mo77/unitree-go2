# いつも ClassicWalk で歩く

Go2 は、いつも Unitree の公式の歩き方 `ClassicWalk` で歩きます。このアプリは Go2 を `ClassicWalk` にしてから、いつもどおり Move を送るだけです。段の上り下りは Go2 自身がします。

## 公式の説明

[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0)（Go2 EDU、ソフト V1.1.6 以上。V1.1.6 は 2025-05-12）：

- `ClassicWalk(true)` で入ります。AI の classic gait で、階段・砂利・芝生・滑りやすい床に強い歩き方です。
- 入っている間、`/sportmodestate` の `error_code` は 2010（Classic）です。
- 階段を降りることは書いてありません。
- `api_id` 2049 と `parameter` `{"data": true}` は、公式の `unitree_sdk2` の `sport_api.hpp` と同じです（2.0.0 から）。
- [About Go2](https://support.unitree.com/home/en/developer/about_Go2)：段は約 16 cm（AIR は約 15 cm）、坂は 40°（AIR は 30°）までです。

## いつ送るか

| とき | 送るもの |
|---|---|
| 「立つ」（伏せから） | StandUp → BalanceStand → `ClassicWalk`（送った後に 2 秒待つ） |
| 「立ち上がる」（おすわりから） | RiseSit → `ClassicWalk` |
| 新しい指示のとき、立っているのに `error_code` が 2010 でない | 計画の前に `ClassicWalk` を 1 回 |

- 3 つ目は、電源を入れて自分で立った Go2 や、リモコンで立たせた Go2 のためです。ログに「歩き方が ClassicWalk でない（error_code 1013）ので、ClassicWalk にします」と出ます。
- 追従のページの「立つ」も、同じ並びを送ります。
- `parameter` は、`Command` が `{"data": true}` を付けます。`{"data": false}` は送りません。
- ソフトが V1.1.6 より前の Go2 は、2049 を受け付けずに 1013 のままです。そのときも計画は動きます。指示のたびに 1 回送って、2 秒待つだけです。

## 偽の Go2 と Gazebo

偽の Go2（`sim/sim_core.py`）と Gazebo の橋渡し（`gazebo/bridge_core.py`）は、共通の `ClassicWalkState` で、立っているときの `ClassicWalk` を受け付けます。

- ジェスチャーと同じく止まって、少し待ちます。
- 歩き方は変えず、`/sportmodestate` に出す立ち・歩き（1013・1015）だけを 2010 にします。
- Gazebo の Go2 は、階段を登れません（平らな床を前提に歩く `unitree_guide` controller）。

## 実機で確かめていないこと

1. 伏せて立ち直した後や、ジェスチャーの後も 2010 のままか。ジェスチャーの後に変わると、同じ指示の中でその後に歩く分は `ClassicWalk` でないまま歩きます（次の指示で入れ直します）。
2. Go2 本体の障害物よけを通した Move（`GO2_OBSTACLE_AUTHORITY=go2`、既定）でも、`ClassicWalk` のまま歩くか。
3. 切り替えに 2 秒で足りるか。
4. 追従のページの UWB の追尾（UTrack）が、`ClassicWalk` のまま動くか。
5. 階段の前で止まらないか。`pc` のときはこのアプリの LiDAR の確かめが段を前の物と見て待ちます。`go2` のときは Go2 本体の障害物よけしだいです。
