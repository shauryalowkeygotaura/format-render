"""Assemble the master video from a brief.

Per beat: narrate -> fetch a CC still -> Ken-Burns clip sized to the narration
-> mux that beat's audio. Then concat. Beat durations come from the narration
itself, never from the brief's `seconds` estimate, because a model's guess at
speech length is not the length edge-tts actually produces.

Checkpointed per beat: a killed render resumes instead of re-synthesising audio
and re-downloading imagery it already has.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import concurrent.futures as cf

import drawn_scenes as ds  # vendored at repo root, see drawn_scenes/VENDORED.txt

from . import broll, captions, cards, config, imagegen, queries, scenes, shots, visuals, voice
from .brief import Brief


@dataclass
class BeatRender:
    index: int
    start: float
    end: float
    narration: str
    image: str
    image_found: bool
    word_timings: list = field(default_factory=list)


@dataclass
class RenderResult:
    video_path: Path
    duration: float
    beats: list[BeatRender]
    hero_still: Path | None
    real_image_ratio: float
    # License credit for the music bed, appended to the upload description.
    music_credit: str = ""
    # Segments the chosen voice did not read (see voice.FALLBACKS): blocks the upload.
    wrong_voice: list[str] = field(default_factory=list)


# Six keeps the network and ffmpeg busy without thrashing a machine that is
# also encoding. Each worker is one download plus one x264 encode.
BROLL_WORKERS = 6
NARRATION_WORKERS = 3
STILL_WORKERS = 4          # Commons search + one Groq judge call + download per shot: all waiting
MAX_HOLD_SEC = 6.0         # longest one still may stay up when the next shot found no new picture


class ComposeError(RuntimeError):
    pass


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        raise ComposeError(f"{cmd[0]} failed: {' | '.join(tail) or proc.returncode}")


def _mux(clip: Path, audio: Path, out: Path, dur: float) -> None:
    """Exactly `dur` seconds of both. Never -shortest: a short picture track must not cut the voice.
    Uncompressed audio in .mov: AAC frames would add ~20 ms a beat and slide the captions."""
    _run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-i", str(audio),
          "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", f"apad,atrim=0:{dur:.6f}",
          "-c:a", "pcm_s16le", "-ar", "48000", str(out)])


def stream_seconds(path: Path, kind: str) -> float:
    """Length of the first video ('v') or audio ('a') stream; 0.0 when it is missing or unreadable."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", f"{kind}:0", "-show_entries",
                        "stream=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip().split("\n")[0].strip(","))
    except ValueError:
        return 0.0


def check_length(path: Path, planned: float, tolerance: float = 1.0) -> None:
    """Fail the render if the file is not as long as what was planned. The fine-art video of
    2026-12-25 planned 414 s, shipped 124 s, and was reported as a success."""
    got = {k: stream_seconds(path, k) for k in "va"}
    if any(abs(s - planned) > tolerance for s in got.values()):
        raise ComposeError(f"{path.name} should be {planned:.1f}s but has {got['v']:.1f}s of video "
                           f"and {got['a']:.1f}s of audio")


# Final-mix loudness. YouTube normalises to about -14 LUFS; the first
# engineering-failures render measured -26.4 LUFS integrated, i.e. ~12 dB
# quieter than everything around it, and Shaurya's first note was "the voice is
# too low". loudnorm on the final mix fixes it for every engine and every video.
TARGET_LUFS = -14.0
TRUE_PEAK = -1.5

# Background music: any .mp3/.wav/.m4a in assets/music (royalty-safe tracks
# only, e.g. YouTube Audio Library). None present -> voice only, still
# normalised. The bed sits at MUSIC_GAIN and ducks under the narration.
MUSIC_DIR = Path(__file__).resolve().parent.parent / "assets" / "music"
MUSIC_GAIN = 0.22


