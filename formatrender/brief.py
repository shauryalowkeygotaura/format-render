"""Load and validate a format-engine brief, plus its format spec.

The brief is the contract between the two projects. Everything the renderer
needs arrives in it; nothing here reaches back into format-engine's internals
except the format spec JSON, which is a documented on-disk artifact.

A brief that failed format-engine's differentiation gate is refused by default.
Rendering a blocked brief is exactly the mistake the gate exists to prevent, so
it takes an explicit --force to do it anyway.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import config


class BriefError(RuntimeError):
    pass


@dataclass
class Beat:
    index: int
    narration: str
    visual: str
    seconds: float
    # Exact Wikimedia Commons queries, one per shot, used BEFORE stock video.
    # Real photographs of the actual subject (Coast Guard debris photos, NOAA
    # wreck images) beat any stock clip; stock stays for generic shots only.
    photos: list[str] = field(default_factory=list)
    # Designed full-frame cards (email, quote, title, stat), rendered as this
    # beat's FIRST shots. See cards.py. Dicts, read by kind.
    cards: list[dict] = field(default_factory=list)
    # Ready-made clips ({"file", "from"}) shown after the cards: a skill's scene, a Blender shot, a recording.
    clips: list[dict] = field(default_factory=list)
    # Written shot by shot: [{"scene", "text"}], the texts together are the narration. See scenes.told.
    shots: list[dict] = field(default_factory=list)


@dataclass
class Brief:
    title: str
    hook: str
    beats: list[Beat]
    topic: str
    format_slug: str
    description: str = ""
    # Purpose-written thumbnail overlay. Defaulted, so it must sit with the
    # other defaulted fields: a default before a non-default field is a
    # dataclass TypeError at import, which compile() cannot catch.
    thumbnail_text: str = ""
    hashtags: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    substance: list[dict] = field(default_factory=list)
    end_screen_followup: str = ""
    hook_photos: list[str] = field(default_factory=list)
    hook_clips: list[dict] = field(default_factory=list)
    # A story has its own drawn scenes in assets/stories/<story>/.
    story: str = ""
    look: str = ""              # one drawing style for the whole video (LOOKS in vtuber-render/scenes/stories/kit.js)
    hook_shots: list[dict] = field(default_factory=list)
    # [[beat, track, shot], ...]: which track of assets/music/themes starts at which beat (-1 = the hook), and at which
    # shot of it (0 when left out). The track "silence" stops the music dead.
    music: list[tuple[int, str, int]] = field(default_factory=list)
    outro: float = 0.0          # seconds the last picture and the music go on after the last word
    gate_passed: bool = True
    gate_failures: list[str] = field(default_factory=list)
    source: Path | None = None

    @property
    def drawn_in(self) -> str:
        """The folder of assets/stories this video's clips are in: the same story in another look is another set of clips."""
        return f"{self.story}-{self.look}" if self.look else self.story

    @property
    def narration_text(self) -> str:
        return " ".join(b.narration for b in self.beats)


def _resolve(ref: str) -> Path:
    """Accept a path, a bare filename, or a brief slug."""
    p = Path(ref)
    if p.exists():
        return p
    for cand in (config.BRIEF_DIR / ref,
                 config.BRIEF_DIR / f"{ref}.json"):
        if cand.exists():
            return cand
    matches = sorted(config.BRIEF_DIR.glob(f"*{ref}*.json"))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = "\n  ".join(m.name for m in matches)
        raise BriefError(f"{ref!r} matches several briefs:\n  {names}")
    raise BriefError(
        f"No brief matching {ref!r}. Looked in {config.BRIEF_DIR}.\n"
        f"Generate one with: python -m formatengine brief <format> --bend 0")


def _photo_list(v) -> list[str]:
    if not isinstance(v, list):
        return []
    return [x.strip()[:160] for x in v if isinstance(x, str) and x.strip()][:16]


def _shot_list(v, narration: str, where: str) -> list[dict]:
    """The authored shots, or [] when there are none. Shots that do not add up to the narration are an error."""
    if not v:
        return []
    ok = isinstance(v, list) and all(isinstance(s, dict) and re.fullmatch(r"[a-z][a-z0-9_]*", str(s.get("scene", "")))
                                     and str(s.get("text", "")).strip() for s in v)
    if not ok:
        raise BriefError(f"{where}: every shot needs a scene name and its text")
    if " ".join(s["text"] for s in v).split() != narration.split():
        raise BriefError(f"{where}: the shots' texts together must be exactly the narration")
    return [{"scene": s["scene"], "text": s["text"].strip(), **_acting(s, where)} for s in v]


