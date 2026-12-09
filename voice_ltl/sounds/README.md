# 声のファイル（追従の見守り）

| ファイル | 文 |
|---|---|
| `are_you_ok.wav` | 大丈夫ですか？ 聞こえたら、返事をしてください。 |
| `notified.wav` | ご家族に連絡しました。 |
| `are_you_ok_page.wav` | 大丈夫ですか？ 聞こえたら、返事をしてください。（追尾画面の機器用） |

16 kHz・モノラル・16 bit（Go2 のスピーカーのメガホン方式に合わせた形）。

**出典**：Open JTalk で合成。声は HTS Voice「NIT ATR503 M001」（Copyright (c) Nagoya Institute of Technology, Department of Computer Science）を使用。ライセンスは CC BY 3.0（https://creativecommons.org/licenses/by/3.0/）。

`are_you_ok_page.wav` は OpenRouter 経由で Kokoro 82M の日本語音声 `jf_alpha` を使い、同じ文を合成して WAV に変換したものです。

作り直すとき（コンテナで。イメージは変わらない）：

```bash
docker compose run --rm --no-deps app bash -c "apt-get update -qq && apt-get install -y -qq open-jtalk open-jtalk-mecab-naist-jdic hts-voice-nitech-jp-atr503-m001 && J='open_jtalk -x /var/lib/mecab/dic/open-jtalk/naist-jdic -m /usr/share/hts-voice/nitech-jp-atr503-m001/nitech_jp_atr503_m001.htsvoice -s 16000 -p 80' && echo '大丈夫ですか？ 聞こえたら、返事をしてください。' | \$J -ow /work/voice_ltl/sounds/are_you_ok.wav && echo 'ご家族に連絡しました。' | \$J -ow /work/voice_ltl/sounds/notified.wav"
```

`-s 16000` だけでなく `-p 80`（フレームの間隔）も付ける。付けないと、ゆっくりした声になる。
