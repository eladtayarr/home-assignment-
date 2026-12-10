# Barre Pilates — luxury promo reel

Two cuts of the same 19.2 s reel, both made from the studio's original 9-minute iPhone clip.

| | File | |
|---|---|---|
| **v2 — cinematic** (latest) | [`output/barre_pilates_reel_cinematic_1080x1920.mp4`](output/barre_pilates_reel_cinematic_1080x1920.mp4) | no text, logo or marks; AI lens, focus pulls, virtual dolly, AI close-up |
| v1 — titled | [`output/barre_pilates_reel_1080x1920.mp4`](output/barre_pilates_reel_1080x1920.mp4) | taglines and **BARRE PILATES** end card |

Reel covers: [`output/cover_cinematic_1080x1920.jpg`](output/cover_cinematic_1080x1920.jpg) (v2, no text) and
[`output/cover_1080x1920.jpg`](output/cover_1080x1920.jpg) (v1).

| | v2 cinematic |
|---|---|
| Duration | 19.2 s (8 bars at 100 BPM) |
| Format | 1080 × 1920, 9:16 vertical, 30 fps progressive |
| Video | H.264 High @ L4.2, 4:2:0, BT.709 SDR (tagged), `+faststart` |
| Audio | AAC-LC 48 kHz stereo 256 kb/s, −14.0 LUFS integrated, true peak −3.4 dBTP |
| File | 37.7 MB (≈ 15.7 Mb/s, a high-quality upload master; Instagram re-encodes on upload) |
| Platform | Instagram Reels and Stories |

## v2 — the cinematic cut

![The same three moments in v1 (left of each pair) and v2](docs/compare_v1_v2.jpg)

The brief for v2: look like a professionally shot film, with no words or marks, using AI to make
the place more beautiful and the picture look like it came from a professional camera.

The phone sat on the floor, locked off, with everything from the floorboards to the mirror wall
in focus. That deep, flat phone look is what v2 removes. The picture is re-shot in software
through a simulated fast cinema lens.

- **AI depth → shallow depth of field.** Depth Anything V2 estimates a depth map for every frame.
  `pipeline/lens.py` turns each map into a per-pixel circle of confusion (blur ∝ |1/z − 1/z_focus|,
  as with a real lens), with an in-focus band wide enough to keep a whole dancer sharp.
  - The mirror wall, the reflections of the rest of the class, the barres and the ceiling melt
    into creamy bokeh.
  - The lamps and LED strips bloom into round highlights, because the blur is computed in linear
    light with the highlights expanded.
  - The floor in front of the low lens goes soft, as on a real floor-level shot.
  - Edges are matted with a guided filter, and the bokeh is gathered only from background
    pixels, so there are no halos or cut-out edges.
- **Focus pulls.** The film opens from black on pure bokeh, then focus travels up the floor onto
  the dancer's feet. At the end, focus drifts off the final pose as the picture fades to black.
- **Virtual dolly.** The depth map also moves the camera. On the relevé line and the développé, the background,
  the dancers and the floor move at their own parallax, so the push-ins read as the camera
  travelling forward, not as a digital zoom.
- **AI super-resolution.** The opening close-up punches 2× into the 1080p original. Real-ESRGAN
  upscales that crop 4×; it is then downsampled and blended with a classical Lanczos upscale,
  so skin keeps its real texture.
- **Crisper subjects.** Subtle sharpening is applied only inside the in-focus band.
- **Finishing.** A light diffusion-filter glow on highlights, a soft vignette and fine grain,
  over the same warm-cream grade as v1.

**Authenticity.** The people are never generated, re-drawn or reshaped. Every pixel of a dancer
comes from the original frame, and the lens only defocuses the space around them.
- The depth model only measures the scene.
- Super-resolution sharpens the original pixels of one close-up.
- The virtual dolly uncovers small slivers of out-of-focus background behind the dancers. They
  are filled with the surrounding blurred background, never with people.

A truly different viewpoint, such as moving the camera up to eye level, would mean inventing
the dancers' bodies and faces from angles that were never filmed, so it was deliberately not
done. Camera position changes here are limited to what the footage supports: reframing,
push-ins and the depth-based dolly.

### The edit

Cuts land on the beat grid of the score (one beat = 0.6 s = 18 frames). All shots run at 50 %
slow motion using the native 60p frames (no interpolation).

| Out (s) | Shot | Source | Camera / lens |
|---|---|---|---|
| 0.0 – 2.4 | Close-up: feet rising onto relevé | 1:16.95 | AI super-resolved 2× close-up; opens from black on bokeh, focus pulls onto the feet |
| 2.4 – 4.8 | The class on relevé (back view) | 1:13.45 | 10-frame dissolve; dolly-in with depth parallax |
| 4.8 – 6.0 | Grand battement, on the beat drop | 6:56.75 | cut on the downbeat of bar 3 |
| 6.0 – 7.2 | Back attitude | 5:09.00 | cut |
| 7.2 – 8.4 | Passé relevé balance | 6:23.45 | cut |
| 8.4 – 9.6 | Kicks in sync | 4:58.70 | cut |
| 9.6 – 13.2 | Développé with port de bras | 8:22.65 | 6-frame dissolve; push from 1.06× to 1.30× with dolly parallax |
| 13.2 – 14.4 | Standing leg hold | 8:07.00 | 4-frame dissolve on the chord change |
| 14.4 – 16.8 | The instructor's hands-on lift | 5:15.05 | cut on bar 7 |
| 16.8 – 19.2 | Assisted vertical split | 5:19.30 | 8-frame dissolve; focus drifts off, fade to black |

