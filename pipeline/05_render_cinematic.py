#!/usr/bin/env python3
"""Render the cinematic cut (v2) of the Barre Pilates reel: 1080x1920, 30 fps, no text or marks.

Same footage, music and colour grade as the titled v1 (04_render_edit.py), re-shot in software:

  * AI depth (Depth Anything V2) for every frame drives a simulated fast large-sensor lens:
    shallow depth of field with round highlight bokeh, a creamy out-of-focus floor in front of the
    low camera, and focus pulls (rack focus) that open and close the film.
  * a virtual dolly: the depth map lets the background, the dancers and the floor move at their
    own parallax, so push-ins read as the camera travelling, not as a digital zoom.
  * AI super-resolution (Real-ESRGAN) for the 2x close-up on the dancers' feet.
  * soft highlight bloom (diffusion-filter look), fine grain, fades from / to black.

Nothing is generated: every pixel of a dancer comes from the original frame (the close-up is
super-resolved, not re-drawn), and nobody is reshaped.  The lens only defocuses the space around
them.

Usage
  05_render_cinematic.py --src IMG_1970.MOV                         # full render -> output/
  05_render_cinematic.py --src IMG_1970.MOV --stills 40,150 --debug # PNG stills (+ CoC overlay)
  05_render_cinematic.py --src IMG_1970.MOV --sheet sheet.png       # contact sheet
"""
import argparse
import hashlib
import importlib.util
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import ai
import lens

ROOT = Path(__file__).resolve().parent.parent
FPS, SRC_FPS = 30, 60
W, H = 1080, 1920
BEAT = 18                      # frames per beat at 100 BPM (0.6 s)
BAR = 4 * BEAT                 # 72 frames = 2.4 s
TOTAL = 8 * BAR                # 576 frames = 19.2 s  (length of the score)
HLG_IN = ("zscale=matrixin=bt2020nc:transferin=arib-std-b67:primariesin=bt2020:rangein=tv:"
          "transfer=arib-std-b67:primaries=bt2020:range=pc,format=gbrpf32le")

# ----------------------------------------------------------------------------------------------
# Edit decision list (cuts on the 100 BPM grid; speed 0.5 = one 60p source frame per 30p frame).
#   zoom / cx / cy : framing in source pixels as in v1 (cy omitted = top-anchored)
#   focus          : box (x0, y0, x1, y1) in *output* pixels on the subject, at the start and end of
#                    the shot (interpolated); pct = percentile of the box's depth taken as the
#                    focal plane (higher = nearer parts of the box)
#   rack           : focus-plane keyframes (shot frame, plane) in normalised disparity
#                    (0 = background wall, 1 = subject, >1 = nearer than the subject)
#   blur           : background blur radius in px (the "aperture")
#   dolly          : virtual camera travel towards the subject over the shot (fraction of the
#                    subject distance); adds depth-correct parallax
#   sr             : super-resolve the punched-in frame with Real-ESRGAN
EDL = [
    dict(name="feet releve CU",  src=76.95,  frames=72,  zoom=(2.00, 2.06), cx=(750, 750), cy=(1000, 1010),
         sr=True, focus=[(330, 1040, 760, 1290)], pct=60, blur=18,
         rack=[(0, 4.5), (8, 4.5), (44, 1.0)], tin=("fade", 18)),
    dict(name="releve line",     src=73.45,  frames=72,  zoom=(1.04, 1.10), cx=(545, 560),
         focus=[(610, 560, 860, 1100)], pct=60, dolly=0.05, tin=("dissolve", 10)),
    dict(name="grand battement", src=416.75, frames=36,  zoom=(1.14, 1.20), cx=(600, 612),
         focus=[(540, 330, 800, 880)], pct=60, zone=(3.0, 0.35), tin=("cut", 0)),
    dict(name="back attitude",   src=309.00, frames=36,  zoom=(1.16, 1.22), cx=(700, 716),
         focus=[(580, 150, 900, 900)], pct=60, tin=("cut", 0)),
    dict(name="passe releve",    src=383.45, frames=36,  zoom=(1.30, 1.36), cx=(720, 730),
         focus=[(480, 280, 800, 900)], pct=60, tin=("cut", 0)),
    dict(name="group in sync",   src=298.70, frames=36,  zoom=(1.04, 1.09), cx=(540, 556),
         focus=[(620, 200, 940, 760)], pct=60, tin=("cut", 0)),
    dict(name="developpe",       src=502.65, frames=108, zoom=(1.06, 1.30), cx=(590, 650),
         focus=[(540, 380, 860, 880)], pct=60, dolly=0.045, tin=("dissolve", 6)),
    dict(name="leg hold",        src=487.00, frames=36,  zoom=(1.30, 1.36), cx=(665, 680),
         focus=[(500, 220, 800, 800)], pct=60, zone=(3.0, 0.35), tin=("dissolve", 4)),
    dict(name="hands-on lift",   src=315.05, frames=72,  zoom=(1.00, 1.04), cx=(540, 530),
         focus=[(420, 200, 900, 700)], pct=60, tin=("cut", 0)),
    dict(name="assisted split",  src=319.30, frames=72,  zoom=(1.06, 1.00), cx=(530, 540),
         focus=[(500, 300, 950, 1000)], pct=65, zone=(1.6, 0.35),
         rack=[(44, 1.0), (72, 7.0)], tin=("dissolve", 8)),
]
FADE_OUT = (18.55, 19.20)          # to black (seconds)
LOOK = dict(blur=16.0,             # default background blur radius (px)
            zone=(1.2, 0.35),      # in-focus band (near, far) in normalised disparity: whole dancer sharp
            near_max=30.0, far_max=22.0,
            bloom=0.10, vignette=0.12, grain=0.011)