def _acting(s: dict, where: str) -> dict:
    """How a shot is played, all optional: `mood` (one voice cue), `pause` (seconds of silence after its last word),
    `sounds` ([[name, seconds after the shot starts, dB]], negative seconds count from the last word)."""
    from .tidy import MOODS  # noqa: PLC0415
    out: dict = {}
    if s.get("mood"):
        if s["mood"] not in MOODS:
            raise BriefError(f"{where}: mood {s['mood']!r} is not one of {', '.join(sorted(MOODS))}")
        out["mood"] = s["mood"]
    if s.get("pause"):
        out["pause"] = max(0.0, min(4.0, float(s["pause"])))
    for x in s.get("sounds") or []:
        if not (isinstance(x, list) and len(x) == 3 and re.fullmatch(r"[a-z][a-z0-9-]*", str(x[0]))):
            raise BriefError(f"{where}: a sound is [name, seconds, dB], not {x!r}")
        out.setdefault("sounds", []).append((x[0], float(x[1]), max(-40.0, min(0.0, float(x[2])))))
    return out


def load_brief(ref: str, *, force: bool = False) -> Brief:
    path = _resolve(ref)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise BriefError(f"{path.name} is not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise BriefError(f"{path.name} is not a brief object")

    gate = raw.get("gate") or {}
    passed = bool(gate.get("passed", True))
    failures = list(gate.get("failures", []))
    if not passed and not force:
        detail = "\n  ".join(failures) or "(no detail recorded)"
        raise BriefError(
            f"{path.name} FAILED format-engine's differentiation gate:\n  {detail}\n\n"
            f"That gate is what keeps a channel out of the inauthentic-content\n"
            f"policy. Fix the brief and regenerate, or pass --force if you have\n"
            f"decided the risk is acceptable.")

    hook = (raw.get("hook") or "").strip()
    if not hook and not force:
        raise BriefError(
            f"{path.name} has no `hook`.\n\n"
            f"compose() leads the video with the hook, so an empty one ships a\n"
            f"video that opens cold on its first expository beat. That is exactly\n"
            f"what produced the asteroid render Shaurya rejected as 'no hooks were\n"
            f"used very boring info overall'. It was silently accepted because\n"
            f"this field used to default to \"\".\n\n"
            f"Fix the brief in format-engine and regenerate, or pass --force if\n"
            f"you have decided a hookless video is acceptable.")

    story = str(raw.get("story") or "")
    if story and not re.fullmatch(r"[a-z0-9_]+", story):
        raise BriefError(f"bad story name {story!r}")
    look = str(raw.get("look") or "")
    if look and not re.fullmatch(r"[a-z]+", look):
        raise BriefError(f"bad look {look!r}")
    beats_raw = raw.get("beats") or []
    if not beats_raw:
        raise BriefError(f"{path.name} has no beats to render")
    beats = []
    for i, b in enumerate(beats_raw):
        if not isinstance(b, dict):
            continue
        narration = (b.get("narration") or "").strip()
        if not narration:
            continue
        beats.append(Beat(
            index=len(beats),
            narration=narration,
            visual=(b.get("visual") or narration)[:200],
            seconds=float(b.get("seconds") or 0) or 0.0,
            photos=_photo_list(b.get("photos")),
            cards=[c for c in (b.get("cards") or []) if isinstance(c, dict)][:8],
            clips=[c for c in (b.get("clips") or []) if isinstance(c, dict) and c.get("file")][:8],
            shots=_shot_list(b.get("shots"), narration, f"beat {i + 1}"),
        ))
    if not beats:
        raise BriefError(f"{path.name} has beats but none carry narration")

    return Brief(
        title=raw.get("title") or path.stem,
        hook=hook,
        thumbnail_text=(raw.get("thumbnail_text") or "").strip(),
        beats=beats,
        topic=raw.get("topic") or "",
        format_slug=raw.get("format_slug") or "",
        description=raw.get("description") or "",
        hashtags=list(raw.get("hashtags") or []),
        tags=list(raw.get("tags") or []),
        substance=list(raw.get("substance") or []),
        end_screen_followup=raw.get("end_screen_followup") or "",
        hook_photos=_photo_list(raw.get("hook_photos")),
        hook_clips=[c for c in (raw.get("hook_clips") or []) if isinstance(c, dict) and c.get("file")][:8],
        story=story,
        look=look,
        music=[(int(m[0]), m[1], int(m[2]) if len(m) == 3 else 0) for m in raw.get("music") or []
               if isinstance(m, list) and len(m) in (2, 3) and isinstance(m[0], int) and re.fullmatch(r"[a-z_]+", str(m[1]))],
        hook_shots=_shot_list(raw.get("hook_shots"), hook, "hook"),
        outro=max(0.0, min(10.0, float(raw.get("outro") or 0))),
        gate_passed=passed,
        gate_failures=failures,
        source=path,
    )


def load_format_spec(slug: str) -> dict:
    """The measured format spec. Empty dict when unavailable, never an error.

    The renderer must still work when format-engine is not on this machine; it
    just falls back to sane defaults instead of building to measured numbers.
    """
    if not slug:
        return {}
    path = config.FORMAT_SPECS / f"{slug}.json"
    if not path.exists():
        return {}
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
        return spec if isinstance(spec, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}
