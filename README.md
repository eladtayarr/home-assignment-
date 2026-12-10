# Barre Pilates — luxury promo reel

**Deliverable:** [`output/barre_pilates_reel_1080x1920.mp4`](output/barre_pilates_reel_1080x1920.mp4)
(plus a Reel cover, [`output/cover_1080x1920.jpg`](output/cover_1080x1920.jpg))

| | |
|---|---|
| Duration | 19.2 s (8 bars at 100 BPM) |
| Format | 1080 × 1920, 9:16 vertical, 30 fps progressive |
| Video | H.264 High @ L4.2, 4:2:0, BT.709 SDR (tagged), `+faststart` |
| Audio | AAC-LC 48 kHz stereo 256 kb/s, −14.0 LUFS integrated, true peak −3.4 dBTP |
| File | 45 MB (≈ 18.8 Mb/s, a high-quality upload master; Instagram re-encodes on upload) |
| Platform | Instagram Reels and Stories (type kept inside the safe zones, see below) |

Cut entirely from the studio's original 9-minute iPhone clip (HLG/Dolby Vision HEVC, 60 fps).
Nothing is generated or retouched: no AI fill, no body or face reshaping, no beauty filters.
The only operations are a global colour grade, reframing crops, speed changes and dissolves.

## The edit

Every cut lands on the beat grid of the score (one beat = 0.6 s = 18 frames).
All shots run at 50 % slow motion. Each native 60p frame becomes one 30p frame, so the
slow motion is real camera frames, not interpolated ones.

| Out (s) | Shot | Source | Camera / transition |
|---|---|---|---|
| 0.0 – 3.6 | The class rises onto relevé (back view) | 1:13.45 | slow push-in 1.00→1.09×, opens from cream · *"Strength meets grace."* |
| 3.6 – 4.8 | Close on the legs rising to relevé | 6:04.00 | 1.45→1.52×, 10-frame dissolve |
| 4.8 – 6.0 | Grand battement, on the beat drop | 6:56.75 | cut on the downbeat of bar 3 |
| 6.0 – 7.2 | Back attitude | 5:09.00 | cut |
| 7.2 – 8.4 | Passé relevé balance | 6:23.45 | cut |
| 8.4 – 9.6 | Back kicks in sync with the mirror line | 4:58.70 | cut |
| 9.6 – 13.2 | Développé with port de bras | 8:22.65 | slow push from wide (1.06×) to close (1.30×), 6-frame dissolve |
| 13.2 – 14.4 | Standing leg hold | 8:07.00 | 4-frame soft cut on the chord change |
| 14.4 – 16.8 | The instructor's hands-on lift | 5:15.05 | cut on bar 7 · *"Move with intention."* |
| 16.8 – 19.2 | Assisted vertical split | 5:19.30 | 8-frame dissolve on the final chord · **BARRE PILATES**, picture dissolves to cream |

What was left out: phone handling at the start and end, set-up and transitions between
exercises, and off-balance moments. Shots were also chosen and framed so that nobody stares
into the lens in the key moments, above all the closing logo shot.

**Stabilisation.** Camera motion was measured on every selected window by phase correlation
of the static floor. Frame-to-frame jitter is under 0.3 px, because the phone was locked off.
No stabilisation was needed, so none was applied (it would only have cost resolution).
The gentle push-ins are synthetic and perfectly smooth, rendered with sub-pixel Lanczos
resampling and kept at or below ~1.5× because the source softens beyond that.

## The look

1. **Base conversion (HLG → SDR).** A 33³ LUT fitted to Apple's own SDR rendition of the same
   clip, so skin and highlights stay natural: `pipeline/01_fit_base_lut.py`.
2. **Creative grade** in OKLab: `pipeline/02_make_look_lut.py`.
   - warm-neutral white balance (tungsten orange pulled toward cream)
   - soft-knee chroma compression, so the floor and lamps become honey-beige while skin
     (measured below the knee) keeps its natural colour
   - matte blacks, creamy highlight roll-off, a gentle S-curve and slightly lifted mids
   - taupe shadows and cream highlights
3. In the compositor: an 11 % corner vignette and very fine luminance grain. The grain also
   dithers the cream fades so they don't band.

## Music

[`assets/music/barre_theme_100bpm.wav`](assets/music/barre_theme_100bpm.wav) is an original,
fully synthesised instrumental in A major at 100 BPM, made in this repo by
`pipeline/03_compose_music.py`, so there are no licensing issues.

- Bars 1–2: warm pad, harp-like arpeggio, soft keys.
- Bar 3, at 4.8 s: a soft kick, finger snaps, shaker and sub-bass enter with the first big movement.
- Bar 8, at 16.8 s: the drums drop out and the last chord rings under the logo with a bell shimmer.

It is mastered to −14 LUFS, Instagram's normalisation target.

## Typography

- Taglines: *Cormorant Garamond* Light, with Light Italic on *grace.* and *intention.*, 88 px.
  The italic word follows 0.28 s after the first words; each fades in over 0.75 s while
  rising 16 px and sharpening from a slight blur.
- Logo: **BARRE PILATES** in *Jost* Regular caps, 50 px. The tracking opens from 0.30 em to
  0.38 em and a hairline rule draws out beneath it. It stays in place while the picture turns
  to cream, and its colour moves from warm white to espresso.
- Warm white `#FFFBF4` on footage, with a 32 % soft shadow for legibility on phones.
  Espresso `#3A2D24` on cream `#F4EEE5`.
- **Safe zones.** All type is centred on the studio floor. Every glyph sits inside
  x 190–887, y 1306–1395 of the 1080 × 1920 frame. That leaves the bottom 525 px (27 %)
  free for the caption, audio and reply bars, keeps the top clear of the header, and keeps
  the right 190 px clear of the like, comment and share column.
- Both fonts are SIL Open Font License; the licences are in `assets/fonts/`.

## Reproduce

Requirements: ffmpeg with `zscale` (zimg) and `lut3d`, plus Python 3 with numpy, scipy,
opencv-python-headless and Pillow (with raqm).

```bash
# full rebuild: base LUT (optional, needs Apple's SDR rendition), look, score, picture
pipeline/run_all.sh /path/to/IMG_1970.MOV [/path/to/IMG_1970_med.mp4]

# or just the picture, with the committed LUT and score
python3 pipeline/04_render_edit.py --src /path/to/IMG_1970.MOV
python3 pipeline/04_render_edit.py --src /path/to/IMG_1970.MOV --sheet sheet.png   # contact sheet
python3 pipeline/04_render_edit.py --src /path/to/IMG_1970.MOV --stills 66,545     # full-res stills
```

The edit decision list, crop moves, type timings and positions are plain data at the top of
`pipeline/04_render_edit.py`. To re-time a cut, change a shot's `frames` (keep multiples of 18,
total 576) or its `src` in-point. The 1.4 GB source clip is not committed.

```
assets/
  fonts/   Cormorant Garamond + Jost (TTF) and OFL licences
  lut/     base_hlg_to_sdr709.cube/.npy - fitted HLG -> BT.709 conversion
  music/   barre_theme_100bpm.wav - mastered score
pipeline/  01 base LUT fit · 02 look LUT · 03 score · 04 edit/render · run_all.sh
output/    final reel + cover
```
