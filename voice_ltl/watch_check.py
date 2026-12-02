"""写真を本物の AI（OpenRouter）に送って、見守りの判断を一覧にする道具。指示文の調整と確かめ用。

    python3 -m voice_ltl.watch_check <画像ファイル>...

1 枚ごとに「ファイル名・人が写っているか・倒れている見込み・説明」をタブ区切りで 1 行出す。
1 枚でも失敗すれば終了コード 1。モデルは env.txt の VISION_MODEL（空なら google/gemini-3-flash-preview）、
鍵は OPENROUTER_API_KEY。**1 枚ごとにお金がかかり、写真は OpenRouter（とその先の AI の会社）に送られる。**

コンテナで（env.txt は compose が環境変数として渡す。写真は watch_samples/ に置くと git に入らない）:
    docker compose run --rm --no-deps app python3 -m voice_ltl.watch_check watch_samples/a.jpg watch_samples/b.png
"""
import argparse
import os
import sys
from pathlib import Path

from voice_ltl.camera import image_content_type
from voice_ltl.vision import DEFAULT_MODEL, Judge, OpenRouterVision, VisionError


class MissingKey(Exception):
    pass


def judge_from_env() -> OpenRouterVision:
    key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not key:
        raise MissingKey("env.txt の OPENROUTER_API_KEY が空です")
    model = (os.environ.get("VISION_MODEL") or "").strip() or DEFAULT_MODEL
    return OpenRouterVision(key, model)


def _line(path: Path, judge: Judge) -> tuple[str, bool]:
    kind = image_content_type(path)
    if kind is None:
        return f"{path.name}\t失敗: 画像ではありません（png・jpg・jpeg）", False
    try:
        data = path.read_bytes()
    except OSError as exc:
        return f"{path.name}\t失敗: 読めません（{type(exc).__name__}）", False
    try:
        v = judge(data, kind)
    except VisionError as exc:
        return f"{path.name}\t失敗: {exc}", False
    person = "あり" if v.person_visible else "なし"
    return f"{path.name}\t人: {person}\t見込み {v.fallen_likelihood:.2f}\t{v.description}", True


def main(argv: list[str] | None = None, judge: Judge | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m voice_ltl.watch_check",
        description="写真を OpenRouter の画像対応モデルに送り、倒れている見込みを一覧にする（1 枚ごとに課金）")
    parser.add_argument("images", nargs="+", help="画像ファイル（png・jpg・jpeg）")
    args = parser.parse_args(argv)
    if judge is None:
        try:
            judge = judge_from_env()
        except MissingKey as exc:
            print(exc, flush=True)
            return 1
    ok = True
    for name in args.images:
        line, good = _line(Path(name), judge)
        print(line, flush=True)
        ok = ok and good
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