def music_credit(track: Path | None) -> str:
    """The attribution a CC-BY track requires, from assets/music/CREDITS.json.

    A track with no recorded credit returns a loud placeholder instead of "",
    so an unlicensed-looking upload is caught at review, not by Content ID.
    """
    if track is None:
        return ""
    try:
        credits = json.loads((MUSIC_DIR / "CREDITS.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        credits = {}
    return credits.get(track.name) or f"MUSIC CREDIT MISSING for {track.name}: check its license before upload"


def pick_music(seed: str) -> Path | None:
    """A stable track per video (crc32 of the seed, not hash(): per-process salt)."""
    if not MUSIC_DIR.is_dir():
        return None
    tracks = sorted(p for p in MUSIC_DIR.iterdir()
                    if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".flac"))
    if not tracks:
        return None
    return tracks[zlib.crc32(seed.encode("utf-8")) % len(tracks)]


def story_music(plan: list[tuple], starts: list[float], total: float, work: Path, outro: float = 0.0,
                shots_at: dict[int, list[float]] | None = None) -> tuple[Path | None, str]:
    """One bed that changes with the story, and its credits. `starts`: when each beat begins, the hook's first;
    `shots_at`: {beat: when each of its shots begins}, for a cue inside a beat. The track "silence" is a dead stop.
    Nothing when a track is missing: the usual single track plays instead."""
    themes, cues = MUSIC_DIR / "themes", []
    for b, name, *k in sorted(plan, key=lambda m: (m[0], m[2] if len(m) > 2 else 0)):
        if -1 <= b < len(starts) - 1:
            at = (shots_at or {}).get(b, [])
            cues.append((max(0.0, at[k[0]] if k and 0 < k[0] < len(at) else starts[b + 1]), themes / f"{name}.mp3"))
    if not cues or (gone := [f.name for _, f in cues if not f.is_file() and f.stem != "silence"]):
        if cues:
            print(f"  music: {', '.join(gone)} not in {themes}, using one track instead")
        return None, ""
    ends = [s for s, _ in cues[1:]] + [total]
    fades = [.12 if b.stem == "silence" else .5 if a.stem == "silence" else 1.2 for (_, a), (_, b) in zip(cues, cues[1:])] + [0]
    cmd, graph = ["ffmpeg", "-y", "-loglevel", "error"], []
    for k, ((start, f), end) in enumerate(zip(cues, ends)):
        length = end - start + fades[k]
        if f.stem == "silence":                  # loudnorm cannot measure nothing
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            graph.append(f"[{k}:a]atrim=0:{length:.3f},asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{k}]")
            continue
        cmd += ["-stream_loop", "-1", "-i", str(f)]
        graph.append(f"[{k}:a]atrim=0:{length:.3f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
                     f"loudnorm=I=-16:TP=-2,aresample=48000[a{k}]")
    last = "a0"
    for k in range(1, len(cues)):
        graph.append(f"[{last}][a{k}]acrossfade=d={fades[k - 1]}:c1=tri:c2=tri[x{k}]")
        last = f"x{k}"
    if outro > 1:                                # the music resolves instead of stopping dead
        graph.append(f"[{last}]afade=t=out:st={total - min(3.0, outro * .7):.3f}:d={min(3.0, outro * .7):.3f}:curve=qsin[end]")
        last = "end"
    out = work / "bed.wav"
    _run([*cmd, "-filter_complex", ";".join(graph), "-map", f"[{last}]", str(out)])
    credits = json.loads((MUSIC_DIR / "CREDITS.json").read_text(encoding="utf-8"))
    names = list(dict.fromkeys(f"themes/{f.name}" for _, f in cues if f.stem != "silence"))
    return out, "\n".join(credits.get(n) or f"MUSIC CREDIT MISSING for {n}" for n in names)


SOUND_DIR = Path(__file__).resolve().parent.parent / "assets" / "sounds"


def story_sounds(placed: list[tuple[str, float, float]], total: float, work: Path) -> tuple[Path | None, str]:
    """Close-up sounds (a lock, footsteps) as one track beside the voice, and their credits. [(name, second, peak dB)]"""
    cmd, graph, names = ["ffmpeg", "-y", "-loglevel", "error"], [], []
    for name, at, db in placed:
        f = next(iter(sorted(SOUND_DIR.glob(f"{name}.*"))), None)
        if f is None:
            print(f"  sound {name} not in {SOUND_DIR}, left out")
            continue
        probe = subprocess.run(["ffmpeg", "-i", str(f), "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, errors="replace")
        peak = re.search(r"max_volume: (-?[\d.]+) dB", probe.stderr)
        cmd += ["-i", str(f)]
        graph.append(f"[{len(names)}:a]aresample=48000,aformat=channel_layouts=stereo,volume={db - float(peak[1] if peak else 0):.1f}dB,"
                     f"adelay={max(0, int(at * 1000))}:all=1[s{len(names)}]")
        names.append(f.name)
    if not names:
        return None, ""
    out = work / "sounds.wav"
    _run([*cmd, "-filter_complex", ";".join(graph) + ";" + "".join(f"[s{k}]" for k in range(len(names)))
          + f"amix=inputs={len(names)}:duration=longest:normalize=0,apad=whole_dur={total:.3f},atrim=0:{total:.3f}[o]", "-map", "[o]", str(out)])
    try:
        credits = json.loads((SOUND_DIR / "credits.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        credits = {}
    said = []
    for n in dict.fromkeys(names):
        c = credits.get(n)
        if not c:
            said.append(f"SOUND CREDIT MISSING for {n}")
        elif c.get("license") != "cc0":
            said.append(f"Sound: \"{c['title']}\" by {c['creator']}, CC {str(c['license']).upper()} ({c['source']})")
    return out, "\n".join(said)


def _premix(music: Path | None, sounds: bool = False) -> str:
    """Audio graph up to (not including) loudness, ending in [m]. Inputs: 0 voice, then the music, then the sounds."""
    if sounds:
        return _premix(music).removesuffix("[m]") + f"[vm];[vm][{2 if music else 1}:a]amix=inputs=2:duration=first:normalize=0[m]"
    # Gentle narrator compression first. TTS speech is peaky: without it the
    # true-peak ceiling stopped loudnorm at -15.4 LUFS instead of -14, and the
    # voice sounded thin next to real channels.
    comp = "acompressor=threshold=-20dB:ratio=3:attack=5:release=120:makeup=2"
    if music is None:
        return f"[0:a]{comp}[m]"
    # Duck the bed under the voice: the narration keys a compressor on the
    # music, so the music swells in the gaps and drops while words land.
    return (f"[0:a]{comp},asplit=2[voice][key];"
            f"[1:a]volume={MUSIC_GAIN}[bed];"
            f"[bed][key]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=450[duck];"
            f"[voice][duck]amix=inputs=2:duration=first:normalize=0[m]")


def _loudnorm_pass2(inputs_cmd: list[str], music: Path | None, sounds: bool = False) -> str:
    """Two-pass loudnorm: measure the real mix, then correct it linearly.

    Single-pass loudnorm undershot by ~2 LU on a test cut (-16.1 vs -14), and
    volume was the first complaint about the first render. Pass 1 measures the
    finished mix (audio only, fast); pass 2 applies the measured values with
    linear=true. Falls back to single-pass if the measurement cannot be read.
    """
    base = f"loudnorm=I={TARGET_LUFS}:TP={TRUE_PEAK}:LRA=11"
    probe = inputs_cmd + ["-filter_complex", f"{_premix(music, sounds)};[m]{base}:print_format=json[a]",
                          "-map", "[a]", "-vn", "-f", "null", "-"]
    probe = [a for a in probe if a not in ("-loglevel", "error")] + ["-hide_banner"]
    proc = subprocess.run(probe, capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr or "", re.S)
    if proc.returncode != 0 or not m:
        return base
    try:
        j = json.loads(m.group(0))
        return (f"{base}:measured_I={j['input_i']}:measured_TP={j['input_tp']}"
                f":measured_LRA={j['input_lra']}:measured_thresh={j['input_thresh']}"
                f":offset={j['target_offset']}:linear=true")
    except (ValueError, KeyError):
        return base


def _concat(parts: list[Path], out: Path, work: Path,
            caption_file: Path | None = None, music: Path | None = None, sounds: Path | None = None) -> None:
    listfile = work / "concat.txt"
    # Absolute paths: the concat demuxer resolves relative entries against the
    # list file's own directory, which would double the prefix.
    listfile.write_text(
        "".join(f"file '{p.resolve().as_posix()}'\n" for p in parts),
        encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
           "-i", str(listfile)]
    if music is not None:
        # Loop the bed for the whole video; -shortest below trims it.
        cmd += ["-stream_loop", "-1", "-i", str(music)]
    if sounds is not None:
        cmd += ["-i", str(sounds)]

    # Burn captions in THIS pass rather than a second one. The concat already
    # re-encodes to libx264, so folding the subtitles filter in costs one
    # filtergraph and avoids a second generation of compression loss.
    # An empty caption file crashes the subtitles filter, hence the size check.
    vchain = "null"
    if caption_file is not None and caption_file.exists() and caption_file.stat().st_size > 0:
        vchain = f"subtitles='{captions.escape_filter_path(caption_file)}'"

    loud = _loudnorm_pass2(cmd, music, sounds is not None)
    achain = f"{_premix(music, sounds is not None)};[m]{loud}[a]"
    cmd += ["-filter_complex", f"[0:v]{vchain}[v];{achain}",
            "-map", "[v]", "-map", "[a]",
            # The only encode a viewer sees: intermediates are near-lossless, so
            # this pass sets final quality. CRF 20 (was default 23).
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", str(out)]
    _run(cmd)


def _palette_pair(spec: dict) -> tuple[str, str]:
    """Gradient fallback colours drawn from the format's own palette."""
    pal = (spec.get("thumbnail_checklist", {}) or {}).get("signature_palette", [])
    hexes = [c["hex"].lstrip("#") for c in pal if c.get("hex")][:2]
    while len(hexes) < 2:
        hexes.append("0b0f1a" if not hexes else hexes[-1])
    return f"0x{hexes[0]}", f"0x{hexes[1]}"


def _pick_hero(renders: list[BeatRender]) -> Path | None:
    """Choose the still the thumbnail should be built from.

    Not simply the first real image: thumbnails live on colour and separation,
    and the thumbnail builder has to hit the format's measured saturation and
    contrast. Handing it the most chromatic still gives that correction loop
    something to work with instead of a flat grey photograph it cannot rescue.
    """
    best, best_score = None, -1.0
    for r in renders:
        if not r.image_found:
            continue
        p = Path(r.image)
        if not p.exists():
            continue
        try:
            from PIL import Image, ImageStat
            im = Image.open(p).convert("RGB").resize((120, 68))
            sat = ImageStat.Stat(im.convert("HSV")).mean[1] / 255.0
            con = ImageStat.Stat(im.convert("L")).stddev[0] / 255.0
        except (OSError, ImportError, IndexError):
            continue
        score = sat * 0.65 + con * 0.35
        if score > best_score:
            best, best_score = p, score
    if best is None:
        for r in renders:
            if r.image_found:
                return Path(r.image)
    return best


LOOKS = ("papercut", "sketch", "anatomy")   # --drawn-style all: every drawn look in turn


def _made_of(text: str, drawn: str, shots_: list[dict] | None = None, story: str = "",
             take: Path | None = None) -> str:
    """What a finished segment was made from. A resumed render reuses it only while this is unchanged: on 2026-12-26 a
    re-render after new scenes and a new cast returned the old video, and an edited script would have too."""
    files = [scenes.STORIES / story / f"{s['scene']}.mp4" for s in shots_] if shots_ else sorted(scenes.LIBRARY.glob("*.*"))
    library = "".join(f"{f.name}{f.stat().st_size if f.is_file() else 0}" for f in files) if drawn == "scenes" else ""
    if shots_:                                  # a redrawn clip can have the same size
        keys = scenes.STORIES / story / "keys.json"
        made = json.loads(keys.read_text(encoding="utf-8")) if keys.is_file() else {}
        library += "".join(str(made.get(s["scene"], "")) for s in shots_)
    code = Path(scenes.__file__).read_text(encoding="utf-8") if drawn == "scenes" else ""
    said = take.read_text(encoding="utf-8") if take and take.is_file() else ""      # a new or trimmed voice take counts too
    return hashlib.sha1("|".join((text, drawn, library, code, said)).encode()).hexdigest()


def compose(brief: Brief, spec: dict, work: Path, *, resume: bool = True,
            use_gen: bool = False, tone: str = "",
            verbose: bool = True, use_broll: bool = False,
            drawn: str = "scenes", drawn_style: str = "auto") -> RenderResult:
    """drawn: scenes (every shot is one of our own cinematic 3D scenes, no b-roll and no cards) | stock (photos/footage only) | mix (Groq picks, per beat, whether a code-drawn
    paper/sketch card says it better; also replaces gradient fallbacks) | drawn (a card every beat) |
    only (no b-roll at all: every shot is a card for the words being said, no footage, no web photos)."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    state_path = work / "beats.json"
    state = {}
    if resume and state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {}

    size = config.RESOLUTION
    palette = _palette_pair(spec)
    # The hook leads the video; it is narration, not metadata.
    segments = ([("hook", brief.hook)] if brief.hook else []) + \
               [(f"beat{b.index}", b.narration) for b in brief.beats]
    told = dict(zip([s for s, _ in segments], ([brief.hook_shots] if brief.hook else []) + [b.shots for b in brief.beats]))
    cues = ([brief.beats[0].visual] if brief.hook else []) + \
           [b.visual for b in brief.beats]
    # Exact real-photo queries per segment (see Beat.photos), aligned with cues.
    photo_lists = ([brief.hook_photos] if brief.hook else []) + \
                  [b.photos for b in brief.beats]
    card_lists = ([[]] if brief.hook else []) + [b.cards for b in brief.beats]
    clip_lists = ([brief.hook_clips] if brief.hook else []) + [b.clips for b in brief.beats]

    parts: list[Path] = []
    renders: list[BeatRender] = []
    # Stock clip ids already used ANYWHERE in this video.
    # Claims, not a plain set: the prefetch below fetches shots concurrently
    # and a plain set lets two workers pick the same clip before either
    # records it.
    used_clip_ids = broll.Claims(state.get('_used_clip_ids', []))
    # Pictures already used anywhere in this video, by URL and by content (one flat building
    # appeared in 5 of 21 sampled frames when this was tracked per beat).
    used_stills = broll.Claims(state.get("_used_stills", []))
    cursor = 0.0
    found_count = 0
    # Kept in the state file: a resumed render still has the segments an earlier run read wrongly.
    voice.FALLBACKS[:] = state.get("_wrong_voice", [])

    def _frames(slug: str, narration) -> tuple[int, int]:
        """(all, outro): a whole number of frames, never shorter than the voice, so beats add up without drift."""
        outro = round(brief.outro * config.FPS) if slug == segments[-1][0] else 0
        return math.ceil(max(narration.duration_sec, 1.0) * config.FPS - 1e-6) + outro, outro

    drawn = drawn if drawn in ("scenes", "stock", "mix", "drawn", "only") else "scenes"
    # Narrate every uncached segment CONCURRENTLY before the visual loop.
    # Narration (LLM markup, TTS per sentence, the STT timing pass) is all
    # network wait and was done one segment at a time, interleaved with the
    # visual work that does not depend on it. Three workers stays inside the
    # Groq and Deepgram per-minute limits; voice.narrate never raises (it
    # falls back to edge-tts), and a failed prefetch is simply redone inline.
    narr_cache: dict[str, object] = {}
    pending = [(slug, text) for slug, text in segments
               if brief.story or not (resume and (work / f"{slug}.mov").exists()     # a story's take needs every length; kept takes cost nothing
                       and state.get(slug, {}).get("made_of") == _made_of(text, drawn, told[slug], brief.drawn_in, work / "audio" / f"{slug}.take.json"))]
    if pending:
        def _narr(item):
            slug_, text_ = item
            try:
                return slug_, voice.narrate(text_, work / "audio", slug_, shots=told[slug_])
            except Exception:  # noqa: BLE001 - redone inline below
                return slug_, None
        with cf.ThreadPoolExecutor(max_workers=NARRATION_WORKERS) as pool:
            for slug_, n_ in pool.map(_narr, pending):
                if n_ is not None:
                    narr_cache[slug_] = n_

    # Better searches: one Groq call per beat, all waiting at once while the first beat is built.
    query_pool = cf.ThreadPoolExecutor(max_workers=NARRATION_WORKERS)
    shot_queries = {
        slug_: query_pool.submit(
            queries.plan,
            shots.spans(text_, shots.plan(narr_cache[slug_].duration_sec, words=len(text_.split()))),
            brief.topic, cue_ if cue_.strip() != text_.strip()[:200] else "")
        for (slug_, text_), cue_ in zip(segments, cues) if slug_ in narr_cache and drawn not in ("only", "scenes")}
    query_pool.shutdown(wait=False)

    # Code-drawn cards (drawn_scenes/, shared with vtuber-render & co): one Groq call over all beats.
    use_broll = use_broll and drawn not in ("only", "scenes")
    scene_shots: dict[str, list[tuple[dict, float]]] = {}
    if drawn == "scenes":                       # cast the whole video at once, so nothing repeats close by
        for slug_, _ in segments:
            if told[slug_] and slug_ in narr_cache:
                scene_shots[slug_] = scenes.told(told[slug_], brief.drawn_in, narr_cache[slug_].duration_sec, narr_cache[slug_].word_timings)
        if scene_shots:                         # one take: the clips are cut to these exact frames
            if lost := [s for s, _ in segments if told[s] and s not in scene_shots]:
                raise RuntimeError(f"no narration for {', '.join(lost)}; run it again")
            take = [[p["scene"], n] for slug_, picks_ in scene_shots.items()
                    for (p, _), n in zip(picks_, scenes.lengths(picks_, *_frames(slug_, narr_cache[slug_])))]
            if not scenes.rendered(brief.drawn_in, take):
                (work / "take.json").write_text(json.dumps(take), encoding="utf-8")
                raise RuntimeError(f"the {len(take)} scenes of this story are not rendered for this narration yet. In vtuber-render: "
                                   f"python scripts/build_story.py {brief.story}{' --look ' * bool(brief.look)}{brief.look} --out {scenes.STORIES / brief.drawn_in} "
                                   f"--take {work / 'take.json'}")
        cuts = [(slug_, line, sec) for slug_, text_ in segments if slug_ in narr_cache and not told[slug_]
                for line, sec in scenes.cut(text_, narr_cache[slug_].duration_sec, narr_cache[slug_].word_timings)]
        if cuts:
            shot_list = scenes.cast([c[1] for c in cuts], brief.topic, scenes.catalogue())
            for (slug_, _, sec), pick in zip(cuts, shot_list):
                scene_shots.setdefault(slug_, []).append((pick, sec))
            for line in scenes.weak(shot_list) if verbose else []:
                print(f"  no scene really shows: {line[:90]}")
    drawn_specs: list[dict] = []
    drawn_beats: set[int] = set()
    if drawn not in ("stock", "scenes"):
        drawn_specs = ds.plan([t for _, t in segments], decide=(drawn == "mix"),
                              video="a 16:9 documentary-style explainer video",
                              stock="a real photograph or stock video of the subject")
        drawn_beats = set(range(len(segments))) if drawn in ("drawn", "only") else ds.decide(drawn_specs)
        if verbose:
            print(f"  drawn cards ({drawn}): beats {sorted(drawn_beats)}")
    drawn_look = ds.choose_style(drawn_style, brief.title)

    cards_in_beat: dict[int, int] = {}
    looks_used: list[str] = []
    words_in_beat: dict[int, set[str]] = {}
    shot_specs: dict[int, list[dict]] = {}

    def _draw(i: int, k: int, seconds: float, shot_lines: list[str] | None = None) -> Path | None:
        if not drawn_specs:
            return None
        # The beat's Groq-picked card is shown once. Further cards in the same beat (photos the
        # judge rejected) get their own headline + icon: ONE Groq call plans every shot of the
        # beat on first need (keyword rules if Groq is down). Never one card 17 times, never
        # keyword-salad headlines ("sweating buying") - both seen on 2026-11-24 CI runs.
        n = cards_in_beat.get(i, 0)
        if (n == 0 and drawn != "only") or not shot_lines or k >= len(shot_lines):
            spec = drawn_specs[i]
        else:
            if i not in shot_specs:
                # Planned from the words spoken during each shot, not from search keywords: joining
                # scraped keywords once drew "Titanium certified" over a sub that never was.
                said = ds.clauses(segments[i][1]) or [segments[i][1]]
                lines = [said[j * len(said) // len(shot_lines)] for j in range(len(shot_lines))]
                shot_specs[i] = ds.plan(lines, video="a 16:9 documentary-style explainer video")
            spec = shot_specs[i][k]
            shown = words_in_beat.setdefault(i, {drawn_specs[i]["word"].lower()})
            if spec["word"].lower() in shown:   # same clause as an earlier card: quote another one
                spec = next((s for c in ds.clauses(segments[i][1])
                             if (s := ds.fallback_spec(c))["word"].lower() not in shown), spec)
            shown.add(spec["word"].lower())
        look = LOOKS[len(looks_used) % len(LOOKS)] if drawn_style == "all" else drawn_look
        looks_used.append(look)
        try:
            out = ds.render(look, spec, seconds, work / "drawn", size=size, seed=7 + i * 31 + k)
            cards_in_beat[i] = n + 1
            return out
        except (RuntimeError, ValueError) as e:
            print(f"  drawn card failed (beat {i}, shot {k}): {e}")
            return None

    def _finish(i, slug, text, narration, files, lens, dur, still_ref, ok, mark) -> None:
        """Join the shots, add the voice, and record the beat so a stopped render resumes after it."""
        muxed = work / f"{slug}.mov"
        track = shots.concat(files, lens, work / f"{slug}_track.mp4", config.FPS)
        _mux(track, narration.audio_path, muxed, dur)
        parts.append(muxed)
        # Word timings are local to this segment; shift them or every caption clusters at zero.
        renders.append(BeatRender(
            index=i, start=cursor, end=cursor + dur, narration=text, image=still_ref, image_found=ok,
            word_timings=[(w, s + cursor, e + cursor) for w, s, e in narration.word_timings]))
        state[slug] = {"made_of": _made_of(text, drawn, told[slug], brief.drawn_in, work / "audio" / f"{slug}.take.json"), "start": cursor, "end": cursor + dur, "image": still_ref,
                       "image_found": ok, "word_timings": narration.word_timings}
        # So a RESUMED render does not re-use clips that cached segments already show.
        state["_used_clip_ids"] = sorted(used_clip_ids)
        state["_used_stills"] = sorted(used_stills)
        state["_wrong_voice"] = list(voice.FALLBACKS)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        if verbose:
            print(f"  [{i+1}/{len(segments)}] {slug}: {dur:5.1f}s  {len(files)} shots ({dur/max(len(files),1):.1f}s each)  {mark}")

    for i, ((slug, text), cue) in enumerate(zip(segments, cues)):
        muxed = work / f"{slug}.mov"
        cached = state.get(slug)
        if resume and muxed.exists() and cached and cached.get("made_of") == _made_of(text, drawn, told[slug], brief.drawn_in, work / "audio" / f"{slug}.take.json"):
            dur = float(cached["end"]) - float(cached["start"])
            parts.append(muxed)
            found_count += 1 if cached.get("image_found") else 0
            renders.append(BeatRender(
                index=i, start=cursor, end=cursor + dur, narration=text,
                image=cached.get("image", ""), image_found=cached.get("image_found", False),
                word_timings=[(w, s + cursor, e + cursor)
                              for w, s, e in cached.get("word_timings", [])]))
            cursor += dur
            if verbose:
                print(f"  [{i+1}/{len(segments)}] {slug}: cached ({dur:.1f}s)")
            continue

        narration = narr_cache.get(slug) or voice.narrate(text, work / "audio", slug, shots=told[slug])
        total_frames, outro = _frames(slug, narration)
        dur = total_frames / config.FPS

        if drawn == "scenes":
            if slug not in scene_shots and told[slug]:
                scene_shots[slug] = scenes.told(told[slug], brief.drawn_in, narration.duration_sec, narration.word_timings)
            if slug not in scene_shots:         # its narration failed the first time round
                cuts = scenes.cut(text, narration.duration_sec, narration.word_timings)
                scene_shots[slug] = list(zip(scenes.cast([x for x, _ in cuts], brief.topic, scenes.catalogue()), [n for _, n in cuts]))
            picks = scene_shots[slug]
            lens = scenes.lengths(picks, total_frames, outro)
            own = [visuals.own_clip(c, work / "own", n / config.FPS, size)
                   for c, n in zip(clip_lists[i] if i < len(clip_lists) else [], lens)]
            jobs = [(k, p["file"], n, p["take"], p.get("told", False)) for k, ((p, _), n) in enumerate(zip(picks, lens)) if k >= len(own) or own[k] is None]
            with cf.ThreadPoolExecutor(max_workers=3) as pool:
                made = dict(pool.map(lambda j: (j[0], scenes.fit(j[1], work / "shots" / f"{slug}_{j[0]:02d}.mp4", j[2],
                                                                  config.FPS, size, j[3], j[4])), jobs))
            files = [made.get(k) or own[k] for k in range(len(picks))]
            still_ref = str(work / "img" / f"{slug}.jpg")
            Path(still_ref).parent.mkdir(parents=True, exist_ok=True)
            _run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{lens[0] / config.FPS * .5:.2f}", "-i", str(files[0]),
                  "-frames:v", "1", "-q:v", "2", still_ref])
            _finish(i, slug, text, narration, files, lens, dur, still_ref, True, " ".join(p["scene"] for p, _ in picks))
            cursor += dur
            continue

        # One beat used to be ONE still held for the whole beat, which on a real
        # render meant a single photograph on screen for 29 seconds against a
        # 3-to-5 second target. Cut it into shots instead, each with its own cue
        # taken from the narration it covers, so the picture tracks what is
        # being said and a bad match costs seconds rather than half a minute.
        n_shots = shots.plan(dur, words=len(text.split()),
                             seconds=shots.CARD_SECONDS if drawn == "only" else shots.SHOT_SECONDS)
        # A purpose-written `visual` cue beats keywords scraped from narration.
        # The 2026-10-22 Machchhu render searched stock with narration words
        # ("Two different causes" -> a sunny festival crowd, "more than five
        # hundred people" -> men pushing a tree), while the beat's own cue said
        # "suspension bridge cables crowd evening". When the brief carries a
        # visual, every shot uses it; variety comes from `variant=k` and the
        # used-clip dedupe, not from swapping in unrelated words.
        # Stock VIDEO only: stills keep per-shot cues, because fetch_still has no
        # variant and one repeated query would return one photo, dedupe away,
        # and hold a single image for the whole beat. Commons stills also do
        # better on narration names (Machchhu, Morbi) than on generic cues.
        authored = bool(cue and cue.strip() and cue.strip() != text.strip()[:120])
        cue_list = shots.shot_cues(text, cue, n_shots)
        said = shots.spans(text, n_shots)
        planned = shot_queries[slug].result() if slug in shot_queries else None
        if not planned or len(planned) != n_shots:
            planned = [{"video": "", "photo": ""}] * n_shots
        broll_cues = [cue] * n_shots if authored else cue_list
        photos = photo_lists[i] if i < len(photo_lists) else []
        card_specs = card_lists[i] if i < len(card_lists) else []
        # Designed cards first, then named real photos, then stock. Never more
        # cards+photos than the beat has shots for.
        card_specs = card_specs[:n_shots]
        own = [p for c in (clip_lists[i] if i < len(clip_lists) else [])
               if (p := visuals.own_clip(c, work / "own", dur / n_shots, size))]
        own = own[:max(0, n_shots - len(card_specs))]
        photos = photos[:max(0, n_shots - len(card_specs) - len(own))]
        card_pngs = (cards.render_cards(card_specs, work / "cards", slug)
                     if card_specs else [])
        designed = len(card_specs) + len(own) + len(photos)
        shot_files: list[Path] = []
        lens: list[int] = []                    # frames each entry of shot_files is on screen
        held: tuple[Path, Path, bool] | None = None   # (still, clip, zoom_in) while the last shot is a photo
        first_still: Path | None = None
        first_ok = False

        seg = dur / n_shots
        frames = shots.frame_counts(total_frames, n_shots)
        (work / "shots").mkdir(parents=True, exist_ok=True)
        # Fetch every shot's footage CONCURRENTLY, then assemble in order.
        # Only the fetch is parallel: the assembly below carries order-dependent
        # state (first_still, held, append order) that a thread pool
        # would scramble. Measured 4.6s per clip after the download and encode
        # fixes, so 225 shots cost 17 minutes serially; the work is network and
        # ffmpeg, both of which idle a 18-core machine one clip at a time.
        prefetched: dict[int, Path | None] = {}
        if use_broll:
            def _grab(k: int, cue_text: str):
                return k, broll.fetch_clip(
                    cue_text, work / "shots" / f"{slug}_{k:02d}_b.mp4",
                    seg, size, topic=brief.topic, used_ids=used_clip_ids,
                    # Forced faces only for scraped cues: an authored cue already
                    # says whether people belong in frame, and a random stock
                    # model in a disaster story is worse than no face at all.
                    want_face=(not authored and not planned[k]["video"]
                               and k % broll.FACE_EVERY_NTH_SHOT == 1),
                    variant=k, term=planned[k]["video"])
            with cf.ThreadPoolExecutor(max_workers=BROLL_WORKERS) as pool:
                todo = [(k, q) for k, q in enumerate(broll_cues) if k >= designed]
                for k, clip in pool.map(lambda a: _grab(*a), todo):
                    prefetched[k] = clip

        # A real photo for every shot footage could not fill, also fetched together.
        def _still(k: int) -> tuple[Path, bool]:
            return visuals.fetch_still(
                planned[k]["photo"] or cue_list[k], work / "img" / f"{slug}_{k:02d}.jpg", size,
                subject=brief.topic, palette=palette, used=used_stills,
                # mix/drawn: judge the Commons picks too; off-topic -> drawn card below
                judge=(None if drawn == "stock" else
                       (lambda urls: broll.relevant_stills(urls, said[k] or text, brief.topic))))
        stills: dict[int, tuple[Path, bool]] = {}
        if not use_gen and drawn != "only":
            need = [k for k in range(designed, n_shots) if prefetched.get(k) is None
                    and not (i in drawn_beats and k == designed)]
            with cf.ThreadPoolExecutor(max_workers=STILL_WORKERS) as pool:
                stills = dict(zip(need, pool.map(_still, need)))

        for k, shot_cue in enumerate(cue_list):
            zoom_in = (i + k) % 2 == 0
            photo: Path | None = None
            shot_out = work / "shots" / f"{slug}_{k:02d}.mp4"

            clip = prefetched.get(k)
            # A beat Groq marked "drawn" gets its card in the first slot no designed card/photo owns.
            if drawn == "only" and k >= designed:
                clip = _draw(i, k, seg + 0.1, shot_lines=cue_list)
            elif i in drawn_beats and k == designed:
                clip = _draw(i, k, seg + 0.1) or clip   # cards round to 0.1 s: a touch long, then cut

            # A designed card for this shot wins over everything else.
            if clip is None and k < len(card_pngs) and card_pngs[k] is not None:
                clip = visuals.ken_burns(card_pngs[k], shot_out, seg, size,
                                         zoom_in=True)
                if first_still is None:
                    first_still, first_ok = card_pngs[k], True
            # Then the beat's own clips, then a named real photo.
            ck = k - len(card_specs)
            if clip is None and 0 <= ck < len(own):
                clip = own[ck]
            pk = ck - len(own)
            if clip is None and 0 <= pk < len(photos):
                still, ok = visuals.fetch_exact(
                    photos[pk], work / "img" / f"{slug}_{k:02d}_p.jpg")
                if ok:
                    if used_stills.claim(shots.digest(still)):
                        if first_still is None:
                            first_still, first_ok = still, True
                        clip = visuals.ken_burns(still, shot_out, seg, size, zoom_in=zoom_in)
                        photo = still

            # Generated imagery, when asked for. Built from the BEAT'S `visual`
            # field, which is purpose-written to describe what should be seen,
            # rather than from keywords scraped out of the narration. That is
            # the whole difference: stock search can only approximate the
            # subject, generation makes it true by construction.
            if clip is None and use_gen:
                prompt = imagegen.build_prompt(cue, shot_cue, tone)
                img = imagegen.generate(prompt, work / "gen" / f"{slug}_{k:02d}.jpg",
                                        seed=abs(hash((slug, k))) % 100000)
                if img is not None:
                    clip = visuals.ken_burns(img, shot_out, seg, size,
                                             zoom_in=((i + k) % 2 == 0))

            if clip is None:
                still, shot_ok = stills.get(k) or _still(k)
                if not shot_ok and drawn != "stock":
                    # No real photo: a drawn card carries the line, a gradient carries nothing.
                    clip = _draw(i, k, seg + 0.1, shot_lines=cue_list)
                if clip is None:
                    if not shot_ok and held and lens[-1] + frames[k] <= MAX_HOLD_SEC * config.FPS:
                        # Nothing new to show: keep the last photo moving instead of repeating a
                        # picture. The shot's TIME is never dropped, or the voice would lose it.
                        lens[-1] += frames[k]
                        visuals.ken_burns(held[0], held[1], lens[-1] / config.FPS, size, zoom_in=held[2])
                        continue
                    if first_still is None:
                        first_still, first_ok = still, shot_ok
                    clip = visuals.ken_burns(still, shot_out, seg, size, zoom_in=zoom_in)
                    photo = still if shot_ok else None
            held = (photo, shot_out, zoom_in) if photo else None
            shot_files.append(clip)
            lens.append(frames[k])

        # Resolve what this beat actually got BEFORE counting it. first_still
        # stays None when stock video supplied every shot: there is no still to
        # record, but the beat did get real footage, so counting it as a
        # gradient fallback would understate real_image_ratio and print
        # "gradient" for a beat that is nothing of the sort.
        if first_still is None:
            still_ref = ""          # no still exists; not an image path
            first_ok = True         # stock footage IS real imagery
        else:
            still_ref = str(first_still)
        found_count += 1 if first_ok else 0

        _finish(i, slug, text, narration, shot_files, lens, dur, still_ref, first_ok, "footage" if first_ok else "gradient")
        cursor += dur

    if not parts:
        raise ComposeError("nothing rendered")

    # Name the master after the render, not after the work directory, or every
    # render on disk is called "work.mp4".
    master = work.parent / f"{work.parent.name}.mp4"

    # Captions on the long-form master. Until now only the vertical shorts got
    # them, because the caption builder lived inside shorts.py, so every
    # long-form upload shipped with no subtitles at all.
    # 0.08 rather than the shorts' 0.14: a 16:9 master has no Shorts UI overlay
    # to clear, so the text can sit lower without being crowded.
    all_words = [wt for b in renders for wt in b.word_timings]
    caption_file = None
    if all_words:
        # Emphasis words come from paralang's markup (`*word*`), saved beside
        # each segment's audio by paced.py. They pop on screen as the word lands.
        pops: set[str] = set()
        for marked in (work / "audio").glob("*.marked.txt"):
            try:
                pops.update(re.findall(r"\*([^*\n]+)\*", marked.read_text(encoding="utf-8")))
            except OSError:
                pass
        pops = {w for p_ in pops for w in p_.split()}
        caption_file = captions.build(
            all_words, 0.0, cursor, work / "master.ass",
            config.RESOLUTION, margin_frac=0.07, pops=None if drawn in ("only", "scenes") else pops, font_frac=0.052)
        if verbose:
            print(f"  captions: {caption_file.name}")
    shots_at, placed = {}, []                    # when every written shot starts, and the sounds that belong to it
    for r, (slug, _) in zip(renders, segments):
        rows = told[slug]
        if not rows or slug not in scene_shots:
            continue
        lens = scenes.lengths(scene_shots[slug], round((r.end - r.start) * config.FPS), round(brief.outro * config.FPS) if r is renders[-1] else 0)
        at = [r.start + sum(lens[:k]) / config.FPS for k in range(len(lens))]
        shots_at[r.index - (1 if brief.hook else 0)] = at
        n = 0
        for row, t0 in zip(rows, at):
            n += len(row["text"].split())
            last = r.word_timings[n - 1][2] if len(r.word_timings) >= n else t0
            placed += [(name, (t0 + t) if t >= 0 else last - t - .01, db) for name, t, db in row.get("sounds", [])]
    bed, bed_credit = story_music(brief.music, [r.start for r in renders] if brief.hook else [0.0, *(r.start for r in renders)],
                                  renders[-1].end, work, brief.outro, shots_at) if brief.music else (None, "")
    music = bed or pick_music(brief.title)
    fx, fx_credit = story_sounds(placed, renders[-1].end, work) if placed else (None, "")
    _concat(parts, master, work, caption_file, music=music, sounds=fx)
    check_length(master, cursor)

    hero = _pick_hero(renders)

    return RenderResult(
        video_path=master,
        duration=cursor,
        beats=renders,
        hero_still=hero,
        real_image_ratio=round(found_count / max(1, len(segments)), 2),
        music_credit="\n".join(x for x in (bed_credit or music_credit(music), fx_credit) if x),
        wrong_voice=list(voice.FALLBACKS),
    )


# A duration in a title is only a RUNTIME claim when nothing after it turns it
# into subject matter. "Explained in 12 Minutes" promises a length, while
# "6 Hours Before Impact" is about the asteroid. Flagging that second one is how
# a gate starts crying wolf, and a gate that cries wolf is a gate nobody reads.
# "of" is excluded on purpose: "12 Minutes of Pure Chaos" is a real claim.
_TITLE_DURATION = re.compile(
    r"(?:in\s+)?(\d+)\s*(?:\+\s*)?(minute|minutes|min|mins|hour|hours|hr|hrs)\b"
    r"(?!\s+(?:before|after|ago|earlier|later|into|from|without|since|until|till)\b)",
    re.IGNORECASE)


def title_duration_conflict(title: str, actual_sec: float) -> str | None:
    """Does the title promise a length the render does not deliver?

    The asteroid render went out as "Every Scariest Asteroid Explained in 12
    Minutes" over 2 minutes 54 seconds of video. Nobody caught it because
    nothing compared the two numbers. A title that overstates length by 4x is
    a bait complaint waiting to happen, and it is metadata, so it is cheap to
    catch here and free to fix without re-rendering.

    Returns a description of the conflict, or None when the title is honest.
    Tolerance is deliberately loose: "in 10 minutes" over 8 real minutes is
    normal rounding, 12 claimed over 3 actual is not.
    """
    m = _TITLE_DURATION.search(title or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    claimed = n * 3600 if unit.startswith(("hour", "hr")) else n * 60
    if claimed <= 0:
        return None
    ratio = actual_sec / claimed
    if 0.6 <= ratio <= 1.8:
        return None
    return (f"title claims {n} {unit} ({claimed/60:.0f}m) but the render is "
            f"{actual_sec/60:.1f}m ({ratio:.0%} of claimed)")


def write_manifest(brief: Brief, result: RenderResult, thumb: dict,
                   out: Path, shorts: list[dict] | None = None) -> Path:
    """Everything an upload step needs, so this project never touches OAuth."""
    checklist = [
        "Made for kids: NO (channel setting AND video setting)",
        "End screen added, pointing at the follow-up title above",
        "Auto-dubbing ON",
        "Altered/synthetic content disclosure: not required when all stills "
        "are Commons photography; required if you swap in generated imagery",
        "Attribution for CC-BY stills belongs in the description",
    ]
    blockers: list[str] = []

    conflict = title_duration_conflict(brief.title, result.duration)
    if conflict:
        blockers.append(f"retitle before upload. {conflict}")

    # Layout is the one thumbnail trait the correction loop cannot fix.
    # Saturation, contrast and brightness are continuous, so a pass can nudge
    # them; layout is categorical. build_best already tries every still, so a
    # layout miss on the winner means NO candidate had the right composition,
    # which is an imagery problem upstream, not a thumbnail problem. That
    # deserves to be visible instead of sitting in a field nobody reads.
    advice = (thumb or {}).get("layout_advice")
    if advice:
        blockers.append(f"thumbnail composition. {advice}")

    # Repeated stills are why the asteroid render showed one Ceres image for
    # its first 30 seconds. Cheap to detect here, and invisible otherwise.
    # Compare CONTENT, not filenames. compose() gives the hook beat[0]'s visual
    # cue, so the hook and the first beat fetch the same picture into two
    # different files. A filename comparison called that "5 distinct stills"
    # and stayed silent while the video opened on the same image twice, which
    # is precisely the defect this check exists to catch.
    digests: dict[str, list[str]] = {}
    for b in result.beats:
        if not b.image:
            continue
        f = Path(b.image)
        try:
            key = hashlib.sha1(f.read_bytes()).hexdigest()
        except OSError:
            key = str(f)  # unreadable: fall back to the path so it still counts
        digests.setdefault(key, []).append(f.name)
    if digests:
        total = sum(len(v) for v in digests.values())
        dupes = {k: v for k, v in digests.items() if len(v) > 1}
        if dupes:
            worst = max(dupes.values(), key=len)
            blockers.append(
                f"imagery repeats: {total} beats use only {len(digests)} distinct "
                f"images, and {' and '.join(worst)} are byte-identical. "
                f"Reuse reads as a frozen video.")

    if wrong := getattr(result, "wrong_voice", []):
        blockers.append(f"wrong voice. {len(wrong)} segments were not read by the chosen voice "
                        f"({voice.PROVIDER}): {', '.join(wrong[:6])}")

    for b in blockers:
        # First items, and shouted, because an upload step scanning this list
        # should trip over them rather than find them under routine items.
        print(f"  WARNING: {b}")
    checklist = [f"BLOCKER: {b}" for b in blockers] + checklist

    payload = {
        "title": brief.title,
        "description": brief.description + (
            f"\n\n{result.music_credit}" if getattr(result, 'music_credit', '') else ""),
        "hashtags": brief.hashtags,
        "tags": brief.tags,
        "end_screen_followup": brief.end_screen_followup,
        "format_slug": brief.format_slug,
        "topic": brief.topic,
        "source_brief": str(brief.source) if brief.source else "",
        "video": str(result.video_path),
        "duration_sec": round(result.duration, 2),
        "real_image_ratio": result.real_image_ratio,
        "thumbnail": thumb,
        "shorts": shorts or [],
        "beats": [asdict(b) for b in result.beats],
        "upload_checklist": checklist,
        "title_duration_conflict": conflict,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out
