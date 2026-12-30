"""Captions show the words in the order of the script, whatever times the transcriber gives."""
from formatrender.aura import place


def check(script, heard):
    got = place(script.split(), heard)
    assert [w for w, _, _ in got] == script.split()
    for (_, a, b), (_, c, _) in zip(got, got[1:]):
        assert a <= b <= c
    return got


def test_overlapping_times_do_not_swap_words():
    got = check("And out here, he has", [("and", 252.12, 252.3), ("out", 252.3, 252.44), ("here", 252.44, 252.76), ("he", 252.32, 253.36), ("has", 253.36, 253.5)])
    assert got[3][1:] == (252.76, 253.36)


def test_a_word_that_ends_late_does_not_push_the_next_one():
    got = check("dollars a month. That could", [("dollars", 1, 1.4), ("a", 1.4, 2.6), ("month", 1.6, 2), ("that", 2.4, 2.6), ("could", 2.6, 2.8)])
    assert got[2][1] == 1.6


def test_a_word_nobody_heard_stays_in_its_place():
    check("until the boat comes. The next", [("until", 0, .3), ("the", .3, .4), ("boat", .4, .8), ("the", 1.5, 1.6), ("next", 1.6, 2)])
