# ClassicWalk と歩行モードの切り替え

follow は既定で Unitree の `ClassicWalk` を使います。位置地図の「歩行状態」に Go2 が返す状態名とコードを表示します。追尾を停止し、Go2 が立って静止したら「歩行モード変更」で ClassicWalk を有効・解除できます。切り替えが確認できた設定は今回の起動中の追尾に使います。

## 公式の説明

[Motion Services Interface V2.0](https://support.unitree.com/home/en/developer/Motion_Services_Interface_V2.0)（Go2 EDU、ソフト V1.1.6 以上。V1.1.6 は 2025-05-12）：

- `ClassicWalk(true)` で入ります。AI の classic gait で、階段・砂利・芝生・滑りやすい床に強い歩き方です。
- 入っている間、`/sportmodestate` の `error_code` は 2010（Classic）です。
- 階段を降りることは書いてありません。
- `api_id` 2049 と `parameter` `{"data": true}` は、公式の `unitree_sdk2` の `sport_api.hpp` と同じです（2.0.0 から）。
- [About Go2](https://support.unitree.com/home/en/developer/about_Go2)：段は約 16 cm（AIR は約 15 cm）、坂は 40°（AIR は 30°）までです。

## いつ送るか

追従のページ（`voice_ltl/follow.py`）で ClassicWalk を選択中の動作は以下の通りです。

| とき | すること |
|---|---|
| 「立つ」（伏せから） | StandUp → BalanceStand → `ClassicWalk`（送った後に 2 秒待つ） |
| 「立つ」（もう立っていて、`error_code` が 2010 でない） | `ClassicWalk` だけを送って 2 秒待つ |
| 追尾を始めるとき | 2010 でなければ `ClassicWalk` を送り、2 秒待って 2010 かを確かめてから歩く |
| 追尾の間 | 0.5 秒ごとに見て、2010 でなければ `ClassicWalk` を送り直す（5 秒に 1 回まで。そのたびにログに出す） |

- 2 秒待っても 2010 にならないときは、ページに「ClassicWalk に入りませんでした（Go2 のソフトが V1.1.6 より前かもしれません）」と出します。追尾は止めません。
- 「立つ」の並びは `actions.ACTIONS["stand"]`（StandUp → BalanceStand → `actions.TO_CLASSIC`）です（`nl_control/go2_nl_control/actions.py`）。「歩行モード変更」で ClassicWalk を解除しているときは、最後の `TO_CLASSIC` を送りません（見守りの見回しで立つときも同じ）。
- ClassicWalk を解除するときは SDK の `ClassicWalk(false)` と同様に、`api_id` 2049 に `{"data": false}` を付けます。

## 偽の Go2 と Gazebo

偽の Go2（`sim/sim_core.py`）と Gazebo の橋渡し（`gazebo/bridge_core.py`）は、共通の `ClassicWalkState` で、立っているときの `ClassicWalk` を受け付けます。

- ジェスチャーと同じく止まって、少し待ちます。
- シミュレータでは立ち・歩きの状態コードを 1013・1015 と 2010 の間で切り替えます。歩行制御器は両モードで同じです。
- Gazebo の Go2 は、階段を登れません（平らな床を前提に歩く `unitree_guide` controller）。

## 実機で確かめていないこと

1. `ClassicWalk` のまま歩いている間も、`error_code` が 2010 のままか。歩いている間に 1015 などを返すと、追尾の間に 5 秒ごとに送り直します。
2. 歩いている途中に `ClassicWalk` を送り直したとき、Go2 が止まったりよろけたりしないか（偽の Go2 は 1 秒止まります）。
3. 伏せて立ち直した後も 2010 のままか。このアプリは、立つたびに送り直します。
4. Go2 本体の障害物よけを通した Move（`/api/obstacles_avoid/request`。実機の追尾はいつもこれ）でも、`ClassicWalk` のまま歩くか。
5. 切り替えに 2 秒で足りるか。
6. 階段の前で止まらないか。実機の追尾では、Go2 本体の障害物よけしだいです（シミュレーションのように PC の LiDAR で判定すると、段を前の物と見てよけます）。
