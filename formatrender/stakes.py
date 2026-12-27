"""How much is at stake, scene by scene: who can lose something, what just changed, what we worry about next.

    doppler run -p philosopher-pipeline -c dev -- python -m formatrender.stakes <brief> [<brief to compare>]

A score per beat (0-10) and the average. It only reports for now; nothing is rewritten.
"""
from __future__ import annotations

import json
import re
import sys

ASK = """You judge a narrated true story scene by scene, as a viewer who can leave at any second. For every scene say:
"who": the person in it who can lose something right now ("" when it is only explanation),
"changed": what is different for them at the end of the scene ("" when nothing),
"worry": the open question a viewer is left with ("" when none),
"danger": 0-10, how much the viewer fears for or with that person DURING this scene. 0 = a fact being explained,
5 = something could go wrong, 9 = it is going wrong now and we do not know how it ends.
Be strict: a danger the narrator has already resolved counts 0-2. Judge the words, not how important the event was.
Reply with JSON only: {"scenes": [{"n": 0, "who": "", "changed": "", "worry": "", "danger": 0}]}"""


def rate(rows: list[dict]) -> list[float]:
    """Danger, less two points each for no person, no change and no open question."""
    out = []
    for r in rows:
        try:
            d = max(0.0, min(10.0, float(r.get("danger", 0))))
        except (TypeError, ValueError):
            d = 0.0
        out.append(max(0.0, d - 2 * sum(not str(r.get(k) or "").strip() for k in ("who", "changed", "worry"))))
    return out


def judge(texts: list[str], chat=None) -> list[dict]:
    if chat is None:
        from drawn_scenes.core import groq_chat as chat  # noqa: PLC0415
    raw = chat([{"role": "system", "content": ASK},
                {"role": "user", "content": "\n\n".join(f"SCENE {i}: {t}" for i, t in enumerate(texts))}], 6000)
    m = re.search(r"\{.*\}", raw or "", re.S)
    rows = {int(r["n"]): r for r in json.loads(m[0])["scenes"]} if m else {}
    if set(rows) != set(range(len(texts))):
        raise ValueError(f"judged {len(rows)} of {len(texts)} scenes")
    return [rows[i] for i in range(len(texts))]


def main() -> int:
    from .brief import load_brief  # noqa: PLC0415
    for ref in sys.argv[1:]:
        b = load_brief(ref, force=True)
        texts = [b.hook, *(x.narration for x in b.beats)]
        rows = judge(texts)
        marks = rate(rows)
        print(f"\n{b.title}: {sum(marks) / len(marks):.1f} out of 10")
        for m, r, t in zip(marks, rows, texts):
            print(f"  {m:4.1f}  {str(r['who'])[:24]:24} {str(r['worry'])[:70]:70} | {t[:50]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
