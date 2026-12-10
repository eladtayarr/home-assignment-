#!/usr/bin/env python3
"""Render the 19.2 s Barre Pilates reel: 1080x1920, 30 fps, H.264 High + AAC.

Stages
  1. ffmpeg decodes each shot's window of the HLG / HEVC original and grades it
     (HLG -> full-range R'G'B' -> 65^3 look LUT -> BT.709 display RGB, 16 bit).
  2. Python composites the edit: 50 % slow motion (60p source frame -> one 30p output frame),
     slow sub-pixel push-ins (Lanczos), cuts on the 100 BPM grid, short dissolves,
     minimalist typography, a very light vignette and fine grain.
  3. ffmpeg converts to BT.709 4:2:0 with error-diffusion dither, encodes, and muxes the score.

Usage
  04_render_edit.py --src IMG_1970.MOV                       # full render -> output/
  04_render_edit.py --src IMG_1970.MOV --sheet sheet.png     # contact sheet only
  04_render_edit.py --src IMG_1970.MOV --stills 30,250,540   # full-res PNG stills only
"""
import argparse
import importlib.util
import queue
import subprocess
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "assets" / "fonts"
FPS, SRC_FPS = 30, 60
W, H = 1080, 1920
BEAT = 18                      # frames per beat at 100 BPM (0.6 s)
BAR = 4 * BEAT                 # 72 frames = 2.4 s
TOTAL = 8 * BAR                # 576 frames = 19.2 s  (length of the score)

CREAM = np.array([244, 238, 229], np.float32) / 255       # fade / end-card colour
INK = np.array([255, 251, 244], np.float32) / 255         # type colour on footage (warm white)
ESPRESSO = np.array([58, 45, 36], np.float32) / 255       # type colour on cream

HLG_IN = ("zscale=matrixin=bt2020nc:transferin=arib-std-b67:primariesin=bt2020:rangein=tv:"
          "transfer=arib-std-b67:primaries=bt2020:range=pc,format=gbrpf32le")

# ----------------------------------------------------------------------------------------------
# Edit decision list.  src = in-point in the original 9:02 clip (seconds); frames = output length
# (all cuts land on the beat grid); speed 0.5 = every 60p source frame becomes one 30p frame.
# zoom = punch-in start->end (1.0 = full frame; the source is soft beyond ~1.5x).
# cx/cy = crop centre in source pixels (portrait 1080x1920); cy omitted = top-anchored, which
# trims the large foreground floor of the floor-level camera instead of the dancers.
# tin = transition into the shot.
EDL = [
    dict(name="releve line",     src=73.45,  frames=108, zoom=(1.00, 1.09), cx=(540, 588), tin=("fade", 14)),
    dict(name="rise to releve",  src=364.00, frames=36,  zoom=(1.45, 1.52), cx=(705, 712), cy=(880, 860), tin=("dissolve", 10)),
    dict(name="grand battement", src=416.75, frames=36,  zoom=(1.14, 1.20), cx=(600, 612), tin=("cut", 0)),
    dict(name="back attitude",   src=309.00, frames=36,  zoom=(1.16, 1.22), cx=(700, 716), tin=("cut", 0)),
    dict(name="passe releve",    src=383.45, frames=36,  zoom=(1.30, 1.36), cx=(720, 730), tin=("cut", 0)),
    dict(name="group in sync",   src=298.70, frames=36,  zoom=(1.04, 1.09), cx=(540, 556), tin=("cut", 0)),
    dict(name="developpe",       src=502.65, frames=108, zoom=(1.06, 1.30), cx=(590, 650), tin=("dissolve", 6)),
    dict(name="leg hold",        src=487.00, frames=36,  zoom=(1.30, 1.36), cx=(665, 680), tin=("dissolve", 4)),
    dict(name="hands-on lift",   src=315.05, frames=72,  zoom=(1.00, 1.04), cx=(540, 530), tin=("cut", 0)),
    dict(name="assisted split",  src=319.30, frames=72,  zoom=(1.06, 1.00), cx=(530, 540), tin=("dissolve", 8)),
]
END_FADE = (18.35, 18.95)     # footage -> cream under the logo (seconds)

