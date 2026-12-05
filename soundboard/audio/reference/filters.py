"""The numpy filters dsp.py ran before the C++ audio maths (native/dsp/obdsp.cpp) took
over every sample, kept as the reference the C++ is tested against. The app never
imports this package (tests/test_reference_mix.py checks).

Running a recursive filter in numpy
-----------------------------------
An IIR filter's every output sample depends on the previous ones, so it can't be
written as one whole-array numpy expression. But a linear filter is a state-space
system (state s, matrices A B C D)

    y[n]   = C s[n] + D x[n]
    s[n+1] = A s[n] + B x[n]

and unrolling it over a chunk of L samples gives the chunk's outputs and the next
chunk's starting state as plain matrix products:

    y_chunk = T x_chunk + O s          T: L x L, the impulse response as a Toeplitz matrix
    s_next  = A^L s + K x_chunk        O: the state's free decay, K: what the input adds

Those matrices are worked out once per filter design, so filtering is a handful of
matrix multiplies over all chunks at once. For an audio block every chunk's starting
state is one more product with a matrix made once per block size (_Plan.scan); a long
signal uses a parallel prefix scan instead (log2(chunks) steps).

The state is kept in scipy's own layout (transposed direct form II per biquad), the
same as the C++ one, so a plan here and a nativedsp.Iir are interchangeable.
"""
from __future__ import annotations

import numpy as np


def _sections_ss(sos: np.ndarray):
    """A cascade of biquads as one state-space system (A, B, C, D), float64, with the
    state ordered like scipy's zi: section 0's two DF2T delays, then section 1's..."""
    a_m = np.zeros((0, 0))
    b_v = np.zeros(0)
    c_v = np.zeros(0)
    d = 1.0
    for row in np.asarray(sos, np.float64):
        b0, b1, b2, a0, a1, a2 = row / row[3]
        ak = np.array([[-a1, 1.0], [-a2, 0.0]])
        bk = np.array([b1 - a1 * b0, b2 - a2 * b0])
        ck = np.array([1.0, 0.0])
        # series: previous cascade (a_m, b_v, c_v, d) feeds this section
        n = len(b_v)
        top = np.hstack([a_m, np.zeros((n, 2))])
        bottom = np.hstack([np.outer(bk, c_v), ak])
        a_m = np.vstack([top, bottom])
        b_v = np.concatenate([b_v, bk * d])
        c_v = np.concatenate([b0 * c_v, ck])
        d = b0 * d
    return a_m, b_v, c_v, d


def _tf_ss(b: np.ndarray, a: np.ndarray):
    """One transfer function b/a as a state-space system in scipy lfilter's DF2T layout."""
    b = np.asarray(b, np.float64)
    a = np.asarray(a, np.float64)
    if a[0] == 0:
        raise ValueError("a[0] must not be 0")
    n = max(len(a), len(b))
    b = np.pad(b, (0, n - len(b))) / a[0]
    a = np.pad(a, (0, n - len(a))) / a[0]
    k = n - 1
    a_m = np.zeros((k, k))
    if k:
        a_m[:, 0] = -a[1:]
        a_m[np.arange(k - 1), np.arange(1, k)] = 1.0
    b_v = b[1:] - a[1:] * b[0]
    c_v = np.zeros(k)
    if k:
        c_v[0] = 1.0
    return a_m, b_v, c_v, float(b[0])


