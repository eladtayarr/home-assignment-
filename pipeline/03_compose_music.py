#!/usr/bin/env python3
"""Original instrumental score for the Barre Pilates reel (fully synthesised, royalty-free).

100 BPM, 4/4, A major.  One beat = 0.6 s = exactly 18 video frames at 30 fps, so every
cut in the edit can sit on the grid.  8 bars = 19.2 s.

  bars 1-2  intro     : warm pad, harp-like pluck arpeggio, soft keys, air swell
  bars 3-7  groove    : + sub bass, soft kick, finger snap, shaker (the "beat")
  bar  8    resolve   : drums out, final Amaj9 rings under the logo, shimmer, fade

Usage: 03_compose_music.py OUT.wav
"""
import sys
import numpy as np
from scipy.signal import fftconvolve, butter, sosfilt

SR = 48000
BPM = 100
BEAT = 60 / BPM                     # 0.6 s
BAR = 4 * BEAT                      # 2.4 s
N_BARS = 8
DUR = N_BARS * BAR                  # 19.2 s
N = int(round(DUR * SR))
rng = np.random.default_rng(7)


def hz(note):
    names = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6, "Gb": 6,
             "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11}
    name, octave = note[:-1], int(note[-1])
    midi = 12 * (octave + 1) + names[name]
    return 440.0 * 2 ** ((midi - 69) / 12)


def env_adsr(n, a, d, s, r, sustain_n=None):
    """Smooth ADSR (raised-cosine segments, no clicks). n = total samples incl. release."""
    a_n, d_n, r_n = max(1, int(a * SR)), max(1, int(d * SR)), max(1, int(r * SR))
    hold = max(0, (sustain_n if sustain_n is not None else n - r_n) - a_n - d_n)
    att = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, a_n))
    dec = s + (1 - s) * (0.5 + 0.5 * np.cos(np.linspace(0, np.pi, d_n)))
    sus = np.full(hold, s)
    rel = s * (0.5 + 0.5 * np.cos(np.linspace(0, np.pi, r_n)))
    e = np.concatenate([att, dec, sus, rel])
    return np.pad(e, (0, max(0, n - len(e))))[:n]


def place(buf, sig, t0, pan=0.0, gain=1.0):
    """Mix mono or stereo `sig` into stereo `buf` at time t0 (seconds) with equal-power pan."""
    i0 = int(round(t0 * SR))
    if i0 >= len(buf):
        return
    if sig.ndim == 1:
        th = (pan + 1) * np.pi / 4
        sig = np.stack([sig * np.cos(th), sig * np.sin(th)], 1) * np.sqrt(2)
    seg = sig[: len(buf) - i0] * gain
    buf[i0: i0 + len(seg)] += seg


# ----------------------------------------------------------------------------- instruments
def pad_note(f, dur, bright=1400.0, detune_cents=(-9, -3.5, 0, 4, 10)):
    """Warm analog-style pad: band-limited detuned saws (additive), soft low-pass rolloff."""
    rel = 1.6
    n = int((dur + rel) * SR)
    t = np.arange(n) / SR
    out = np.zeros((n, 2))
    lfo = 1 + 0.18 * np.sin(2 * np.pi * 0.23 * t + rng.uniform(0, 6))          # slow filter drift
    for j, c in enumerate(detune_cents):
        fj = f * 2 ** (c / 1200)
        ph = rng.uniform(0, 2 * np.pi)
        s = np.zeros(n)
        kmax = int(min(40, 9000 / fj))
        for k in range(1, kmax + 1):
            fc = bright * lfo
            amp = (1 / k) / np.sqrt(1 + (k * fj / fc) ** 4)
            s += amp * np.sin(2 * np.pi * k * fj * t + ph * k)
        pan = np.linspace(-0.7, 0.7, len(detune_cents))[j]
        th = (pan + 1) * np.pi / 4
        out[:, 0] += s * np.cos(th)
        out[:, 1] += s * np.sin(th)
    e = env_adsr(n, 0.9, 0.6, 0.85, rel, sustain_n=int(dur * SR))
    return out * e[:, None] / len(detune_cents)


