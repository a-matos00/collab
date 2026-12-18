"""Composes a reel's music bed from scratch: assets/music/bed.wav, at its final level in the mix.

Everything is synthesized here with numpy (additive pads, an electric-piano voice, bass, kick, clap, hats, a
convolution reverb from shaped noise), so the music is our own composition and needs no licence. The same seed
gives the same file.

The bed is already shaped for its reel: it fades in, ducks under the key moments listed in the reel's sfx.json
(bell, bong, clicks, switches, and a little under caption impacts), fades out over the end card, and sits at
BED_LUFS so that the sound effects play over it at full volume (the HyperFrames project plays it at volume 1).

Usage: python3 tools/compose_music.py <project dir>   (the reel is chosen by the folder name)"""
import json
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

SR = 48000
BED_LUFS = -25.5  # the old bed's level in the approved mix (about -26 LUFS), music just above the SFX
NOTE = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8,
        "Ab": 8, "A": 9, "A#": 10, "Bb": 10, "B": 11}


def midi(name):
    return 12 * (int(name[-1]) + 1) + NOTE[name[:-1]]


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def chord(*names):
    return [midi(x) for x in names]


def tt(n):
    return np.arange(n) / SR


def band(x, lo=None, hi=None, order=2):
    """Smooth FFT band-limit (Butterworth-shaped magnitude) of a mono signal."""
    size = 1 << int(np.ceil(np.log2(len(x) + 1)))
    spec = np.fft.rfft(x, size)
    f = np.fft.rfftfreq(size, 1 / SR)
    g = np.ones_like(f)
    if hi:
        g /= np.sqrt(1 + (f / hi) ** (2 * order))
    if lo:
        g *= 1 / np.sqrt(1 + (lo / np.maximum(f, 1e-3)) ** (2 * order))
    return np.fft.irfft(spec * g, size)[: len(x)]


# Master EQ, dB at frequency (log-interpolated): clear rumble, less low-mid mud, more presence and air.
MASTER_EQ = ((20, -18), (32, -3), (60, 2), (120, 1), (300, -4), (600, -2), (1500, 1), (3000, 6), (6000, 6),
             (12000, 4), (16000, -2), (24000, -12))


def eq(x, points):
    size = 1 << int(np.ceil(np.log2(len(x) + 1)))
    f = np.maximum(np.fft.rfftfreq(size, 1 / SR), 1)
    fs, gs = zip(*points)
    g = 10 ** (np.interp(np.log10(f), np.log10(fs), gs) / 20)
    return np.fft.irfft(np.fft.rfft(x, size) * g, size)[: len(x)]


class Bus:
    def __init__(self, dur):
        self.n = int(round(dur * SR))
        self.x = np.zeros((2, self.n))

    def add(self, t, sig, pan=0.0, gain=1.0):
        if sig.ndim == 1:
            a = (pan + 1) * np.pi / 4
            sig = np.vstack([sig * np.cos(a), sig * np.sin(a)]) * np.sqrt(2)
        i = int(round(t * SR))
        s0 = max(0, -i)
        i0, i1 = i + s0, min(self.n, i + sig.shape[1])
        if i1 > i0:
            self.x[:, i0:i1] += gain * sig[:, s0:s0 + i1 - i0]


# ---------------------------------------------------------------- voices

def env_asr(n, attack, release_at, release):
    t = tt(n)
    e = np.clip(t / max(attack, 1e-4), 0, 1)
    e = 0.5 - 0.5 * np.cos(np.pi * e)
    r = np.clip((t - release_at) / release, 0, 1)
    return e * (0.5 + 0.5 * np.cos(np.pi * r))


def pad_note(m, dur, rng, cutoff=1100.0, attack=0.6, release=1.2):
    """Three detuned additive saws, spread left / centre / right, with a gentle low-pass rolloff."""
    f0 = hz(m)
    n = int((dur + release) * SR)
    t = tt(n)
    out = np.zeros((2, n))
    for cents, pan in ((-9, -0.7), (0, 0.0), (9, 0.7)):
        f = f0 * 2 ** (cents / 1200)
        sig = np.zeros(n)
        for h in range(1, int(min(9000, cutoff * 2.5) / f) + 1):
            a = (1 / h) / np.sqrt(1 + (h * f / cutoff) ** 4)
            sig += a * np.sin(2 * np.pi * h * f * t + rng.uniform(0, 2 * np.pi))
        lfo = 1 + 0.08 * np.sin(2 * np.pi * rng.uniform(0.15, 0.35) * t + rng.uniform(0, 6.28))
        ang = (pan + 1) * np.pi / 4
        out += np.vstack([np.cos(ang), np.sin(ang)])[:, :1] * (sig * lfo)
    return out * env_asr(n, attack, dur, release) / 3


