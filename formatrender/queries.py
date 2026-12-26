"""One concrete footage + photo search per shot, written from the words spoken during it.

Scraped keywords gave searches like "painting panning fine art" (the judge kept 0 of 60 clips) and
"modern art fine". One Groq call per beat reads the narration and names what a camera would SEE.
Returns None on any failure, and the caller falls back to the keyword cues, so this never costs a render.
"""
from __future__ import annotations

import json
import os
import re

SYSTEM = (
    "You are the picture researcher for a documentary. For every numbered shot, name what is on screen while "
    "its words are spoken. 'video': a stock-footage search of 2 to 4 plain words naming visible things or "
    "actions (\"restorer cleaning painting\", \"cracked oil painting\"). No camera words (panning, close-up), "
    "no abstract nouns, no names a stock library would not have. 'photo': a Wikimedia Commons search of 1 to 5 "
    "words; use the exact person, place, object or event when the words name one, else the plain subject. "
    "Stay inside the video's topic. If a line is abstract, show the beat's subject doing something. Never "
    "show anything that would mislead about what happened. Neighbouring shots must differ. "
    'Reply JSON {"shots": [{"i": 0, "video": "...", "photo": "..."}]}')


def _clean(q, lo: int, hi: int) -> str:
    """Whitelist: letters, digits, spaces, hyphen, apostrophe; between lo and hi words, else ''."""
    if not isinstance(q, str):
        return ""
    words = re.findall(r"[^\W_][\w'-]*", q)[:hi]
    return " ".join(words) if len(words) >= lo else ""


def plan(spans: list[str], topic: str, visual: str = "") -> list[dict] | None:
    """[{'video', 'photo'}] per span ('' where the model gave nothing usable), or None."""
    if not spans or os.environ.get("FR_QUERIES", "1") == "0":
        return None
    try:
        import drawn_scenes  # noqa: PLC0415  (vendored; rotates the Groq key pool)
        raw = drawn_scenes.groq_chat([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Topic: {topic}\nWhat this beat should show: {visual or '(not given)'}\n"
                                        "Shots:\n" + "\n".join(f"{i}: {s}" for i, s in enumerate(spans))}],
            min(6000, 1200 + 120 * len(spans)))
        got = json.loads(raw).get("shots", [])
        out = [{"video": "", "photo": ""} for _ in spans]
        for g in got if isinstance(got, list) else []:
            i = g.get("i") if isinstance(g, dict) else None
            if isinstance(i, int) and 0 <= i < len(out):
                out[i] = {"video": _clean(g.get("video"), 2, 5), "photo": _clean(g.get("photo"), 1, 7)}
    except Exception as e:  # noqa: BLE001 - better searches are a bonus, never a blocker
        print(f"  shot searches unavailable: {str(e)[:120]}")
        return None
    return out if any(o["video"] or o["photo"] for o in out) else None