# Typography: Cormorant Garamond (light serif, italic accent) + Jost (geometric sans, tracked caps).
# Baselines sit on the studio floor at y ~1370: clear of the Reels/Stories top bar, the caption
# and reply areas (bottom ~27 % kept free) and the right-hand button column.
TEXTS = [
    dict(kind="line", y=1370, size=88, t_in=0.45, t_out=3.00,
         spans=[("Strength meets ", "CormorantGaramond-Light.ttf", 0.00),
                ("grace.", "CormorantGaramond-LightItalic.ttf", 0.28)]),
    dict(kind="line", y=1370, size=88, t_in=14.75, t_out=16.05,
         spans=[("Move with ", "CormorantGaramond-Light.ttf", 0.00),
                ("intention.", "CormorantGaramond-LightItalic.ttf", 0.28)]),
    dict(kind="logo", y=1362, size=50, t_in=16.95, text="BARRE PILATES", font="Jost-Regular.ttf",
         tracking=(0.30, 0.38), rule=96),
]
TYPE_IN, TYPE_OUT, RISE, BLUR_IN, BLUR_OUT = 0.75, 0.50, 16.0, 3.0, 2.0
SHADOW = dict(color=np.array([38, 28, 22], np.float32) / 255, opacity=0.32, blur=6.0, dy=2.0)
SS = 4                                      # glyph supersampling


# ----------------------------------------------------------------------------------------------
def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def ease_out(x):
    x = np.clip(x, 0.0, 1.0)
    return 1 - (1 - x) ** 3


def ease_in_out(x):
    x = np.clip(x, 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def plan(edl):
    """Absolute start frames, dissolve handles and source windows for every shot."""
    start = 0
    shots = []
    for i, s in enumerate(edl):
        s = dict(s)
        s.setdefault("speed", 0.5)
        s["start"] = start
        s["end"] = start + s["frames"]
        kind, n = s["tin"]
        s["pre"] = n // 2 if kind == "dissolve" else 0
        start = s["end"]
        shots.append(s)
    for i, s in enumerate(shots):
        nxt = shots[i + 1] if i + 1 < len(shots) else None
        s["post"] = (nxt["tin"][1] - nxt["pre"]) if nxt and nxt["tin"][0] == "dissolve" else 0
        s["first"] = s["start"] - s["pre"]
        s["last"] = s["end"] + s["post"]                      # exclusive
        step = s["speed"] * SRC_FPS / FPS                     # source frames per output frame
        s["t0"] = s["src"] - s["pre"] * step / SRC_FPS
        span = (s["last"] - s["first"] - 1) * step
        s["nsrc"] = int(np.floor(span + 1e-6)) + 1 + (1 if step % 1 else 0)
    assert shots[-1]["end"] == TOTAL, f"edit is {shots[-1]['end']} frames, score is {TOTAL}"
    return shots


class ShotReader(threading.Thread):
    """Decodes + grades one shot window in a background ffmpeg process (16-bit RGB frames)."""

    def __init__(self, src, lut, shot):
        super().__init__(daemon=True)
        self.shot, self.q = shot, queue.Queue(maxsize=6)
        self.cmd = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{shot['t0']:.4f}", "-i", str(src),
                    "-frames:v", str(shot["nsrc"]),
                    "-vf", f"{HLG_IN},lut3d=file={lut}:interp=tetrahedral,format=rgb48le",
                    "-f", "rawvideo", "-pix_fmt", "rgb48le", "pipe:1"]
        self.cache, self.next_index, self.ended, self.stop = {}, 0, False, False
        self.proc = None

    def run(self):
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE)
        nbytes = W * H * 6
        while not self.stop:
            buf = self.proc.stdout.read(nbytes)
            if len(buf) < nbytes:
                break
            self.q.put(np.frombuffer(buf, np.uint16).reshape(H, W, 3))
        self.q.put(None)

    def advance(self, k):
        """Make source frame k (relative to the window start) available.  k must not decrease."""
        while self.next_index <= k:
            fr = None if self.ended else self.q.get()
            if fr is None:                                    # window ran short: hold the last frame
                if not self.ended:
                    print(f"warning: {self.shot['name']} source window ended at frame {self.next_index}")
                self.ended = True
                fr = self.cache[self.next_index - 1]
            self.cache[self.next_index] = fr
            self.next_index += 1
        for old in [j for j in self.cache if j < k - 1]:
            del self.cache[old]

    def frame(self, k):
        self.advance(k)
        return self.cache[k].astype(np.float32) * (1 / 65535)

    def close(self):
        """Stop early (stills / contact-sheet modes); a fully consumed window has already exited."""
        self.stop = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        while not self.q.empty():
            self.q.get_nowait()


