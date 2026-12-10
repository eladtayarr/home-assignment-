#!/usr/bin/env python3
"""Fit a 3D LUT that converts the iPhone HLG/BT.2020 source into a natural SDR
BT.709 image, using Apple's own SDR rendition of the same clip as the target.

Both renditions are decoded at matching timestamps; pixel pairs are splatted
(trilinear) into a 33^3 grid, regularised toward a zscale tone-mapped fallback
where data is sparse, smoothed, and written as a .cube file whose input domain
is full-range HLG R'G'B' (exactly what render uses before lut3d).
"""
import json, subprocess, sys, numpy as np
from pathlib import Path

SRC = Path(sys.argv[1])        # original HLG .MOV
REF = Path(sys.argv[2])        # Apple SDR 720p rendition
OUT = Path(sys.argv[3])        # output .cube
N = 33
W, H = 360, 640

# Must match the decode path used by the renderer (04_render_edit.py: HLG_IN).
HLG_TO_RGB = ("zscale=matrixin=bt2020nc:transferin=arib-std-b67:primariesin=bt2020:rangein=tv:"
              "transfer=arib-std-b67:primaries=bt2020:range=pc,format=gbrpf32le")
SDR_TO_RGB = "zscale=matrixin=bt709:transferin=bt709:primariesin=bt709:rangein=tv:range=pc,format=gbrpf32le"

def grab(path, t, chain):
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{t:.4f}", "-i", str(path), "-frames:v", "1",
           "-vf", f"{chain},scale={W}:{H}:flags=area", "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32).reshape(3, H, W)          # planar G,B,R
    return np.stack([a[2], a[0], a[1]], -1)                       # -> R,G,B

def box(a, r=2):
    # separable box blur to suppress codec noise / tiny misalignments
    k = 2 * r + 1
    c = np.cumsum(np.pad(a, ((r + 1, r), (0, 0), (0, 0)), mode="edge"), 0)
    a = (c[k:] - c[:-k]) / k
    c = np.cumsum(np.pad(a, ((0, 0), (r + 1, r), (0, 0)), mode="edge"), 1)
    return (c[:, k:] - c[:, :-k]) / k

times = [k / 30 + 0.004 for k in np.linspace(15 * 30, 540 * 30, 64).round().astype(int)]
X, Y = [], []
def flat(a, thr=0.03):
    l = a.mean(-1)
    g = np.abs(np.diff(l, axis=0, append=l[-1:])) + np.abs(np.diff(l, axis=1, append=l[:, -1:]))
    return g < thr
for t in times:
    x = np.clip(grab(SRC, t, HLG_TO_RGB), 0, 1)
    y = np.clip(grab(REF, t, SDR_TO_RGB), 0, 1)
    # Unblurred pixels in locally flat areas of BOTH renditions: excludes edges and moving
    # contours (where 60p/30p sampling or scaling differ) without biasing thin highlights.
    keep = flat(x) & flat(y)
    X.append(x[keep]); Y.append(y[keep])
X = np.concatenate(X).astype(np.float64); Y = np.concatenate(Y).astype(np.float64)
print("pairs:", len(X))

def splat(X, Y, n):
    p = X * (n - 1); i0 = np.clip(np.floor(p).astype(int), 0, n - 2); f = p - i0
    acc = np.zeros((n ** 3, 3)); wsum = np.zeros(n ** 3)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (np.where(dr, f[:, 0], 1 - f[:, 0]) * np.where(dg, f[:, 1], 1 - f[:, 1]) *
                     np.where(db, f[:, 2], 1 - f[:, 2]))
                idx = ((i0[:, 0] + dr) * n + (i0[:, 1] + dg)) * n + (i0[:, 2] + db)
                wsum += np.bincount(idx, w, n ** 3)
                for c in range(3):
                    acc[:, c] += np.bincount(idx, w * Y[:, c], n ** 3)
    return acc, wsum

def lut_apply(lut, X):
    n = lut.shape[0]; p = np.clip(X, 0, 1) * (n - 1); i0 = np.clip(np.floor(p).astype(int), 0, n - 2); f = p - i0
    out = np.zeros_like(X)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (np.where(dr, f[:, 0], 1 - f[:, 0]) * np.where(dg, f[:, 1], 1 - f[:, 1]) *
                     np.where(db, f[:, 2], 1 - f[:, 2]))
                out += w[:, None] * lut[i0[:, 0] + dr, i0[:, 1] + dg, i0[:, 2] + db]
    return out

