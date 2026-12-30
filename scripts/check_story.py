"""Is this story ready to render? No keys, no network: python scripts/check_story.py BRIEF-STEM [--take take.json]

The daily writer (format-engine/STORY-JOB.md) runs it before it pushes. --take also writes estimated shot lengths, for
`build_story.py --joins`. Finds format-engine and vtuber-render beside this repo (or FORMAT_ENGINE_HOME, VTUBER_HOME)."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from formatrender import brief as briefs, config  # noqa: E402

VTUBER = Path(os.environ.get("VTUBER_HOME", ROOT.parent / "vtuber-render"))
WORDS, SHOTS, WPS = (850, 1450), 45, 2.35
TRACKS = {"anxious", "dread", "duck", "elevator", "grief", "investigations", "monkeys", "scheming", "sneaky", "silence"}


def drawn(story: str) -> tuple[list[str], list[str]]:
    """(scenes, scenes that have a link out), in file order."""
    a, _, b = (VTUBER / f"scenes/stories/{story}.js").read_text("utf-8").partition("export const LINKS")
    return re.findall(r"^  ([a-z]\w+): \{", a, re.M), re.findall(r'^  (\w+): \{ way: "(?:in|out|with)"', b, re.M)


def looks() -> list[str]:
    return re.findall(r"^  (\w+): \{ style:", (VTUBER / "scenes/stories/kit.js").read_text("utf-8").partition("export const LOOKS")[2].partition("};")[0], re.M)


def shots_of(d: dict) -> list[dict]:
    return [*(d.get("hook_shots") or []), *(s for b in d.get("beats") or [] for s in b.get("shots") or [])]


def problems(d: dict, earlier: list[dict], scenes: list[str], links: list[str], all_looks: list[str], sounds: set[str]) -> list[str]:
    bad, shots, beats = [], shots_of(d), d.get("beats") or []
    names, text = [s["scene"] for s in shots], " ".join(s["text"] for s in shots)
    n = len(text.split())
    if not WORDS[0] <= n <= WORDS[1]:
        bad.append(f"{n} spoken words, wanted {WORDS[0]} to {WORDS[1]}")
    if len(shots) < SHOTS:
        bad.append(f"{len(shots)} shots, wanted at least {SHOTS}")
    if long := [s["scene"] for s in shots if len(s["text"].split()) > 40]:
        bad.append(f"over 40 words on one picture: {', '.join(long)}")
    if twice := sorted({x for x in names if names.count(x) > 1}):
        bad.append(f"a scene is used twice: {', '.join(twice)}")
    if [x for x in scenes if x != "thumb"] != names:
        bad.append(f"the scenes in the story file must be the shots, in order. Missing: {[x for x in names if x not in scenes]}, extra: {[x for x in scenes if x not in names and x != 'thumb']}")
    if links != names[:-1]:
        bad.append(f"LINKS needs one row for every scene but the last, in order. Missing: {[x for x in names[:-1] if x not in links]}")
    if "thumb" not in scenes:
        bad.append("no `thumb` scene: it is the YouTube thumbnail")
    if d.get("look") not in all_looks:
        bad.append(f"look must be one of {', '.join(all_looks)}")
    if d.get("look") in [e.get("look") for e in earlier[-3:]]:
        bad.append("one of the last three videos had this look")
    if not d.get("shape") or d["shape"] in [e.get("shape") for e in earlier[-2:]]:
        bad.append("`shape` (how the story is told) is missing, or one of the last two videos had it")
    music = d.get("music") or []
    if wrong := [m[1] for m in music if m[1] not in TRACKS]:
        bad.append(f"no such track: {', '.join(wrong)}")
    if not music or music[0][0] != -1 or not any(m[1] == "silence" for m in music):
        bad.append("music must start at the hook (-1) and go silent at least once, before the worst moment")
    for m in music:
        row = d.get("hook_shots") or [] if m[0] == -1 else beats[m[0]].get("shots", []) if 0 <= m[0] < len(beats) else []
        if not (m[2] if len(m) > 2 else 0) < len(row):
            bad.append(f"music row {m} points at a beat or shot that does not exist (beats count from 0)")
    if wrong := sorted({x[0] for s in shots for x in s.get("sounds") or [] if x[0] not in sounds}):
        bad.append(f"no such sound: {', '.join(wrong)}")
    if len({s.get("mood") for s in shots if s.get("mood")}) < 4:
        bad.append("the voice needs at least four different moods")
    if not any(float(s.get("pause") or 0) >= 1.2 for s in shots):
        bad.append("no real silence: give the worst moment a pause of 1.2 seconds or more")
    if not 3 <= float(d.get("outro") or 0) <= 6:
        bad.append("outro must be 3 to 6 seconds")
    src = [urlparse(str(c.get("source", ""))) for c in d.get("substance") or []]
    if len(src) < 8 or any(u.scheme != "https" for u in src) or len({u.netloc for u in src}) < 2:
        bad.append("substance needs 8 or more claims, each with an https source, from at least two websites")
    if missing := [u.netloc for u in {x.netloc: x for x in src}.values() if u.netloc not in d.get("description", "")]:
        bad.append(f"the description must link its sources: {', '.join(missing)}")
    if re.search("[\u2013\u2014]", json.dumps(d, ensure_ascii=False)):
        bad.append("no long dashes anywhere")
    if len(d.get("title", "")) > 75 or not d.get("title"):
        bad.append("title: 1 to 75 characters")
    if "?" not in d.get("title", ""):
        bad.append("title: ask a question that sounds impossible, and answer it in the video (STORY-JOB.md, `title`)")
    if len([t for t in d.get("alt_titles") or [] if "?" in t and len(t) <= 75]) < 2 or len(d.get("alt_titles") or []) < 3:
        bad.append("alt_titles: three more wild ones, at least two of them questions")
    if not 1 <= len(d.get("thumbnail_text", "").split()) <= 4:
        bad.append("thumbnail_text: 1 to 4 words")
    if any(d.get("story") == e.get("story") or d.get("title") == e.get("title") for e in earlier):
        bad.append("this story was already told")
    if not (d.get("gate") or {}).get("passed"):
        bad.append("gate.passed must be true, or the render job skips it")
    return bad


def take(d: dict) -> list[list]:
    """Estimated [scene, frames]: the real lengths come from the voice."""
    rows = [[s["scene"], round(30 * (max(1.6, len(s["text"].split()) / WPS) + float(s.get("pause") or .2)))] for s in shots_of(d)]
    rows[-1][1] += round(30 * float(d.get("outro") or 0))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("brief")
    ap.add_argument("--take")
    a = ap.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,119}", a.brief):
        sys.exit("give the file name without .json")
    f = config.BRIEF_DIR / f"{a.brief}.json"
    try:
        briefs.load_brief(str(f))
    except briefs.BriefError as e:
        sys.exit(f"story check: {e}")
    d = json.loads(f.read_text("utf-8"))
    if not re.fullmatch(r"[a-z0-9_]+", d.get("story") or "") or not (VTUBER / f"scenes/stories/{d['story']}.js").is_file():
        sys.exit("story check: `story` must name a file in vtuber-render/scenes/stories")
    # the date at the end of a file name is the order they were written in
    others = sorted((p for p in config.BRIEF_DIR.glob("*.json") if p != f and not p.name.startswith("test-")), key=lambda p: p.stem[-10:])
    earlier = [x for p in others if (x := json.loads(p.read_text("utf-8"))).get("story")]
    if a.take:
        Path(a.take).write_text(json.dumps(take(d)), encoding="utf-8")
    bad = problems(d, earlier, *drawn(d["story"]), looks(), {p.stem for p in (ROOT / "assets/sounds").iterdir()})
    print("\n".join(f"story check: {b}" for b in bad) or f"story check: ok, about {sum(n for _, n in take(d)) / 1800:.1f} minutes")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
