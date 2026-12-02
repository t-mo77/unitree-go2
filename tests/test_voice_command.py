from voice_ltl.voice_command import decide, normalize


def test_normalize_unifies_width_kana_and_drops_marks():
    assert normalize(" トマッテ！ ") == "とまって"
    assert normalize("来て。") == "来て"
    assert normalize("きてー") == "きて"          # 末尾の ー・っ・〜 を落とす


def test_stop_words_anywhere():
    for t in ("止まって", "とまって", "止まれ！", "ストップ", "ちょっと止まって", "止めて", "停止"):
        assert decide(t) == "stop", t


def test_come_only_when_the_whole_utterance_is_come():
    for t in ("来て", "きて", "来て。", "ついてきて", "ついて来て", "付いて来て", "着て"):
        assert decide(t) == "come", t


def test_everyday_sentences_do_nothing():
    for t in ("ちょっと来て", "これ着てみて", "来てる？", "ついてきてくれた", "今日はいい天気ですね", "", "   "):
        assert decide(t) is None, t


def test_stop_wins_over_come():
    assert decide("来て止まって") == "stop"


def test_everyday_words_that_contain_a_stop_word_do_not_stop():
    # 「まとめて」は「とめて」を、「まとまって」は「とまって」を含むが、止める言葉ではない
    for t in ("まとめて", "まとめて買っておいて", "意見がまとまって", "マトメテ"):
        assert decide(t) is None, t
    assert decide("まとめて止めて") == "stop"


def test_words_about_stopping_stop_as_designed():
    # 止まることについての言葉は、問いでも止める（止める側に倒す。止めても安全）
    for t in ("止まってる？", "一時停止", "立ち止まって", "とまってくれる？"):
        assert decide(t) == "stop", t