def keys_note(m, vel, length=1.6, rng=None):
    """Electric-piano voice: harmonic partials whose upper partials decay faster, plus a short tine on the attack."""
    f = hz(m)
    n = int((length + 0.25) * SR)
    t = tt(n)
    base = 1.5 * (262 / f) ** 0.4
    sig = np.zeros(n)
    for k, (ratio, amp) in enumerate(((1, 1.0), (2, 0.42), (3, 0.16), (4, 0.09), (5, 0.04), (6, 0.02))):
        if f * ratio > 15000:
            break
        sig += amp * vel ** (0.3 * k) * np.exp(-t / (base / (1 + 0.9 * k))) * np.sin(2 * np.pi * f * ratio * t)
    sig += 0.12 * vel * np.exp(-t / 0.012) * np.sin(2 * np.pi * min(f * 7.1, 14000) * t)
    sig *= np.clip(t / 0.0015, 0, 1) * np.clip((length + 0.25 - t) / 0.25, 0, 1)
    return np.tanh(1.2 * vel * sig) / np.tanh(1.2)


def bass_note(m, dur, vel=1.0):
    f = hz(m)
    n = int((dur + 0.08) * SR)
    t = tt(n)
    sig = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) + 0.12 * np.sin(6 * np.pi * f * t)
    sig += 0.25 * np.exp(-t / 0.04) * np.sin(8 * np.pi * f * t)  # a little bite so phones hear the line
    sig = np.tanh(1.3 * sig) / np.tanh(1.3)
    e = np.clip(t / 0.005, 0, 1) * np.clip((dur + 0.08 - t) / 0.08, 0, 1) * (0.85 + 0.15 * np.exp(-t / 0.3))
    return vel * sig * e


def kick(rng, vel=1.0):
    n = int(0.5 * SR)
    t = tt(n)
    freq = 47 + 95 * np.exp(-t / 0.028)
    body = np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t / 0.2)
    click = band(rng.standard_normal(n), 900, 5000) * np.exp(-t / 0.004) * 0.25
    return vel * np.tanh(1.5 * (body + click)) / np.tanh(1.5)


def clap(rng, vel=1.0):
    n = int(0.4 * SR)
    t = tt(n)
    noise = band(rng.standard_normal(n), 900, 4200)
    e = sum(np.where(t >= d, np.exp(-(t - d) / 0.005), 0) for d in (0, 0.009, 0.019))
    e += np.where(t >= 0.019, np.exp(-(t - 0.019) / 0.085), 0) * 0.7
    body = 0.35 * np.sin(2 * np.pi * 185 * t) * np.exp(-t / 0.045)
    return vel * (noise / (np.abs(noise).max() + 1e-9) * e + body)


def hat(rng, vel=1.0, decay=0.022):
    n = int(0.12 * SR)
    t = tt(n)
    noise = band(rng.standard_normal(n), 7000, 15000)
    return vel * noise / (np.abs(noise).max() + 1e-9) * np.exp(-t / decay) * np.clip(t / 0.001, 0, 1)


def shaker(rng, vel=1.0):
    n = int(0.16 * SR)
    t = tt(n)
    noise = band(rng.standard_normal(n), 4500, 12000)
    e = np.clip(t / 0.018, 0, 1) * np.exp(-np.maximum(t - 0.018, 0) / 0.045)
    return vel * noise / (np.abs(noise).max() + 1e-9) * e


def air_swell(rng, length):
    """Rising filtered-noise swell into a downbeat."""
    n = int(length * SR)
    t = tt(n)
    noise = band(rng.standard_normal(n), 1500, 9000)
    return noise / (np.abs(noise).max() + 1e-9) * (t / length) ** 3 * np.clip((length - t) / 0.01, 0, 1)


