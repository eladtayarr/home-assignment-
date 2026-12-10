#!/usr/bin/env bash
# Rebuild everything from the original clip.
#   pipeline/run_all.sh /path/to/IMG_1970.MOV [/path/to/IMG_1970_med.mp4]
# IMG_1970_med.mp4 is the SDR rendition Apple serves for the same shared-album item; it is only
# needed to (re)fit the HLG -> SDR base LUT, which is already committed in assets/lut/.
# The cinematic cut also needs the two AI models; they are fetched from the Hugging Face Hub into
# build/models/ on first use (see pipeline/ai.py).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$1"; REF="${2:-}"
mkdir -p "$ROOT/build"

if [[ -n "$REF" ]]; then
  python3 "$ROOT/pipeline/01_fit_base_lut.py" "$SRC" "$REF" "$ROOT/assets/lut/base_hlg_to_sdr709.cube"
fi

# grade: base LUT + creative look, baked to a 65^3 cube
python3 "$ROOT/pipeline/02_make_look_lut.py" "$ROOT/assets/lut/base_hlg_to_sdr709.npy" "$ROOT/build/look_65.cube" 65

# score: synthesise, then master to -14 LUFS integrated (24-bit)
python3 "$ROOT/pipeline/03_compose_music.py" "$ROOT/build/premaster.wav"
I=$(ffmpeg -hide_banner -nostats -i "$ROOT/build/premaster.wav" -af ebur128 -f null - 2>&1 \
    | sed -n '/Summary/,$p' | awk '/ I:/{print $2}')
G=$(python3 -c "print(round(-14.0-($I),2))")
ffmpeg -v error -y -i "$ROOT/build/premaster.wav" -af "volume=${G}dB" -c:a pcm_s24le \
    "$ROOT/assets/music/barre_theme_100bpm.wav"

# picture + mux: the cinematic cut (v2, no text) ...
python3 "$ROOT/pipeline/05_render_cinematic.py" --src "$SRC" --lut "$ROOT/build/look_65.cube" --jobs 2
# ... and the titled cut (v1)
python3 "$ROOT/pipeline/04_render_edit.py" --src "$SRC" --lut "$ROOT/build/look_65.cube"
