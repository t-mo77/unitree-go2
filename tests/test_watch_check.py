"""写真を本物の AI で確かめる道具（python3 -m voice_ltl.watch_check）。AI は偽物を渡す。"""
from voice_ltl import watch_check
from voice_ltl.vision import Verdict, VisionError


def test_prints_one_line_per_image(tmp_path, capsys):
    (tmp_path / "fallen_a.jpg").write_bytes(b"\xff\xd8x")
    (tmp_path / "b.png").write_bytes(b"\x89PNGx")
    seen = []

    def judge(img, ct):
        seen.append((img, ct))
        return Verdict(True, 0.82, "床に倒れています") if ct == "image/jpeg" else Verdict(False, 0.0, "人はいません")

    assert watch_check.main([str(tmp_path / "fallen_a.jpg"), str(tmp_path / "b.png")], judge=judge) == 0
    assert capsys.readouterr().out.splitlines() == [
        "fallen_a.jpg\t人: あり\t見込み 0.82\t床に倒れています",
        "b.png\t人: なし\t見込み 0.00\t人はいません",
    ]
    assert seen == [(b"\xff\xd8x", "image/jpeg"), (b"\x89PNGx", "image/png")]


def test_failure_sets_exit_code(tmp_path, capsys):
    (tmp_path / "a.jpg").write_bytes(b"\xff\xd8x")
    (tmp_path / "b.jpg").write_bytes(b"\xff\xd8y")
    answers = [VisionError("AI の答えが読めませんでした"), Verdict(True, 0.1, "立っています")]

    def judge(img, ct):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert watch_check.main([str(tmp_path / "a.jpg"), str(tmp_path / "b.jpg")], judge=judge) == 1
    assert capsys.readouterr().out.splitlines() == [
        "a.jpg\t失敗: AI の答えが読めませんでした",
        "b.jpg\t人: あり\t見込み 0.10\t立っています",
    ]


def test_not_an_image_and_missing_file_are_failures(tmp_path, capsys):
    (tmp_path / "note.txt").write_text("x")
    judge = lambda img, ct: Verdict(True, 0.5, "x")
    assert watch_check.main([str(tmp_path / "note.txt"), str(tmp_path / "missing.jpg")], judge=judge) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("note.txt\t失敗: ") and out[1].startswith("missing.jpg\t失敗: ")


def test_missing_key_without_judge(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (tmp_path / "a.jpg").write_bytes(b"\xff\xd8x")
    assert watch_check.main([str(tmp_path / "a.jpg")]) == 1
    assert "env.txt の OPENROUTER_API_KEY が空です" in capsys.readouterr().out