# ----------------------------------------------------------------------------------------------
def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def ease_in_out(x):
    x = np.clip(x, 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * x)


def plan(edl):
    """Absolute start frames, dissolve handles and source windows for every shot."""
    start, shots = 0, []
    for s in edl:
        s = dict(s)
        s.setdefault("speed", 0.5)
        s["start"], s["end"] = start, start + s["frames"]
        kind, n = s["tin"]
        s["pre"] = n // 2 if kind == "dissolve" else 0
        start = s["end"]
        shots.append(s)
    for i, s in enumerate(shots):
        nxt = shots[i + 1] if i + 1 < len(shots) else None
        s["post"] = (nxt["tin"][1] - nxt["pre"]) if nxt and nxt["tin"][0] == "dissolve" else 0
        s["first"] = s["start"] - s["pre"]
        s["last"] = s["end"] + s["post"]                      # exclusive
        step = s["speed"] * SRC_FPS / FPS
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
        while self.next_index <= k:
            fr = None if self.ended else self.q.get()
            if fr is None:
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
        self.stop = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        while not self.q.empty():
            self.q.get_nowait()


# ----------------------------------------------------------------------------------------------
# Framing
def shot_u(shot, f):
    return (f - shot["start"]) / max(shot["frames"] - 1, 1)  # 0..1 across the shot


def dolly_at(shot, f):
    return shot.get("dolly", 0.0) * float(ease_in_out(shot_u(shot, f)))


def framing(shot, f):
    """Zoom and crop centre (source px) at output frame f, kept inside the frame (with the extra
    margin the virtual dolly needs, since it reveals a little more background at the sides)."""
    u = shot_u(shot, f)
    z0, z1 = shot["zoom"]
    z = z0 * (z1 / z0) ** u
    cx = shot["cx"][0] + (shot["cx"][1] - shot["cx"][0]) * u
    top = "cy" not in shot
    cy = H / (2 * z) if top else shot["cy"][0] + (shot["cy"][1] - shot["cy"][0]) * u
    half = W / (2 * z) / (1 - dolly_at(shot, f))
    cx = float(np.clip(cx, min(half, W / 2), max(W - half, W / 2)))
    cy = float(np.clip(cy, H / (2 * z), H - H / (2 * z)))
    return z, cx, cy, top


