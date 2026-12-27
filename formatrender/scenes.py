"""Every shot a code-drawn scene that acts the line out: no stock footage, no word cards.

The clips are our own, each in its own drawing style, rendered once (vtuber-render/scenes/looks.html,
scripts/build_looks.py) and kept in assets/scenes. index.json says what each one shows and what it can stand for.
`name.mp4` is the scene's main shot; `name_1.mp4`, `name_2.mp4` are other camera angles of it.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

LIBRARY = Path(__file__).resolve().parents[1] / "assets" / "scenes"
STORIES = LIBRARY.parent / "stories"   # <story>/<scene>.mp4: scenes drawn for one video, one per shot
MIN_SHOT, MAX_SHOT = 2.4, 5.2     # seconds a scene stays up
SPEED = (0.72, 1.3)               # how far a scene may be sped up or slowed so its action ends with the shot
AGAIN = 7                         # a scene may only come back for a line it fits this well
REST = 2                          # shots that must pass before the same scene may come back at all
CHUNK = 24                        # lines per Groq call

SYSTEM = (
    "You are the director of a documentary. Every line of narration gets one shot from a fixed library of animated "
    "scenes. Score how well scenes show each line, 0 to 10. 9 or 10: the scene shows the very thing the line names "
    "(cars stopped at dead signals: the traffic scene; a pipe running dry: the tap). 6 to 8: it shows the same event or "
    "place. 3 to 5: only the mood fits. A line that is half a sentence belongs to the sentence around it. A scene that "
    "would mislead or show something cheerful during a disaster scores 0. "
    'Give every scene that scores 3 or more, at least four per line. '
    "One entry per numbered line, never merged; copy the line's first five words into 'says'. "
    'Reply JSON {"shots": [{"i": 0, "says": "first five words of it", "scores": {"<scene name from the library>": 9, "<another scene name>": 6, "<another>": 4, "<another>": 3}}]}')
BEAM = 60                         # partial casts kept while searching for the best whole one


def catalogue(root: Path = LIBRARY) -> dict[str, dict]:
    """{scene: {"about", "files"}} for every scene that is described and rendered."""
    try:
        about = json.loads((root / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for name, text in about.items():
        files = [p for p in [root / f"{name}.mp4", *sorted(root.glob(f"{name}_[0-9].mp4"))] if p.is_file()]
        if files:
            out[name] = {"about": text, "files": files}
    return out


def cut(text: str, duration: float, timings: list | None = None) -> list[tuple[str, float]]:
    """[(words, seconds)]: shots that change where a sentence ends, inside MIN_SHOT..MAX_SHOT."""
    words = text.split()
    if not words:
        return [(text, duration)]
    if timings and len(timings) == len(words):
        ends = [float(t[2]) for t in timings[:-1]] + [duration]
    else:                                        # no usable timing: long words take longer to say
        size = [len(w) + 2 + (5 if w[-1] in ".?!" else 0) for w in words]
        ends = [duration * sum(size[:k + 1]) / sum(size) for k in range(len(words))]
    shots, first, start = [], 0, 0.0
    for k, w in enumerate(words):
        if k == len(words) - 1:
            break
        length = ends[k] - start
        sentence = bool(re.search(r"[.?!][\"'”’)]*$", w))
        pause = sentence or w[-1] in ",;:"
        if (length >= MIN_SHOT and sentence) or (length >= MAX_SHOT * .72 and pause) or ends[k + 1] - start > MAX_SHOT:
            at = k
            if not pause:                        # forced: leave the end of the sentence at least four words
                left = next((n for n in range(1, 4) if k + n < len(words) and re.search(r"[.?!][\"'”’)]*$", words[k + n])), 4)
                while left < 4 and ends[at - 1] - start >= MIN_SHOT:
                    at, left = at - 1, left + 1
            shots.append((" ".join(words[first:at + 1]), ends[at] - start))
            first, start = at + 1, ends[at]
    tail = (" ".join(words[first:]), duration - start)
    if shots and tail[1] < MIN_SHOT * .7:        # a flash at the end: share it with the shot before
        said, length = shots.pop()
        joined, total = f"{said} {tail[0]}", length + tail[1]
        if total <= MAX_SHOT:
            return shots + [(joined, total)]
        return shots + [(said, total / 2), (tail[0], total / 2)]
    return shots + [tail]


def told(shots: list[dict], story: str, duration: float, timings: list | None = None) -> list[tuple[dict, float]]:
    """[(pick, seconds)] for a passage written shot by shot: every scene changes on the first word of its own line."""
    count = [len(s["text"].split()) for s in shots]
    if timings and len(timings) == sum(count):
        starts = [float(t[1]) for t in timings]
    else:
        size = [len(w) + 2 + (5 if w[-1] in ".?!" else 0) for s in shots for w in s["text"].split()]
        starts = [duration * sum(size[:k]) / sum(size) for k in range(len(size))]
    at = [0.0] + [max(0.0, starts[sum(count[:k])] - .08) for k in range(1, len(shots))] + [duration]
    return [({"file": STORIES / story / f"{s['scene']}.mp4", "scene": s["scene"], "fit": 10, "line": s["text"], "take": 0, "told": True},
             max(.2, b - a)) for s, a, b in zip(shots, at, at[1:])]


def lengths(picks: list[tuple[dict, float]], frames: int, outro: int = 0) -> list[int]:
    """Whole frames per shot, `frames` in all; the last one also holds the `outro`."""
    whole = sum(x for _, x in picks)
    edges = [round((frames - outro) * sum(x for _, x in picks[:k]) / whole) for k in range(len(picks))] + [frames]
    return [b - a for a, b in zip(edges, edges[1:])]


def rendered(story: str, take: list[list]) -> bool:
    """Is exactly this take on disk? Its clips are slices of one camera move, so one changed length breaks two joins."""
    folder = STORIES / story
    try:
        have = json.loads((folder / "take.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return have == take and all((folder / f"{n}.mp4").is_file() for n, _ in take)


def _whose(entry: dict, part: list[str]) -> int | None:
    """Which line an answer is about. The model joins half sentences and loses count (2026-12-26: every score sat one
    line late), so its quote of the line decides and its number only breaks ties."""
    i = entry.get("i")
    i = i if isinstance(i, int) and 0 <= i < len(part) else None
    said = re.findall(r"[a-z0-9']+", str(entry.get("says", "")).lower())[:5]
    if len(said) < 2:
        return i if not said else None
    hits = [k for k, x in enumerate(part) if re.findall(r"[a-z0-9']+", x.lower())[:len(said)] == said]
    return min(hits, key=lambda k: abs(k - (i or 0))) if hits else None


def _by_words(line: str, library: dict) -> list[str]:
    """No model: rank scenes by the words they share with the line."""
    said = {w[:5] for w in re.findall(r"[a-z]{4,}", line.lower())}
    score = {n: len(said & {w[:5] for w in re.findall(r"[a-z]{4,}", s["about"].lower())}) for n, s in library.items()}
    return sorted(library, key=lambda n: -score[n])


def cast(lines: list[str], topic: str, library: dict, chat=None) -> list[dict]:
    """[{"file", "scene", "fit", "take"}] per line: the best sequence for the whole video, not line by line.
    "take" counts how often that file was shown before, so a scene that returns is framed differently."""
    if not library:
        raise RuntimeError(f"no scenes in {LIBRARY}: render them with vtuber-render/scripts/build_looks.py")
    if chat is None:
        import drawn_scenes  # noqa: PLC0415  (vendored; rotates the Groq key pool)
        chat = drawn_scenes.groq_chat
    menu = "\n".join(f"{n}: {s['about']}" for n, s in library.items())
    scored: list[dict[str, float]] = []
    for at in range(0, len(lines), CHUNK):
        part, got = lines[at:at + CHUNK], {}
        for _ in range(3):                       # it sometimes answers only part of the list: ask for the rest
            todo = [i for i in range(len(part)) if i not in got]
            if not todo:
                break
            ask = [part[i] for i in todo]
            before = f"The line before: {lines[at + todo[0] - 1]}\n" if at + todo[0] else ""
            try:
                raw = chat([{"role": "system", "content": SYSTEM},
                            {"role": "user", "content": f"Library:\n{menu}\n\nTopic: {topic}\n{before}Lines:\n"
                             + "\n".join(f"{i}: {x}" for i, x in enumerate(ask))}], min(6000, 1500 + 130 * len(ask)))
                for g in json.loads(raw).get("shots", []):
                    if isinstance(g, dict) and isinstance(g.get("scores"), dict) and (k := _whose(g, ask)) is not None:
                        marks = {n: max(0.0, min(10.0, float(v))) for n, v in g["scores"].items()
                                 if n in library and isinstance(v, (int, float)) and not isinstance(v, bool)}
                        if marks:
                            got[todo[k]] = marks
            except Exception as e:  # noqa: BLE001 - a worse cast, never a lost render
                print(f"  scene casting: {str(e)[:120]}")
        if len(got) < len(part):
            print(f"  scene casting fell back to keywords for {len(part) - len(got)} of {len(part)} lines")
        scored += [got.get(i, {}) for i in range(len(part))]

    for i in range(1, len(scored)):              # still no answer: half a sentence belongs to the line before it
        scored[i] = scored[i] or {n: v * .8 for n, v in scored[i - 1].items()}
    rest = min(REST, max(0, len(library) - 1))
    beam: list[tuple[float, list[str]]] = [(0.0, [])]
    for line, marks in zip(lines, scored):
        order = _by_words(line, library)
        worth = {n: marks.get(n, 0.0) + (len(order) - k) * .02 for k, n in enumerate(order)}   # words only break ties
        grown = []
        for total, seq in beam:
            for n, w in worth.items():
                if n in seq[-rest:] and rest:
                    continue
                gap = next((k for k, m in enumerate(reversed(seq), 1) if m == n), None)
                grown.append((total + w - (0 if gap is None else 1.0 + max(0, 6 - gap) * .5 + .7 * seq.count(n) + (4 if w < AGAIN else 0)), [*seq, n]))
        beam = sorted(grown, key=lambda g: -g[0])[:BEAM]

    out: list[dict] = []
    shown: dict[Path, int] = {}
    for line, marks, name in zip(lines, scored, beam[0][1]):
        file = min(library[name]["files"], key=lambda f: shown.get(f, 0))
        out.append({"file": file, "scene": name, "fit": marks.get(name, 0) if marks else None, "line": line, "take": shown.get(file, 0)})
        shown[file] = shown.get(file, 0) + 1
    return out


def weak(shots: list[dict], under: int = 5) -> list[str]:
    """Lines the library has no good picture for: the next scenes worth building."""
    return [s["line"] for s in shots if s["fit"] is not None and s["fit"] < under]


# How a scene is framed the 1st, 2nd, 3rd... time it is shown: (zoom, how far the frame leans left/right, up/down).
FRAMES = ((1.0, 0, 0), (1.32, -.5, 0), (1.18, .8, .3), (1.45, 0, -.2), (1.25, .5, -.6))


def fit(src: Path, out: Path, frames: int, fps: int, size: tuple[int, int], take: int = 0,
        told: bool = False) -> Path:
    """The scene retimed to last exactly the shot, so what it acts out is finished before the cut. A `told` scene was
    drawn for this line: it plays at its own speed and is only cut to length."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                       capture_output=True, text=True)
    try:
        have = float(r.stdout)
    except ValueError:
        raise RuntimeError(f"unreadable scene {src}") from None
    slow = max(SPEED[0], min(SPEED[1], frames / fps / have))
    if told:
        slow = min(SPEED[1], max(1.0, frames / fps / have))
    # Slowed frames are blended, or a 1.3x stretch stutters.
    rate = f"minterpolate=fps={fps}:mi_mode=blend" if slow > 1.02 else f"fps={fps}"
    w, h = size
    zoom, dx, dy = FRAMES[take % len(FRAMES)]
    big, tall = round(w * zoom / 2) * 2, round(h * zoom / 2) * 2
    out.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf",
         f"setpts=PTS*{slow:.4f},{rate},scale={big}:{tall}:force_original_aspect_ratio=increase:flags=lanczos,"
         f"crop={w}:{h}:(iw-ow)/2*{1 + dx}:(ih-oh)/2*{1 + dy},"
         f"tpad=stop_mode=clone:stop_duration=3,setsar=1,format=yuv420p",
         "-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "15", str(out)],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"scene {src.name} failed: {r.stderr[-200:]}")
    return out