Compared with v1, the text and end card are gone, and the close-up of the feet replaces the
1.5× crop of the legs (6:04). The framing still trims the large foreground floor; the lens now
turns what remains into soft foreground.

### AI models

Both models run locally on the CPU through onnxruntime and are fetched once, at pinned
revisions, into `build/models/` (`pipeline/ai.py`).

| Model | Use | Licence |
|---|---|---|
| [Depth Anything V2 Small](https://huggingface.co/onnx-community/depth-anything-v2-small) (ONNX) | per-frame relative depth | Apache-2.0 |
| [Real-ESRGAN general-x4v3](https://github.com/xinntao/Real-ESRGAN), weights from [mlx-community/Real-ESRGAN-general-x4v3](https://huggingface.co/mlx-community/Real-ESRGAN-general-x4v3) | 4× super-resolution of the close-up; the ONNX graph is built from the published weights (denoise strength 0.5) | BSD-3-Clause |

## v1 — the titled cut

The same grade and score, with a lighter edit:
- *"Strength meets grace."* opens on the relevé line.
- *"Move with intention."* plays over the hands-on lift.
- **BARRE PILATES** closes on a cream end card.

Nothing in v1 is generated or retouched. The only operations are a global grade, reframing,
speed changes and dissolves. The renderer is `pipeline/04_render_edit.py`.

Its typography (in v1 only):
- Fonts: *Cormorant Garamond* Light with Light Italic accents for the taglines, and *Jost*
  Regular tracked caps for the logo.
- Colours: warm white `#FFFBF4` on footage, espresso on cream for the end card.
- Safe zones: all glyphs inside x 190–887, y 1306–1395 of the 1080 × 1920 frame. That keeps the
  Reels header, caption area and right-hand button column clear.

## Shared by both cuts

**Footage.** IMG_1970.MOV: HEVC Main10, HLG / Dolby Vision, 60 fps, 9:02. Camera motion was
measured by phase correlation on the static floor. Jitter is under 0.3 px (the phone was locked
off), so no stabilisation was needed and none was applied.

**Grade.**
1. A 33³ HLG → SDR base LUT fitted to Apple's own SDR rendition of the clip, so skin and
   highlights stay natural: `pipeline/01_fit_base_lut.py`.
2. An OKLab creative look: `pipeline/02_make_look_lut.py`. It sets a warm-neutral white
   balance, compresses chroma with a soft knee so the floor and lamps turn honey-beige while
   skin keeps its colour, and adds matte blacks, a creamy roll-off, taupe shadows and cream
   highlights.

**Music.** [`assets/music/barre_theme_100bpm.wav`](assets/music/barre_theme_100bpm.wav) is an
original, fully synthesised instrumental in A major at 100 BPM (`pipeline/03_compose_music.py`),
so there are no licensing issues. It is mastered to −14 LUFS, Instagram's normalisation target.
- Bars 1–2: pad and harp-like arpeggio.
- 4.8 s: soft kick, snaps and sub-bass enter.
- 16.8 s: the drums drop out and the last chord rings.

## Reproduce

Requirements:
- ffmpeg with `zscale` (zimg) and `lut3d`.
- Python 3 with numpy, scipy, opencv-python-headless and Pillow (with raqm).
- For v2 also onnxruntime, onnx and huggingface_hub.

```bash
# full rebuild: base LUT (optional, needs Apple's SDR rendition), look, score, both cuts
pipeline/run_all.sh /path/to/IMG_1970.MOV [/path/to/IMG_1970_med.mp4]

# v2 only (about 25 min on 4 CPU cores with --jobs 2; depth maps are cached in build/cache/)
python3 pipeline/05_render_cinematic.py --src /path/to/IMG_1970.MOV --jobs 2
python3 pipeline/05_render_cinematic.py --src /path/to/IMG_1970.MOV --stills 50,342 --debug  # stills + focus overlay

# v1 only (about 3 min)
python3 pipeline/04_render_edit.py --src /path/to/IMG_1970.MOV
```

The edit decision list is plain data at the top of each renderer: in-points, lengths, framing,
and for v2 also focus boxes, focus pulls, blur and dolly amounts. To re-time a cut, keep shot
lengths in multiples of 18 frames, totalling 576. The 1.4 GB source clip is not committed.

```
assets/
  fonts/   Cormorant Garamond + Jost (TTF) and OFL licences (v1 titles)
  lut/     base_hlg_to_sdr709.cube/.npy - fitted HLG -> BT.709 conversion
  music/   barre_theme_100bpm.wav - mastered score
pipeline/  01 base LUT fit · 02 look LUT · 03 score · 04 v1 render · 05 v2 render
           ai.py (depth + super-resolution models) · lens.py (depth of field, bloom) · run_all.sh
output/    both reels + covers
docs/      v1 / v2 comparison frames
```