class _Plan:
    """The block matrices of one filter, or of a bank of filters of the same order
    run side by side, transposed for signals laid out as rows (one row per
    channel, time along the row). Leading axis: the filter in the bank.

    The products with the signal (T, K) run in the signal's dtype; everything that
    touches the state stays float64. The state of a cascade of low-frequency
    biquads is badly conditioned (a 60 Hz shelf's poles sit at radius 0.996), and
    rounding A^L to float32 alone would make the filter drift by ~1e-3."""

    __slots__ = ("L", "S", "D", "TT", "OT", "KT", "ApowT", "_squares", "_scans")

    def __init__(self, systems, dtype):
        s = len(systems[0][1])
        # cost per sample ~ L (Toeplitz) + 2S (state in and out); per chunk, the
        # Python and scan overhead: so chunks of 64 at least, longer for big states
        L = 64
        while L < 4 * s and L < 256:
            L *= 2
        t, o, k, apow = zip(*(self._blocks(ss, L) for ss in systems))
        self.L, self.S = L, s
        self.D = np.array([ss[3] for ss in systems])
        self.TT = np.ascontiguousarray(np.stack(t).transpose(0, 2, 1), dtype)  # (F, L, L)
        self.OT = np.ascontiguousarray(np.stack(o).transpose(0, 2, 1))         # (F, S, L)
        self.KT = np.ascontiguousarray(np.stack(k), dtype)                     # (F, L, S)
        self.ApowT = np.ascontiguousarray(np.stack(apow).transpose(0, 1, 3, 2))
        self._squares: dict[int, list[np.ndarray]] = {}
        self._scans: dict[tuple[int, int], tuple] = {}

    @staticmethod
    def _blocks(ss, L):
        a_m, b_v, c_v, d = ss
        s = len(b_v)
        apow = np.empty((L + 1, s, s))
        apow[0] = np.eye(s)
        for k in range(1, L + 1):
            apow[k] = apow[k - 1] @ a_m
        o = apow[:L].transpose(0, 2, 1) @ c_v                 # (L, S): C A^k
        h = np.empty(L)                                       # impulse response
        h[0] = d
        h[1:] = o[:L - 1] @ b_v
        lag = np.arange(L)[:, None] - np.arange(L)[None, :]
        t = np.where(lag >= 0, h[np.clip(lag, 0, None)], 0.0)
        kk = apow[L - 1::-1] @ b_v                            # (L, S): A^(L-1-m) B
        return t, o, kk, apow

    def square(self, r: int, i: int) -> np.ndarray:
        """(A^r)^(2^i), transposed; built on first use. Thread-safe: a longer list is
        built aside and swapped in whole. (Appending to the shared list wasn't: the
        main output and the send device run the same plan on two audio threads, and both
        appending the same square left [P, P², P², …] for good.)"""
        sq = self._squares.get(r)
        if sq is None or len(sq) <= i:
            sq = list(sq or [self.ApowT[:, r]])
            while len(sq) <= i:
                sq.append(sq[-1] @ sq[-1])
            self._squares[r] = sq
        return sq[i]

    # Audio blocks (a few chunks) take the one-product path below; past this many
    # chunks (a whole song being rendered) the prefix scan is better: its log2(chunks)
    # steps are each one big product, while the block matrix grows with chunks².
    SCAN_MAX = 32

    def scan(self, r: int, full: int) -> tuple:
        """The matrices for a block of `full` chunks of r samples, built on first use:
        (K, T, O, G, H) with, writing P = (A^r)^T and u_i = chunk i's input through K,
            [start of chunk 0 | ... | start of chunk full-1 | state after the block]
              = [u_0 | ... | u_{full-1}] @ G  +  s_0 @ H
        (G's block (i, j) is P^(j-1-i) for i < j; H's block j is P^j). So every
        chunk's starting state comes from one matrix product instead of a prefix scan
        over the chunks: three batched products and a copy, each a few microseconds
        of numpy on the audio thread for a few hundred flops. K, T and O are this
        block size's contiguous slices of KT, TT and OT, so BLAS never copies them.
        For a plan of one filter they're 2-D (a plain BLAS call, no batch loop).
        Thread-safe: built aside and swapped in whole (the main output and the send
        device run the same plan on two audio threads)."""
        got = self._scans.get((r, full))
        if got is not None:
            return got
        S, L, F = self.S, self.L, len(self.D)
        p = self.ApowT[:, r]                                     # (F, S, S)
        pw = [np.broadcast_to(np.eye(S), (F, S, S))]
        for _ in range(full):
            pw.append(pw[-1] @ p)
        g = np.zeros((F, full * S, (full + 1) * S))
        h = np.empty((F, S, (full + 1) * S))
        for j in range(full + 1):
            h[:, :, j * S:(j + 1) * S] = pw[j]
            for i in range(j):
                g[:, i * S:(i + 1) * S, j * S:(j + 1) * S] = pw[j - 1 - i]
        mats = (self.KT[:, L - r:], self.TT[:, :r, :r], self.OT[:, :, :r], g, h)
        if F == 1:
            mats = tuple(a[0] for a in mats)
        got = tuple(np.ascontiguousarray(a) for a in mats)
        if len(self._scans) > 64:   # block sizes change with the device: a bounded cache
            self._scans = {}
        self._scans[(r, full)] = got
        return got

    def run(self, x: np.ndarray, s: np.ndarray):
        """x (M, n) contiguous in this plan's dtype, the input of every filter in the
        bank; state s (F, M, S) float64 -> (y (F, M, n), new state)."""
        m, n = x.shape
        S, L, F = self.S, self.L, len(self.D)
        if S == 0:
            return x[None] * self.D.astype(x.dtype)[:, None, None], s
        if n == 0:
            return np.empty((F, m, 0), x.dtype), s
        # equal chunks of at most L (480 samples -> 8 x 60), so usually no remainder
        r = -(-n // -(-n // L))
        full = n // r
        y = np.empty((F, m, n), x.dtype)
        xc = x[:, :full * r].reshape(m * full, r)           # one row per chunk
        if full <= self.SCAN_MAX:   # an audio block: every chunk's start in one product
            kt, tt, ot, g, h = self.scan(r, full)
            u = (xc @ kt).astype(np.float64, copy=False)     # (F,) m * full, S
            if F == 1:
                states = u.reshape(m, full * S) @ g + s[0] @ h   # (m, (full + 1) * S)
                starts = states[:, :full * S].reshape(m * full, S)
                yc = xc @ tt                                 # (m * full, r)
                yc += starts @ ot
                s = states[:, full * S:].reshape(1, m, S)
            else:
                states = u.reshape(F, m, full * S) @ g + s @ h   # (F, m, (full + 1) * S)
                starts = states[:, :, :full * S].reshape(F, m * full, S)
                yc = xc @ tt                                 # (F, m * full, r)
                yc += starts @ ot
                s = states[:, :, full * S:]
        else:   # a long signal (an effect being baked into a sound)
            u = (xc @ self.KT[:, L - r:]).astype(np.float64).reshape(F, m, full, S)
            u[:, :, 0] += s @ self.ApowT[:, r]
            # prefix scan: u[j] <- sum_{i<=j} (A^r)^(j-i) u[i] = the state after chunk j
            k, i = 1, 0
            while k < full:
                u[:, :, k:] += u[:, :, :-k] @ self.square(r, i)[:, None]
                k *= 2
                i += 1
            starts = np.empty_like(u)
            starts[:, :, 0] = s
            starts[:, :, 1:] = u[:, :, :-1]
            yc = xc @ self.TT[:, :r, :r]                    # (F, chunks, r)
            yc += starts.reshape(F, m * full, S) @ self.OT[:, :, :r]
            s = u[:, :, -1]
        y[:, :, :full * r] = yc.reshape(F, m, full * r)
        rem = n - full * r
        if rem:
            xr = x[:, full * r:]
            yr = xr @ self.TT[:, :rem, :rem]
            yr += s @ self.OT[:, :, :rem]
            y[:, :, full * r:] = yr
            s = s @ self.ApowT[:, rem] + xr @ self.KT[:, L - rem:]
        return y, s

    def step(self, x: np.ndarray, s: np.ndarray, at: int = 0) -> np.ndarray:
        """nativedsp.Iir.step: run() with the state moved on in place."""
        y, s2 = self.run(x, s)
        s[...] = s2
        return y


_plans: dict = {}


def plan(kind: str, coeffs: tuple[np.ndarray, ...], dtype) -> _Plan:
    """dsp._plan's numpy twin (tests swap it in): the cached plan for these coefficients."""
    key = (kind, dtype.char) + tuple((c.shape, c.tobytes()) for c in coeffs)
    p = _plans.get(key)
    if p is None:
        if kind == "sos":
            systems = [_sections_ss(coeffs[0])]
        elif kind == "bank":
            systems = [_sections_ss(sos) for sos in coeffs[0]]
        else:
            systems = [_tf_ss(*coeffs)]
        if len(_plans) > 256:
            _plans.clear()
        p = _plans[key] = _Plan(systems, dtype)
    return p


def running_min(x: np.ndarray, size: int) -> np.ndarray:
    """out[i] = min(x[i : i + size]) for every full window (len(x) - size + 1 values).

    van Herk / Gil-Werman: cut x into blocks of `size`, take running minima forward
    and backward inside each block; every window is then one block's suffix and the
    next block's prefix. Three passes, whatever the window size."""
    x = np.asarray(x)
    n = len(x)
    if size < 1 or size > n:
        raise ValueError("size must be between 1 and len(x)")
    if size == 1:
        return x.copy()
    blocks = -(-n // size)
    fill = np.inf if x.dtype.kind == "f" else np.iinfo(x.dtype).max
    g = np.full(blocks * size, fill, dtype=x.dtype)
    g[:n] = x
    g = g.reshape(blocks, size)
    pre = np.minimum.accumulate(g, axis=1).ravel()
    suf = np.minimum.accumulate(g[:, ::-1], axis=1)[:, ::-1].ravel()
    k = n - size + 1
    return np.minimum(suf[:k], pre[size - 1: size - 1 + k])


def hermite(p0, p1, p2, p3, f):
    """4-point cubic (Catmull-Rom) interpolation between p1 and p2 at fraction f.
    Linear interpolation dulls the top end and leaves images around it (measured
    -20 dB against a proper resampler on music); this is much cleaner for the
    cost of two more reads."""
    return p1 + 0.5 * f * (p2 - p0 + f * (2 * p0 - 5 * p1 + 4 * p2 - p3
                                          + f * (3 * (p1 - p2) + p3 - p0)))
