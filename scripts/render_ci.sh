# render_ci.sh BRIEF : voice the brief, draw its story scenes, render, check. Used by .github/workflows/render.yml.
# A story's scenes are as long as its spoken lines, so the first pass stops after the voice and leaves work/take.json.
set -euo pipefail
BRIEF=$1
LOG=$(mktemp)
pass() { python -m formatrender render "$BRIEF" --drawn "${DRAWN:-scenes}" --drawn-style "${STYLE:-auto}" 2>&1 | tee -a "$LOG"; }      # both passes: the voice is read in the first

read -r STORY LOOK FOLDER < <(python - "$BRIEF" <<'E'
import re, sys
from formatrender.brief import load_brief
b = load_brief(sys.argv[1])
assert all(re.fullmatch(r"[a-z0-9_]*", x) for x in (b.story, b.look)), "bad story or look name"
print(b.story or "-", b.look or "-", b.drawn_in or "-")
E
)
if ! pass; then
  TAKE=$(ls output/*/work/take.json 2>/dev/null | head -1 || true)
  if [ "$STORY" = "-" ] || [ -z "$TAKE" ]; then echo "::error::the render failed before any drawing was asked for"; exit 1; fi
  python scripts/check_long.py --voice "$LOG"
  LOOKS=(); [ "$LOOK" = "-" ] || LOOKS=(--look "$LOOK")
  OUT="$PWD/assets/stories/$FOLDER"; TAKE="$PWD/$TAKE"
  draw() { (cd vtuber-render && python scripts/build_story.py "$STORY" "${LOOKS[@]}" --out "$OUT" --take "$TAKE" --workers 3); }
  draw || draw                     # finished clips are kept: the second go only draws what failed
  # the thumbnail is its own drawing, not a shot of the video
  if grep -q '^  thumb: {' "vtuber-render/scenes/stories/$STORY.js"; then
    (cd vtuber-render && python scripts/build_story.py "$STORY" thumb "${LOOKS[@]}" --out "$OUT")
  fi
  pass
fi
python scripts/check_long.py "$LOG" output/*/manifest.json