def out_to_src(z, cx, cy):
    """2x3 affine: output pixel -> source pixel (pixel-centre convention)."""
    return np.array([[1 / z, 0, cx - (W / 2) / z + 0.5 / z - 0.5],
                     [0, 1 / z, cy - (H / 2) / z + 0.5 / z - 0.5]], np.float64)


def frame_standard(img, z, cx, cy):
    if abs(z - 1) < 1e-4 and abs(cx - W / 2) < 1e-3 and abs(cy - H / 2) < 1e-3:
        return img
    return cv2.warpAffine(img, out_to_src(z, cx, cy), (W, H), flags=cv2.INTER_LANCZOS4 | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REFLECT)


def frame_superres(img, z, cx, cy, sr):
    """Crop with a small margin, super-resolve 4x, downscale (area) to ~output scale, then place
    with a sub-pixel affine so slow push-ins stay perfectly smooth."""
    m = out_to_src(z, cx, cy)
    sx0, sy0 = m[0, 2], m[1, 2]
    sx1, sy1 = m[0, 0] * (W - 1) + sx0, m[1, 1] * (H - 1) + sy0
    x0, y0 = max(int(np.floor(sx0)) - 4, 0), max(int(np.floor(sy0)) - 4, 0)
    x1, y1 = min(int(np.ceil(sx1)) + 5, W), min(int(np.ceil(sy1)) + 5, H)
    big = sr(np.ascontiguousarray(img[y0:y1, x0:x1]))         # 4x
    r = z / 4                                                  # big px -> output px
    bw, bh = max(int(round(big.shape[1] * r)), 1), max(int(round(big.shape[0] * r)), 1)
    small = cv2.resize(big, (bw, bh), interpolation=cv2.INTER_AREA)
    rx, ry = bw / big.shape[1], bh / big.shape[0]
    # output px -> source px -> big px (4 per source px) -> small px
    a = np.array([[m[0, 0] * 4 * rx, 0, ((m[0, 2] - x0 + 0.5) * 4) * rx - 0.5],
                  [0, m[1, 1] * 4 * ry, ((m[1, 2] - y0 + 0.5) * 4) * ry - 0.5]], np.float64)
    return cv2.warpAffine(small, a, (W, H), flags=cv2.INTER_LANCZOS4 | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REFLECT)


# ----------------------------------------------------------------------------------------------
# Depth -> normalised disparity -> lens
def focus_box(shot, f):
    boxes = shot["focus"]
    if len(boxes) == 1:
        return boxes[0]
    u = float(np.clip(shot_u(shot, f), 0, 1))
    return tuple(a + (b - a) * u for a, b in zip(boxes[0], boxes[1]))


def focus_plane(shot, f):
    keys = shot.get("rack")
    if not keys:
        return 1.0
    k = f - shot["start"]
    if k <= keys[0][0]:
        return keys[0][1]
    for (f0, v0), (f1, v1) in zip(keys, keys[1:]):
        if k <= f1:
            return v0 + (v1 - v0) * float(ease_in_out((k - f0) / max(f1 - f0, 1e-6)))
    return keys[-1][1]


def measure(shot, f, disp):
    """Raw disparity of the subject (focus box) and of the background (far 15 % of the frame)."""
    x0, y0, x1, y1 = (int(round(v)) for v in focus_box(shot, f))
    box = disp[max(y0, 0):min(y1, H), max(x0, 0):min(x1, W)]
    d_f = float(np.percentile(box, shot.get("pct", 55)))
    d_b = float(np.percentile(disp[::4, ::4], 15))
    return d_f, d_b