def reverb_ir(rng, rt_low=2.4, rt_high=1.1, length=3.0, predelay=0.018):
    n = int(length * SR)
    t = tt(n)
    ir = np.zeros((2, n + int(predelay * SR)))
    for ch in range(2):
        low = band(rng.standard_normal(n), 120, 2200) * np.exp(-6.91 * t / rt_low)
        high = band(rng.standard_normal(n), 2200, 9000) * np.exp(-6.91 * t / rt_high)
        x = (low + 0.6 * high) * np.clip(t / 0.006, 0, 1)
        ir[ch, -n:] = x / np.sqrt(np.sum(x ** 2))
    return ir


def convolve(x, ir):
    size = 1 << int(np.ceil(np.log2(x.shape[1] + ir.shape[1])))
    out = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)
    return out[:, : x.shape[1]]


def sidechain(n, hits, depth=0.4, release=0.16):
    g = np.ones(n)
    for th, d in hits:
        i = int(round(th * SR))
        if i >= n:
            continue
        k = np.arange(min(n - max(i, 0), int(0.9 * SR)))
        tk = k / SR
        shape = np.clip(tk / 0.004, 0, 1) * np.exp(-np.maximum(tk - 0.004, 0) / release)
        seg = slice(max(i, 0), max(i, 0) + len(k))
        g[seg] = np.minimum(g[seg], 1 - d * depth * shape)
    return g


# ---------------------------------------------------------------- the three beds

class Song:
    def __init__(self, dur, bpm, origin, seed):
        self.dur, self.beat, self.origin = dur, 60 / bpm, origin
        self.rng = np.random.default_rng(seed)
        self.pad, self.keys, self.bass, self.drums, self.fx = (Bus(dur) for _ in range(5))
        self.kicks = []

    def at(self, bar, beat=0.0):
        return self.origin + (bar * 4 + beat) * self.beat

    def k(self, bar, beat, vel=1.0):
        t = self.at(bar, beat)
        self.drums.add(t, kick(self.rng, vel), gain=0.9)
        self.kicks.append((t, vel))

    def mix(self, pad_send=0.35, keys_send=0.45, drum_send=0.12):
        n = self.pad.n
        sc = sidechain(n, self.kicks)
        dry = self.pad.x * sc + self.keys.x + self.bass.x * sc + self.drums.x + self.fx.x
        wet = convolve(self.pad.x * sc * pad_send + self.keys.x * keys_send + self.drums.x * drum_send + self.fx.x * 0.3,
                       reverb_ir(self.rng))
        out = dry + 0.55 * wet
        for ch in range(2):
            out[ch] = eq(out[ch], MASTER_EQ)
        return out


def arp_pattern(song, bar, notes, vel, steps=8, length=0.9, pattern=None, pan_spread=0.35, sub=2):
    pattern = pattern or list(range(steps))
    for i, s in enumerate(range(steps)):
        m = notes[pattern[i] % len(notes)]
        song.keys.add(song.at(bar, s / sub), keys_note(m, vel * (1.0 if s % 2 == 0 else 0.82), length),
                      pan=pan_spread * (1 if i % 2 else -1))