def pluck(f, dur=2.2, bright=1.0):
    """Harp / kalimba-like pluck: decaying harmonic partials (exact tuning) + soft transient."""
    n = int(dur * SR)
    t = np.arange(n) / SR
    s = np.zeros(n)
    for k in range(1, 14):
        fk = f * k * (1 + 0.0004 * k * k)                      # touch of inharmonicity (string stiffness)
        if fk > 16000:
            break
        # warm, mellow spectrum: strong fundamental, upper partials fall away quickly
        amp = (1 / k ** 1.4) * (0.85 * bright) ** (k - 1)
        tau = 1.3 / (1 + 0.7 * (k - 1))
        s += amp * np.exp(-t / tau) * np.sin(2 * np.pi * fk * t + rng.uniform(0, 0.3))
    att = np.minimum(1, t / 0.0025)
    noise = rng.standard_normal(n) * np.exp(-t / 0.006) * 0.05
    noise = sosfilt(butter(2, [1500, 6000], "bandpass", fs=SR, output="sos"), noise)
    tail = np.minimum(1, (n - np.arange(n)) / (0.05 * SR))
    return (s * att + noise) * tail * 0.6


def epiano(f, dur=2.4, vel=1.0):
    """FM electric-piano voice (1:1 carrier/modulator with decaying index + soft tine)."""
    n = int((dur + 0.8) * SR)
    t = np.arange(n) / SR
    idx = 1.6 * vel * np.exp(-t / 0.35) + 0.25
    body = np.sin(2 * np.pi * f * t + idx * np.sin(2 * np.pi * f * t))
    tine = 0.12 * vel * np.exp(-t / 0.08) * np.sin(2 * np.pi * f * 7.0 * t)
    e = np.exp(-t / 1.6) * np.minimum(1, t / 0.004)
    e *= env_adsr(n, 0.001, 0.001, 1.0, 0.8, sustain_n=int(dur * SR))
    return (body + tine) * e * 0.5


def bell(f, dur=3.5):
    """Glassy FM bell for the logo shimmer (inharmonic ratio)."""
    n = int(dur * SR)
    t = np.arange(n) / SR
    idx = 2.2 * np.exp(-t / 0.5)
    s = np.sin(2 * np.pi * f * t + idx * np.sin(2 * np.pi * f * 3.5 * t))
    return s * np.exp(-t / 1.2) * np.minimum(1, t / 0.003) * np.minimum(1, (n - np.arange(n)) / (0.1 * SR))


def sub_bass(f, dur):
    n = int((dur + 0.15) * SR)
    t = np.arange(n) / SR
    s = (np.sin(2 * np.pi * f * t) + 0.38 * np.sin(2 * np.pi * 2 * f * t + 0.3)
         + 0.16 * np.sin(2 * np.pi * 3 * f * t + 0.7) + 0.06 * np.sin(2 * np.pi * 4 * f * t))
    return np.tanh(1.3 * s) / np.tanh(1.3) * env_adsr(n, 0.012, 0.2, 0.8, 0.15, sustain_n=int(dur * SR)) * 0.55


def kick():
    n = int(0.5 * SR)
    t = np.arange(n) / SR
    f = 46 + 75 * np.exp(-t / 0.045)
    ph = 2 * np.pi * np.cumsum(f) / SR
    body = np.sin(ph) * np.exp(-t / 0.22) * np.minimum(1, t / 0.0015)
    click = sosfilt(butter(2, 2500, "lowpass", fs=SR, output="sos"), rng.standard_normal(n)) * np.exp(-t / 0.004) * 0.15
    return (body + click) * 0.9


def snap():
    """Finger snap / soft clap: band-passed noise bursts + small tonal body."""
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    nz = rng.standard_normal(n)
    nz = sosfilt(butter(2, [1200, 5200], "bandpass", fs=SR, output="sos"), nz)
    e = np.zeros(n)
    for off, a in ((0.0, 0.7), (0.008, 0.85), (0.017, 1.0)):              # clap-style micro bursts
        tt = np.clip(t - off, 0, None)
        e += a * (t >= off) * np.exp(-tt / 0.045)
    tone = 0.25 * np.sin(2 * np.pi * 1650 * t) * np.exp(-t / 0.02)
    return (nz * e + tone) * 0.35


def shaker():
    n = int(0.12 * SR)
    t = np.arange(n) / SR
    nz = sosfilt(butter(4, 6500, "highpass", fs=SR, output="sos"), rng.standard_normal(n))
    e = np.minimum(1, t / 0.006) * np.exp(-t / 0.035)
    return nz * e * 0.12


def air_swell(dur, f_lo=500, f_hi=7000):
    """Filtered-noise swell used as an intro breath and as a riser into the drop."""
    n = int(dur * SR)
    nz = rng.standard_normal((n, 2))
    nz = sosfilt(butter(2, [f_lo, f_hi], "bandpass", fs=SR, output="sos"), nz, axis=0)
    e = np.sin(np.linspace(0, np.pi / 2, n)) ** 2.5
    r = int(0.035 * SR)
    e[-r:] *= np.cos(np.linspace(0, np.pi / 2, r)) ** 2                 # click-free ends
    e[:r] *= np.sin(np.linspace(0, np.pi / 2, r)) ** 2
    return nz * e[:, None] * 0.05