def dolly_warp(shot, f, z, cx, cy, top, n_std):
    """Backward map for the virtual dolly.  Relative to the subject (n = 1), a point with
    normalised disparity n scales by m(n) = (1 - d) / (1 - d n) about the anchor, i.e. the camera
    has travelled a fraction d of the subject distance.  Returns source-pixel maps for the image,
    the disparity seen through the move and a mask of disoccluded background."""
    d = dolly_at(shot, f)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    # scale about the floor line under the dancers (near the true horizon of the floor-level lens):
    # feet stay planted, the floor slides under the camera, the background closes in behind
    ax, ay = W / 2, (shot.get("anchor_y", 1180) - cy) * z + H / 2
    n_cap = lambda n: np.clip(n, 0.0, 3.0)                    # the near floor is fully defocused anyway
    m = lambda n: (1 - d) / (1 - d * n_cap(n))
    n_used = np.ones((H, W), np.float32)
    for it in range(7):                                       # damped fixed point: where does this pixel come from?
        s = 1 / m(n_used)
        px = ax + (xx - ax) * s
        py = ay + (yy - ay) * s
        n_new = cv2.remap(n_std, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        if it < 6:
            n_used = 0.5 * n_used + 0.5 * n_cap(n_new)
    # pixels whose fixed point does not settle sit in the background uncovered by the move
    hole = (np.abs(n_cap(n_new) - n_used) > 0.15).astype(np.float32)
    hole = cv2.GaussianBlur(cv2.dilate(hole, np.ones((3, 3), np.uint8)), (0, 0), 1.0)
    n_out = np.where(hole > 0.5, np.minimum(n_new, 0.0), n_new).astype(np.float32)
    aff = out_to_src(z, cx, cy)
    sx = (aff[0, 0] * px + aff[0, 2]).astype(np.float32)
    sy = (aff[1, 1] * py + aff[1, 2]).astype(np.float32)
    return sx, sy, n_out, np.clip(hole, 0, 1)


class ShotLens:
    """Per-shot state: depth inference (+ disk cache), temporal smoothing, focus and the lens."""

    def __init__(self, shot, depth_model, sr_model, cache_dir):
        self.shot, self.depth, self.sr = shot, depth_model, sr_model
        self.cache_dir = cache_dir
        self.prev = None                                      # (luma, n) of the previous frame
        self.df = self.db = None

    def _cache(self, kind, f, key):
        h = hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:10]
        return self.cache_dir / f"{self.shot['name'].replace(' ', '_')}_{kind}_{f:04d}_{h}.npy"

    def render(self, src_img, f, src_key, debug=False):
        img, c, hole = self.prepare(src_img, f, src_key)
        out = lens.depth_of_field(img, c, hole=hole)
        return (out, c) if debug else out

    def prepare(self, src_img, f, src_key):
        """Framed (and sharpened) image, signed CoC map and disocclusion mask for frame f."""
        shot = self.shot
        z, cx, cy, top = framing(shot, f)
        key = dict(src=src_key, z=round(z, 6), cx=round(cx, 4), cy=round(cy, 4), sr=bool(shot.get("sr")))
        if shot.get("sr"):
            p = self._cache("sr", f, key)
            if p.exists():
                img = np.load(p).astype(np.float32)
            else:
                img = frame_superres(src_img, z, cx, cy, self.sr)
                img = np.clip(0.65 * img + 0.35 * frame_standard(src_img, z, cx, cy), 0, 1)
                np.save(p, img.astype(np.float16))
        else:
            img = frame_standard(src_img, z, cx, cy)
        p = self._cache("depth", f, key)
        if p.exists():
            raw = np.load(p).astype(np.float32)
        else:
            raw = self.depth(img)
            np.save(p, raw.astype(np.float16))
        disp = lens.refine_depth(cv2.resize(raw, (W, H), interpolation=cv2.INTER_CUBIC), img)

        d_f, d_b = measure(shot, f, disp)
        if self.df is None:
            self.df, self.db = d_f, d_b
        else:                                                 # steady the focus like a focus puller
            self.df += 0.35 * (d_f - self.df)
            self.db += 0.35 * (d_b - self.db)
        n = (disp - self.db) / max(self.df - self.db, 0.05)

        luma = img @ lens.LUMA
        if self.prev is not None:                             # calm depth flicker on static areas
            diff = cv2.GaussianBlur(np.abs(luma - self.prev[0]), (0, 0), 3)
            w = 0.5 * np.exp(-(diff / 0.02) ** 2)
            n = (1 - w) * n + w * self.prev[1]
        self.prev = (luma, n)

        hole = None
        if shot.get("dolly", 0) > 0 and dolly_at(shot, f) > 1e-4:
            sx, sy, n, hole = dolly_warp(shot, f, z, cx, cy, top, n.astype(np.float32))
            img = cv2.remap(src_img, sx, sy, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT)

        zn, zf = shot.get("zone", LOOK["zone"])
        blur = shot.get("blur", LOOK["blur"])
        k = blur / max(1 - zf, 0.05)
        c = lens.coc_map(n, focus_plane(shot, f), k, zn, zf, LOOK["near_max"], LOOK["far_max"])
        # crisp up what is in focus (the phone's 1080p is soft); out-of-focus areas are untouched
        sharp = np.clip(1 - np.abs(c) / 2.0, 0, 1)[..., None]
        detail = img - cv2.GaussianBlur(img, (0, 0), 1.2)
        img = np.clip(img + (0.30 if not shot.get("sr") else 0.12) * detail * sharp, 0, 1)
        return img, c, hole