def shot_image(shot, reader, f):
    """Time-remapped, reframed image of `shot` at output frame f."""
    step = shot["speed"] * SRC_FPS / FPS
    pos = (f - shot["first"]) * step
    k0 = int(np.floor(pos + 1e-6))
    frac = pos - k0
    img = reader.frame(k0)
    if frac > 1e-3:                                           # fractional speed: frame blend
        img = img * (1 - frac) + reader.frame(k0 + 1) * frac

    u = (f - shot["start"]) / max(shot["frames"] - 1, 1)      # 0..1 across the shot (extrapolates in handles)
    z0, z1 = shot["zoom"]
    z = z0 * (z1 / z0) ** u
    cx = shot["cx"][0] + (shot["cx"][1] - shot["cx"][0]) * u
    if "cy" in shot:
        cy = shot["cy"][0] + (shot["cy"][1] - shot["cy"][0]) * u
    else:
        cy = H / (2 * z)                                      # top-anchored
    cx = float(np.clip(cx, W / (2 * z), W - W / (2 * z)))
    cy = float(np.clip(cy, H / (2 * z), H - H / (2 * z)))
    if abs(z - 1) < 1e-4 and abs(cx - W / 2) < 1e-3 and abs(cy - H / 2) < 1e-3:
        return img
    # output pixel centre (x + .5) maps to source (cx + (x + .5 - W/2) / z) in continuous coords
    m = np.array([[1 / z, 0, cx - (W / 2) / z + 0.5 / z - 0.5],
                  [0, 1 / z, cy - (H / 2) / z + 0.5 / z - 0.5]], np.float64)
    out = cv2.warpAffine(img, m, (W, H), flags=cv2.INTER_LANCZOS4 | cv2.WARP_INVERSE_MAP,
                         borderMode=cv2.BORDER_REFLECT)
    amount = float(np.clip(0.55 * (z - 1.0), 0.0, 0.25))     # recover a little upscaling softness
    if amount > 0:
        out = out + amount * (out - cv2.GaussianBlur(out, (0, 0), 1.1))
    return np.clip(out, 0, 1)


# ----------------------------------------------------------------------------------------------
# Typography
_font_cache = {}


def font(name, px):
    key = (name, px)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(str(FONTS / name), px, layout_engine=ImageFont.Layout.RAQM)
    return _font_cache[key]


def span_mask(text, font_name, size, tracking_em=0.0):
    """Coverage mask of one run of text, rendered at SSx and box-filtered down.
    Returns (mask float32, baseline_y, left_pad, advance) in output pixels."""
    f = font(font_name, size * SS)
    asc, desc = f.getmetrics()
    pad = 24 * SS                                             # room for the soft shadow
    if tracking_em == 0:
        adv = f.getlength(text)
        glyphs = [(0.0, text)]
    else:
        tr = tracking_em * size * SS
        glyphs, x = [], 0.0
        for c in text:
            glyphs.append((x, c))
            x += f.getlength(c) + tr
        adv = x - tr
    wpx = int(np.ceil((adv + 2 * pad) / SS)) * SS
    hpx = int(np.ceil((asc + desc + 2 * pad) / SS)) * SS
    img = Image.new("L", (wpx, hpx), 0)
    d = ImageDraw.Draw(img)
    for x, s in glyphs:
        d.text((pad + x, pad + asc), s, font=f, fill=255, anchor="ls")
    small = img.reduce(SS)
    return np.asarray(small, np.float32) / 255, (pad + asc) / SS, pad / SS, adv / SS


