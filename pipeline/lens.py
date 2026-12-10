"""Cinematic lens simulation driven by an AI depth map.

`depth_of_field` renders a shallow depth of field from one graded frame and its relative inverse
depth (disparity) map from Depth Anything V2 (bigger = nearer):

  * circle of confusion  c = k * shrink(disparity - focus)   (thin lens: blur ~ |1/z - 1/z_focus|;
    `shrink` keeps a small in-focus zone so a whole dancer stays sharp, like a real focus band)
  * background (c < 0) is blurred with *background-only* normalised convolution: the in-focus
    dancer never bleeds into the bokeh (no halos) and the background just behind her edges is
    filled from the surrounding background
  * foreground (c > 0, the floor in front of the floor-level camera) gets its own blur
  * blurring happens in linear light with highlights temporarily expanded, so clipped lamps and
    LED strips spread into bright round bokeh discs the way a fast lens renders them
  * a disk-kernel stack computed at full / half / quarter resolution keeps it fast on a CPU

Images are float32 display-referred BT.709 RGB in 0..1, shape (H, W, 3).
"""
import cv2
import numpy as np

LEVELS = [0.0, 1.5, 3.0, 5.0, 8.0, 12.0, 17.0, 23.0, 30.0]     # blur radii (px) of the stack
LUMA = np.float32([0.2126, 0.7152, 0.0722])


def srgb_to_linear(x):
    x = np.maximum(x, 0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4).astype(np.float32)


def linear_to_srgb(x):
    x = np.maximum(x, 0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055).astype(np.float32)