# ----------------------------------------------------------------------------------------------
def build_lut(path):
    spec = importlib.util.spec_from_file_location("look", ROOT / "pipeline" / "02_make_look_lut.py")
    look = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(look)
    base = np.load(ROOT / "assets" / "lut" / "base_hlg_to_sdr709.npy")
    path.parent.mkdir(parents=True, exist_ok=True)
    look.write_cube(look.bake(base, 65), path, "Barre Pilates - HLG to SDR709 + warm cream look")


def vignette(strength):
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.sqrt(((x + 0.5 - W / 2) / (W / 2)) ** 2 + ((y + 0.5 - H / 2) / (H / 2)) ** 2) / np.sqrt(2)
    return (1 - strength * smoothstep((r - 0.38) / 0.62))[..., None].astype(np.float32)


def coc_overlay(img, c):
    a = np.clip(np.abs(c) / 20, 0, 1)[..., None]
    col = np.where(c[..., None] > 0, np.float32([1.0, 0.45, 0.0]), np.float32([0.1, 0.35, 1.0]))
    return img * (1 - 0.55 * a) + col * 0.55 * a


def encoder_cmd(args):
    return ["ffmpeg", "-v", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", f"{W}x{H}", "-framerate", str(FPS), "-i", "pipe:0",
            "-i", args.music,
            "-map", "0:v", "-map", "1:a",
            "-vf", "zscale=rangein=full:range=limited:matrix=709:dither=error_diffusion,format=yuv420p",
            "-c:v", "libx264", "-preset", "slower", "-crf", str(args.crf), "-tune", "film",
            "-profile:v", "high", "-level:v", "4.2", "-maxrate", "28M", "-bufsize", "56M",
            "-x264-params", "keyint=60:min-keyint=30:colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
            "-movflags", "+faststart", "-shortest", args.out]