def place(frame, mask, x, y, color, opacity, blur):
    """Alpha-composite `mask` (top-left at sub-pixel x, y) in `color` onto frame, in place."""
    if opacity <= 0.002:
        return
    m = mask
    if blur > 0.05:
        m = cv2.GaussianBlur(m, (0, 0), blur)
    ix, iy = int(np.floor(x)), int(np.floor(y))
    fx, fy = x - ix, y - iy
    if fx > 1e-3 or fy > 1e-3:
        m = cv2.warpAffine(m, np.float32([[1, 0, fx], [0, 1, fy]]), (m.shape[1] + 1, m.shape[0] + 1),
                           flags=cv2.INTER_CUBIC)
    m = np.clip(m, 0, 1) * opacity
    h, w = m.shape
    x0, y0, x1, y1 = max(ix, 0), max(iy, 0), min(ix + w, W), min(iy + h, H)
    if x1 <= x0 or y1 <= y0:
        return
    a = m[y0 - iy:y1 - iy, x0 - ix:x1 - ix, None]
    roi = frame[y0:y1, x0:x1]
    roi *= 1 - a
    roi += a * color


class Line:
    """Serif tagline; each span fades/rises/sharpens in with its own delay."""

    def __init__(self, spec):
        self.spec = spec
        self.parts = [span_mask(t, fn, spec["size"]) + (delay,) for t, fn, delay in spec["spans"]]
        total = sum(p[3] for p in self.parts)
        x = W / 2 - total / 2
        self.xs = []
        for p in self.parts:
            self.xs.append(x)
            x += p[3]

    def draw(self, frame, t, color, shadow=1.0):
        s = self.spec
        out = 1 - ease_in_out((t - s["t_out"]) / TYPE_OUT)
        for (mask, base, padl, adv, delay), x in zip(self.parts, self.xs):
            a = ease_out((t - s["t_in"] - delay) / TYPE_IN)
            op = a * out
            dy = RISE * (1 - a)
            blur = BLUR_IN * (1 - a) + BLUR_OUT * (1 - out)
            px, py = x - padl, s["y"] - base + dy
            if shadow > 0:
                place(frame, mask, px, py + SHADOW["dy"], SHADOW["color"], op * SHADOW["opacity"] * shadow,
                      float(np.hypot(SHADOW["blur"], blur)))
            place(frame, mask, px, py, color, op, blur)


class Logo:
    """Tracked caps that settle open, plus a hairline that draws out from the centre."""

    def __init__(self, spec):
        self.spec, self.cache = spec, {}

    def mask(self, tracking):
        key = round(tracking, 4)
        if key not in self.cache:
            self.cache[key] = span_mask(self.spec["text"], self.spec["font"], self.spec["size"], key)
        return self.cache[key]

    def draw(self, frame, t, color, shadow=1.0):
        s = self.spec
        p = (t - s["t_in"]) / 2.4
        tr = s["tracking"][0] + (s["tracking"][1] - s["tracking"][0]) * ease_out(p)
        mask, base, padl, adv = self.mask(tr)
        a = ease_out((t - s["t_in"]) / 0.9)
        px, py, blur = W / 2 - adv / 2 - padl, s["y"] - base + 10 * (1 - a), BLUR_IN * (1 - a)
        r = ease_out((t - s["t_in"] - 0.35) / 1.1)
        half = s["rule"] / 2 * r
        rule = None
        if half > 0.5:
            rule = np.zeros((40, int(round(2 * half)) + 40), np.float32)
            rule[19:21, 20:-20] = 1.0                          # 2 px hairline
            rx, ry = W / 2 - (rule.shape[1] - 40) / 2 - 20, s["y"] + 32 - 20
        if shadow > 0:
            place(frame, mask, px, py + SHADOW["dy"], SHADOW["color"], a * SHADOW["opacity"] * shadow,
                  float(np.hypot(SHADOW["blur"], blur)))
            if rule is not None:
                place(frame, rule, rx, ry + SHADOW["dy"], SHADOW["color"], a * SHADOW["opacity"] * shadow,
                      SHADOW["blur"])
        place(frame, mask, px, py, color, a, blur)
        if rule is not None:
            place(frame, rule, rx, ry, color, 0.85 * a, 0.35)


