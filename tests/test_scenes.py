"""Scene mode: every shot is one of our own drawn scenes, no footage, photos or cards."""
import json
import subprocess

import pytest

from formatrender import broll, compose, scenes, shots, visuals, voice
from formatrender.brief import Beat, Brief
from formatrender.tts import Narration

TEXT = ("Level one, the flicker. The lights stutter in the kitchen. The fridge clicks. Somewhere far away a transmission "
        "line just snapped against a tower. The grid absorbed the hit. You will never know.")


def _clip(path, seconds=4.5, color="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "lib"
    about = {n: f"{n} | {w}" for n, w in (("bulb", "lights flicker kitchen"), ("pylons", "transmission line tower grid"), ("tap", "water"),
                                          ("candle", "dark"), ("city", "streets"), ("gauges", "pressure"), ("clock", "time"), ("missing", "x"))}
    root.mkdir()
    (root / "index.json").write_text(json.dumps(about))
    for n in about:
        if n != "missing":
            _clip(root / f"{n}.mp4", 1)
    _clip(root / "bulb_1.mp4", 1)
    return scenes.catalogue(root)


def test_only_rendered_scenes_are_offered(library):
    assert "missing" not in library and len(library["bulb"]["files"]) == 2


@pytest.mark.parametrize("seconds", [1.2, 6, 14.3, 31])
def test_shots_cover_the_voice_exactly_and_end_on_sentences(seconds):
    got = scenes.cut(TEXT, seconds)
    assert " ".join(w for w, _ in got) == TEXT
    assert abs(sum(s for _, s in got) - seconds) < 1e-6
    assert all(s > 0 for _, s in got) and (seconds > 20 or all(s <= scenes.MAX_SHOT + 1e-6 for _, s in got))
    if seconds == 14.3:
        assert sum(w.endswith(".") for w, _ in got) >= len(got) - 1


def test_cast_follows_the_director_but_never_repeats_close_by(library):
    def chat(messages, limit):
        return json.dumps({"shots": [{"i": i, "scores": {"bulb": 9, "nonsense": 10, "tap": "x"}} for i in range(14)]})
    got = scenes.cast([f"line {i}" for i in range(14)], "blackout", library, chat)
    names = [g["scene"] for g in got]
    assert set(names) <= set(library) and names.count("bulb") >= 3
    for i, n in enumerate(names):
        assert n not in names[max(0, i - scenes.REST):i]
    bulbs = [(g["file"].name, g["take"]) for g in got if g["scene"] == "bulb"]
    assert bulbs[:3] == [("bulb.mp4", 0), ("bulb_1.mp4", 0), ("bulb.mp4", 1)]


def test_the_right_scene_is_saved_for_the_line_that_needs_it(library):
    """2026-12-26: the tap was spent on a so-so line, then rested when the water stopped."""
    marks = [{"tap": 6, "candle": 5}, {"tap": 10, "candle": 3}, {"city": 10}]
    got = scenes.cast(["it gets worse", "the water stops", "cars stop"], "blackout", library,
                      lambda *a: json.dumps({"shots": [{"i": i, "scores": m} for i, m in enumerate(marks)]}))
    assert [g["scene"] for g in got] == ["candle", "tap", "city"]


def test_scores_follow_the_quoted_line_not_the_count(library):
    lines = ["The traffic signals are", "dead tonight in the city.", "The water stops running now."]
    raw = {"shots": [{"i": 0, "says": "The traffic signals are", "scores": {"city": 9}},
                     {"i": 1, "says": "The water stops running now", "scores": {"tap": 9}}]}
    got = scenes.cast(lines, "blackout", library, lambda *a: json.dumps(raw))
    assert got[0]["scene"] == "city" and got[2]["scene"] == "tap" and got[1]["scene"] != "tap"


def test_lines_the_model_skipped_are_asked_again(library):
    asked = []
    def chat(messages, limit):
        asked.append(messages[1]["content"])
        line, scene = ("the cars all stop", "city") if len(asked) == 1 else ("the water runs out", "tap")
        return json.dumps({"shots": [{"i": 0, "says": line, "scores": {scene: 9}}]})
    got = scenes.cast(["the cars all stop", "the water runs out"], "blackout", library, chat)
    assert [g["scene"] for g in got] == ["city", "tap"] and len(asked) == 2 and "0: the water runs out" in asked[1]


def test_a_forced_cut_never_strands_the_last_word():
    got = scenes.cut("Somewhere three counties over a transmission line just snapped against a tower. The grid absorbed the hit.", 7.4)
    assert not any(w.startswith("tower.") for w, _ in got)


def test_a_badly_fitting_shot_is_reported(library):
    got = scenes.cast(["a goose"], "geese", library, lambda *a: json.dumps({"shots": [{"i": 0, "scores": {"bulb": 2}}]}))
    assert scenes.weak(got) == ["a goose"]


def test_cast_survives_a_dead_model_and_a_missing_library(library):
    def chat(*a):
        raise RuntimeError("429")
    assert scenes.cast(["the transmission line hit a tower"], "grid", library, chat)[0]["scene"] == "pylons"
    with pytest.raises(RuntimeError, match="build_looks"):
        scenes.cast(["x"], "grid", {}, chat)


@pytest.mark.parametrize("frames", [75, 130, 156])
def test_scene_is_retimed_to_the_shot(tmp_path, frames):
    out = scenes.fit(_clip(tmp_path / "a.mp4"), tmp_path / "o.mp4", frames, 30, (640, 360))
    n = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames,width", "-of", "csv=p=0", str(out)],
                       capture_output=True, text=True).stdout.strip()
    assert n == f"640,{frames}"


