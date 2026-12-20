"""Build a thumbnail TO a measured format spec, then verify it against that spec.

This is the reason format-render exists as its own project rather than a flag on
an existing pipeline. Every other renderer in this vault composites a thumbnail
that looks good. This one composites a thumbnail that *matches numbers measured
off channels the algorithm is currently rewarding*, then re-measures its own
output and corrects until it agrees.

The loop:

    format-engine deconstruct  ->  measured checklist (layout, palette,
                                   header band, saturation, contrast, brightness)
    format-render thumbnail    ->  composite built to those targets
    format-engine analyze      ->  re-measure the composite
    correction passes          ->  close the gap on the continuous traits

format-engine is soft-imported. When it is missing the renderer still produces a
perfectly good thumbnail from defaults; it just cannot verify it, and says so.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import (Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter,
                 ImageFont, ImageOps, ImageStat)

from . import config

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\impact.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

_FILLER = {"the", "a", "an", "of", "in", "on", "to", "and", "is", "are", "for",
           "every", "explained", "minutes", "minute"}


def _analyzer():
    """Soft-import format-engine's thumbnail analyzer. None when unavailable."""
    home = config.FORMAT_ENGINE_HOME
    if not home.exists():
        return None
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    try:
        from formatengine.packaging import analyze_thumbnail
        return analyze_thumbnail
    except ImportError:
        return None


def _font(size: int):
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def choose_overlay(title: str, overlay_text: str = "", max_words: int = 4) -> str:
    """What actually goes on the thumbnail.

    Prefers purpose-written text from the brief. Deriving the overlay FROM the
    title, which is what _punchy does, structurally guarantees the thumbnail
    repeats the title, and repeating the title is the most common thumbnail
    mistake there is: the viewer has already read it, so it adds nothing and
    closes the curiosity gap it should be opening.

    It is also how "Every Asteroid That Could Actually Hit Earth Explained"
    became the overlay "ASTEROID THAT COULD ACTUALLY", a truncated fragment
    whose payload words were precisely the ones cut off.
    """
    t = (overlay_text or "").strip()
    if t:
        return " ".join(t.split()[:max_words]).upper()
    return _punchy(title, max_words)


def _punchy(title: str, max_words: int = 4) -> str:
    """Strip a title down to what is legible at thumbnail scale.

    Runtime clauses are dropped whole rather than word by word. Filtering
    "explained in 12 minutes" a token at a time removes the words and strands
    the number, so the overlay reads "SCARIEST ASTEROID 12".
    """
    head = re.split(r"\s[|\-–—:]\s", title)[0]
    # "... explained in 12 minutes", "... in 100 seconds", "... (12 min)"
    head = re.sub(r"\s*\(?\b(explained\s+)?in\s+\d+\s*(minutes?|mins?|seconds?|secs?)\b\)?",
                  "", head, flags=re.I)
    head = re.sub(r"\s*\b\d+\s*(minutes?|mins?|seconds?|secs?)\b", "", head, flags=re.I)
    tokens = re.findall(r"[A-Za-z0-9']+", head)
    words = [w for w in tokens if w.lower() not in _FILLER]
    # A bare number that survived is a leftover, not a hook. A LEADING number
    # is the listicle count and earns its place ("25 MOST INCREDIBLE BIRDS").
    words = [w for i, w in enumerate(words) if i == 0 or not w.isdigit()]
    if not words:
        words = tokens[:max_words]
    return " ".join(words[:max_words]).upper()


def _hexes(spec: dict, n: int = 2) -> list[str]:
    pal = (spec.get("thumbnail_checklist", {}) or {}).get("signature_palette", [])
    out = [c["hex"] for c in pal if c.get("hex")][:n]
    while len(out) < n:
        out.append("#101820" if not out else out[-1])
    return out