def smoothstep(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- highlight expansion (bokeh)
_hl_tab = {}


def _hl_table(boost, t0):
    key = (round(boost, 4), round(t0, 4))
    if key not in _hl_tab:
        y = np.linspace(0, 1, 8193, dtype=np.float32)
        _hl_tab[key] = (y * (1 + boost * smoothstep(t0, 1.0, y)), y)
    return _hl_tab[key]


def expand_highlights(lin, boost, t0):
    y = np.clip(lin @ LUMA, 0, 1)
    return lin * (1 + boost * smoothstep(t0, 1.0, y))[..., None]


def contract_highlights(x, boost, t0):
    """Per-pixel inverse of expand_highlights (exact on flat areas, brighter where lights spread)."""
    yp_tab, y_tab = _hl_table(boost, t0)
    yp = x @ LUMA
    y = np.interp(yp, yp_tab, y_tab).astype(np.float32)
    s = np.where(yp > 1e-6, y / np.maximum(yp, 1e-6), 1.0).astype(np.float32)
    return np.minimum(x * s[..., None], 1.0)


# ---------------------------------------------------------------- kernels & filters
_kernels = {}


def disk(r):
    """Anti-aliased disk kernel (normalised) with a faintly brighter rim, like real bokeh."""
    key = round(r, 3)
    if key not in _kernels:
        n = int(np.ceil(r)) + 1
        y, x = np.mgrid[-n:n + 1, -n:n + 1].astype(np.float32)
        rr = np.sqrt(x * x + y * y)
        k = np.clip(r + 0.5 - rr, 0, 1)
        k *= 0.9 + 0.1 * np.clip(rr / max(r, 1e-3), 0, 1) ** 2
        _kernels[key] = (k / k.sum()).astype(np.float32)
    return _kernels[key]


def blur_level(img, r):
    """Disk blur of radius r px; large radii are computed at reduced resolution."""
    if r <= 0:
        return img
    h, w = img.shape[:2]
    s = 1 if r < 4.5 else (2 if r < 10 else 4)
    small = img if s == 1 else cv2.resize(img, (w // s, h // s), interpolation=cv2.INTER_AREA)
    out = cv2.filter2D(small, -1, disk(r / s), borderType=cv2.BORDER_REFLECT)
    if s > 1:
        out = cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR)
    return out


def guided_filter(guide, src, r, eps):
    """He et al. guided filter with a grey guide."""
    k = (2 * r + 1, 2 * r + 1)
    mean = lambda a: cv2.boxFilter(a, -1, k, borderType=cv2.BORDER_REFLECT)
    mI, mp = mean(guide), mean(src)
    a = (mean(guide * src) - mI * mp) / (mean(guide * guide) - mI * mI + eps)
    b = mp - a * mI
    return mean(a) * guide + mean(b)


def refine_depth(disp, img, r=8, eps=1e-3):
    """Snap an upsampled disparity map's edges to the picture's edges (same size as img)."""
    g = np.ascontiguousarray(img @ LUMA)
    lo, hi = float(disp.min()), float(disp.max())
    span = max(hi - lo, 1e-6)
    return guided_filter(g, (disp - lo) / span, r, eps) * span + lo


def shrink(x, near, far, knee=0.35):
    """Soft dead zone: 0 inside [-far, near], linear (slope 1) outside, smooth knee."""
    def side(v, d):
        kd = max(knee * d, 1e-6)
        return np.where(v <= d - kd, 0.0,
                        np.where(v >= d + kd, v - d, (v - d + kd) ** 2 / (4 * kd)))
    return np.where(x >= 0, side(x, near), -side(-x, far)).astype(np.float32)


# ---------------------------------------------------------------- depth of field
def coc_map(disp, focus, k, zone_near, zone_far, near_max, far_max):
    """Signed circle of confusion in px (negative = behind the focal plane)."""
    c = k * shrink(disp - focus, zone_near, zone_far)
    return np.clip(c, -far_max, near_max).astype(np.float32)


def depth_of_field(img, c, boost=2.5, t0=0.6, hole=None, matte_r=4, matte_eps=4e-3, guard=3):
    """Blur `img` with the signed CoC map `c` (px).  `hole` (H, W) marks pixels that must be
    re-filled from the background (e.g. disocclusions); returns display RGB.

    The subject/background transition is a matte snapped to the picture's own edges with a
    guided filter, and the bokeh is gathered only from background pixels at least `guard` px away
    from the subject, so dark leggings never smear into the bright studio and edges stay optical
    rather than cut out."""
    lin = srgb_to_linear(img)
    src = expand_highlights(lin, boost, t0)
    r_bg = np.maximum(-c, 0)
    r_fg = np.maximum(c, 0)
    bgm = smoothstep(0.25, 1.25, r_bg).astype(np.float32)        # background membership
    if hole is not None:
        bgm = np.maximum(bgm, hole)
    g = np.ascontiguousarray(img @ LUMA)
    a_bg = np.clip(guided_filter(g, bgm, matte_r, matte_eps), 0, 1)
    m_src = cv2.erode(bgm, np.ones((2 * guard + 1, 2 * guard + 1), np.uint8)) if guard else bgm
    if hole is not None:
        m_src = m_src * (1 - hole)
    bg_stack = np.concatenate([src * m_src[..., None], m_src[..., None]], -1)

    acc_bg = np.zeros_like(src)
    acc_fg = np.zeros_like(src)
    sum_bg = np.zeros(c.shape, np.float32)
    sum_fg = np.zeros(c.shape, np.float32)
    r_bgc = np.maximum(r_bg, 1.0)                 # matte-edge pixels still need a background colour
    nlev = len(LEVELS)
    for j, R in enumerate(LEVELS):
        lo = LEVELS[j - 1] if j > 0 else None
        hi = LEVELS[j + 1] if j + 1 < nlev else None

        def hat(r):                                                # piecewise-linear interpolation weights
            w = np.zeros_like(r)
            if lo is None:
                w = np.where(r <= R, 1.0, w)
            else:
                w = np.where((r > lo) & (r <= R), (r - lo) / (R - lo), w)
            if hi is None:
                w = np.where(r > R, 1.0, w)
            else:
                w = np.where((r > R) & (r < hi), (hi - r) / (hi - R), w)
            return w.astype(np.float32)

        wb, wf = hat(r_bgc), hat(r_fg)
        if j == 0:
            wb = wb * 0
        if wb.max() > 0:
            b = blur_level(bg_stack, max(R, 1.5))
            norm = b[..., 3:4]
            col = np.where(norm > 1e-3, b[..., :3] / np.maximum(norm, 1e-3), src)
            acc_bg += col * wb[..., None]
            sum_bg += wb
        if wf.max() > 0:
            acc_fg += (src if R == 0 else blur_level(src, R)) * wf[..., None]
            sum_fg += wf
    bg = acc_bg / np.maximum(sum_bg, 1e-6)[..., None]
    fg = acc_fg / np.maximum(sum_fg, 1e-6)[..., None]

    w_bg = a_bg[..., None]
    w_fg = (smoothstep(0.0, 1.0, r_fg) * (1 - a_bg))[..., None]
    out = src * (1 - w_bg - w_fg) + bg * w_bg + fg * w_fg
    out = contract_highlights(out, boost, t0)
    return np.clip(linear_to_srgb(out), 0, 1)


def bloom(img, strength=0.12, threshold=0.7, sigma=(6, 24, 60), tint=(1.0, 0.92, 0.82)):
    """Soft highlight glow (a light diffusion-filter look); display RGB in/out."""
    lin = srgb_to_linear(img)
    y = lin @ LUMA
    hi = lin * smoothstep(threshold, 1.0, y)[..., None]
    h, w = y.shape
    small = cv2.resize(hi, (w // 4, h // 4), interpolation=cv2.INTER_AREA)
    glow = sum(cv2.GaussianBlur(small, (0, 0), s / 4) for s in sigma) / len(sigma)
    glow = cv2.resize(glow, (w, h), interpolation=cv2.INTER_LINEAR) * np.float32(tint)
    return np.clip(linear_to_srgb(lin + strength * glow), 0, 1)
