"""Stories written shot by shot: the picture changes on the word, nothing is cast, nothing is reused."""
import json

import pytest

from formatrender import brief, scenes, voice

SHOTS = [{"scene": "door", "text": "The door is locked."}, {"scene": "key", "text": "A plumber has a key."}]


def _brief(tmp_path, **beat):
    f = tmp_path / "b.json"
    f.write_text(json.dumps({"title": "T", "hook": "Look at this.", "story": "tale", "beats": [
        {"narration": "The door is locked. A plumber has a key.", "shots": SHOTS, **beat}]}), encoding="utf-8")
    return f


def test_scene_changes_on_the_first_word_of_its_line():
    words = "The door is locked. A plumber has a key.".split()
    timings = [(w, i * .5, i * .5 + .4) for i, w in enumerate(words)]
    got = scenes.told(SHOTS, "tale", 5.0, timings)
    assert [p["scene"] for p, _ in got] == ["door", "key"]
    assert got[0][1] == pytest.approx(1.92) and sum(s for _, s in got) == pytest.approx(5.0)
    assert sum(s for _, s in scenes.told(SHOTS, "tale", 5.0, [])) == pytest.approx(5.0)      # no timings: estimated


def test_brief_reads_shots_and_refuses_ones_that_drift_from_the_narration(tmp_path):
    b = brief.load_brief(str(_brief(tmp_path)))
    assert b.story == "tale" and b.beats[0].shots == SHOTS
    with pytest.raises(brief.BriefError):
        brief.load_brief(str(_brief(tmp_path, narration="Something else.")))
    with pytest.raises(brief.BriefError):
        brief.load_brief(str(_brief(tmp_path, shots=[{"scene": "../x", "text": "a"}])))


def test_a_scene_returns_only_for_a_line_it_really_fits():
    lib = {n: {"about": n, "files": [scenes.LIBRARY / f"{n}.mp4"]} for n in ("aa", "bb", "cc", "dd", "ee")}
    lines = [f"line number {i}" for i in range(5)]
    marks = [{"aa": 9, "bb": 5}, {"bb": 9}, {"cc": 9}, {"dd": 9}, {"aa": 6, "ee": 3}]
    chat = lambda *_: json.dumps({"shots": [{"i": i, "says": lines[i], "scores": m} for i, m in enumerate(marks)]})  # noqa: E731
    assert [s["scene"] for s in scenes.cast(lines, "t", lib, chat)][-1] == "ee"
    marks[-1]["aa"] = 10
    assert [s["scene"] for s in scenes.cast(lines, "t", lib, chat)][-1] == "aa"


def test_a_take_is_kept_until_its_text_changes_and_a_fallback_never_is(tmp_path, monkeypatch):
    calls = []

    def fake(text, out_dir, slug, **_):
        calls.append(text)
        f = tmp_path / f"{slug}.wav"
        f.write_bytes(b"x" * len(text))
        return voice.Narration(audio_path=f, duration_sec=1.0, word_timings=[("a", 0.0, .5)])
    monkeypatch.setattr(voice, "_narrate", fake)
    monkeypatch.setattr(voice, "FALLBACKS", [])
    for t in ("one", "one", "two!"):
        n = voice.narrate(t, tmp_path, "s")
    assert calls == ["one", "two!"] and n.word_timings == [("a", 0.0, .5)]
    voice.FALLBACKS.append("f")
    voice.narrate("x", tmp_path, "f")
    voice.narrate("x", tmp_path, "f")
    assert calls[2:] == ["x", "x"]


def test_a_finished_section_is_not_reused_after_its_voice_changed(tmp_path):
    from formatrender import compose
    take = tmp_path / "s.take.json"
    take.write_text("one", encoding="utf-8")
    before = compose._made_of("t", "only", None, "", take)
    assert compose._made_of("t", "only", None, "", take) == before
    take.write_text("two", encoding="utf-8")
    assert compose._made_of("t", "only", None, "", take) != before


def test_one_take_needs_exactly_the_frames_it_was_drawn_for(tmp_path, monkeypatch):
    picks = [({"scene": "door"}, 1.0), ({"scene": "key"}, 2.0)]
    assert scenes.lengths(picks, 91) == [30, 61]
    assert scenes.lengths(picks, 91 + 60, 60) == [30, 121]              # only the last picture holds the outro
    monkeypatch.setattr(scenes, "STORIES", tmp_path)
    (tmp_path / "tale").mkdir()
    take = [["door", 30], ["key", 61]]
    assert not scenes.rendered("tale", take)
    (tmp_path / "tale/take.json").write_text(json.dumps(take), encoding="utf-8")
    assert not scenes.rendered("tale", take)                            # the clips themselves are missing
    for n, _ in take:
        (tmp_path / f"tale/{n}.mp4").write_bytes(b"x")
    assert scenes.rendered("tale", take) and not scenes.rendered("tale", [["door", 31], ["key", 61]])


def test_outro_is_read_and_kept_sane(tmp_path):
    assert brief.load_brief(str(_brief(tmp_path))).outro == 0
    f = _brief(tmp_path)
    f.write_text(json.dumps({**json.loads(f.read_text(encoding="utf-8")), "outro": 99}), encoding="utf-8")
    assert brief.load_brief(str(f)).outro == 10


def test_a_look_has_its_own_clips(tmp_path):
    f = _brief(tmp_path)
    assert brief.load_brief(str(f)).drawn_in == "tale"
    raw = json.loads(f.read_text(encoding="utf-8"))
    f.write_text(json.dumps({**raw, "look": "noir"}), encoding="utf-8")
    assert brief.load_brief(str(f)).drawn_in == "tale-noir"
    f.write_text(json.dumps({**raw, "look": "../x"}), encoding="utf-8")
    with pytest.raises(brief.BriefError):
        brief.load_brief(str(f))