# ----------------------------------------------------------------------------- reverb / delay
def make_ir(rt_low=2.6, rt_mid=2.1, rt_high=1.1, length=3.2, predelay=0.022):
    n = int(length * SR)
    t = np.arange(n) / SR
    ir = np.zeros((n, 2))
    bands = [(None, 400, rt_low), (400, 3000, rt_mid), (3000, None, rt_high)]
    for ch in range(2):
        acc = np.zeros(n)
        for lo, hi, rt in bands:
            nz = rng.standard_normal(n)
            if lo is None:
                sos = butter(2, hi, "lowpass", fs=SR, output="sos")
            elif hi is None:
                sos = butter(2, lo, "highpass", fs=SR, output="sos")
            else:
                sos = butter(2, [lo, hi], "bandpass", fs=SR, output="sos")
            acc += sosfilt(sos, nz) * np.exp(-6.91 * t / rt)
        acc *= np.minimum(1, t / 0.012)                                    # soften onset
        ir[:, ch] = acc
    pd = int(predelay * SR)
    ir = np.vstack([np.zeros((pd, 2)), ir])
    return ir / np.sqrt((ir ** 2).sum(0, keepdims=True))


def reverb(x, ir, wet):
    y = np.stack([fftconvolve(x[:, c], ir[:, c])[: len(x)] for c in range(2)], 1)
    return x * (1 - wet * 0.3) + y * wet


def pingpong(x, delay_s, fb=0.35, mix=0.25):
    d = int(delay_s * SR)
    out = np.zeros_like(x)
    l, r = x[:, 0].copy(), x[:, 1].copy()
    tap_l, tap_r = np.zeros(len(x)), np.zeros(len(x))
    g = mix
    src_l, src_r = (l + r) * 0.5, (l + r) * 0.5
    for i in range(1, 6):
        sh = d * i
        if sh >= len(x):
            break
        tgt = tap_l if i % 2 else tap_r
        tgt[sh:] += src_l[: len(x) - sh] * g
        g *= fb
    lp = butter(2, 4500, "lowpass", fs=SR, output="sos")
    out[:, 0] = x[:, 0] + sosfilt(lp, tap_l)
    out[:, 1] = x[:, 1] + sosfilt(lp, tap_r)
    return out


def k_loudness(x, a, b):
    from scipy.signal import lfilter
    seg = x[int(a * SR): int(b * SR)]
    y = lfilter([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585], seg, axis=0)
    y = lfilter([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621], y, axis=0)
    return -0.691 + 10 * np.log10((y ** 2).mean(0).sum() + 1e-15)


# Perceptual (K-weighted) targets for the groove section, in LUFS before mastering.
# The pluck carries the identity, keys and pad sit just behind, beat stays subtle.
TARGETS = {"arp": -19.0, "keys": -20.0, "pad": -21.0, "bass": -21.0, "drums": -21.5}


# ----------------------------------------------------------------------------- arrangement
# (bar index 0-based, beats) -> chord (pad voicing, bass root, arpeggio tones)
CH = {
    "Dmaj9": (["A3", "C#4", "E4", "F#4"], "D2", ["F#4", "A4", "C#5", "E5"]),
    "C#m7":  (["G#3", "B3", "E4", "G#4"], "C#2", ["E4", "G#4", "B4", "E5"]),
    "Bm9":   (["A3", "C#4", "D4", "F#4"], "B1", ["D4", "F#4", "A4", "C#5"]),
    "Amaj9": (["G#3", "B3", "C#4", "E4"], "A1", ["C#4", "E4", "G#4", "B4"]),
    "F#m9":  (["A3", "C#4", "E4", "G#4"], "F#2", ["C#4", "E4", "G#4", "A4"]),
    "E9sus": (["A3", "B3", "D4", "F#4"], "E2", ["B3", "D4", "F#4", "A4"]),
    "A69":   (["A3", "B3", "C#4", "E4", "F#4"], "A1", ["C#5", "E5", "F#5", "B5"]),
}
# (start beat, length in beats, chord)
PROG = [(0, 4, "Dmaj9"), (4, 4, "C#m7"), (8, 4, "Bm9"), (12, 4, "Amaj9"),
        (16, 4, "Dmaj9"), (20, 2, "C#m7"), (22, 2, "F#m9"), (24, 2, "Bm9"), (26, 2, "E9sus"),
        (28, 4, "A69")]