# Fallback mapping: zscale HLG->linear->mobius tonemap->BT.709 evaluated on the grid itself,
# then corrected by a global affine colour fit so it agrees with Apple where data exists.
g = np.linspace(0, 1, N)
R, G, B = np.meshgrid(g, g, g, indexing="ij")
grid = np.stack([R, G, B], -1).reshape(-1, 3).astype(np.float32)
planar = np.stack([grid[:, 1], grid[:, 2], grid[:, 0]])                # G,B,R planes
cmd = ["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-s", f"{N*N}x{N}", "-i", "-",
       "-vf", ("zscale=transferin=arib-std-b67:primariesin=bt2020:rangein=pc:transfer=linear:npl=400:primaries=bt2020,"
               "zscale=primaries=bt709,tonemap=tonemap=mobius:desat=0,zscale=transfer=bt709:range=pc,format=gbrpf32le"),
       "-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-"]
fb = np.frombuffer(subprocess.run(cmd, input=planar.tobytes(), capture_output=True, check=True).stdout, np.float32)
fb = fb.reshape(3, -1); fallback = np.stack([fb[2], fb[0], fb[1]], -1).astype(np.float64)
fb_lut = fallback.reshape(N, N, N, 3)
Fx = lut_apply(fb_lut, X[::7]); A = np.c_[Fx, np.ones(len(Fx))]
M, *_ = np.linalg.lstsq(A, Y[::7], rcond=None)
fallback = np.clip(np.c_[fallback, np.ones(len(fallback))] @ M, 0, 1)

acc, wsum = splat(X, Y, N)
K = 25.0                                                                 # regularisation strength
lut = (acc + K * fallback) / (wsum[:, None] + K)
lut = lut.reshape(N, N, N, 3)
# light smoothing in LUT space (3-tap binomial per axis) to remove sampling noise
for ax in range(3):
    pad = [(0, 0)] * 4; pad[ax] = (1, 1)
    q = np.pad(lut, pad, mode="edge")                                   # no wrap-around at cube faces
    lo = [slice(None)] * 4; mid = [slice(None)] * 4; hi = [slice(None)] * 4
    lo[ax] = slice(0, -2); mid[ax] = slice(1, -1); hi[ax] = slice(2, None)
    lut = 0.25 * q[tuple(lo)] + 0.5 * q[tuple(mid)] + 0.25 * q[tuple(hi)]
lut = np.clip(lut, 0, 1)

# --- Highlight extension -------------------------------------------------------------
# Thin, very bright sources (LED strips, lamp cores) are under-represented after the
# anti-noise blur, so the fitted top end plateaus (~0.8) where Apple's render reaches
# ~0.93-1.0. Above HLG max-channel V0 we reuse the well-fitted colour at level V0 (same
# chromaticity) and lift it with a smooth Hermite shoulder that reaches 1.0 at HLG 0.985.
V0 = 0.90
neutral = lambda v: lut_apply(lut, np.array([[v, v, v]]))[0].mean()
L0 = neutral(V0); d = 0.01; S0 = (neutral(V0) - neutral(V0 - d)) / d
def shoulder(v):
    t = np.clip((v - V0) / (0.985 - V0), 0, 1); h = 0.985 - V0
    h00 = 2*t**3 - 3*t**2 + 1; h10 = t**3 - 2*t**2 + t; h01 = -2*t**3 + 3*t**2
    return np.where(v <= V0, L0, h00 * L0 + h10 * h * S0 + h01 * 1.0)
nodes = np.stack(np.meshgrid(g, g, g, indexing="ij"), -1).reshape(-1, 3)
m = nodes.max(1)
hi = m > V0
base_col = lut_apply(lut, nodes[hi] * (V0 / m[hi])[:, None])
ext = np.clip(base_col * (shoulder(m[hi]) / L0)[:, None], 0, 1)
w = np.clip((m[hi] - V0) / 0.06, 0, 1)[:, None]; w = w * w * (3 - 2 * w)
w = w * (K / (wsum[hi] + K))[:, None]          # trust measured data where it exists
flat = lut.reshape(-1, 3).copy()
flat[hi] = (1 - w) * flat[hi] + w * ext
lut = flat.reshape(N, N, N, 3)
print(f"highlight extension: V0={V0} L0={L0:.3f} slope={S0:.3f}  ->",
      {v: round(float(lut_apply(lut, np.array([[v, v, v]]))[0].mean()), 3) for v in (0.75, 0.8, 0.85, 0.9, 0.95, 1.0)})

pred = lut_apply(lut, X[::11]); err = np.abs(pred - Y[::11])
print("fit MAE (0-255):", (err.mean(0) * 255).round(2), " p95:", (np.percentile(err, 95, axis=0) * 255).round(1))
print("coverage: grid nodes with weight>5:", int((wsum > 5).sum()), "of", N ** 3)

with open(OUT, "w") as f:
    f.write(f'TITLE "HLG2020 to SDR709 - fitted to Apple rendition"\nLUT_3D_SIZE {N}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n')
    for b in range(N):              # .cube order: R fastest, then G, then B
        for gg in range(N):
            for r in range(N):
                v = lut[r, gg, b]
                f.write(f"{v[0]:.6f} {v[1]:.6f} {v[2]:.6f}\n")
np.save(str(OUT.with_suffix(".npy")), lut)
print("wrote", OUT)