# ----------------------------------------------------------------------------------------------
def build_lut(path):
    spec = importlib.util.spec_from_file_location("look", ROOT / "pipeline" / "02_make_look_lut.py")
    look = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(look)
    base = np.load(ROOT / "assets" / "lut" / "base_hlg_to_sdr709.npy")
    path.parent.mkdir(parents=True, exist_ok=True)
    look.write_cube(look.bake(base, 65), path, "Barre Pilates - HLG to SDR709 + warm cream look")


def vignette():
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((x + 0.5 - W / 2) / (W / 2)) ** 2 + ((y + 0.5 - H / 2) / (H / 2)) ** 2) / np.sqrt(2)
    return (1 - 0.11 * smoothstep((r - 0.38) / 0.62))[..., None].astype(np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="original IMG_1970.MOV (HLG HEVC)")
    ap.add_argument("--lut", default=str(ROOT / "build" / "look_65.cube"))
    ap.add_argument("--music", default=str(ROOT / "assets" / "music" / "barre_theme_100bpm.wav"))
    ap.add_argument("--out", default=str(ROOT / "output" / "barre_pilates_reel_1080x1920.mp4"))
    ap.add_argument("--cover", default=str(ROOT / "output" / "cover_1080x1920.jpg"))
    ap.add_argument("--cover-frame", type=int, default=548)
    ap.add_argument("--sheet", help="write a contact sheet (every --every frames) instead of a video")
    ap.add_argument("--every", type=int, default=9)
    ap.add_argument("--stills", help="comma-separated frame numbers to save as full-res PNGs")
    ap.add_argument("--stills-dir", default=".")
    ap.add_argument("--crf", type=float, default=16)
    args = ap.parse_args()

    lut = Path(args.lut)
    if not lut.exists():
        print("baking look LUT ->", lut)
        build_lut(lut)

    shots = plan(EDL)
    for s in shots:
        print(f"{s['name']:16s} out {s['start'] / FPS:5.2f}-{s['end'] / FPS:5.2f}s  src {s['src']:7.2f}s "
              f"x{s['speed']}  zoom {s['zoom'][0]:.2f}->{s['zoom'][1]:.2f}  {s['tin'][0]}")

    wanted = None
    if args.sheet:
        wanted = set(range(args.every // 2, TOTAL, args.every))
    elif args.stills:
        wanted = {int(v) for v in args.stills.split(",")}
    f_lo, f_hi = (min(wanted), max(wanted) + 1) if wanted else (0, TOTAL)

    vig = vignette()
    texts = [Line(t) if t["kind"] == "line" else Logo(t) for t in TEXTS]
    rng = np.random.default_rng(1970)

    enc = None
    if wanted is None:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        enc = subprocess.Popen([
            "ffmpeg", "-v", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", f"{W}x{H}", "-framerate", str(FPS), "-i", "pipe:0",
            "-i", args.music,
            "-map", "0:v", "-map", "1:a",
            "-vf", "zscale=rangein=full:range=limited:matrix=709:dither=error_diffusion,format=yuv420p",
            "-c:v", "libx264", "-preset", "slower", "-crf", str(args.crf), "-tune", "film",
            "-profile:v", "high", "-level:v", "4.2", "-maxrate", "28M", "-bufsize", "56M",
            "-x264-params", "keyint=60:min-keyint=30:colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
            "-movflags", "+faststart", "-shortest", args.out], stdin=subprocess.PIPE)

    readers = {}
    sheet, t_start = [], time.time()
    for f in range(f_lo, f_hi):
        t = f / FPS
        # start decoders a little ahead, retire finished ones
        for i, s in enumerate(shots):
            if i not in readers and s["first"] - 24 <= f < s["last"] and s["last"] > f_lo:
                readers[i] = ShotReader(args.src, lut, s)
                readers[i].start()
        active = [i for i, s in enumerate(shots) if s["first"] <= f < s["last"]]
        render = wanted is None or f in wanted

        img = None
        for i in active:
            s = shots[i]
            if not render:
                step = s["speed"] * SRC_FPS / FPS
                pos = (f - s["first"]) * step
                readers[i].advance(int(np.floor(pos + 1e-6)))  # keep the decoder moving
                continue
            layer = shot_image(s, readers[i], f)
            kind, n = s["tin"]
            if img is None:
                img = layer
            elif kind == "dissolve":
                w = smoothstep((f - s["first"] + 0.5) / n)
                img = img * (1 - w) + layer * w
            else:
                img = layer
        for i in [i for i in readers if shots[i]["last"] <= f + 1]:
            readers.pop(i).close()
        if not render:
            continue

        img = img * vig
        if f < shots[0]["tin"][1]:                                    # open from cream
            w = ease_in_out((f + 0.5) / shots[0]["tin"][1])
            img = CREAM * (1 - w) + img * w
        end = ease_in_out((t - END_FADE[0]) / (END_FADE[1] - END_FADE[0]))
        if end > 0:
            img = img * (1 - end) + CREAM * end

        # fine luminance grain (also dithers the soft cream gradients)
        g = cv2.GaussianBlur(rng.standard_normal((H, W), dtype=np.float32), (0, 0), 0.6)
        lum = img @ np.float32([0.2126, 0.7152, 0.0722])
        img = img + (0.012 * g * (0.35 + 2.0 * lum * (1 - lum)))[..., None]

        for tx in texts:
            if tx.spec["kind"] == "logo" and end > 0:
                # the logo stays put while the picture turns to cream: warm white -> espresso
                tx.draw(img, t, INK * (1 - end) + ESPRESSO * end, shadow=1 - end)
            else:
                tx.draw(img, t, INK)

        out16 = (np.clip(img, 0, 1) * 65535 + 0.5).astype(np.uint16)
        if enc:
            enc.stdin.write(out16.tobytes())
            if f == args.cover_frame:
                Image.fromarray((out16 >> 8).astype(np.uint8)).save(args.cover, quality=95)
        if args.stills and f in wanted:
            Image.fromarray((out16 >> 8).astype(np.uint8)).save(Path(args.stills_dir) / f"still_{f:03d}.png")
        if args.sheet and f in wanted:
            sm = cv2.resize(out16, (W // 6, H // 6), interpolation=cv2.INTER_AREA)
            sheet.append(((sm >> 8).astype(np.uint8), f))
        if f % 48 == 0:
            el = time.time() - t_start
            print(f"frame {f:3d}/{TOTAL}  {el:6.1f}s", flush=True)

    if enc:
        enc.stdin.close()
        enc.wait()
        print("wrote", args.out)
    if args.sheet:
        font_l = ImageFont.load_default()
        cols = 12
        tw, th = W // 6, H // 6
        rows = (len(sheet) + cols - 1) // cols
        canvas = Image.new("RGB", (cols * (tw + 2), rows * (th + 2)), (0, 0, 0))
        d = ImageDraw.Draw(canvas)
        for j, (im, f) in enumerate(sheet):
            x, y = (j % cols) * (tw + 2), (j // cols) * (th + 2)
            canvas.paste(Image.fromarray(im), (x, y))
            d.rectangle([x, y, x + 44, y + 12], fill=(0, 0, 0))
            d.text((x + 2, y), f"{f / FPS:5.2f}", fill=(255, 230, 0), font=font_l)
        canvas.save(args.sheet)
        print("wrote", args.sheet)


if __name__ == "__main__":
    main()