def reel1():
    """Relief. D major at 106.7 BPM, bars of 2.25 s, so the fix (9.0 s) and the end card (20.25 s) land on downbeats.
    Bars 0-3 sit in B minor, soft and unresolved; bar 4 resolves to D and the groove comes in."""
    s = Song(23.5, 320 / 3, 0.0, 101)
    prog = [("B2", chord("B3", "D4", "F#4", "C#5")), ("G2", chord("G3", "B3", "D4", "F#4")),
            ("E2", chord("E3", "G3", "B3", "D4")), ("A2", chord("A3", "D4", "E4", "A4")),
            ("D2", chord("D3", "F#3", "A3", "E4")), ("C#2", chord("C#3", "E3", "A3", "E4")),
            ("B1", chord("B2", "D3", "F#3", "A3")), ("G1", chord("G2", "B2", "D3", "F#3")),
            ("A1", chord("A2", "D3", "E3", "A3"))]
    bar_len = 4 * s.beat
    for b, (root, notes) in enumerate(prog):
        bright = 1300 if b < 4 else 2200
        for m in notes:
            s.pad.add(s.at(b), pad_note(m, bar_len if b != 8 else 2 * s.beat, s.rng, cutoff=bright, attack=0.5 if b else 0.35), gain=0.16)
        arp = [notes[0] + 12, notes[1] + 12, notes[2] + 12, notes[3] + 12]
        if b < 4:
            arp_pattern(s, b, arp, 0.32, pattern=[0, 2, 1, 3, 0, 2, 1, 3], length=0.7)
        else:
            arp_pattern(s, b, arp, 0.42, pattern=[0, 2, 3, 1, 2, 3, 1, 2], length=0.8)
            for beat in (0, 1.5, 2, 3, 3.5):
                s.bass.add(s.at(b, beat), bass_note(midi(root), 0.4 if beat % 1 else 0.45), gain=0.32)
    # bar 8: suspension resolving on beat 3
    for m in chord("A2", "C#3", "E3", "A3"):
        s.pad.add(s.at(8, 2), pad_note(m, 2 * s.beat, s.rng, cutoff=1500, attack=0.15), gain=0.1)
    # tension pulse: kick on 1 from bar 2, hats from bar 3, a swell into the fix
    for b in (2, 3):
        s.k(b, 0, 0.55)
        s.k(b, 2, 0.4)
    for st in range(8):
        s.drums.add(s.at(3, st / 2 + 0.5), hat(s.rng, 0.18 + 0.05 * (st % 2)), pan=0.25)
    s.fx.add(s.at(4) - 2 * s.beat, air_swell(s.rng, 2 * s.beat), gain=0.09)
    # groove after the fix: kick on 1 and 3, soft clap on 2 and 4, off-beat hats
    for b in range(4, 9):
        for beat, v in ((0, 1.0), (2, 0.8), (2.75, 0.45) if b % 2 else (0, 0)):
            if v:
                s.k(b, beat, v)
        for beat in (1, 3):
            s.drums.add(s.at(b, beat), clap(s.rng, 0.42), pan=0.05)
        for st in range(8):
            s.drums.add(s.at(b, st / 2 + 0.5), hat(s.rng, 0.32), pan=0.3)
            if b >= 6:
                s.drums.add(s.at(b, st / 2 + 0.25), hat(s.rng, 0.12), pan=-0.3)
    s.fx.add(s.at(9) - 2 * s.beat, air_swell(s.rng, 2 * s.beat), gain=0.07)
    # end card: D add9, one kick, a strummed chord that rings out
    end = chord("D3", "A3", "E4", "F#4", "A4")
    for m in end:
        s.pad.add(s.at(9), pad_note(m, 2.6, s.rng, cutoff=1400, attack=0.05, release=1.6), gain=0.15)
    for i, m in enumerate(end + [midi("D5")]):
        s.keys.add(s.at(9) + i * 0.018, keys_note(m, 0.5, 2.8), pan=-0.4 + 0.16 * i)
    s.bass.add(s.at(9), bass_note(midi("D2"), 2.4), gain=0.32)
    s.k(9, 0, 0.9)
    return s


