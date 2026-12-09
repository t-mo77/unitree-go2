#!/usr/bin/env bash
# Ubuntu 22.04 / Python 3.10。既存のROS 2を使い、アプリ依存だけ専用環境へ入れる。
set -euo pipefail
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd -- "$repo_dir"
python3 -m venv --system-site-packages --without-pip .venv
venv_site=$("$repo_dir/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
if [[ ! -f "$venv_site/pip/__init__.py" ]]; then
  python3 -m pip install --target "$venv_site" pip
fi
"$repo_dir/.venv/bin/python" -m pip install -r requirements-local.txt
# 追尾のページの声の操作（「来て」「止まって」）で使う Whisper のモデルを、ネットがあるうちに読み込んでおく。
# 置き場所と WHISPER_MODEL は run_local.sh と同じ（voice_ltl/local.py の environment）。
# 読めなくても setup は止めない（追尾のページを起動したときに、もう一度読みにいく）。
echo '声の操作で使う Whisper のモデルを読み込んでいます（初回はダウンロードします）…'
if "$repo_dir/.venv/bin/python" - <<'PY'
import os

from voice_ltl.local import environment

os.environ.update(environment("follow-fake"))
from voice_ltl.stt import Transcriber  # noqa: E402  置き場所（HF_HUB_CACHE）を決めてから読む

model = os.environ.get("WHISPER_MODEL") or "small"
Transcriber(model).load()
print(f"Whisper のモデル（{model}）を読み込みました。")
PY
then
  :
else
  echo '注意：Whisper のモデルを読み込めませんでした（ネットにつながっているか確かめてください）。setup は続けます。声の操作は、追尾のページを起動したときにもう一度モデルを読みにいきます。' >&2
fi
echo '完了。bash scripts/run_local.sh follow-fake で偽Go2と追尾のページを起動できます。'
