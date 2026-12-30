"""The daily writer works alone: a story that would render badly has to be refused before it is pushed."""
import copy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("check_story", Path(__file__).resolve().parent.parent / "scripts/check_story.py")
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)

MOODS = ["serious", "sad", "calm", "dramatic"]
SHOTS = [{"scene": f"s{i}", "text": "word " * 19 + "end.", "mood": MOODS[i % 4], "pause": 1.5 if i == 30 else .3, "sounds": [["wind", 0, -14]]} for i in range(50)]
GOOD = {"title": "Can he live?", "alt_titles": ["Would you?", "Could you?", "He was alone"], "story": "alone", "look": "comic", "shape": "countdown", "thumbnail_text": "41 DAYS", "outro": 4,
        "hook_shots": SHOTS[:4], "beats": [{"shots": SHOTS[4:30]}, {"shots": SHOTS[30:]}], "music": [[-1, "dread"], [1, "silence", 0], [1, "grief", 2]],
        "substance": [{"claim": "x", "source": f"https://{h}/a"} for h in ("a.org", "b.org") * 4], "description": "a.org b.org", "gate": {"passed": True}}
NAMES = [s["scene"] for s in SHOTS]


def check(d, earlier=(), scenes=None, links=None):
    return cs.problems(d, list(earlier), scenes or [*NAMES, "thumb"], links or NAMES[:-1], ["comic", "noir"], {"wind"})


def test_a_good_story_passes_and_gets_a_take():
    assert check(GOOD) == []
    rows = cs.take(GOOD)
    assert [n for n, _ in rows] == NAMES and rows[-1][1] - rows[-2][1] == 120


@pytest.mark.parametrize("change, says", [
    ({"look": "nope"}, "look must be"), ({"shape": ""}, "shape"), ({"outro": 0}, "outro"), ({"title": "a \u2014 b?"}, "long dashes"), ({"title": "He was alone"}, "sounds impossible"), ({"alt_titles": ["Would you?"]}, "three more"),
    ({"music": [[-1, "dread"]]}, "silent"), ({"music": [[-1, "dread"], [7, "silence"]]}, "does not exist"), ({"music": [[-1, "rock"], [1, "silence"]]}, "no such track"),
    ({"substance": GOOD["substance"][::2]}, "two websites"), ({"description": "a.org"}, "b.org"), ({"gate": {}}, "gate"), ({"beats": GOOD["beats"][:1]}, "spoken words")])
def test_faults_are_named(change, says):
    assert any(says in p for p in check({**GOOD, **change}))


def test_scenes_links_sounds_and_repeats():
    assert any("Missing: ['s3']" in p for p in check(GOOD, scenes=[n for n in [*NAMES, "thumb"] if n != "s3"]))
    assert any("LINKS" in p for p in check(GOOD, links=NAMES[:-2]))
    d = copy.deepcopy(GOOD)
    d["beats"][0]["shots"][0]["sounds"] = [["kazoo", 0, -9]]
    assert any("kazoo" in p for p in check(d))
    assert any("last three" in p for p in check(GOOD, [{"look": "comic"}]))
    assert any("already told" in p for p in check(GOOD, [{"story": "alone"}]))


def test_the_tracks_it_allows_are_the_ones_we_have():
    credits = (cs.ROOT / "assets/music/CREDITS.json").read_text("utf-8")
    assert all(f"themes/{t}.mp3" in credits for t in cs.TRACKS - {"silence"})