def reel2():
    """'Wait, that's it?' Upbeat pop groove in G at 104.3 BPM; the payoff (18.0 s) is a downbeat and the end card
    (21.45 s) is beat 3 of the last bar, where the band stops on one G add9 hit."""
    s = Song(24.5, 60 / 0.575, -0.4, 202)
    prog = [("C2", chord("C3", "E3", "G3", "B3")), ("G2", chord("G3", "B3", "D4", "G4")),
            ("F#2", chord("F#3", "A3", "D4", "F#4")), ("E2", chord("E3", "G3", "B3", "D4")),
            ("C2", chord("C3", "G3", "B3", "D4")), ("G2", chord("G3", "B3", "D4", "G4")),
            ("D2", chord("D3", "F#3", "A3", "D4")), ("C2", chord("C3", "E3", "G3", "B3")),
            ("G2", chord("G3", "B3", "D4", "F#4")), ("C2", chord("C3", "E3", "G3", "D4"))]
    bar_len = 4 * s.beat
    for b, (root, notes) in enumerate(prog):
        last = b == 9
        length = 2 * s.beat if last else bar_len
        cutoff = 1800 if b < 8 else 2600
        for m in notes:
            s.pad.add(s.at(b), pad_note(m, length, s.rng, cutoff=cutoff, attack=0.35, release=0.5 if last else 1.0),
                      gain=0.11)
        # off-beat chord stabs
        for beat in (0.5, 1.5, 2.5, 3.5):
            if last and beat > 1.5:
                continue
            for i, m in enumerate(notes):
                s.keys.add(s.at(b, beat) + i * 0.006, keys_note(m + 12, 0.36, 0.28), pan=-0.3 + 0.2 * i, gain=0.7)
        if b >= 5:  # a bright arpeggio on top once the second terminal starts
            top = [notes[0] + 24, notes[2] + 24, notes[1] + 24, notes[3] + 24]
            if not last:
                arp_pattern(s, b, top, 0.3 if b < 8 else 0.38, length=0.5, pan_spread=0.5)
            else:
                arp_pattern(s, b, top, 0.36, steps=4, length=0.5, pan_spread=0.5)
        if b >= 1:
            for beat, dur in ((0, 0.5), (0.75, 0.3), (1.5, 0.45), (2, 0.4), (2.75, 0.3), (3.5, 0.45)):
                if last and beat >= 2:
                    continue
                s.bass.add(s.at(b, beat), bass_note(midi(root) + (12 if beat in (0.75, 2.75) else 0), dur), gain=0.3)
    for b in range(1, 10):
        last = b == 9
        for beat, v in ((0, 1.0), (1.5, 0.55), (2, 0.85)):
            if not (last and beat >= 2):
                s.k(b, beat, v)
        if b >= 2:
            for beat in (1, 3):
                if not (last and beat == 3):
                    s.drums.add(s.at(b, beat), clap(s.rng, 0.5), pan=0.04)
        for st in range(16 if b >= 5 else 8):
            beat = st / (4 if b >= 5 else 2)
            if last and beat >= 2:
                continue
            on_off = (st % 2 == 1) if b < 5 else (st % 4 == 2)
            s.drums.add(s.at(b, beat), hat(s.rng, 0.34 if on_off else 0.13), pan=0.3)
    s.fx.add(s.at(8) - 4 * s.beat, air_swell(s.rng, 4 * s.beat), gain=0.1)
    # the stop: one G add9 hit on beat 3 of the last bar, ringing out
    t_end = s.at(9, 2)
    end = chord("G2", "D3", "A3", "B3", "D4", "G4")
    for m in end[1:]:
        s.pad.add(t_end, pad_note(m, 2.2, s.rng, cutoff=1600, attack=0.03, release=1.4), gain=0.13)
    for i, m in enumerate(end[1:] + [midi("B4")]):
        s.keys.add(t_end + i * 0.012, keys_note(m + 12 if m < midi("G3") else m, 0.55, 2.6), pan=-0.45 + 0.15 * i)
    s.bass.add(t_end, bass_note(midi("G1"), 2.2), gain=0.34)
    s.drums.add(t_end, kick(s.rng, 1.0), gain=0.9)
    s.kicks.append((t_end, 1.0))
    s.drums.add(t_end, clap(s.rng, 0.45))
    return s


