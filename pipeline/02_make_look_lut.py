#!/usr/bin/env python3
"""Creative "luxury wellness" grade, baked together with the fitted HLG->SDR base LUT.

Look (applied in OKLab on the natural SDR base):
  * warm-neutral white balance  - tungsten orange pulled toward cream
  * soft-knee chroma compression - saturated floor/lamps become honey-beige, skin stays natural
  * honey hue nudge             - saturated oranges drift a few degrees toward gold
  * matte blacks (~6/255) and creamy highlight roll-off (~246/255) with a gentle S-curve
  * split tone                  - warm taupe shadows, cream highlights

Usage: 02_make_look_lut.py BASE.npy OUT.cube [size]
Importable: `look(rgb)` works on float arrays in display-referred BT.709 (0-1).
"""
import sys
import numpy as np

# ------------------------------------------------------------------ colour helpers
def srgb_to_linear(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055)


M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
               [0.2119034982, 0.6806995451, 0.1073969566],
               [0.0883024619, 0.2817188376, 0.6299787005]])
M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
               [1.9779984951, -2.4285922050, 0.4505937099],
               [0.0259040371, 0.7827717662, -0.8086757660]])
M1i = np.linalg.inv(M1)
M2i = np.linalg.inv(M2)


def lin_to_oklab(rgb):
    lms = rgb @ M1.T
    return np.cbrt(lms) @ M2.T


def oklab_to_lin(lab):
    lms = lab @ M2i.T
    return (lms ** 3) @ M1i.T


def smoothstep(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


# ------------------------------------------------------------------ the look
PARAMS = dict(
    wb=(0.935, 1.0, 1.075),        # linear-light channel gains (cooler than the tungsten base)
    chroma_gain=0.93,              # global chroma below the knee
    chroma_knee=0.070,             # OKLab chroma where compression starts (measured skin ~0.068)
    chroma_slope=0.30,             # compression slope above the knee (floor ~0.107, lamps ~0.15)
    wood_desat=0.80,               # extra chroma factor for wood/lamp hues (58-85 deg), skin is ~51 deg
    hue_shift_deg=5.0,             # saturated oranges -> honey/gold (skin hues excluded)
    black=0.118,                   # OKLab L of output black  (~6/255 display)
    white=0.975,                   # OKLab L of output white  (~246/255 display)
    s_curve=0.18,                  # 0 = linear, 1 = full smoothstep
    mid_gamma=0.93,                # <1 lifts mids slightly (airy)
    shadow_tint=(0.004, 0.009),    # (a, b) added in shadows: warm taupe
    highlight_tint=(0.001, 0.011), # (a, b) added in highlights: cream
)


def look(rgb, p=PARAMS):
    lin = srgb_to_linear(rgb)
    y0 = lin @ np.array([0.2126, 0.7152, 0.0722])
    lin = lin * np.array(p["wb"])
    y1 = lin @ np.array([0.2126, 0.7152, 0.0722])
    lin = lin * (y0 / np.maximum(y1, 1e-6))[..., None]            # keep luminance through the WB move
    lab = lin_to_oklab(np.clip(lin, 0, None))
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(a, b)
    h = np.arctan2(b, a)

    # soft-knee chroma compression
    k, g, sl = p["chroma_knee"], p["chroma_gain"], p["chroma_slope"]
    Cn = np.where(C <= k, C * g, k * g + (C - k) * sl)
    hd = np.degrees(h)
    # wood / lamp hues: extra desaturation toward beige; skin (~51 deg) sits outside the band
    wood = smoothstep(54, 60, hd) * (1 - smoothstep(85, 98, hd))
    Cn = Cn * (1 - (1 - p["wood_desat"]) * wood)
    # hue nudge for saturated wood/lamp oranges toward honey-gold, weighted by saturation
    h = h + np.radians(p["hue_shift_deg"]) * wood * smoothstep(0.05, 0.11, C)

    # tone curve on L (matte black, gentle S, creamy white)
    Lc = np.clip(L, 0, 1) ** p["mid_gamma"]
    s = Lc * Lc * (3 - 2 * Lc)
    Lc = (1 - p["s_curve"]) * Lc + p["s_curve"] * s
    Lo = p["black"] + (p["white"] - p["black"]) * Lc
    # lifted shadows keep their absolute chroma -> slightly softer colour in the blacks (filmic)
    a2, b2 = Cn * np.cos(h), Cn * np.sin(h)

    ws = 1 - smoothstep(0.18, 0.55, Lo)
    wh = smoothstep(0.62, 0.95, Lo)
    a2 = a2 + p["shadow_tint"][0] * ws + p["highlight_tint"][0] * wh
    b2 = b2 + p["shadow_tint"][1] * ws + p["highlight_tint"][1] * wh

    out = oklab_to_lin(np.stack([Lo, a2, b2], -1))
    return np.clip(linear_to_srgb(np.clip(out, 0, 1)), 0, 1)


# ------------------------------------------------------------------ LUT baking
def trilinear(lut, x):
    n = lut.shape[0]
    p = np.clip(x, 0, 1) * (n - 1)
    i0 = np.clip(np.floor(p).astype(int), 0, n - 2)
    f = p - i0
    out = np.zeros_like(x)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (np.where(dr, f[..., 0], 1 - f[..., 0]) * np.where(dg, f[..., 1], 1 - f[..., 1]) *
                     np.where(db, f[..., 2], 1 - f[..., 2]))
                out += w[..., None] * lut[i0[..., 0] + dr, i0[..., 1] + dg, i0[..., 2] + db]
    return out


def bake(base_lut, size=65, p=PARAMS):
    g = np.linspace(0, 1, size)
    R, G, B = np.meshgrid(g, g, g, indexing="ij")
    grid = np.stack([R, G, B], -1)
    return look(trilinear(base_lut, grid), p)


def write_cube(lut, path, title):
    n = lut.shape[0]
    with open(path, "w") as f:
        f.write(f'TITLE "{title}"\nLUT_3D_SIZE {n}\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n')
        flat = lut.transpose(2, 1, 0, 3).reshape(-1, 3)              # R fastest, then G, then B
        np.savetxt(f, flat, fmt="%.6f")


if __name__ == "__main__":
    base = np.load(sys.argv[1])
    out = sys.argv[2]
    size = int(sys.argv[3]) if len(sys.argv) > 3 else 65
    lut = bake(base, size)
    write_cube(lut, out, "Barre Pilates - HLG to SDR709 + warm cream look")
    print("wrote", out, lut.shape)
