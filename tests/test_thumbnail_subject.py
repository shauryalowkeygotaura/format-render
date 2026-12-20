"""Thumbnails show the subject: a named photo wins, and panels never repeat one picture."""
from PIL import Image, ImageDraw

from formatrender import thumbnail


def _photo(path, color, box):
    im = Image.new("RGB", (1280, 720), color)
    d = ImageDraw.Draw(im)
    for x in range(box[0], box[2], 14):
        d.line([(x, box[1]), (x, box[3])], fill="white", width=4)
    im.save(path)
    return path


def test_same_photo_fetched_twice_counts_once(tmp_path):
    a = _photo(tmp_path / "hook_04_p.jpg", (10, 60, 160), (800, 100, 1200, 600))
    b = _photo(tmp_path / "beat0_04_p.jpg", (10, 60, 160), (800, 100, 1200, 600))
    c = _photo(tmp_path / "beat1_00_p.jpg", (160, 40, 10), (100, 100, 400, 600))
    assert thumbnail._distinct([a, b, c]) == [a, c]


def test_words_go_on_the_calm_side(tmp_path):
    for name, box, calm_left in (("r", (800, 60, 1240, 660), True), ("l", (40, 60, 480, 660), False)):
        p = _photo(tmp_path / f"{name}.png", (10, 60, 160), box)
        out = tmp_path / f"{name}_out.jpg"
        res = thumbnail.build_subject("T", [p], {}, out, "THEY WERE WARNED")
        assert res["chosen_still"] == p.name
        im = Image.open(out).convert("RGB")
        yellow = [x for x in range(0, 1280, 4) for y in range(0, 720, 4)
                  if im.getpixel((x, y))[0] > 220 and im.getpixel((x, y))[1] > 170 and im.getpixel((x, y))[2] < 90]
        assert yellow and (max(yellow) < 760 if calm_left else min(yellow) > 520)


def test_no_named_photo_falls_through(tmp_path):
    assert thumbnail.build_subject("T", [], {}, tmp_path / "o.jpg") is None
    (tmp_path / "bad.jpg").write_bytes(b"nope")
    assert thumbnail.build_subject("T", [tmp_path / "bad.jpg"], {}, tmp_path / "o.jpg") is None


def test_panels_show_different_pictures(tmp_path):
    paths = []
    for i, c in enumerate([(200, 0, 0), (0, 200, 0), (0, 0, 200), (200, 200, 0)]):
        p = tmp_path / f"{i}.png"
        Image.new("RGB", (640, 360), c).save(p)
        paths.append(p)
    im = thumbnail._place(Image.new("RGB", (1280, 720)), paths[0], "multi_subject", 4, paths[1:])
    assert len({im.getpixel((160 + i * 322, 300)) for i in range(4)}) == 4