def render_parallel(args, shots):
    """Split the timeline at hard cuts into balanced parts, render them in worker processes, then
    stream the parts through one encoder (identical output to a single-process render)."""
    cost = np.ones(TOTAL)
    for s in shots:
        if s.get("sr"):
            cost[max(s["first"], 0):s["last"]] += 1.0
    cuts = [s["start"] for s in shots[1:] if s["tin"][0] == "cut"]
    bounds = [0]
    for j in range(1, args.jobs):
        target = cost.sum() * j / args.jobs
        bounds.append(min(cuts, key=lambda c: abs(cost[:c].sum() - target)))
    bounds = sorted(set(bounds)) + [TOTAL]
    parts, procs = [], []
    for a, b in zip(bounds, bounds[1:]):
        part = Path(args.cache) / f"part_{a:03d}_{b:03d}.rgb48"
        cmd = [sys.executable, str(Path(__file__).resolve()), "--src", args.src, "--lut", args.lut,
               "--cache", args.cache, "--range", f"{a}:{b}", "--raw", str(part),
               "--cover", args.cover, "--cover-frame", str(args.cover_frame)]
        print("worker", a, b, flush=True)
        procs.append(subprocess.Popen(cmd))
        parts.append(part)
    if any(p.wait() for p in procs):
        raise SystemExit("a render worker failed")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.Popen(encoder_cmd(args), stdin=subprocess.PIPE)
    for part in parts:
        with open(part, "rb") as fh:
            while True:
                buf = fh.read(W * H * 6 * 8)
                if not buf:
                    break
                enc.stdin.write(buf)
        part.unlink()
    enc.stdin.close()
    enc.wait()
    print("wrote", args.out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="original IMG_1970.MOV (HLG HEVC)")
    ap.add_argument("--lut", default=str(ROOT / "build" / "look_65.cube"))
    ap.add_argument("--music", default=str(ROOT / "assets" / "music" / "barre_theme_100bpm.wav"))
    ap.add_argument("--out", default=str(ROOT / "output" / "barre_pilates_reel_cinematic_1080x1920.mp4"))
    ap.add_argument("--cover", default=str(ROOT / "output" / "cover_cinematic_1080x1920.jpg"))
    ap.add_argument("--cover-frame", type=int, default=342)
    ap.add_argument("--cache", default=str(ROOT / "build" / "cache"))
    ap.add_argument("--sheet", help="write a contact sheet (every --every frames) instead of a video")
    ap.add_argument("--every", type=int, default=9)
    ap.add_argument("--stills", help="comma-separated frame numbers to save as full-res PNGs")
    ap.add_argument("--stills-dir", default=".")
    ap.add_argument("--debug", action="store_true", help="stills: add CoC overlay + focus box panel")
    ap.add_argument("--range", help="render only frames A:B (stills/sheet testing)")
    ap.add_argument("--crf", type=float, default=16)
    ap.add_argument("--jobs", type=int, default=1, help="render in N parallel processes (split at hard cuts)")
    ap.add_argument("--raw", help=argparse.SUPPRESS)          # worker mode: raw rgb48le frames -> file
    args = ap.parse_args()

    lut = Path(args.lut)
    if not lut.exists():
        print("baking look LUT ->", lut)
        build_lut(lut)
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)

    shots = plan(EDL)
    for s in shots:
        print(f"{s['name']:16s} out {s['start'] / FPS:5.2f}-{s['end'] / FPS:5.2f}s  src {s['src']:7.2f}s "
              f"zoom {s['zoom'][0]:.2f}->{s['zoom'][1]:.2f}  dolly {s.get('dolly', 0):.2f}  "
              f"{'SR ' if s.get('sr') else ''}{s['tin'][0]}")

    wanted = None
    if args.sheet:
        wanted = set(range(args.every // 2, TOTAL, args.every))
    elif args.stills:
        wanted = {int(v) for v in args.stills.split(",")}
    elif args.range:
        a, b = (int(v) for v in args.range.split(":"))
        wanted = set(range(a, b))
    f_lo, f_hi = (min(wanted), max(wanted) + 1) if wanted else (0, TOTAL)

    if wanted is None and args.jobs > 1:
        return render_parallel(args, shots)

    depth_model = ai.Depth(threads=4 if args.jobs == 1 and not args.raw else 2)
    sr_model = ai.SuperRes(0.5, threads=2 if args.raw else 4) if any(s.get("sr") for s in shots) else None
    vig = vignette(LOOK["vignette"])
    raw = open(args.raw, "wb") if args.raw else None

    enc = None
    if wanted is None:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        enc = subprocess.Popen(encoder_cmd(args), stdin=subprocess.PIPE)

    readers, lenses = {}, {}
    sheet, t_start = [], time.time()
    for f in range(f_lo, f_hi):
        t = f / FPS
        for i, s in enumerate(shots):
            if i not in readers and s["first"] - 24 <= f < s["last"] and s["last"] > f_lo:
                readers[i] = ShotReader(args.src, lut, s)
                readers[i].start()
                lenses[i] = ShotLens(s, depth_model, sr_model, cache)
        active = [i for i, s in enumerate(shots) if s["first"] <= f < s["last"]]
        render = wanted is None or f in wanted

        img, dbg = None, None
        for i in active:
            s = shots[i]
            step = s["speed"] * SRC_FPS / FPS
            pos = (f - s["first"]) * step
            k0 = int(np.floor(pos + 1e-6))
            if not render:
                readers[i].advance(k0)
                lenses[i].prev = None                         # temporal state is only valid frame-to-frame
                continue
            frac = pos - k0
            src = readers[i].frame(k0)
            if frac > 1e-3:
                src = src * (1 - frac) + readers[i].frame(k0 + 1) * frac
            res = lenses[i].render(src, f, dict(t0=s["t0"], k=k0, frac=round(frac, 4)), debug=args.debug)
            layer, c = res if args.debug else (res, None)
            kind, n = s["tin"]
            if img is None or kind != "dissolve":
                img, dbg = layer, (c, i)
            else:
                w = smoothstep((f - s["first"] + 0.5) / n)
                img = img * (1 - w) + layer * w
                if w > 0.5:
                    dbg = (c, i)
        for i in [i for i in readers if shots[i]["last"] <= f + 1]:
            readers.pop(i).close()
            lenses.pop(i, None)
        if not render:
            continue

        img = lens.bloom(img, strength=LOOK["bloom"], threshold=0.72)
        img = img * vig
        if f < shots[0]["tin"][1]:                                    # open from black
            img = img * float(ease_in_out((f + 0.5) / shots[0]["tin"][1]))
        img = img * (1 - float(ease_in_out((t - FADE_OUT[0]) / (FADE_OUT[1] - FADE_OUT[0]))))
        rng = np.random.default_rng(1970 + f)                         # grain is a function of the frame
        g = cv2.GaussianBlur(rng.standard_normal((H, W), dtype=np.float32), (0, 0), 0.55)
        lum = img @ lens.LUMA
        img = img + (LOOK["grain"] * g * (0.30 + 2.0 * lum * (1 - lum)))[..., None]

        out16 = (np.clip(img, 0, 1) * 65535 + 0.5).astype(np.uint16)
        if enc or raw:
            (enc.stdin if enc else raw).write(out16.tobytes())
            if f == args.cover_frame:
                Image.fromarray((out16 >> 8).astype(np.uint8)).save(args.cover, quality=95)
        if (args.stills or (args.range and not raw)) and f in wanted:
            out8 = (out16 >> 8).astype(np.uint8)
            if args.debug and dbg[0] is not None:
                c, i = dbg
                ov = coc_overlay(np.clip(img, 0, 1), c)
                x0, y0, x1, y1 = (int(round(v)) for v in focus_box(shots[i], f))
                ov8 = (ov * 255).astype(np.uint8).copy()
                cv2.rectangle(ov8, (x0, y0), (x1, y1), (255, 255, 0), 3)
                out8 = np.concatenate([out8, ov8], 1)
            Image.fromarray(out8).save(Path(args.stills_dir) / f"v2_{f:03d}.png")
        if args.sheet and f in wanted:
            sm = cv2.resize(out16, (W // 6, H // 6), interpolation=cv2.INTER_AREA)
            sheet.append(((sm >> 8).astype(np.uint8), f))
        if f % 24 == 0 or wanted is not None:
            el = time.time() - t_start
            print(f"frame {f:3d}/{TOTAL}  {el:7.1f}s", flush=True)

    if enc:
        enc.stdin.close()
        enc.wait()
        print("wrote", args.out)
    if raw:
        raw.close()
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
