"""The narration says the script and nothing else."""
import numpy as np
import pytest

from formatrender import tidy

SR = 24000


def _audio(total, *sounds):
    x = np.zeros(int(total * SR), np.int16)
    for a, b in sounds:
        t = np.arange(int(a * SR), int(b * SR))
        x[t] = (8000 * np.sin(t * .1)).astype(np.int16)
    return x


def test_only_plain_moods_reach_the_voice():
    got = tidy.moods_only("[neutral] One. [sad][soft tone] Two. [sarcastic][laughing] Three *four*. [gasping]")
    assert got == "[neutral] One. [sad] Two. [sarcastic] Three *four*."
    assert tidy.moods_only("[calm][serious] Go. [dramatic]") == "[serious] Go."


def test_a_spoken_cue_and_a_trailing_sigh_are_cut_and_the_words_move():
    text = "they wear nobody looks"
    heard = [("they", 0, .5), ("wear", .5, 1), ("soft", 2, 2.3), ("tone", 2.3, 2.6), ("nobody", 3.5, 4), ("looks", 4, 4.5)]
    x = _audio(6, (0, 1), (2, 2.6), (3.5, 4.5), (5, 5.4))
    after = [("they", 0, .5), ("wear", .5, 1), ("nobody", 1.45, 1.95), ("looks", 1.95, 2.45)]
    pcm, words, extra = tidy.tidy(x.tobytes(), SR, text, heard, lambda _: after)
    assert [w[0] for w in words] == text.split() and extra == []
    assert len(pcm) / 2 / SR == pytest.approx(2.7, abs=.1)
    _, moved = tidy.cut(x, SR, tidy.place(text.split(), heard))
    assert moved[2][1] == pytest.approx(1.45, abs=.06)


def test_a_cut_that_loses_a_word_is_not_used_and_a_beat_is_left_alone():
    x = _audio(4, (0, 1), (2, 2.4), (3, 4))
    heard = [("one", 0, 1), ("um", 2, 2.4), ("two", 3, 4)]
    pcm, words, extra = tidy.tidy(x.tobytes(), SR, "one two", heard, lambda _: [("one", 0, 1)])
    assert pcm == x.tobytes() and extra == ["um"] and len(words) == 2
    y = _audio(2.8, (0, 1), (1.8, 2.8))
    assert len(tidy.cut(y, SR, [("one", 0, 1), ("two", 1.8, 2.8)])[0]) == len(y)      # a dramatic pause stays
    z, words = tidy.cut(_audio(5, (0, 1), (4, 5)), SR, [("one", 0, 1), ("two", 4, 5)])  # three dead seconds do not
    assert len(z) / SR == pytest.approx(2.8, abs=.05) and words[1][1] == pytest.approx(1.8, abs=.05)


def test_a_number_written_as_a_digit_is_the_same_word():
    assert tidy._hits([("Around", 0, 1), ("7", 1, 2)], "around seven") == 2


def test_a_hesitation_inside_a_phrase_is_cut_but_a_comma_pause_is_not():
    sr = 24000
    def tone(s): return (np.sin(np.arange(int(sr * s)) * .05) * 9000).astype(np.int16)
    def quiet(s): return np.zeros(int(sr * s), np.int16)
    # "one room in Paris to <0.5> look at one, <0.5> small painting"
    pcm = np.concatenate([tone(1.), quiet(.5), tone(1.), quiet(.5), tone(1.)])
    words = [("one", 0, .2), ("room", .2, .4), ("in", .4, .6), ("Paris", .6, .8), ("to", .8, 1.), ("look", 1.5, 1.9),
             ("at", 1.9, 2.2), ("one,", 2.2, 2.5), ("small", 3., 3.5), ("painting", 3.5, 4.)]
    out, moved = tidy.cut(pcm, sr, words)
    assert abs((len(pcm) - len(out)) / sr - (.5 - tidy.HITCH_KEEP)) < .04
    assert abs(moved[5][1] - (1. + tidy.HITCH_KEEP)) < .04
