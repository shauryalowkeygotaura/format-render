"""The first and last word of a cut keep their caption."""
from formatrender import captions


def shown(words, start, end, tmp_path):
    text = captions.build(words, start, end, tmp_path / "a.ass", (1080, 1920)).read_text(encoding="utf-8")
    return [line.split(",", 9)[1:3] + [line.split(",", 9)[9]] for line in text.splitlines() if line.startswith("Dialogue")]


def test_the_last_word_is_not_lost_when_it_is_heard_a_moment_past_the_end(tmp_path):
    words = [("He", 10.0, 10.2), ("was", 10.2, 10.4), ("alone.", 10.4, 11.02), ("Then", 11.05, 11.3), ("rain.", 11.3, 11.7)]
    assert shown(words, 10.0, 11.0, tmp_path) == [["0:00:00.00", "0:00:01.00", "He was alone."]]


def test_the_next_short_does_not_repeat_it(tmp_path):
    words = [("alone.", 10.4, 11.02), ("Then", 11.05, 11.3), ("rain.", 11.3, 11.7)]
    assert shown(words, 11.0, 12.0, tmp_path) == [["0:00:00.05", "0:00:00.70", "Then rain."]]