GROOVE = (8, 28)          # drums & bass from beat 8 (bar 3) until beat 28 (bar 8)


def compose():
    pad = np.zeros((N, 2)); keys = np.zeros((N, 2)); arp = np.zeros((N, 2))
    bass = np.zeros((N, 2)); drums = np.zeros((N, 2)); fx = np.zeros((N, 2))

    for b0, nb, name in PROG:
        voicing, root, tones = CH[name]
        t0 = b0 * BEAT
        last = name == "A69"
        dur = nb * BEAT + (0.0 if not last else 0.0)
        for i, v in enumerate(voicing):
            place(pad, pad_note(hz(v), dur + 0.15 if not last else DUR - t0, bright=1300 if not last else 1700),
                  max(0.0, t0 - 0.05), gain=0.22)
        # keys: soft chord on the downbeat (+ a lighter push on beat 3 in the groove)
        for i, v in enumerate(voicing):
            place(keys, epiano(hz(v), BEAT * nb, vel=0.75), t0 + 0.004 * i, pan=-0.3 + 0.2 * i, gain=0.16)
        lh = root[:-1] + str(int(root[-1]) + 1)                            # left-hand root, one octave above the bass
        place(keys, epiano(hz(lh), BEAT * nb, vel=0.55), t0, pan=-0.1, gain=0.15)
        if GROOVE[0] <= b0 < GROOVE[1] and nb == 4:
            for i, v in enumerate(voicing[1:]):
                place(keys, epiano(hz(v), BEAT * 1.5, vel=0.45), t0 + 2.5 * BEAT + 0.004 * i,
                      pan=0.25 - 0.2 * i, gain=0.10)
        # bass (groove section only): root on 1, short pickup on "and" of 3
        if GROOVE[0] <= b0 < GROOVE[1]:
            place(bass, sub_bass(hz(root), BEAT * min(nb, 2.5)), t0, gain=0.9)
            if nb == 4:
                place(bass, sub_bass(hz(root), BEAT * 1.2), t0 + 2.5 * BEAT, gain=0.6)
        if last:
            place(bass, sub_bass(hz(root), DUR - t0 - 0.2), t0, gain=0.7)
        # pluck arpeggio: flowing 8ths, gentle velocity shape
        pattern = [0, 2, 1, 3, 2, 1, 3, 2]
        steps = nb * 2
        for s in range(steps):
            if last and s > 3:
                break
            tone = tones[pattern[s % 8]]
            octave_up = (s % 8 == 4) and not last
            f = hz(tone) * (2 if octave_up else 1)
            vel = 0.75 + 0.25 * np.cos(np.pi * (s % 4) / 2) * 0.5
            humanise = rng.normal(0, 0.006)
            place(arp, pluck(f, 2.4, bright=0.92) * vel, t0 + s * BEAT / 2 + max(0, humanise),
                  pan=0.35 * np.sin(s * 1.3), gain=0.22)

    # counter-melody on keys in bars 5-8 (descending, consonant with the changes)
    melody = [(16, 2, "F#5"), (18, 2, "E5"), (20, 2, "E5"), (22, 2, "C#5"), (24, 2, "D5"), (26, 2, "B4"),
              (28, 4, "C#5")]
    for b, nb, note in melody:
        place(keys, epiano(hz(note), nb * BEAT, vel=0.9), b * BEAT + 0.01, pan=0.1, gain=0.16)

    # drums
    k = kick(); sn = snap(); sh = shaker()
    for beat in range(GROOVE[0], GROOVE[1]):
        t = beat * BEAT
        if beat % 4 in (0, 2):
            place(drums, k, t, gain=0.75)
        if beat % 4 in (1, 3):
            place(drums, sn, t + 0.006, pan=0.08, gain=0.55)
        for s16 in range(4):                                             # swung 16th shaker
            swing = 0.012 if s16 % 2 else 0.0
            acc = 1.0 if s16 == 2 else (0.55 if s16 % 2 else 0.4)
            place(drums, sh * acc, t + s16 * BEAT / 4 + swing, pan=0.35, gain=0.8)
    # extra kick on "and of 4" in bar 6 for lift
    place(drums, k, 23.5 * BEAT, gain=0.45)

    # fx: intro breath, riser into the drop, shimmer on the logo
    place(fx, air_swell(2.2, 300, 5000)[::-1] * 0.8, 0.0)                 # breath that settles
    place(fx, air_swell(1.6, 800, 9000) * 1.1, GROOVE[0] * BEAT - 1.6)    # riser into bar 3
    place(fx, air_swell(1.2, 800, 9000) * 0.7, 28 * BEAT - 1.2)            # lift into the resolve
    for i, nt in enumerate(["E6", "B6", "C#7"]):
        place(fx, bell(hz(nt), 3.0), 28 * BEAT + 0.05 + i * BEAT / 2, pan=-0.4 + 0.4 * i, gain=0.05)

    # ------------------------------------------------------------------ mix
    ir_big = make_ir(); ir_small = make_ir(1.2, 0.9, 0.5, 1.6, 0.012)
    hp110 = butter(2, 110, "highpass", fs=SR, output="sos")
    pad = sosfilt(hp110, pad, axis=0)
    pad = reverb(pad, ir_big, 0.45)
    keys = reverb(keys, ir_big, 0.35)
    arp = pingpong(arp, BEAT * 0.75, fb=0.4, mix=0.3)
    arp = reverb(arp, ir_big, 0.40)
    drums_wet = reverb(drums, ir_small, 0.22)
    fx = reverb(fx, ir_big, 0.5)

    # sidechain: duck pad/bass slightly on kicks for a gentle pulse
    duck = np.ones(N)
    for beat in range(GROOVE[0], GROOVE[1]):
        if beat % 4 in (0, 2):
            i0 = int(beat * BEAT * SR)
            L = int(0.32 * SR)
            curve = 1 - 0.22 * np.exp(-np.arange(L) / (0.09 * SR))
            duck[i0:i0 + L] = np.minimum(duck[i0:i0 + L], curve[: max(0, min(L, N - i0))])
    pad *= duck[:, None]; bass *= duck[:, None]

    stems = {"pad": pad, "keys": keys, "arp": arp, "bass": bass, "drums": drums_wet}
    a, b = GROOVE[0] * BEAT, GROOVE[1] * BEAT
    for name, st in stems.items():
        st *= 10 ** ((TARGETS[name] - k_loudness(st, a, b)) / 20)
    fx *= 10 ** ((TARGETS["pad"] - 12.0 - k_loudness(fx, 0, 4.8)) / 20)    # intro breath ~12 LU under pad
    mix = pad + keys + arp + bass + drums_wet + fx
    # dynamics: intro sits ~2.5 dB under the groove and swells into the drop (bar 3)
    t = np.arange(N) / SR
    drop = GROOVE[0] * BEAT
    sect_db = np.interp(t, [0, drop - 1.2, drop, DUR], [-2.5, -2.5, 0.0, 0.0])
    mix *= (10 ** (sect_db / 20))[:, None]
    mix = sosfilt(butter(2, 28, "highpass", fs=SR, output="sos"), mix, axis=0)
    # gentle 'air' shelf above ~7.5 kHz for a polished, modern sheen
    mix = mix + 0.22 * sosfilt(butter(2, 7500, "highpass", fs=SR, output="sos"), mix, axis=0)
    # subtle presence lift (~+2 dB around 2-5 kHz) for clarity on phone speakers
    mix = mix + 0.28 * sosfilt(butter(1, [2000, 5000], "bandpass", fs=SR, output="sos"), mix, axis=0)

    # final fade (last 0.9 s) and short fade-in
    fade = np.ones(N)
    fo = int(0.9 * SR); fade[-fo:] = np.cos(np.linspace(0, np.pi / 2, fo)) ** 2
    fi = int(0.02 * SR); fade[:fi] = np.linspace(0, 1, fi)
    mix *= fade[:, None]

    # glue compression (RMS, 2:1 above -16 dBFS) + soft-knee peak limiting
    peak_norm = mix / (np.abs(mix).max() + 1e-9)
    rms = np.sqrt(np.maximum(sosfilt(butter(1, 8, "lowpass", fs=SR, output="sos"), (peak_norm ** 2).mean(1)), 1e-12))
    db = 20 * np.log10(rms)
    thr = -16.0
    gain_db = np.where(db > thr, (thr - db) * 0.5, 0.0)
    mix = peak_norm * (10 ** (gain_db / 20))[:, None]
    mix = np.tanh(mix * 1.1) / np.tanh(1.1)
    return mix / np.abs(mix).max() * 0.89, pad, keys, arp, bass, drums_wet, fx


if __name__ == "__main__":
    import wave
    out = sys.argv[1] if len(sys.argv) > 1 else "music.wav"
    mix, *stems = compose()
    pcm = (np.clip(mix, -1, 1) * 32767).astype("<i2")
    with wave.open(out, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())
    print(f"wrote {out}: {len(mix)/SR:.2f}s  peak {np.abs(mix).max():.3f}")