def reel3():
    """Calm and confident. A major at 100 BPM, bars of 2.4 s placed so the end card (16.6 s) is a downbeat.
    Sustained pads, a soft felt-piano figure, a steady kick and shaker, no snare."""
    s = Song(20.0, 100, -0.2, 303)
    prog = [("F#2", chord("F#3", "A3", "C#4", "G#4")), ("D2", chord("D3", "F#3", "A3", "C#4")),
            ("C#2", chord("C#3", "E3", "A3", "E4")), ("B1", chord("B2", "D3", "F#3", "A3")),
            ("D2", chord("D3", "F#3", "A3", "C#4")), ("E2", chord("E3", "A3", "B3", "E4")),
            ("E2", chord("E3", "G#3", "B3", "D4"))]
    bar_len = 4 * s.beat
    for b, (root, notes) in enumerate(prog):
        for m in notes:
            s.pad.add(s.at(b), pad_note(m, bar_len, s.rng, cutoff=1100 if b < 2 else 1700, attack=0.7), gain=0.12)
        fig = [notes[0] + 12, notes[2] + 12, notes[3] + 12, notes[1] + 12]
        for i, beat in enumerate((0, 1, 1.5, 2, 3, 3.5) if b >= 1 else (0, 1, 2, 3)):
            s.keys.add(s.at(b, beat), keys_note(fig[i % 4], 0.36 if b < 3 else 0.44, 1.2), pan=0.3 * (-1) ** i)
        if b >= 1:
            s.bass.add(s.at(b), bass_note(midi(root), 2 * s.beat - 0.05), gain=0.4)
            s.bass.add(s.at(b, 2), bass_note(midi(root), 2 * s.beat - 0.05, 0.85), gain=0.4)
            s.k(b, 0, 0.75 if b >= 2 else 0.5)
            s.k(b, 2, 0.6 if b >= 2 else 0.4)
        if b >= 2:
            for st in range(8):
                s.drums.add(s.at(b, st / 2), shaker(s.rng, 0.22 if st % 2 else 0.11), pan=0.35)
        if b >= 3:
            s.drums.add(s.at(b, 3), clap(s.rng, 0.18), pan=-0.1)
    s.fx.add(s.at(7) - 4 * s.beat, air_swell(s.rng, 4 * s.beat), gain=0.07)
    end = chord("A2", "E3", "G#3", "B3", "C#4", "E4")
    for m in end[1:]:
        s.pad.add(s.at(7), pad_note(m, 2.4, s.rng, cutoff=1200, attack=0.06, release=1.6), gain=0.14)
    for i, m in enumerate(end[1:] + [midi("A4")]):
        s.keys.add(s.at(7) + i * 0.022, keys_note(m, 0.45, 2.8), pan=-0.4 + 0.14 * i)
    s.bass.add(s.at(7), bass_note(midi("A1"), 2.6), gain=0.32)
    s.k(7, 0, 0.8)
    return s


REELS = {"01-blind-claudes": (reel1, 21.2), "02-one-line": (reel2, 22.3), "03-cant-read": (reel3, 17.8)}

# How far the bed ducks (dB) under each kind of cue in sfx.json: key moments the most, caption changes a little.
DUCK = (("impactBell", 5.0), ("bong", 4.5), ("click", 4.0), ("switch", 3.0), ("impactSoft", 2.0))


def duck_curve(n, cues):
    g = np.ones(n)
    t = tt(n)
    for c in cues:
        db = next((d for key, d in DUCK if key in c.get("file", "")), 0)
        if not db:
            continue
        depth = 1 - 10 ** (-db / 20)
        t0 = c["t"]
        x = np.where(t < t0 - 0.06, 0,
                     np.where(t < t0, 0.5 - 0.5 * np.cos(np.pi * (t - t0 + 0.06) / 0.06),
                              np.where(t < t0 + 0.25, 1,
                                       np.where(t < t0 + 0.85, 0.5 + 0.5 * np.cos(np.pi * (t - t0 - 0.25) / 0.6), 0))))
        g = np.minimum(g, 1 - depth * x)
    return g


def fades(n, fade_out_at, dur):
    t = tt(n)
    g = np.clip(t / 0.3, 0, 1)
    r = np.clip((t - fade_out_at) / (dur - fade_out_at), 0, 1)
    return g * np.cos(np.pi / 2 * r) ** 2


def measure_lufs(path):
    res = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                          "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True, text=True)
    return float(json.loads(res.stderr[res.stderr.rindex("{"):])["input_i"])


def write_wav(path, x, rng):
    dither = (rng.uniform(-0.5, 0.5, x.shape) + rng.uniform(-0.5, 0.5, x.shape)) / 32768
    pcm = np.clip(np.round((x + dither) * 32767), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.T.tobytes())


def main():
    project = Path(sys.argv[1])
    build, fade_out_at = REELS[project.resolve().name]
    song = build()
    x = song.mix()
    x /= np.abs(x).max()
    x = np.tanh(1.1 * x) / np.tanh(1.1)  # gentle glue on the few loudest peaks
    cues = json.loads((project / "sfx.json").read_text())["cues"]
    x *= duck_curve(x.shape[1], cues) * fades(x.shape[1], fade_out_at, song.dur)
    rng = np.random.default_rng(7)
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.wav"
        write_wav(probe, x * 0.5, rng)
        gain = 0.5 * 10 ** ((BED_LUFS - measure_lufs(probe)) / 20)
    x *= gain
    peak = np.abs(x).max()
    out = project / "assets/music/bed.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_wav(out, x, rng)
    print(f"{out}: {song.dur} s, peak {20 * np.log10(peak):.1f} dBFS, {measure_lufs(out):.1f} LUFS")


if __name__ == "__main__":
    main()