def _rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _base_canvas(size, colors: list[str]) -> Image.Image:
    """Vertical gradient in the format's own signature palette."""
    w, h = size
    top, bottom = _rgb(colors[0]), _rgb(colors[-1])
    img = Image.new("RGB", (1, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return img.resize((w, h))


def _place(canvas: Image.Image, still: Path | None, layout: str,
           subject_count: int, others: list[Path] | None = None) -> Image.Image:
    """Lay imagery onto the canvas according to the measured layout.

    `others` fill the remaining panels, so a multi-subject layout shows several
    pictures. Without them it repeated one: four copies of the same sea cave.
    """
    w, h = canvas.size
    if not still or not Path(still).exists():
        return canvas
    try:
        src = Image.open(still).convert("RGB")
    except OSError:
        return canvas

    def cover(im, tw, th):
        ratio = max(tw / im.width, th / im.height)
        im = im.resize((max(1, int(im.width * ratio)), max(1, int(im.height * ratio))))
        left = (im.width - tw) // 2
        top = (im.height - th) // 2
        return im.crop((left, top, left + tw, top + th))

    if layout in ("three_subject", "multi_subject"):
        n = max(2, min(subject_count or 3, 4))
        pad = 8
        pool = [src]
        for p in others or []:
            if len(pool) == n:
                break
            try:
                pool.append(Image.open(p).convert("RGB"))
            except OSError:
                continue
        panel_w = (w - pad * (n - 1)) // n
        for i in range(n):
            panel = cover(pool[i % len(pool)], panel_w, h)
            # Flanking panels sit back so the centre reads as the odd one out,
            # which is the composition the measured "middle_unique" rule wants.
            if n == 3 and i != 1:
                panel = panel.filter(ImageFilter.GaussianBlur(1.2))
                panel = ImageEnhance.Brightness(panel).enhance(0.72)
            canvas.paste(panel, (i * (panel_w + pad), 0))
        return canvas

    if layout == "two_subject_versus":
        half = w // 2
        canvas.paste(cover(src, half, h), (0, 0))
        right = ImageEnhance.Brightness(cover(src, w - half, h)).enhance(0.78)
        canvas.paste(right, (half, 0))
        return canvas

    if layout == "single_center_subject":
        cw, ch = int(w * 0.56), int(h * 0.78)
        canvas.paste(cover(src, cw, ch), ((w - cw) // 2, (h - ch) // 2))
        return canvas

    # scene_no_clear_subject: full bleed, the environment IS the subject
    canvas.paste(cover(src, w, h), (0, 0))
    return canvas


def _header_band(img: Image.Image, text: str) -> Image.Image:
    """Text band across the top, which is a measured rule on many formats.

    The scrim fades out rather than ending on a hard line. A flat rectangle
    puts a full-width horizontal edge in the frame, and the subject detector
    reads that edge as a region boundary: a scene thumbnail then measures as
    `two_subject_versus` and fails its own format check.
    """
    w, h = img.size
    band_h = int(h * 0.22)
    fade = int(band_h * 0.45)
    mask = Image.new("L", (1, band_h))
    px = mask.load()
    for y in range(band_h):
        if y < band_h - fade:
            px[0, y] = 175
        else:
            t = (y - (band_h - fade)) / max(1, fade)
            px[0, y] = int(175 * (1.0 - t))
    mask = mask.resize((w, band_h))
    scrim = Image.new("RGB", (w, band_h), (0, 0, 0))
    region = img.crop((0, 0, w, band_h))
    img.paste(Image.composite(scrim, region, mask), (0, 0))
    draw = ImageDraw.Draw(img)
    size = int(band_h * 0.55)
    while size > 12:
        font = _font(size)
        if draw.textlength(text, font=font) <= w * 0.92:
            break
        size -= 4
    font = _font(size)
    tw = draw.textlength(text, font=font)
    draw.text(((w - tw) / 2, (band_h - size) / 2 - size * 0.08), text,
              font=font, fill=(255, 255, 255),
              stroke_width=max(2, size // 18), stroke_fill=(0, 0, 0))
    return img


def _big_text(img: Image.Image, text: str) -> Image.Image:
    """Bottom-left punch words for formats without a header band."""
    w, h = img.size
    draw = ImageDraw.Draw(img)
    size = int(h * 0.20)
    while size > 20:
        font = _font(size)
        if draw.textlength(text, font=font) <= w * 0.86:
            break
        size -= 6
    font = _font(size)
    x, y = int(w * 0.05), int(h * 0.68)
    draw.text((x, y), text, font=font, fill=(255, 255, 255),
              stroke_width=max(3, size // 14), stroke_fill=(0, 0, 0))
    return img


def _targets(spec: dict) -> dict:
    cl = spec.get("thumbnail_checklist", {}) or {}
    return {
        "layout": cl.get("dominant_layout", "scene_no_clear_subject"),
        "subject_count": cl.get("subject_count_mode", 0),
        "header": cl.get("header_text_rate", 0) >= 0.6,
        "saturation": cl.get("avg_saturation"),
        "contrast": cl.get("avg_contrast"),
        "brightness": cl.get("avg_brightness"),
    }


def _correct(path: Path, targets: dict, analyze) -> dict:
    """Re-measure our own output and close the gap on continuous traits.

    Layout and subject count are structural: they are either built right or
    they are not. Saturation, contrast and brightness are continuous, so they
    can be driven toward the format's measured values by iteration.

    Some gaps cannot be closed by processing at all. `ImageEnhance.Color`
    multiplies the chroma that is already there, so a near-monochrome
    photograph stays near-monochrome no matter how many passes you run. When a
    trait stops moving, the loop says so and names the real fix rather than
    burning passes and reporting a mismatch with no explanation.
    """
    report = {"passes": 0, "history": [], "stalled": []}
    prev: dict[str, float] = {}
    stalled: set[str] = set()

    for _ in range(config.THUMB_CORRECTION_PASSES):
        try:
            got = analyze(path)
        except (ValueError, OSError):
            return report
        report["history"].append({k: got.get(k) for k in
                                  ("saturation", "contrast", "brightness", "layout")})

        img = Image.open(path).convert("RGB")
        changed = False
        for trait, enhancer in (("saturation", ImageEnhance.Color),
                                ("contrast", ImageEnhance.Contrast),
                                ("brightness", ImageEnhance.Brightness)):
            want = targets.get(trait)
            have = got.get(trait)
            if not want or not have or have <= 0 or trait in stalled:
                continue
            if abs(have - want) <= config.THUMB_MATCH_TOLERANCE:
                continue
            # A trait that barely moved after a full pass will not move on the
            # next one either; the headroom simply is not in the pixels.
            if trait in prev and abs(have - prev[trait]) < 0.01:
                stalled.add(trait)
                continue
            prev[trait] = have
            # Clamp the per-pass factor: a single aggressive correction
            # overshoots and the loop oscillates instead of converging.
            factor = max(0.65, min(1.5, want / have))
            img = enhancer(img).enhance(factor)
            changed = True
        if not changed:
            break
        img.save(path, quality=92)
        report["passes"] += 1

    advice = {
        "saturation": "source still is near-monochrome; this format's thumbnails "
                      "are colourful. Pick a beat with a colour-rich Commons image, "
                      "or pass --still explicitly.",
        "contrast": "source still is flat; choose an image with a clear "
                    "light/dark subject separation.",
        "brightness": "source still cannot reach the format's exposure; choose a "
                      "brighter or darker base image.",
    }
    report["stalled"] = [{"trait": t, "fix": advice.get(t, "")} for t in sorted(stalled)]
    return report


def build(title: str, still: Path | None, spec: dict, out: Path,
          overlay_text: str = "", others: list[Path] | None = None) -> dict:
    """Composite a thumbnail to the format's measured spec and verify it."""
    targets = _targets(spec)
    colors = _hexes(spec)
    canvas = _base_canvas(config.THUMB_SIZE, colors)
    canvas = _place(canvas, still, targets["layout"], targets["subject_count"], others)

    punch = choose_overlay(title, overlay_text)
    canvas = _header_band(canvas, punch) if targets["header"] else _big_text(canvas, punch)

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, quality=92)

    analyze = _analyzer()
    result = {"path": str(out), "targets": targets, "verified": False}
    if analyze is None:
        result["note"] = ("format-engine not importable from "
                          f"{config.FORMAT_ENGINE_HOME}; thumbnail built from "
                          "defaults and not verified")
        return result

    result["correction"] = _correct(out, targets, analyze)
    try:
        final = analyze(out)
    except (ValueError, OSError) as e:
        result["note"] = f"verification failed: {e}"
        return result

    checks = []
    if targets["layout"]:
        checks.append(("layout", final.get("layout"), targets["layout"],
                       final.get("layout") == targets["layout"]))
    for trait in ("saturation", "contrast", "brightness"):
        want = targets.get(trait)
        if want:
            have = final.get(trait, 0)
            checks.append((trait, round(have, 3), round(want, 3),
                           abs(have - want) <= config.THUMB_MATCH_TOLERANCE))
    result["verified"] = True
    result["checks"] = checks
    result["matches"] = sum(1 for c in checks if c[3])
    result["total"] = len(checks)

    # Layout is structural. No amount of post-processing turns a photograph of
    # one object into a scene composition, so when it misses, say what would
    # actually fix it rather than reporting a bare NO.
    got_layout = final.get("layout")
    if got_layout and got_layout != targets["layout"]:
        result["layout_advice"] = _layout_advice(got_layout, targets["layout"])
    return result


_LAYOUT_HINT = {
    "scene_no_clear_subject":
        "this format uses wide environmental frames with no single hero object. "
        "Your still is a subject on a plain background. Choose a beat whose cue "
        "names a landscape, a field of objects, or a wide view.",
    "three_subject":
        "this format lines up three subjects with a distinct one in the middle. "
        "Supply three stills, or pick a cue that returns a group shot.",
    "two_subject_versus":
        "this format is a two-way split. Pick a cue naming two things in "
        "opposition.",
    "single_center_subject":
        "this format puts one object dead centre filling the frame. Choose a cue "
        "naming a single concrete thing.",
}


def _layout_advice(got: str, want: str) -> str:
    return (f"built {got}, format wants {want}: "
            + _LAYOUT_HINT.get(want, "pick a still whose composition matches."))


def build_best(title: str, stills: list[Path], spec: dict, out: Path,
               overlay_text: str = "") -> dict:
    """Build from every candidate still and keep the one that matches best.

    Which still you start from changes the score more than any amount of
    post-processing does: one beat's image lands three of four measured traits
    while another lands two, on the same format and the same correction loop.
    Choosing by measured match beats choosing by "looks nice", and the
    verification pass is already built, so this is just running it in a loop.
    """
    import shutil
    import tempfile

    stills = [Path(p) for p in stills if p and Path(p).exists()]
    if not stills:
        return build(title, None, spec, out, overlay_text)
    # Without the analyzer there is no score to choose on, so trying every
    # still would be N full composites to pick arbitrarily.
    if len(stills) == 1 or _analyzer() is None:
        return build(title, stills[0], spec, out, overlay_text)

    scratch = Path(tempfile.mkdtemp(prefix="fr_cand_", dir=str(out.parent)))
    best_path, best_still, best_score = None, None, -1.0
    tried = []
    try:
        for i, s in enumerate(stills):
            # Index-prefixed: two stills with the same stem from different
            # directories would otherwise share a scratch file, and since the
            # correction loop rewrites that file in place the second candidate
            # would be scored against the first one's enhanced pixels.
            cand = scratch / f"{i:02d}_{s.stem}.jpg"
            try:
                res = build(title, s, spec, cand, overlay_text, stills[i + 1:] + stills[:i])
            except (OSError, ValueError) as e:
                tried.append({"still": s.name, "matches": f"skipped ({e})"})
                continue
            total = res.get("total") or 0
            score = (res.get("matches", 0) / total) if total else -1.0
            tried.append({"still": s.name,
                          "matches": f"{res.get('matches', 0)}/{total}"})
            if score > best_score:
                best_path, best_still, best_score = cand, s, score

        if best_path is None:
            return build(title, stills[0], spec, out, overlay_text)

        # Reuse the winning composite instead of rebuilding it; the correction
        # loop is the expensive part and it has already run on this file.
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(best_path, out)
        final = _reverify(out, spec)
        final["chosen_still"] = best_still.name
        final["candidates"] = tried
        return final
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _distinct(paths: list[Path]) -> list[Path]:
    """Drop repeats of the same picture: one photo is fetched once per shot that uses it."""
    kept: list[tuple[Path, Image.Image]] = []
    for p in paths:
        try:
            small = Image.open(p).convert("L").resize((16, 16))
        except OSError:
            continue
        if all(ImageStat.Stat(ImageChops.difference(small, k)).mean[0] > 4 for _, k in kept):
            kept.append((p, small))
    return [p for p, _ in kept]


def _busy(im: Image.Image) -> float:
    """How much detail a region holds; words belong on the calm side."""
    return ImageStat.Stat(im.convert("L").filter(ImageFilter.FIND_EDGES)).mean[0]


def build_subject(title: str, photos: list[Path], spec: dict, out: Path,
                  overlay_text: str = "") -> dict | None:
    """One real photo of the actual subject, full frame, words stacked on its calm side.

    For briefs that name photos. The spec scorer measures colour and layout and
    cannot know what a picture shows, so a sea cave beat the real submarine 4/4
    to 3/4. Named photos are on topic by construction, so the choice here is only
    which one is most striking. The result is still measured against the format
    and a layout miss is still reported. None when no photo is readable.
    """
    w, h = config.THUMB_SIZE
    best = None
    for p in _distinct(photos):
        im = _fit_band(p, w, h)
        half = w // 2
        left, right = _busy(im.crop((0, 0, half, h))), _busy(im.crop((half, 0, w, h)))
        sat = ImageStat.Stat(im.convert("HSV")).mean[1] / 255
        con = ImageStat.Stat(im.convert("L")).stddev[0] / 128
        calm = abs(left - right) / max(left + right, 1e-6)
        score = min(sat, 0.6) + min(con, 0.6) + calm
        if best is None or score > best[0]:
            best = (score, im, left <= right, p)
    if best is None:
        return None
    _, im, on_left, chosen = best
    im = ImageEnhance.Contrast(ImageEnhance.Color(im).enhance(1.3)).enhance(1.15)
    reach = int(w * 0.6)
    ramp = Image.new("L", (w, 1))
    ramp.putdata([int(215 * max(0.0, 1 - x / reach)) for x in range(w)])
    if not on_left:
        ramp = ImageOps.mirror(ramp)
    im.paste((4, 8, 16), mask=ramp.resize((w, h)))

    words = choose_overlay(title, overlay_text).split()
    draw = ImageDraw.Draw(im)
    size = int(h * 0.82 / max(len(words), 2))
    while size > 24 and max(draw.textlength(x, font=_font(size)) for x in words) > w * 0.43:
        size -= 4
    font, step = _font(size), int(size * 1.08)
    y = (h - step * len(words)) // 2 + step // 2
    x = int(w * 0.04) if on_left else int(w * 0.96)
    for i, word in enumerate(words):
        last = i == len(words) - 1 and len(words) > 1
        draw.text((x, y + i * step), word, font=font, anchor="lm" if on_left else "rm",
                  fill=(255, 210, 31) if last else (255, 255, 255),
                  stroke_width=max(4, size // 16), stroke_fill=(0, 0, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out, quality=92)
    res = _reverify(out, spec)
    res["chosen_still"] = chosen.name
    res["candidates"] = [{"still": p.name, "matches": "named photo"} for p in photos]
    return res


def _reverify(path: Path, spec: dict) -> dict:
    """Re-measure an already-built thumbnail without re-running corrections."""
    targets = _targets(spec)
    result = {"path": str(path), "targets": targets, "verified": False,
              "correction": {"passes": 0, "history": [], "stalled": []}}
    analyze = _analyzer()
    if analyze is None:
        return result
    try:
        final = analyze(path)
    except (ValueError, OSError) as e:
        result["note"] = f"verification failed: {e}"
        return result
    checks = []
    if targets["layout"]:
        checks.append(("layout", final.get("layout"), targets["layout"],
                       final.get("layout") == targets["layout"]))
    for trait in ("saturation", "contrast", "brightness"):
        want = targets.get(trait)
        if want:
            have = final.get(trait, 0)
            checks.append((trait, round(have, 3), round(want, 3),
                           abs(have - want) <= config.THUMB_MATCH_TOLERANCE))
    result.update(verified=True, checks=checks,
                  matches=sum(1 for c in checks if c[3]), total=len(checks))
    got_layout = final.get("layout")
    if got_layout and got_layout != targets["layout"]:
        result["layout_advice"] = _layout_advice(got_layout, targets["layout"])
    return result


# Hue ramp for banded layouts, red through blue. The escalation is carried by
# COLOUR, not just by the numbers, which is what makes the winning "N levels of"
# thumbnails readable at phone size before a single word is processed.
# Ordered COOL to HOT. Direction is chosen per format, not fixed:
#   danger escalation  -> ends RED, because the last level is the worst
#   premium escalation -> ends VIOLET, the "rare tier" convention the
#                         "N levels of luxury" channels use
# Getting this backwards puts calm green on the catastrophe band, which is what
# the first build did: level 4 was grid collapse and it rendered green.
_BAND_COLOURS = [
    (32, 108, 214), (26, 168, 176), (46, 176, 68), (168, 200, 30),
    (247, 178, 20), (240, 104, 24), (222, 28, 32), (150, 16, 20),
]
_PREMIUM_COLOURS = [
    (222, 28, 32), (240, 104, 24), (247, 178, 20), (46, 176, 68),
    (26, 168, 176), (32, 108, 214), (108, 62, 190), (168, 44, 200),
]


def _fit_band(still: Path, w: int, h: int) -> Image.Image:
    """Centre-crop a still to exactly one band, filling it."""
    im = Image.open(still).convert("RGB")
    sw, sh = im.size
    scale = max(w / sw, h / sh)
    im = im.resize((max(1, int(sw * scale)), max(1, int(sh * scale))), Image.LANCZOS)
    sw, sh = im.size
    # Crop slightly above centre: faces and subjects sit high in a frame.
    top = max(0, int((sh - h) * 0.35))
    left = max(0, (sw - w) // 2)
    return im.crop((left, top, left + w, top + h))


def _tint(im: Image.Image, rgb: tuple[int, int, int], amount: float = 0.72) -> Image.Image:
    """Force a band onto its ramp colour.

    Blending the source directly does NOT work: a white rocket on blue sky
    blended toward red came out magenta, and two adjacent bands both landed on
    orange, so the ramp stopped reading as a ramp. The fix is to throw the
    source hue away first - desaturate to luminance, then colourise that
    luminance from black through the band colour to white. The photo survives as
    tonal structure while the hue is guaranteed.
    """
    grey = ImageOps.grayscale(im)
    grey = ImageOps.autocontrast(grey, cutoff=2)
    r, g, b = rgb
    # Midtone lands ON the band colour; highlights lift toward white so subjects
    # stay separable instead of flattening into a colour block.
    tinted = ImageOps.colorize(grey, black=(0, 0, 0),
                               mid=(r, g, b),
                               white=(min(255, r + 90), min(255, g + 90), min(255, b + 90)))
    out = Image.blend(im, tinted, amount)
    return ImageEnhance.Contrast(out).enhance(1.18)


def _stroked(draw, xy, text, font, fill=(255, 255, 255), stroke=6):
    draw.text(xy, text, font=font, fill=fill,
              stroke_width=stroke, stroke_fill=(0, 0, 0), anchor="mm")


def build_levels(title: str, stills: list[Path], out: Path,
                 overlay_text: str = "", size: tuple[int, int] = (1280, 720),
                 escalation: str = "danger") -> dict:
    """The banded "N levels of" thumbnail: one numbered colour band per level.

    Measured against 60 real thumbnails, the "7 levels of" format does not use a
    photograph at all. It uses a graphic composition: N vertical bands on a red
    to blue ramp, each numbered, each holding its own subject. The format is
    legible at a glance before any text is read.

    Our previous thumbnails were a single dark still with a caption, scoring
    31.9 colourfulness against 118.7 for this format - dead last of six groups
    measured, and 3.7x below the format we were nominally competing in.
    """
    w, h = size
    ramp = _PREMIUM_COLOURS if escalation == "premium" else _BAND_COLOURS
    n = max(2, min(len(stills), len(ramp)))
    stills = list(stills)[:n]
    canvas = Image.new("RGB", size, (12, 12, 14))
    # Integer band edges so rounding cannot leave a seam between panels.
    edges = [(i * w) // n for i in range(n + 1)]

    for i, still in enumerate(stills):
        x0, x1 = edges[i], edges[i + 1]
        bw = x1 - x0
        colour = ramp[round(i * (len(ramp) - 1) / max(1, n - 1))]
        try:
            band = _fit_band(still, bw, h)
        except (OSError, ValueError):
            band = Image.new("RGB", (bw, h), colour)
        canvas.paste(_tint(band, colour), (x0, 0))

    draw = ImageDraw.Draw(canvas)
    num_font = _font(int(h * 0.30))
    lab_font = _font(int(h * 0.075))
    for i in range(n):
        cx = (edges[i] + edges[i + 1]) // 2
        _stroked(draw, (cx, int(h * 0.30)), str(i + 1), num_font, stroke=9)
        _stroked(draw, (cx, int(h * 0.47)), "LEVEL", lab_font, stroke=5)

    text = choose_overlay(title, overlay_text, max_words=4)
    if text:
        band_h = int(h * 0.17)
        strip = Image.new("RGB", (w, band_h), (10, 10, 12))
        canvas.paste(strip, (0, h - band_h))
        _stroked(draw, (w // 2, h - band_h // 2), text, _font(int(band_h * 0.62)), stroke=5)

    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, quality=92)
    return {"path": str(out), "layout": "levels_band", "bands": n, "text": text}
