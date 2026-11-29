"""Mualliflik huquqisiz fon musiqasi (kod bilan yaratiladi).

Yengil, ijobiy kayfiyat: I–V–vi–IV akkordlari, yumshoq pad, arpedjio va bas.
`make(path, seconds, seed)` — WAV fayl yozadi (44.1 kHz, stereo).
`seed` har xil bo'lsa, tonallik va arpedjio naqshi biroz o'zgaradi.
"""
import wave

import numpy as np

SR = 44100
BPM = 96


def _note(midi):
    return 440.0 * 2 ** ((midi - 69) / 12)


def _env(n, attack, release):
    e = np.ones(n)
    a, r = min(int(attack * SR), n), min(int(release * SR), n)
    if a:
        e[:a] = np.linspace(0, 1, a)
    if r:
        e[-r:] *= np.linspace(1, 0, r)
    return e


def make(path, seconds=20.0, seed=1):
    rng = np.random.default_rng(seed)
    key = [0, 2, -3, 5][seed % 4]  # tonallikni biroz almashtirish
    beat = 60 / BPM
    bar = 4 * beat
    total = int(seconds * SR)
    t_all = np.arange(total) / SR
    left = np.zeros(total)
    right = np.zeros(total)
    # I–V–vi–IV (C–G–Am–F) asosida
    chords = [[60, 64, 67], [55, 59, 62], [57, 60, 64], [53, 57, 60]]
    patterns = [[0, 1, 2, 1, 0, 2, 1, 2], [0, 2, 1, 2, 0, 1, 2, 1], [0, 1, 2, 0, 1, 2, 1, 0]]
    pat = patterns[int(rng.integers(len(patterns)))]
    n_bars = int(np.ceil(seconds / bar))
    for b in range(n_bars):
        ch = [m + key for m in chords[b % 4]]
        start = int(b * bar * SR)
        n = min(int(bar * SR), total - start)
        if n <= 0:
            break
        t = np.arange(n) / SR
        # Pad: yumshoq, sekin kiradi
        pad = sum(np.sin(2 * np.pi * _note(m) * t) + 0.25 * np.sin(2 * np.pi * 2 * _note(m) * t) for m in ch)
        pad *= _env(n, 0.6, 0.6) * 0.045
        # Bas
        bass = np.sin(2 * np.pi * _note(ch[0] - 24) * t) * _env(n, 0.05, 0.4) * 0.09
        left[start:start + n] += pad + bass
        right[start:start + n] += pad * 0.9 + bass
        # Arpedjio: 8 ta nota bir taktda
        step = bar / 8
        for k, idx in enumerate(pat):
            s2 = start + int(k * step * SR)
            n2 = min(int(step * 2.5 * SR), total - s2)
            if n2 <= 0:
                continue
            t2 = np.arange(n2) / SR
            f = _note(ch[idx] + 12)
            tone = (np.sin(2 * np.pi * f * t2) + 0.3 * np.sin(2 * np.pi * 2 * f * t2)) * np.exp(-t2 * 4.5)
            tone *= _env(n2, 0.005, 0.05) * 0.06
            pan = 0.35 + 0.3 * (k % 2)
            left[s2:s2 + n2] += tone * (1 - pan)
            right[s2:s2 + n2] += tone * pan
    # Umumiy kirish/chiqish
    fade = np.ones(total)
    fi, fo = int(1.0 * SR), int(2.0 * SR)
    fade[:fi] = np.linspace(0, 1, fi)
    fade[-fo:] *= np.linspace(1, 0, fo)
    st = np.stack([left * fade, right * fade], axis=1)
    st = st / (np.abs(st).max() + 1e-9) * 0.5  # ovoz baland bo'lmasin
    del t_all
    data = (st * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())
    return path