def test_scene_video_uses_no_footage_photos_or_cards(monkeypatch, tmp_path, library):
    def banned(*a, **k):
        raise AssertionError("b-roll or a card was used")
    for mod, name in ((visuals, "fetch_still"), (visuals, "fetch_exact"), (broll, "fetch_clip"), (compose.ds, "plan"), (compose.ds, "render"),
                      (compose.queries, "plan")):
        monkeypatch.setattr(mod, name, banned)
    monkeypatch.setattr(compose.config, "RESOLUTION", (320, 180))
    monkeypatch.setattr(compose, "pick_music", lambda seed: None)
    monkeypatch.setattr(scenes, "catalogue", lambda: library)
    monkeypatch.setattr(compose.ds, "groq_chat", lambda *a: '{"shots": []}')

    def narrate(text, d, slug, **_):
        f = d / f"{slug}.wav"
        f.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=9.37:sample_rate=24000", str(f)], check=True)
        return Narration(f, 9.37, [])
    monkeypatch.setattr(voice, "narrate", narrate)
    brief = Brief(title="t", topic="grid", format_slug="", hook=TEXT, hook_photos=["a photo"],
                  beats=[Beat(index=0, narration=TEXT, visual="v", seconds=0, photos=["another"])])
    res = compose.compose(brief, {}, tmp_path / "work", use_broll=True, verbose=False)
    for kind in "av":
        assert abs(compose.stream_seconds(res.video_path, kind) - 18.8) < .2
    again = compose.compose(brief, {}, tmp_path / "work", verbose=False)      # resumes from finished beats
    assert abs(again.duration - res.duration) < 1e-6
    told = []
    monkeypatch.setattr(voice, "narrate", lambda t, d, slug, **_: told.append(slug) or narrate(t, d, slug))
    compose.compose(brief, {}, tmp_path / "work", verbose=False)
    assert told == []                            # nothing changed: nothing is made again
    brief.beats[0].narration = TEXT.replace("kitchen", "hallway")
    compose.compose(brief, {}, tmp_path / "work", verbose=False)
    assert told == ["beat0"]                     # an edited line is never served from the old render
