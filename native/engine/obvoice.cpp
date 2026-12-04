// The voice changer's most used effects in C++ (soundboard/voicefx/builtin): Compressor,
// Tone, Radio, Distortion, Echo, Reverb, Chorus, Pitch, Parametric equalizer and Voice blend
// & output, with the Effects pop-up's copies of Radio, Echo, Reverb and Autotune.
//
// Each one is the Python effect's run() in C++, step for step: the same filters (designed
// here the way soundboard/audio/dsp.py designs them, rounded to float32 like the Python's),
// the same glides, the same float32 / double roundings where they show, and the kernels
// both already share (native/dsp/obdsp.cpp: the compressor, echo line, reverb, chorus,
// waveshaper, splice search, cubic read and YIN). tests/test_nativevoice.py holds each to
// its Python twin on the same input.
//
// Two ways in: one effect at a time (ob_vfx_*: the Python effect hands its block to its
// twin, with its settings, on the mic's thread), or a whole chain (ob_vc_*: the mic effect's
// pump in obengine.cpp runs your voice through it on its own thread, with no Python at all).
// Nothing here allocates, locks or waits once made: memory is taken when an effect or a
// chain is made (the settings thread), never in a block.
#include <atomic>
#include <complex>
#include <cstring>
#include <math.h>
#include <new>
#include <stdint.h>
#include <stdlib.h>
#if defined(__x86_64__) || defined(_M_X64)
#include <xmmintrin.h>
#endif

#if defined(_WIN32)
#define OB_API extern "C" __declspec(dllexport)
#else
#define OB_API extern "C" __attribute__((visibility("default")))
#endif

typedef int64_t i64;
typedef std::complex<double> cd;

extern "C" int ob_cubic(const float *src, i64 len, int ch, double pos0, double step, i64 off,
                        i64 n, float g, int add, float *dst);
extern "C" int ob_splice(const float *cand, int ch, const float *mid, int ovl, int seek,
                         double *work, i64 work_len);
extern "C" int ob_shaper(const float *h, int taps, int factor, float *up, float *down,
                         const float *x, float *y, i64 n, int kind, double a0, double a1,
                         double b0, double b1);
extern "C" int ob_echo(float *line, i64 d, i64 *at, const float *x, float *y, i64 n, float mix,
                       float fb, const double *sos, int sections, double *z);
extern "C" i64 ob_reverb_bytes(int rate);
extern "C" int ob_reverb_init(void *state, i64 bytes, int rate, int pre, const double *hp);
extern "C" int ob_reverb_run(void *state, i64 bytes, const float *x, float *y, i64 n, double g,
                             double a, int pre, float mix, int combs, int aps);
extern "C" int ob_reverb_clear(void *state, i64 bytes, int combs, int aps);
extern "C" int ob_compressor(const float *x, float *y, i64 n, double *g, int chunk, int rate,
                             double threshold, double ratio, double knee, double attack,
                             double release, float boost0, float boost1);
extern "C" int ob_chorus(float *hist, i64 h, const float *x, float *y, i64 n, double *phase,
                         double w, double depth, const double *depths, double c, float mix);
extern "C" double ob_yin(const float *h, i64 len, int dec, int tmin, int tmax, double sr,
                         double *work);

namespace vfx {

constexpr int ABI = 1;
constexpr int MAXB = 8192;          // the longest block one call runs (a longer one: in pieces)
constexpr int MAXP = 12;            // settings of one effect
constexpr int MAXS = 4;             // biquad sections in one filter
constexpr int MIN_RATE = 8000, MAX_RATE = 192000;
constexpr double PI = 3.141592653589793;

// what Python's effect types are, in the chain's slots (voicefx/native.py SLOTS)
enum Kind { K_COMP, K_TONE, K_RADIO, K_DIST, K_ECHO, K_REVERB, K_CHORUS, K_PITCH, K_EQ,
            K_OUTPUT, K_N };
constexpr int SLOTS = 14;
constexpr int SLOT_KIND[SLOTS] = {K_COMP, K_TONE, K_RADIO, K_DIST, K_ECHO, K_REVERB, K_CHORUS,
                                  K_PITCH, K_EQ, K_OUTPUT, K_RADIO, K_ECHO, K_REVERB, K_PITCH};
constexpr int NPARAMS[K_N] = {5, 4, 5, 4, 4, 4, 4, 8, 9, 2};

// Very quiet tails turn into denormal floats: flushed to zero for the length of a call (as
// obdsp.cpp's kernels do: the Python effects' filters flush them the same way)
struct Denormals {
#if defined(__x86_64__) || defined(_M_X64)
    unsigned old;
    Denormals() : old(_mm_getcsr()) { _mm_setcsr(old | 0x8040); }
    ~Denormals() { _mm_setcsr(old); }
#else
    Denormals() {}
#endif
};

inline float f32(double v) { return (float)v; }
inline bool finite_f(float v) { return v - v == 0.0f; }
inline int imin(int a, int b) { return a < b ? a : b; }
inline int imax(int a, int b) { return a > b ? a : b; }
inline double dmin(double a, double b) { return a < b ? a : b; }
inline double dmax(double a, double b) { return a > b ? a : b; }
// Python's round(): to the nearest, halves to even
inline double pyround(double v) { return nearbyint(v); }

template <class T> T *take(size_t n) {
    T *p = static_cast<T *>(calloc(n ? n : 1, sizeof(T)));
    return p;
}

// a float32 ramp: numpy.linspace(a, b, n + 1, dtype=float32)[1:] (parts._glide's)
void glide(double a, double b, int n, float *out) {
    double step = (b - a) / (double)n;
    for (int i = 0; i < n; ++i)
        out[i] = f32((double)(i + 1) * step + a);
    if (n)
        out[n - 1] = f32(b);
}

// ------------------------------------------------------------------ filter design
// (dsp.butter, dsp.matched_biquad: the same maths, rounded to float32 at the end like the
// Python's `.astype(F32)`)

struct Sos {
    int n = 0;
    double c[MAXS][5];   // b0 b1 b2 a1 a2 (a0 1), float32 values
};

void sos_from(Sos &s, const double rows[][6], int n) {
    s.n = n;
    for (int k = 0; k < n; ++k) {
        float a0 = f32(rows[k][3]);
        s.c[k][0] = (double)f32(rows[k][0]) / a0;
        s.c[k][1] = (double)f32(rows[k][1]) / a0;
        s.c[k][2] = (double)f32(rows[k][2]) / a0;
        s.c[k][3] = (double)f32(rows[k][4]) / a0;
        s.c[k][4] = (double)f32(rows[k][5]) / a0;
    }
}

enum { BT_LOW, BT_HIGH, BT_BAND };

// dsp.butter(order, wn, btype, fs) as rows of (b0 b1 b2 a0 a1 a2); the number of rows
int butter(int order, int kind, double w0, double w1, double rate, double out[][6]) {
    if (order < 1 || order > 2 * MAXS)
        return 0;
    double w[2] = {w0 / (rate / 2), w1 / (rate / 2)};
    int nw = kind == BT_BAND ? 2 : 1;
    for (int i = 0; i < nw; ++i)
        if (!(w[i] > 0.0 && w[i] < 1.0))
            return 0;
    cd poles[2 * MAXS * 2];
    int np = 0;
    cd ref;
    double warped[2];
    for (int i = 0; i < nw; ++i)
        warped[i] = 4.0 * tan(PI * w[i] / 2.0);
    cd proto[2 * MAXS];
    for (int k = 0; k < order; ++k)
        proto[k] = std::exp(cd(0.0, PI * (double)(2 * k + order + 1) / (double)(2 * order)));
    if (kind == BT_LOW) {
        for (int k = 0; k < order; ++k)
            poles[np++] = proto[k] * warped[0];
        ref = 1.0;
    } else if (kind == BT_HIGH) {
        for (int k = 0; k < order; ++k)
            poles[np++] = warped[0] / proto[k];
        ref = -1.0;
    } else {
        double bw = warped[1] - warped[0], wc = sqrt(warped[0] * warped[1]);
        cd half[2 * MAXS], root[2 * MAXS];
        for (int k = 0; k < order; ++k) {
            half[k] = proto[k] * bw / 2.0;
            root[k] = std::sqrt(half[k] * half[k] - wc * wc + cd(0.0, 0.0));
        }
        for (int k = 0; k < order; ++k)
            poles[np++] = half[k] + root[k];
        for (int k = 0; k < order; ++k)
            poles[np++] = half[k] - root[k];
        ref = std::exp(cd(0.0, 2.0 * atan(wc / 4.0)));
    }
    cd zp[4 * MAXS];
    for (int k = 0; k < np; ++k)
        zp[k] = (4.0 + poles[k]) / (4.0 - poles[k]);
    struct Sec { cd p[2]; int n; double r; };
    Sec sec[4 * MAXS];
    int ns = 0;
    double reals[4 * MAXS];
    int nr = 0;
    for (int k = 0; k < np; ++k)
        if (zp[k].imag() > 1e-12) {
            sec[ns].p[0] = zp[k], sec[ns].p[1] = std::conj(zp[k]), sec[ns].n = 2;
            sec[ns].r = std::abs(zp[k]);
            ++ns;
        }
    for (int k = 0; k < np; ++k)
        if (fabs(zp[k].imag()) <= 1e-12)
            reals[nr++] = zp[k].real();
    for (int i = 1; i < nr; ++i)   // sorted by abs, stable
        for (int j = i; j > 0 && fabs(reals[j - 1]) > fabs(reals[j]); --j) {
            double t = reals[j];
            reals[j] = reals[j - 1];
            reals[j - 1] = t;
        }
    while (nr >= 2) {
        double p1 = reals[--nr], p2 = reals[--nr];
        sec[ns].p[0] = p1, sec[ns].p[1] = p2, sec[ns].n = 2;
        sec[ns].r = dmax(fabs(p1), fabs(p2));
        ++ns;
    }
    if (nr) {
        sec[ns].p[0] = reals[0], sec[ns].n = 1, sec[ns].r = fabs(reals[0]);
        ++ns;
    }
    if (ns > MAXS)
        return 0;
    for (int i = 1; i < ns; ++i)   // by |pole|, stable
        for (int j = i; j > 0 && sec[j - 1].r > sec[j].r; --j) {
            Sec t = sec[j];
            sec[j] = sec[j - 1];
            sec[j - 1] = t;
        }
    cd zinv = 1.0 / ref;
    for (int s = 0; s < ns; ++s) {
        double a[3], b[3];
        if (sec[s].n == 2) {
            cd p = sec[s].p[0], q = sec[s].p[1];
            a[0] = 1.0, a[1] = (-(p + q)).real(), a[2] = (p * q).real();
            if (kind == BT_LOW)
                b[0] = 1.0, b[1] = 2.0, b[2] = 1.0;
            else if (kind == BT_HIGH)
                b[0] = 1.0, b[1] = -2.0, b[2] = 1.0;
            else
                b[0] = 1.0, b[1] = 0.0, b[2] = -1.0;
        } else {
            a[0] = 1.0, a[1] = -sec[s].p[0].real(), a[2] = 0.0;
            b[0] = 1.0, b[1] = kind == BT_LOW ? 1.0 : -1.0, b[2] = 0.0;
        }
        // np.polyval(b[::-1], z): b2 z^2 + b1 z + b0
        cd nb = (b[2] * zinv + b[1]) * zinv + b[0];
        cd na = (a[2] * zinv + a[1]) * zinv + a[0];
        double g = std::abs(nb / na);
        out[s][0] = b[0] / g, out[s][1] = b[1] / g, out[s][2] = b[2] / g;
        out[s][3] = a[0], out[s][4] = a[1], out[s][5] = a[2];
    }
    return ns;
}

bool butter_sos(Sos &s, int order, int kind, double w0, double w1, double rate) {
    double rows[MAXS][6];
    int n = butter(order, kind, w0, w1, rate, rows);
    if (!n)
        return false;
    sos_from(s, rows, n);
    return true;
}

enum { EQ_PEAK, EQ_LOWSHELF, EQ_HIGHSHELF };

// least squares of a (m, 3) system by Householder QR (numpy.linalg.lstsq's answer, which is
// unique here: the columns are independent)
void lstsq3(double (*A)[3], double *b, int m, double *x) {
    for (int k = 0; k < 3; ++k) {
        double norm = 0.0;
        for (int i = k; i < m; ++i)
            norm += A[i][k] * A[i][k];
        norm = sqrt(norm);
        if (norm == 0.0)
            continue;
        double alpha = A[k][k] > 0 ? -norm : norm;
        double v0 = A[k][k] - alpha;
        // v = (v0, A[k+1..][k]); H = I - 2 v v^T / v^T v
        double vv = v0 * v0;
        for (int i = k + 1; i < m; ++i)
            vv += A[i][k] * A[i][k];
        if (vv == 0.0)
            continue;
        for (int j = k + 1; j < 3; ++j) {
            double d = v0 * A[k][j];
            for (int i = k + 1; i < m; ++i)
                d += A[i][k] * A[i][j];
            d = 2.0 * d / vv;
            A[k][j] -= d * v0;
            for (int i = k + 1; i < m; ++i)
                A[i][j] -= d * A[i][k];
        }
        double d = v0 * b[k];
        for (int i = k + 1; i < m; ++i)
            d += A[i][k] * b[i];
        d = 2.0 * d / vv;
        b[k] -= d * v0;
        for (int i = k + 1; i < m; ++i)
            b[i] -= d * A[i][k];
        A[k][k] = alpha;
    }
    for (int k = 2; k >= 0; --k) {
        double s = b[k];
        for (int j = k + 1; j < 3; ++j)
            s -= A[k][j] * x[j];
        x[k] = A[k][k] != 0.0 ? s / A[k][k] : 0.0;
    }
}

constexpr int GRID = 256;

// dsp.matched_biquad: one EQ band as (b0 b1 b2 1 a1 a2)
void matched(int kind, double f0, double gain_db, double rate, double q, double row[6]) {
    double a = pow(10.0, gain_db / 40.0);
    double num[3], den[3];
    if (kind == EQ_PEAK) {
        num[0] = 1.0, num[1] = a / q, num[2] = 1.0;
        den[0] = 1.0, den[1] = 1.0 / (a * q), den[2] = 1.0;
    } else {
        double r = sqrt(a) / q;
        if (kind == EQ_LOWSHELF) {
            num[0] = a, num[1] = a * r, num[2] = a * a;
            den[0] = a, den[1] = r, den[2] = 1.0;
        } else {
            num[0] = a * a, num[1] = a * r, num[2] = a;
            den[0] = 1.0, den[1] = r, den[2] = a;
        }
    }
    double w = 2.0 * PI * dmin(f0, rate * 0.45) / rate;
    cd disc = std::sqrt(cd(den[1] * den[1] - 4.0 * den[0] * den[2], 0.0));
    cd r0 = (-den[1] + disc) / (2.0 * den[0]), r1 = (-den[1] - disc) / (2.0 * den[0]);
    cd z0 = std::exp(r0 * w), z1 = std::exp(r1 * w);
    double a1 = -(z0 + z1).real(), a2 = (z0 * z1).real();
    static thread_local double A[GRID][3], B[GRID], target[GRID], cosv[GRID], wt[GRID];
    double lo = log10(2.0 * PI * 10.0 / rate), hi = log10(PI);
    double step = (hi - lo) / (double)(GRID - 1);
    for (int i = 0; i < GRID; ++i) {
        double om = pow(10.0, (double)i * step + lo);
        if (i == 0)
            om = 2.0 * PI * 10.0 / rate;
        if (i == GRID - 1)
            om = PI;
        cd s(0.0, om / w), e = std::exp(cd(0.0, -om));
        cd h = ((num[0] * s + num[1]) * s + num[2]) / ((den[0] * s + den[1]) * s + den[2]);
        double ha = std::abs(h), pa = std::abs(1.0 + a1 * e + a2 * e * e);
        target[i] = ha * ha * pa * pa;
        cosv[i] = cos(om);
        wt[i] = 1.0 / target[i];
    }
    double p[3] = {0, 0, 0};
    for (int it = 0; it < 3; ++it) {
        for (int i = 0; i < GRID; ++i) {
            A[i][0] = cosv[i] * cosv[i] * wt[i];
            A[i][1] = cosv[i] * wt[i];
            A[i][2] = wt[i];
            B[i] = target[i] * wt[i];
        }
        lstsq3(A, B, GRID, p);
        for (int i = 0; i < GRID; ++i) {
            double v = cosv[i] * cosv[i] * p[0] + cosv[i] * p[1] + p[2];
            wt[i] = 1.0 / sqrt(target[i] * dmax(v, target[i] * 1e-3));
        }
    }
    double p2 = p[0];
    double q0 = sqrt(dmax(p[0] + p[1] + p[2], 1e-30)), q1 = sqrt(dmax(p[0] - p[1] + p[2], 1e-30));
    double sm = (q0 + q1) / 2, dd = sqrt(dmax(sm * sm - p2, 0.0));
    row[0] = (sm + dd) / 2, row[1] = (q0 - q1) / 2, row[2] = (sm - dd) / 2;
    row[3] = 1.0, row[4] = a1, row[5] = a2;
}

// ------------------------------------------------------------------ filters with memory
// dsp.SmoothSos as parts._Filter runs it: the state in double, rounded to float32 after
// each block; a new design crossfades over FADE samples from the old one, each with its own
// memory; one that comes in mid-fade waits for the fade to end.

constexpr int FADE = 1024;

struct Smooth {
    bool has = false;          // a design (not straight through)
    int id = 0;                // which design (0: straight through)
    Sos cur;
    double z[MAXS][2] = {};
    bool ohas = false;
    Sos old;
    double oz[MAXS][2] = {};
    int pos = -1;
    bool fresh = true;
    bool fading() const { return pos >= 0; }
    bool idle() const { return !has && pos < 0; }
};

void sos_block(const Sos &s, double z[][2], const float *x, float *y, int n) {
    double z1[MAXS], z2[MAXS];
    for (int k = 0; k < s.n; ++k)
        z1[k] = z[k][0], z2[k] = z[k][1];
    for (int i = 0; i < n; ++i) {
        double v = (double)x[i];
        for (int k = 0; k < s.n; ++k) {
            const double *c = s.c[k];
            double o = c[0] * v + z1[k];
            z1[k] = c[1] * v - c[3] * o + z2[k];
            z2[k] = c[2] * v - c[4] * o;
            v = o;
        }
        y[i] = (float)v;
    }
    for (int k = 0; k < s.n; ++k)   // as sosfilt's float32 zi
        z[k][0] = (double)(float)z1[k], z[k][1] = (double)(float)z2[k];
}

// y = the block through `design` (id: which one; nullptr / 0 straight through). y may be x.
void smooth_run(Smooth &f, const float *x, float *y, int n, int id, const Sos *design,
                float *scratch) {
    if (n <= 0)
        return;
    if (!design)
        id = 0;
    if (id != f.id && f.pos < 0) {
        bool ohas = f.has;
        Sos old = f.cur;
        double oz[MAXS][2];
        memcpy(oz, f.z, sizeof oz);
        bool same = ohas && design && old.n == design->n;
        f.id = id;
        f.has = design != nullptr;
        if (f.has) {
            f.cur = *design;
            if (!same)
                memset(f.z, 0, sizeof f.z);
        }
        if (!f.fresh) {
            f.ohas = ohas;
            f.old = old;
            memcpy(f.oz, oz, sizeof oz);
            f.pos = 0;
        }
    }
    f.fresh = false;
    if (f.pos < 0) {
        if (f.has)
            sos_block(f.cur, f.z, x, y, n);
        else if (y != x)
            memcpy(y, x, sizeof(float) * (size_t)n);
        return;
    }
    // y: the new design's, scratch: the old one's
    if (f.ohas)
        sos_block(f.old, f.oz, x, scratch, n);
    else
        memcpy(scratch, x, sizeof(float) * (size_t)n);
    if (f.has)
        sos_block(f.cur, f.z, x, y, n);
    else if (y != x)
        memcpy(y, x, sizeof(float) * (size_t)n);
    for (int i = 0; i < n; ++i) {
        double k = (double)(f.pos + i + 1);
        float r = f32(0.5 - 0.5 * cos(PI * dmin(k, (double)FADE) / (double)FADE));
        y[i] = scratch[i] + (y[i] - scratch[i]) * r;
    }
    f.pos += n;
    if (f.pos >= FADE) {
        f.ohas = false;
        f.pos = -1;
    }
}

// parts._Filter: redesigned when its key changes
struct Filt {
    double key[MAXP];
    int nkey = -1;           // -1: never run
    int ids = 0;             // designs made
    bool none = true;        // the design is None
    Sos sos;
    Smooth s;
};

// the key changed: true (the caller designs into f.sos / sets f.none)
bool filt_new(Filt &f, const double *key, int nk) {
    bool same = f.nkey == nk;
    for (int i = 0; same && i < nk; ++i)
        same = f.key[i] == key[i];
    if (same)
        return false;
    f.nkey = nk;
    memcpy(f.key, key, sizeof(double) * (size_t)nk);
    ++f.ids;
    return true;
}

void filt_run(Filt &f, const float *x, float *y, int n, float *scratch) {
    smooth_run(f.s, x, y, n, f.none ? 0 : f.ids, f.none ? nullptr : &f.sos, scratch);
}

// ------------------------------------------------------------------ FFT (mixed radix)
// for the formant stage's frames (any size the mic's rate gives); double precision

struct Fft {
    int n = 0;
    int fac[32];
    int nf = 0;
    cd *tw = nullptr;        // e^(-2 pi i j / n)
    cd *a = nullptr, *b = nullptr;

    bool make(int size) {
        n = size;
        int m = size;
        nf = 0;
        while (m % 4 == 0 && nf < 31)
            fac[nf++] = 4, m /= 4;
        while (m % 2 == 0 && nf < 31)
            fac[nf++] = 2, m /= 2;
        for (int p = 3; p * p <= m && nf < 31; p += 2)
            while (m % p == 0 && nf < 31)
                fac[nf++] = p, m /= p;
        if (m > 1 && nf < 31)
            fac[nf++] = m, m = 1;
        if (m != 1)
            return false;
        tw = take<cd>((size_t)n);
        a = take<cd>((size_t)n);
        b = take<cd>((size_t)n);
        if (!tw || !a || !b)
            return false;
        for (int j = 0; j < n; ++j)
            tw[j] = std::exp(cd(0.0, -2.0 * PI * (double)j / (double)n));
        return true;
    }
    void free_all() {
        ::free(tw), ::free(a), ::free(b);
        tw = a = b = nullptr;
    }

    // out[k] = sum in[j] w^(jk), stride through `in`; sign -1 forward, +1 inverse
    void rec(const cd *in, cd *out, int size, int stride, const int *f, bool inv) {
        if (size == 1) {
            out[0] = in[0];
            return;
        }
        int p = f[0], m = size / p;
        for (int q = 0; q < p; ++q)
            rec(in + q * stride, out + q * m, m, stride * p, f + 1, inv);
        int unit = n / size;
        cd t[64];
        for (int k = 0; k < m; ++k) {
            for (int q = 0; q < p; ++q) {
                cd w = tw[(i64)q * k * unit % n];
                if (inv)
                    w = std::conj(w);
                t[q] = out[q * m + k] * w;
            }
            for (int r = 0; r < p; ++r) {
                cd s = 0.0;
                for (int q = 0; q < p; ++q) {
                    cd w = tw[(i64)q * r * (n / p) % n];
                    if (inv)
                        w = std::conj(w);
                    s += t[q] * w;
                }
                out[k + r * m] = s;
            }
        }
    }
    // generic radices above 64 can't happen: factors are 2, 3, 4 and odd primes of the rate
    bool ok() const {
        for (int i = 0; i < nf; ++i)
            if (fac[i] > 64)
                return false;
        return true;
    }

    // numpy.fft.rfft of float32 x (n), as complex64: bins n/2 + 1
    void rfft(const float *x, cd *spec) {
        for (int j = 0; j < n; ++j)
            a[j] = cd((double)x[j], 0.0);
        rec(a, b, n, 1, fac, false);
        for (int k = 0; k <= n / 2; ++k)
            spec[k] = cd((double)(float)b[k].real(), (double)(float)b[k].imag());
    }
    // numpy.fft.irfft(spec, n) (double)
    void irfft(const cd *spec, double *y) {
        int bins = n / 2 + 1;
        for (int k = 0; k < bins; ++k)
            a[k] = spec[k];
        a[0] = cd(spec[0].real(), 0.0);
        if (n % 2 == 0)
            a[n / 2] = cd(spec[n / 2].real(), 0.0);
        for (int k = bins; k < n; ++k)
            a[k] = std::conj(a[n - k]);
        rec(a, b, n, 1, fac, true);
        for (int j = 0; j < n; ++j)
            y[j] = b[j].real() / (double)n;
    }
};

// ------------------------------------------------------------------ the formant stage
// pitch._Stft + pitch._Stage + pitch._envelope_shift: the voice's envelope moved by a factor

struct Stage {
    int n = 0, hop = 0, bins = 0, lifter = 0, xf = 1;
    Fft fft;
    float *win = nullptr, *owin = nullptr;
    double *cosn = nullptr;            // cos(2 pi j / n)
    float *buf = nullptr;  int buf_n = 0;     // input not yet in a whole frame
    float *acc = nullptr;              // n: overlap-add still being summed
    float *out = nullptr;  int out_n = 0;     // finished, not handed back
    float *frame = nullptr, *z = nullptr;
    cd *spec = nullptr;
    double *mag = nullptr, *cep = nullptr, *env = nullptr, *dy = nullptr;
    int wait = 0;
    double g = 0.0;
    bool on = false;

    bool make(int size, int xfade, int lift) {
        n = imax(64, size - size % 4);
        hop = n / 4;
        bins = n / 2 + 1;
        lifter = lift;
        xf = imax(1, xfade);
        if (!fft.make(n) || !fft.ok())
            return false;
        win = take<float>(n), owin = take<float>(n), cosn = take<double>(n);
        buf = take<float>((size_t)n + MAXB), acc = take<float>((size_t)n + MAXB + n);
        out = take<float>((size_t)hop + MAXB + n), frame = take<float>(n);
        z = take<float>((size_t)MAXB + n);
        spec = take<cd>(bins), mag = take<double>(bins), cep = take<double>(lift);
        env = take<double>(bins), dy = take<double>(n);
        if (!win || !owin || !cosn || !buf || !acc || !out || !frame || !z || !spec || !mag ||
                !cep || !env || !dy)
            return false;
        float sum = 0.0f;
        // np.sum(win ** 2) in float32 (pairwise): summed here in double, then rounded
        double sumd = 0.0;
        for (int j = 0; j < n; ++j) {
            win[j] = f32(0.5 - 0.5 * cos(2.0 * PI * (double)j / (double)n));
            float w2 = win[j] * win[j];
            sumd += (double)w2;
        }
        sum = (float)sumd;
        float norm = f32((double)hop / (double)sum);
        for (int j = 0; j < n; ++j) {
            owin[j] = win[j] * norm;
            cosn[j] = cos(2.0 * PI * (double)j / (double)n);
        }
        reset();
        return true;
    }
    void reset() {
        buf_n = n - hop;
        memset(buf, 0, sizeof(float) * (size_t)buf_n);
        memset(acc, 0, sizeof(float) * (size_t)n);
        out_n = hop;
        memset(out, 0, sizeof(float) * (size_t)hop);
        wait = n;
        g = 0.0;
        on = true;
    }
    void free_all() {
        fft.free_all();
        ::free(win), ::free(owin), ::free(cosn), ::free(buf), ::free(acc), ::free(out);
        ::free(frame), ::free(z), ::free(spec), ::free(mag), ::free(cep), ::free(env), ::free(dy);
    }

    // _envelope_shift on one frame's spectrum, by `factor` (its formants moved)
    void shift(double factor) {
        for (int k = 0; k < bins; ++k) {
            float re = (float)spec[k].real(), im = (float)spec[k].imag();
            float a = hypotf(re, im);
            mag[k] = (double)logf(a + 1e-7f);
        }
        // the first `lifter` cepstrum coefficients: (w_k / n) cos(2 pi k j / n) summed
        for (int j = 0; j < lifter; ++j) {
            double s = 0.0;
            for (int k = 0; k < bins; ++k) {
                double wk = (k == 0 || k == bins - 1) ? 1.0 : 2.0;
                s += mag[k] * (wk * cosn[(i64)k * j % n] / (double)n);
            }
            cep[j] = s;
        }
        for (int k = 0; k < bins; ++k) {
            double s = 0.0;
            for (int j = 0; j < lifter; ++j)
                s += cep[j] * ((j == 0 ? 1.0 : 2.0) * cosn[(i64)k * j % n]);
            env[k] = s;
        }
        for (int k = 0; k < bins; ++k) {
            double kk = (double)k / factor;
            i64 i0 = (i64)kk;
            if (i0 > bins - 1)
                i0 = bins - 1;
            i64 i1 = i0 + 1 > bins - 1 ? bins - 1 : i0 + 1;
            double fr = dmin(kk - (double)i0, 1.0);
            double d = env[i0] * (1.0 - fr) + env[i1] * fr - env[k];
            d = d < -3.5 ? -3.5 : d > 3.5 ? 3.5 : d;
            spec[k] *= exp(d);
        }
    }

    // _Stft.run: x (len n) through frames shifted by `factor` (identity: |log2| <= 1e-3)
    void stft(const float *x, int len, double factor, float *y) {
        memcpy(buf + buf_n, x, sizeof(float) * (size_t)len);
        int total = buf_n + len;
        int frames = total >= n ? (total - n) / hop + 1 : 0;
        memset(acc + n, 0, sizeof(float) * (size_t)hop * frames);   // the overlap-add's new end
        // done = [self.out] + acc[:hop * frames]
        for (int f = 0; f < frames; ++f) {
            const float *src = buf + (size_t)f * hop;
            for (int j = 0; j < n; ++j)
                frame[j] = src[j] * win[j];
            fft.rfft(frame, spec);
            if (fabs(log2(factor)) > 1e-3)
                shift(factor);
            fft.irfft(spec, dy);
            float *a = acc + (size_t)f * hop;
            for (int j = 0; j < n; ++j)
                a[j] += f32(dy[j]) * owin[j];
        }
        // finished output: out (out_n) then acc[:hop * frames]
        int done = out_n + hop * frames;
        memcpy(out + out_n, acc, sizeof(float) * (size_t)hop * frames);
        // acc keeps its last n samples
        memmove(acc, acc + (size_t)hop * frames, sizeof(float) * (size_t)n);
        memmove(buf, buf + (size_t)hop * frames, sizeof(float) * (size_t)(total - hop * frames));
        buf_n = total - hop * frames;
        memcpy(y, out, sizeof(float) * (size_t)len);
        out_n = done - len;
        memmove(out, out + len, sizeof(float) * (size_t)out_n);
    }

    // _Stage.run (want: True): in place over x
    void run(float *x, int len, double factor) {
        stft(x, len, factor, z);
        if (g == 1.0 && wait <= 0) {
            memcpy(x, z, sizeof(float) * (size_t)len);
            return;
        }
        int w0 = wait;
        wait = imax(0, wait - len);
        double step = 1.0 / (double)xf;
        float e = 0.0f;
        for (int i = 0; i < len; ++i) {
            int k = imax(i + 1 - w0, 0);
            double v = g + step * (double)k;
            e = f32(v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v);
            x[i] = x[i] + (z[i] - x[i]) * e;
        }
        if (len)
            g = (double)e;
    }
};

// ------------------------------------------------------------------ the effects

struct Rng {
    uint64_t s[2];
    bool has = false;
    double spare = 0.0;
    void seed(uint64_t v) {
        s[0] = v ^ 0x9E3779B97F4A7C15ull;
        s[1] = (v << 17) ^ 0xD1B54A32D192ED03ull;
        if (!s[0] && !s[1])
            s[0] = 1;
        has = false;
    }
    uint64_t next() {
        uint64_t a = s[0], b = s[1], r = a + b;
        b ^= a;
        s[0] = ((a << 55) | (a >> 9)) ^ b ^ (b << 14);
        s[1] = (b << 36) | (b >> 28);
        return r;
    }
    double uniform() { return ((double)(next() >> 11) + 0.5) * (1.0 / 9007199254740992.0); }
    double normal() {
        if (has) {
            has = false;
            return spare;
        }
        double u = uniform(), v = uniform();
        double r = sqrt(-2.0 * log(u));
        spare = r * sin(2.0 * PI * v);
        has = true;
        return r * cos(2.0 * PI * v);
    }
};

struct Effect {
    int kind = -1, rate = 0;
    bool light = false;
    virtual ~Effect() {}
    virtual void reset(const double *p) = 0;
    virtual void run(const double *p, bool light_on, float *x, int n) = 0;   // in place
    virtual double latency(const double *) const { return 0.0; }
    bool made = false;
};

// scratch shared by one effect's block (each effect owns its own: no sharing between threads)
struct Scratch {
    float a[MAXB], b[MAXB], c[MAXB];
};

// --- Compressor
struct Comp : Effect {
    double g = 1.0, boost = 1.0;
    float y[MAXB];
    void reset(const double *p) override {
        g = 1.0;
        boost = pow(10.0, p[2] / 20.0);
    }
    void run(const double *p, bool, float *x, int n) override {
        double b = pow(10.0, p[2] / 20.0);
        if (!n) {
            boost = b;
            return;
        }
        ob_compressor(x, y, n, &g, imax(1, (int)(rate * 0.001)), rate, p[0], p[1], 6.0,
                      p[3] / 1000.0, p[4] / 1000.0, f32(boost), f32(b));
        memcpy(x, y, sizeof(float) * (size_t)n);
        boost = b;
    }
};

// --- Tone
struct Tone : Effect {
    Filt f;
    Scratch s;
    void reset(const double *) override { f = Filt(); }
    void run(const double *p, bool, float *x, int n) override {
        double b = p[0], m = p[1], pr = p[2], t = p[3];
        bool any = b != 0.0 || m != 0.0 || pr != 0.0 || t != 0.0;
        if (!any && f.s.idle())
            return;
        double key[4] = {b, m, pr, t};
        if (filt_new(f, key, 4)) {
            f.none = !any;
            if (any) {
                double rows[4][6];
                matched(EQ_LOWSHELF, 160, rate, b, 0.707, rows[0]);   // (parts._biquad: q 0.707)
                matched(EQ_PEAK, 1000, rate, m, 1.0, rows[1]);
                matched(EQ_PEAK, 2500, rate, pr, 1.0, rows[2]);
                matched(EQ_HIGHSHELF, 6000, rate, t, 0.707, rows[3]);
                sos_from(f.sos, rows, 4);
            }
        }
        filt_run(f, x, x, n, s.a);
    }
    // (matched's argument order: kind, f0, gain, rate, q)
    static void matched(int kind, double f0, int rate, double gain, double q, double row[6]) {
        vfx::matched(kind, f0, gain, (double)rate, q, row);
    }
};

// --- Radio
struct Radio : Effect {
    Filt bp, bpn, bpc;
    Rng rng;
    bool talking = false;
    double quiet = 0.0;
    float *pend = nullptr;
    int pend_n = 0, pend_at = 0, pend_cap = 0;
    bool has_g = false;
    double g = 1.0;
    Scratch s;
    float hiss[MAXB], add[MAXB], gl[MAXB];
    bool alloc() {
        pend_cap = (int)(rate * 0.18) + 1;
        pend = take<float>((size_t)pend_cap);
        return pend != nullptr;
    }
    ~Radio() override { ::free(pend); }
    void reset(const double *) override {
        bp = bpn = bpc = Filt();
        talking = false;
        quiet = 0.0;
        pend_n = pend_at = 0;
        has_g = false;
        rng.seed((uint64_t)(uintptr_t)this ^ (uint64_t)rate * 0x2545F4914F6CDD1Dull);
    }
    void burst(double secs, double level, bool click) {
        int n = imin((int)(rate * secs), pend_cap);
        for (int i = 0; i < n; ++i) {
            double t = (double)i / rate;
            double env = exp(-t / (secs * (click ? 0.15 : 0.35)));
            env *= dmin(t / 0.003, 1.0);
            double z = rng.normal() * env * level;
            if (click)
                z += sin(2.0 * PI * 1200.0 * t) * env * level * 1.5;
            pend[i] = f32(z);
        }
        pend_n = n;
        pend_at = 0;
    }
    void design(Filt &f, double lo, double hi) {
        double key[2] = {lo, hi};
        if (filt_new(f, key, 2))
            f.none = !butter_sos(f.sos, 2, BT_BAND, lo, hi, rate);
    }
    void run(const double *p, bool, float *x, int n) override {
        double lo = p[0], hi = dmin(dmax(p[1], lo * 1.5), rate * 0.45);
        // squelch first reads the dry voice
        bool sq = p[4] >= 0.5;
        if (sq) {
            double ss = 0.0;
            for (int i = 0; i < n; ++i)
                ss += (double)(x[i] * x[i]);
            double level = 20.0 * log10(sqrt(n ? ss / n : 0.0) + 1e-9);
            if (level > -42) {
                if (!talking) {
                    talking = true;
                    burst(0.03, 0.3, true);
                }
                quiet = 0.0;
            } else if (talking) {
                quiet += (double)n / rate;
                if (quiet > 0.3) {
                    talking = false;
                    burst(0.18, 0.3, false);
                }
            }
            for (int i = 0; i < n; ++i)
                add[i] = pend_at < pend_n ? pend[pend_at++] : 0.0f;
        }
        design(bp, lo, hi);
        filt_run(bp, x, x, n, s.a);
        double gn = pow(10.0, p[2] / 20.0);
        double g0 = has_g ? g : gn;
        has_g = true, g = gn;
        if (g0 == gn) {
            float gf = f32(gn), d = sqrtf(gf < 4.0f ? gf : 4.0f);
            for (int i = 0; i < n; ++i)
                x[i] = tanhf(x[i] * gf) / d;
        } else {
            glide(g0, gn, n, gl);
            for (int i = 0; i < n; ++i)
                x[i] = tanhf(x[i] * gl[i]) / sqrtf(gl[i] < 4.0f ? gl[i] : 4.0f);
        }
        if (p[3] > 0) {
            float lvl = f32(p[3] * 3);
            for (int i = 0; i < n; ++i)
                hiss[i] = f32(rng.normal()) * lvl;
            design(bpn, lo, hi);
            filt_run(bpn, hiss, hiss, n, s.a);
            for (int i = 0; i < n; ++i)
                x[i] += hiss[i];
        }
        if (sq) {
            design(bpc, lo, hi);
            filt_run(bpc, add, add, n, s.a);
            for (int i = 0; i < n; ++i)
                x[i] = x[i] + tanhf(add[i]);
        }
    }
};

// parts._Oversampled's lowpass: a Kaiser-windowed sinc, TAPS long
constexpr int OS_TAPS = 48, OS_FACTOR = 4;

double bessel_i0(double x) {
    double s = 1.0, t = 1.0, q = x * x / 4.0;
    for (int k = 1; k < 500; ++k) {
        t *= q / ((double)k * (double)k);
        s += t;
        if (t < s * 1e-17)
            break;
    }
    return s;
}

void os_taps(float *h) {
    double v[OS_TAPS], sum = 0.0, cut = 0.45 / OS_FACTOR, beta = 8.0;
    double alpha = (OS_TAPS - 1) / 2.0, i0b = bessel_i0(beta);
    for (int i = 0; i < OS_TAPS; ++i) {
        double m = (double)i - (OS_TAPS - 1) / 2.0;
        double xx = 2 * cut * m;
        double sinc = xx == 0.0 ? 1.0 : sin(PI * xx) / (PI * xx);
        double r = ((double)i - alpha) / alpha;
        double kw = bessel_i0(beta * sqrt(dmax(0.0, 1.0 - r * r))) / i0b;
        v[i] = 2 * cut * sinc * kw;
        sum += v[i];
    }
    for (int i = 0; i < OS_TAPS; ++i)
        h[i] = f32(v[i] / sum);
}

// --- Distortion
struct Dist : Effect {
    Filt lp;
    float h[OS_TAPS], up[OS_TAPS - 1], down[OS_TAPS - 1];
    double g = 1.0, level = 0.5, floor_ = 0.0, held = 0.0, gate = 1.0;
    Scratch s;
    float y[MAXB], gl[MAXB];
    void reset(const double *p) override {
        lp = Filt();
        os_taps(h);
        memset(up, 0, sizeof up);
        memset(down, 0, sizeof down);
        g = pow(10.0, p[0] / 20.0), level = p[2];
        floor_ = held = 0.0;
        gate = 1.0;
    }
    double latency(const double *) const override {
        return (OS_TAPS - 1) / (double)OS_FACTOR / rate;
    }
    void run(const double *p, bool, float *x, int n) override {
        double gn = pow(10.0, p[0] / 20.0), ln = p[2];
        double g0 = g, l0 = level;
        g = gn, level = ln;
        if (!n)
            return;
        // the talk gate (1 while it's off)
        double want = 1.0;
        if (p[3] != 0.0) {
            double ss = 0.0;
            for (int i = 0; i < n; ++i)
                ss += (double)(x[i] * x[i]);
            double lv = 10.0 * log10(ss / n + 1e-12);
            floor_ = dmin(lv, floor_ + 3.0 * n / rate);
            if (lv > dmax(floor_ + 12.0, -70.0))
                held = 0.12;
            else
                held -= (double)n / rate;
            want = held > 0 ? 1.0 : 0.0;
        }
        double ga = gate;
        if (want >= ga)
            gate = want;
        else
            gate = dmax(want, ga - (double)n / rate / 0.06);
        ob_shaper(h, OS_TAPS, OS_FACTOR, up, down, x, y, n, 0, g0, gn, l0, ln);
        double tone = p[1];
        double key[1] = {tone};
        if (filt_new(lp, key, 1))
            lp.none = !butter_sos(lp.sos, 1, BT_LOW, dmin(tone, rate * 0.45), 0, rate);
        filt_run(lp, y, y, n, s.a);
        if (ga == gate) {
            float gf = f32(gate);
            for (int i = 0; i < n; ++i)
                x[i] = y[i] * gf;
        } else {
            glide(ga, gate, n, gl);
            for (int i = 0; i < n; ++i)
                x[i] = y[i] * gl[i];
        }
    }
};

// --- Echo: parts._Line (a ring: `at` its oldest sample) and the tone lowpass
struct Echo : Effect {
    float *line = nullptr, *line2 = nullptr;
    int cap = 0, d = 0;
    i64 at = 0;
    Filt lp;
    Scratch s;
    float del[MAXB], y[MAXB];
    bool alloc() {
        cap = (int)(rate * 1.0) + 2;
        line = take<float>((size_t)cap), line2 = take<float>((size_t)cap);
        return line && line2;
    }
    ~Echo() override { ::free(line), ::free(line2); }
    int len_of(const double *p) const { return imax(1, (int)(rate * p[0] / 1000.0)); }
    void reset(const double *p) override {
        d = len_of(p);
        memset(line, 0, sizeof(float) * (size_t)cap);
        at = 0;
        lp = Filt();
    }
    // the oldest c samples into out (c <= d)
    static void line_take(const float *ln, int dd, i64 a, int c, float *out) {
        int k = imin(c, dd - (int)a);
        memcpy(out, ln + a, sizeof(float) * (size_t)k);
        if (c > k)
            memcpy(out + k, ln, sizeof(float) * (size_t)(c - k));
    }
    void run(const double *p, bool, float *x, int n) override {
        int nd = len_of(p);
        bool moved = false;
        int od = d;
        i64 oat = at;
        if (nd != d) {   // resized: the newest min(d, nd) samples kept, at 0
            memcpy(line2, line, sizeof(float) * (size_t)d);   // the old line, as it was
            int k = imin(nd, d);
            // oldest first: roll by -at
            for (int i = 0; i < k; ++i)
                line[nd - k + i] = line2[(at + (d - k) + i) % d];
            for (int i = 0; i < nd - k; ++i)
                line[i] = 0.0f;
            d = nd;
            at = 0;
            moved = true;
        }
        float fb = f32(p[1]), mix = f32(p[2]);
        double tone = p[3];
        bool dark = tone < 12000 || !lp.s.idle();
        for (int i = 0; i < n;) {
            int c = imin(d, n - i);
            line_take(line, d, at, c, del);
            if (moved) {   // take_after: from the old line's take, crossfaded
                int k = imin(c, od);
                line_take(line2, od, oat, k, y);
                for (int j = 0; j < k; ++j)
                    del[j] += (y[j] - del[j]) * f32((double)j * (-1.0 / (double)k) + 1.0);
                moved = false;
            }
            if (dark) {
                double key[1] = {tone};
                if (filt_new(lp, key, 1)) {
                    lp.none = !(tone < 12000);
                    if (!lp.none)
                        lp.none = !butter_sos(lp.sos, 1, BT_LOW, dmin(tone, rate * 0.45), 0, rate);
                }
                filt_run(lp, del, del, c, s.a);
            }
            for (int j = 0; j < c; ++j) {
                float in = x[i + j];
                x[i + j] = in + mix * del[j];
                del[j] = in + fb * del[j];
            }
            // put: replace the oldest c with the newest
            int k = imin(c, d - (int)at);
            memcpy(line + at, del, sizeof(float) * (size_t)k);
            if (c > k)
                memcpy(line, del + k, sizeof(float) * (size_t)(c - k));
            at = (at + c) % d;
            i += c;
        }
    }
};

// --- Reverb (obdsp's, with the high-pass Python designs for it)
struct Reverb : Effect {
    void *st = nullptr;
    i64 bytes = 0;
    double hp[5];
    float y[MAXB];
    bool alloc() {
        bytes = ob_reverb_bytes(rate);
        if (bytes <= 0)
            return false;
        st = take<double>((size_t)(bytes / 8 + 1));
        Sos s;
        if (!butter_sos(s, 2, BT_HIGH, 150, 0, rate) || s.n != 1)
            return false;
        memcpy(hp, s.c[0], sizeof hp);
        return st != nullptr;
    }
    ~Reverb() override { ::free(st); }
    void reset(const double *p) override {
        ob_reverb_init(st, bytes, rate, (int)(p[3] / 1000.0 * rate), hp);
        light = false;
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        if (light && !light_on)   // the lines that sat out start from silence
            ob_reverb_clear(st, bytes, 4, 2);
        light = light_on;
        if (!n)
            return;
        double g = 0.7 + 0.28 * p[0], a = exp(-2.0 * PI * p[1] / rate);
        ob_reverb_run(st, bytes, x, y, n, g, a, (int)(p[3] / 1000.0 * rate), (float)p[2],
                      light ? 4 : 8, light ? 2 : 4);
        memcpy(x, y, sizeof(float) * (size_t)n);
    }
};

// --- Chorus
struct Chorus : Effect {
    float *hist = nullptr, *buf = nullptr;
    int h = 0;
    double phase = 0.0, depth = 0.0;
    bool has_depth = false;
    double depths[MAXB];
    float y[MAXB];
    bool alloc() {
        h = (int)(rate * 20.0 / 1000.0) + 2;
        hist = take<float>((size_t)h);
        buf = take<float>((size_t)h + MAXB);
        return hist && buf;
    }
    ~Chorus() override { ::free(hist), ::free(buf); }
    void reset(const double *) override {
        memset(hist, 0, sizeof(float) * (size_t)h);
        phase = 0.0;
        has_depth = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        int voices = (int)pyround(p[3]);
        double dn = dmin(p[1], 20.0 - 1.5) * rate / 1000.0;
        double d0 = has_depth ? depth : dn;
        has_depth = true, depth = dn;
        bool gl = d0 != dn;
        if (gl) {
            double step = (dn - d0) / (double)n;
            for (int i = 0; i < n; ++i)
                depths[i] = (double)(i + 1) * step + d0;
            depths[n - 1] = dn;
        }
        double w = 2.0 * PI * p[0] / rate;
        if (voices == 2) {
            ob_chorus(hist, h, x, y, n, &phase, w, gl ? 0.0 : dn, gl ? depths : nullptr,
                      1.0 * rate / 1000.0, f32(p[2]));
            memcpy(x, y, sizeof(float) * (size_t)n);
            return;
        }
        memcpy(buf, hist, sizeof(float) * (size_t)h);
        memcpy(buf + h, x, sizeof(float) * (size_t)n);
        float mix = f32(p[2]);
        float scale = mix * f32(1.0 / voices);
        for (int i = 0; i < n; ++i) {
            double ph = phase + w * (double)(i + 1);
            double base = (double)(h - 1) + (double)i - 1.0 * rate / 1000.0;
            double dd = gl ? depths[i] : dn;
            double wet = 0.0;
            for (int v = 0; v < voices; ++v) {
                double off = (double)v * (2.0 * PI / voices);
                double pos = base - dd * (1.0 + sin(ph + off)) * 0.5;
                i64 k = (i64)pos;
                double f = pos - (double)k;
                wet += (double)buf[k] * (1 - f) + (double)buf[k + 1] * f;
            }
            y[i] = x[i] * (1.0f - mix) + f32(wet) * scale;
        }
        double last = phase + w * (double)n;
        phase = fmod(last, 2.0 * PI);
        if (phase < 0)
            phase += 2.0 * PI;
        memcpy(hist, buf + n, sizeof(float) * (size_t)h);
        memcpy(x, y, sizeof(float) * (size_t)n);
    }
};

// --- Parametric equalizer
struct VEq : Effect {
    Filt f;
    Scratch s;
    void reset(const double *) override { f = Filt(); }
    void run(const double *p, bool, float *x, int n) override {
        bool gains = p[1] != 0.0 || p[4] != 0.0 || p[7] != 0.0;
        if (!gains && f.s.idle())
            return;
        if (filt_new(f, p, 9)) {
            f.none = !gains;
            if (gains) {
                double rows[3][6];
                for (int i = 0; i < 3; ++i)
                    matched(EQ_PEAK, dmin(p[3 * i], rate * 0.45), p[3 * i + 1], rate, p[3 * i + 2],
                            rows[i]);
                sos_from(f.sos, rows, 3);
            }
        }
        filt_run(f, x, x, n, s.a);
    }
};

// --- Voice blend & output: the dry voice lined up with the effects before it, blended
struct VOut : Effect {
    float *line = nullptr;
    int cap = 0, d = 0;
    i64 at = 0;
    double mix = 1.0, gain = 1.0;
    float al[MAXB], am[MAXB], vo[MAXB];
    bool alloc() {
        cap = (int)(rate * 2.0) + 2;
        line = take<float>((size_t)cap);
        return line != nullptr;
    }
    ~VOut() override { ::free(line); }
    void reset(const double *p) override {
        d = 0;
        at = 0;
        mix = p[0];
        gain = pow(10.0, p[1] / 20.0);
    }
    void run(const double *, bool, float *, int) override {}
    void finish(const double *p, const float *dry, float *wet, int n, double lat) {
        int delay = imax(0, (int)pyround(lat * rate));
        if (delay > cap)
            delay = cap;
        const float *dr = dry;
        if (delay) {
            if (d != delay) {
                d = delay;
                at = 0;
                memset(line, 0, sizeof(float) * (size_t)d);
            }
            for (int a = 0; a < n; a += d) {
                int c = imin(d, n - a);
                Echo::line_take(line, d, at, c, al + a);
                int k = imin(c, d - (int)at);
                memcpy(line + at, dry + a, sizeof(float) * (size_t)k);
                if (c > k)
                    memcpy(line, dry + a + k, sizeof(float) * (size_t)(c - k));
                at = (at + c) % d;
            }
            dr = al;
        } else {
            d = 0;
        }
        double m = p[0], g = pow(10.0, p[1] / 20.0);
        bool gm = mix != m, gg = gain != g;
        if (gm)
            glide(mix, m, n, am);
        if (gg)
            glide(gain, g, n, vo);
        float mf = f32(m), gf = f32(g);
        for (int i = 0; i < n; ++i) {
            float amt = gm ? am[i] : mf, vol = gg ? vo[i] : gf;
            wet[i] = (dr[i] + (wet[i] - dr[i]) * amt) * vol;
        }
        mix = m, gain = g;
    }
};

// --- Pitch (WSOLA + cubic resample, formants, Autotune, Mix, Blur)
constexpr int P_ST = 0, P_NAT = 1, P_SIZE = 2, P_TUNE = 3, P_MIX = 4, P_GAP = 5, P_BLUR = 6,
              P_UNDER = 7;
const int KEY_NOTES[7] = {0, 2, 3, 5, 7, 8, 10};

struct Pitch : Effect {
    int seq = 0, seek = 0, ovl = 0, xf = 1, lifter = 8, fsize = 0;
    float *fade_in = nullptr, *fade_out = nullptr;
    float *hist = nullptr;  int hist_n = 0;
    float *dhist = nullptr; int dhist_n = 0;
    float *inb = nullptr;   int inb_n = 0, inb_cap = 0;
    float *mid = nullptr;
    float *str = nullptr;   int str_n = 0, str_cap = 0;
    float *made = nullptr;  int made_cap = 0;
    float *dbuf = nullptr, *aa_scr = nullptr;
    double *work = nullptr;
    i64 work_len = 0;
    double skip = 0.0, rs_phase = 0.0;
    i64 pads = 0, slows = 0;
    bool running = false, blend = false;
    double wet_g = 0.0, ratio = 1.0, mixv = 1.0, formant = 1.0;
    bool has_held = false, has_mix_g = false;
    int held = 0;
    double mix_g = 1.0;
    Filt aa;
    // the formant stages (made when first wanted, then kept)
    Stage fst, dst;
    bool fst_on = false, dst_on = false, fst_ok = false, dst_ok = false;
    // Blur
    void *verb = nullptr;
    i64 verb_bytes = 0;
    double verb_hp[5];
    bool verb_on = false;
    Filt verb_eq;
    // Autotune
    int t_dec = 1, t_tmin = 2, t_tmax = 2, t_window = 0;
    double t_sr = 0.0;
    double *t_work = nullptr;
    float *recent = nullptr;
    double tune_st = 0.0;
    bool has_note = false;
    double tune_note = 0.0;
    Scratch s;
    float wet[MAXB], dry[MAXB], room[MAXB], env[MAXB], gm[MAXB];

    bool alloc() {
        seq = (int)(rate * 30.0 / 1000), seek = (int)(rate * 10.0 / 1000), ovl = (int)(rate * 7.0 / 1000);
        xf = imax(1, (int)(rate * 10.0 / 1000));
        lifter = imax(8, (int)(rate * 0.0011));
        fsize = imax(64, (int)(rate * 0.02) / 4 * 4);
        hist_n = (int)(rate * 0.35);
        dhist_n = (int)(rate * 0.15);
        inb_cap = hist_n + MAXB + 4 * (seq + seek) + 16;
        // stretched: the head start (at most ~need * 4.3) + a block's worth at the
        // fastest read, + room for what one block's stretch adds
        str_cap = 8 * (seq + seek) + 6 * (hist_n + MAXB) + 64;
        made_cap = 6 * (hist_n + MAXB) + 4 * seq + 64;
        fade_in = take<float>(ovl), fade_out = take<float>(ovl);
        hist = take<float>(hist_n), dhist = take<float>(dhist_n);
        inb = take<float>(inb_cap), mid = take<float>(ovl), str = take<float>(str_cap);
        made = take<float>(made_cap);
        aa_scr = take<float>(made_cap);
        dbuf = take<float>((size_t)dhist_n + MAXB);
        work_len = (i64)(seek + 2 * ovl) + seek + 1;
        work = take<double>((size_t)work_len);
        t_dec = imax(1, rate / 12000);
        t_sr = (double)rate / t_dec;
        t_tmin = imax(2, (int)(t_sr / 1000.0));
        t_tmax = (int)(t_sr / 65.0) + 1;
        t_window = 2 * t_tmax * t_dec;
        t_work = take<double>((size_t)3 * (t_window / t_dec + 1));
        recent = take<float>((size_t)hist_n + MAXB);
        verb_bytes = ob_reverb_bytes(rate);
        verb = verb_bytes > 0 ? take<double>((size_t)(verb_bytes / 8 + 1)) : nullptr;
        Sos hp;
        if (!butter_sos(hp, 2, BT_HIGH, 150, 0, rate) || hp.n != 1)
            return false;
        memcpy(verb_hp, hp.c[0], sizeof verb_hp);
        if (!fade_in || !fade_out || !hist || !dhist || !inb || !mid || !str || !made || !dbuf ||
                !aa_scr || !work || !t_work || !recent || !verb)
            return false;
        for (int i = 0; i < ovl; ++i) {
            fade_in[i] = f32((double)i * (1.0 / ovl));
            fade_out[i] = 1.0f - fade_in[i];
        }
        fst_ok = fst.make(fsize, xf, lifter);
        dst_ok = dst.make(fsize, xf, lifter);
        return fst_ok && dst_ok;
    }
    ~Pitch() override {
        ::free(fade_in), ::free(fade_out), ::free(hist), ::free(dhist), ::free(inb), ::free(mid);
        ::free(str), ::free(made), ::free(aa_scr), ::free(dbuf), ::free(work), ::free(t_work), ::free(recent);
        ::free(verb);
        fst.free_all();
        dst.free_all();
    }
    void reset(const double *p) override {
        memset(hist, 0, sizeof(float) * (size_t)hist_n);
        memset(dhist, 0, sizeof(float) * (size_t)dhist_n);
        running = blend = false;
        wet_g = 0.0, ratio = 1.0, mixv = 1.0, formant = 1.0;
        has_held = has_mix_g = false;
        aa = Filt();
        aa.s.fresh = false;   // first switched on mid-voice: fade in from unfiltered
        fst_on = dst_on = verb_on = false;
        verb_eq = Filt();
        tune_st = 0.0;
        has_note = false;
        reset_stretch(1.0, p);
    }

    int need(double tempo) const {
        return imax(seek + seq, (int)((double)(seq - ovl) * tempo) + 2);
    }
    void reset_stretch(double r, const double *p) {
        inb_n = 0;
        memset(mid, 0, sizeof(float) * (size_t)ovl);
        skip = 0.0;
        double head = (double)need(1.0 / r) * r * (p[P_TUNE] > 0 ? 1.08 : 1.0);
        str_n = imin((int)head + 5, str_cap);
        memset(str, 0, sizeof(float) * (size_t)str_n);
        rs_phase = 0.0;
        pads = slows = 0;
    }
    // _stretch: consume inb into made (returns how many)
    int stretch(double tempo) {
        int body = seq - ovl, nd = need(tempo), m = 0;
        int start = 0;
        while (inb_n - start >= nd && m + seq <= made_cap) {
            const float *cand = inb + start;
            int k = ob_splice(cand, 1, mid, ovl, seek, work, work_len);
            if (k < 0)
                k = 0;
            const float *sq = cand + k;
            for (int i = 0; i < ovl; ++i)
                made[m + i] = mid[i] * fade_out[i] + sq[i] * fade_in[i];
            m += ovl;
            memcpy(made + m, sq + ovl, sizeof(float) * (size_t)(body - ovl));
            m += body - ovl;
            memcpy(mid, sq + body, sizeof(float) * (size_t)ovl);
            double adv = (double)body * tempo + skip;
            int i = (int)adv;
            skip = adv - (double)i;
            start += i;
        }
        if (start) {
            inb_n -= start;
            memmove(inb, inb + start, sizeof(float) * (size_t)inb_n);
        }
        return m;
    }
    void str_append(const float *v, int m) {
        if (str_n + m > str_cap) {   // (can't happen at real sizes: the oldest go)
            int drop = str_n + m - str_cap;
            if (drop > str_n)
                drop = str_n;
            memmove(str, str + drop, sizeof(float) * (size_t)(str_n - drop));
            str_n -= drop;
            if (m > str_cap)
                v += m - str_cap, m = str_cap;
        }
        memcpy(str + str_n, v, sizeof(float) * (size_t)m);
        str_n += m;
    }
    void add_stretched(int m, double r) {
        bool up = r > 1.02;
        if (up || !aa.s.idle()) {
            double cut = 0.45 * rate / r;
            double key[2] = {up ? 1.0 : 0.0, up ? pyround(cut) : 0.0};
            if (filt_new(aa, key, 2)) {
                aa.none = !up;
                if (up)
                    aa.none = !butter_sos(aa.sos, 4, BT_LOW, cut, 0, rate);
            }
            filt_run(aa, made, made, m, aa_scr);
        }
        str_append(made, m);
    }
    void remember(const float *x, int n) {
        if (n >= hist_n) {
            memcpy(hist, x + (n - hist_n), sizeof(float) * (size_t)hist_n);
            return;
        }
        memmove(hist, hist + n, sizeof(float) * (size_t)(hist_n - n));
        memcpy(hist + (hist_n - n), x, sizeof(float) * (size_t)n);
    }
    void prime(double r, const double *p) {
        reset_stretch(r, p);
        memcpy(dhist, hist + (hist_n - dhist_n), sizeof(float) * (size_t)dhist_n);
        int head = str_n;
        int k = need(1.0 / r) + (int)((double)(head + seq) / r);
        int take_n = imin(k, hist_n);
        memcpy(inb, hist + (hist_n - take_n), sizeof(float) * (size_t)take_n);
        inb_n = take_n;
        int m = stretch(1.0 / r);
        if (m)
            add_stretched(m, r);
        int keep = imax(head - (int)((double)inb_n * r), 0);
        if (keep < str_n) {
            memmove(str, str + (str_n - keep), sizeof(float) * (size_t)keep);
            str_n = keep;
        }
    }
    void resample(double r, int n, float *y) {
        double ph = rs_phase;
        i64 nd = (i64)(1 + ph + (double)(n - 1) * r) + 3;
        if (str_n < nd && n > 1) {
            double fit = ((double)str_n - 4.01 - ph) / (double)(n - 1);
            if (fit >= 0.5 * r) {
                r = fit;
                nd = (i64)(1 + ph + (double)(n - 1) * r) + 3;
                ++slows;
            }
        }
        if (str_n < nd) {
            int add = (int)(nd - str_n);
            if (str_n + add > str_cap)
                add = str_cap - str_n;
            memset(str + str_n, 0, sizeof(float) * (size_t)add);
            str_n += add;
            ++pads;
        }
        ob_cubic(str, str_n, 1, 1 + ph, r, 0, n, 1.0f, 0, y);
        double nph = ph + (double)n * r;
        i64 cut = (i64)nph;
        if (cut > str_n)
            cut = str_n;
        memmove(str, str + cut, sizeof(float) * (size_t)(str_n - cut));
        str_n -= (int)cut;
        rs_phase = nph - (double)(i64)nph;
    }
    double snap(double note, bool key) {
        int lo = (int)floor(note) - 2;
        double best = 0.0, bd = 1e300;
        bool any = false;
        for (int k = lo; k < lo + 6; ++k) {
            int m = ((k % 12) + 12) % 12;
            bool in = !key;
            for (int j = 0; !in && j < 7; ++j)
                in = KEY_NOTES[j] == m;
            if (!in)
                continue;
            double dd = fabs((double)k - note);
            if (!any || dd < bd)
                best = k, bd = dd, any = true;
        }
        if (has_note) {
            int hm = (((int)tune_note % 12) + 12) % 12;
            bool hin = !key;
            for (int j = 0; !hin && j < 7; ++j)
                hin = KEY_NOTES[j] == hm;
            if (fabs(note - tune_note) < fabs(note - best) + 0.15 && hin)
                best = tune_note;
        }
        has_note = true;
        tune_note = best;
        return best;
    }
    // (ratio, formant) for this block (before x is remembered)
    void target(const double *p, const float *x, int n, double &r, double &fm) {
        double base = pow(2.0, p[P_ST] / 12.0);
        double tune = p[P_TUNE];
        if (tune > 0) {
            int rn = hist_n + n;
            memcpy(recent, hist, sizeof(float) * (size_t)hist_n);
            memcpy(recent + hist_n, x, sizeof(float) * (size_t)n);
            int lag = need(1.0 / dmax(base, 1e-3)) - t_window / 2;
            int end = imin(rn, imax(t_window, rn - imax(lag, 0)));
            double f0 = ob_yin(recent + (end - t_window), t_window, t_dec, t_tmin, t_tmax, t_sr,
                               t_work);
            if (f0 > 0) {
                double note = 12.0 * log2(f0 * base / 440.0);
                double want = snap(note, tune >= 0.98) - note;
                double tau = 0.005 + 0.15 * (1 - tune);
                double a = tune >= 0.98 ? 1.0 : 1 - exp(-(double)n / (rate * tau));
                tune_st += (want - tune_st) * a;
            }
        } else {
            tune_st = 0.0;
            has_note = false;
        }
        r = base * pow(2.0, tune_st / 12.0);
        double want = pow(base, 1.0 - p[P_NAT]) * pow(2.0, -p[P_SIZE] / 12.0);
        fm = want / r;
    }
    bool wants_formants(const double *p) const {
        double base = pow(2.0, p[P_ST] / 12.0);
        double sh = pow(base, -p[P_NAT]) * pow(2.0, -p[P_SIZE] / 12.0);
        return fabs(log2(sh)) > 1e-3;
    }
    double latency(const double *p) const override {
        if (!(running || fabs(p[P_ST]) >= 0.01 || p[P_SIZE] != 0.0 || p[P_TUNE] > 0))
            return 0.0;
        double r = pow(2.0, p[P_ST] / 12.0);
        double sec = (double)need(1.0 / r) / rate;
        if (fst_on || wants_formants(p))
            sec += (double)fst.n / rate;
        return sec;
    }
    void hold_back(const double *p, const float *d, int n, float *out) {
        memcpy(dbuf, dhist, sizeof(float) * (size_t)dhist_n);
        memcpy(dbuf + dhist_n, d, sizeof(float) * (size_t)n);
        int bl = dhist_n + n;
        memcpy(dhist, dbuf + (bl - dhist_n), sizeof(float) * (size_t)dhist_n);
        double lag = (latency(p) + 0.0073 * log2(1.0 / ratio)) * rate - (dst_on ? dst.n : 0);
        int k = imax(imin((int)pyround((1.0 - p[P_GAP]) * dmax(lag, 0.0)), dhist_n), 0);
        int k0 = has_held ? held : k;
        has_held = true, held = k;
        const float *cur = dbuf + (bl - n - k);
        if (k0 == k) {
            memcpy(out, cur, sizeof(float) * (size_t)n);
            return;
        }
        const float *old = dbuf + (bl - n - k0);
        for (int i = 0; i < n; ++i) {
            float rr = f32((double)(i + 1) * (1.0 / n));
            if (i == n - 1)
                rr = 1.0f;
            out[i] = old[i] + (cur[i] - old[i]) * rr;
        }
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        double mix = p[P_MIX];
        bool on = (fabs(p[P_ST]) >= 0.01 || fabs(p[P_SIZE]) >= 0.01 || p[P_TUNE] > 0) && mix > 0;
        if (!on && !running) {
            remember(x, n);
            return;
        }
        if (on) {
            double r, fm;
            target(p, x, n, r, fm);
            if (!running) {
                running = true;
                prime(r, p);
            }
            ratio = r, mixv = mix, formant = fm;
        }
        double r = ratio;
        mix = mixv;
        remember(x, n);
        if (inb_n + n > inb_cap) {   // (never at real sizes)
            int drop = inb_n + n - inb_cap;
            memmove(inb, inb + drop, sizeof(float) * (size_t)(inb_n - drop));
            inb_n -= drop;
        }
        memcpy(inb + inb_n, x, sizeof(float) * (size_t)n);
        inb_n += n;
        int m = stretch(1.0 / r);
        if (m)
            add_stretched(m, r);
        resample(r, n, wet);
        if (!fst_on && fabs(log2(formant)) > 1e-3 && fst_ok) {
            fst_on = true;
            fst.reset();
        }
        if (fst_on)
            fst.run(wet, n, formant);
        double blur = p[P_BLUR];
        if (!verb_on && blur > 0) {
            verb_on = true;
            ob_reverb_init(verb, verb_bytes, rate, (int)(10.0 / 1000.0 * rate), verb_hp);
            verb_eq = Filt();
        }
        if (verb_on) {
            // Reverb(size 0, tone 9000, mix 1): the room alone, its middle scooped out
            double g = 0.7, a = exp(-2.0 * PI * 9000.0 / rate);
            ob_reverb_run(verb, verb_bytes, wet, room, n, g, a, (int)(10.0 / 1000.0 * rate), 1.0f,
                          8, 4);
            for (int i = 0; i < n; ++i)
                room[i] = (room[i] - 0.4f * wet[i]) * 1.25f;
            double key[1] = {1.0};
            if (filt_new(verb_eq, key, 1)) {
                double row[1][6];
                matched(EQ_PEAK, 500.0, -20.0, rate, 0.7, row[0]);
                sos_from(verb_eq.sos, row, 1);
                verb_eq.none = false;
            }
            filt_run(verb_eq, room, room, n, s.a);
            float bf = f32(blur);
            for (int i = 0; i < n; ++i)
                wet[i] = wet[i] + room[i] * bf;
        }
        (void)light_on;
        if (mix < 1)
            blend = true;
        if (blend) {
            double dd = pow(2.0, -p[P_SIZE] * p[P_UNDER] / 12.0);
            memcpy(dry, x, sizeof(float) * (size_t)n);
            if (!dst_on && mix < 1 && fabs(log2(dd)) > 1e-3 && dst_ok) {
                dst_on = true;
                dst.reset();
            }
            if (dst_on)
                dst.run(dry, n, dd);
            hold_back(p, dry, n, room);
            double m0 = has_mix_g ? mix_g : mix;
            has_mix_g = true, mix_g = mix;
            if (mix < 1 || m0 < 1) {
                if (m0 != mix) {
                    glide(m0, mix, n, gm);
                    for (int i = 0; i < n; ++i)
                        wet[i] = room[i] * (1.0f - gm[i]) + wet[i] * gm[i];
                } else {
                    float mf = f32(mix);
                    for (int i = 0; i < n; ++i)
                        wet[i] = room[i] * (1.0f - mf) + wet[i] * mf;
                }
            }
        }
        double g0 = wet_g, tg = on ? 1.0 : 0.0;
        if (g0 == tg) {
            memcpy(x, wet, sizeof(float) * (size_t)n);
            return;
        }
        double step = (1.0 / xf) * (tg > g0 ? 1 : -1);
        float e = (float)g0;
        for (int i = 0; i < n; ++i) {
            double v = g0 + step * (double)(i + 1);
            e = f32(v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v);
            x[i] = x[i] + (wet[i] - x[i]) * e;
        }
        if (n)
            wet_g = (double)e;
        if (!on && wet_g <= 0.0) {
            running = false;
            fst_on = dst_on = verb_on = false;
            has_held = has_mix_g = false;
            tune_st = 0.0;
        }
    }
};

Effect *make(int kind, int rate) {
    if (rate < MIN_RATE || rate > MAX_RATE)
        return nullptr;
    Effect *e = nullptr;
    bool ok = true;
    switch (kind) {
    case K_COMP: e = new (std::nothrow) Comp(); break;
    case K_TONE: e = new (std::nothrow) Tone(); break;
    case K_RADIO: { auto *r = new (std::nothrow) Radio(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    case K_DIST: e = new (std::nothrow) Dist(); break;
    case K_ECHO: { auto *r = new (std::nothrow) Echo(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    case K_REVERB: { auto *r = new (std::nothrow) Reverb(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    case K_CHORUS: { auto *r = new (std::nothrow) Chorus(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    case K_PITCH: { auto *r = new (std::nothrow) Pitch(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    case K_EQ: e = new (std::nothrow) VEq(); break;
    case K_OUTPUT: { auto *r = new (std::nothrow) VOut(); if (r) { r->rate = rate; ok = r->alloc(); } e = r; break; }
    default: return nullptr;
    }
    if (!e)
        return nullptr;
    if (!ok) {
        delete e;
        return nullptr;
    }
    e->kind = kind;
    e->rate = rate;
    return e;
}

bool good(const double *p, int nv, int kind) {
    if (!p || kind < 0 || kind >= K_N || nv != NPARAMS[kind])
        return false;
    for (int i = 0; i < nv; ++i)
        if (!(p[i] - p[i] == 0.0))
            return false;
    return true;
}

// ------------------------------------------------------------------ a whole chain

struct Spec {
    int count = 0;
    int light = 0;
    int slot[SLOTS];
    double vals[SLOTS][MAXP];
};

struct Chain {
    int rate = 0;
    Effect *fx[SLOTS] = {};
    bool present[SLOTS] = {};
    double last[SLOTS][MAXP] = {};
    Spec box[3];
    std::atomic<int> mid{1};
    int back = 2, front = 0;
    Spec cur;
    bool has = false;
    std::atomic<int> want_reset{0};
    float dry[MAXB], m[MAXB];
};

constexpr int DIRTY = 4;

// (the reader) the newest spec, if one came
void chain_take(Chain &c) {
    if (c.want_reset.exchange(0, std::memory_order_acq_rel)) {
        for (bool &p : c.present)
            p = false;
    }
    int m = c.mid.load(std::memory_order_acquire);
    if (!(m & DIRTY))
        return;
    m = c.mid.exchange(c.front, std::memory_order_acq_rel);
    c.front = m & 3;
    const Spec &s = c.box[c.front];
    bool now[SLOTS] = {};
    for (int i = 0; i < s.count; ++i)
        now[s.slot[i]] = true;
    for (int k = 0; k < SLOTS; ++k)
        if (!now[k])
            c.present[k] = false;   // gone: made fresh if it comes back
    c.cur = s;
    c.has = true;
}

void chain_run(Chain &c, float *x, int n) {
    chain_take(c);
    if (!c.has || !c.cur.count)
        return;
    const Spec &s = c.cur;
    bool blend = SLOT_KIND[s.slot[s.count - 1]] == K_OUTPUT;
    memcpy(c.dry, x, sizeof(float) * (size_t)n);
    double lat = 0.0;
    for (int i = 0; i < s.count; ++i) {
        int k = s.slot[i];
        Effect *e = c.fx[k];
        if (!e)
            continue;
        const double *p = s.vals[i];
        if (!c.present[k]) {
            e->reset(p);
            c.present[k] = true;
        }
        if (e->kind == K_OUTPUT)
            static_cast<VOut *>(e)->finish(p, c.dry, x, n, lat);
        else
            e->run(p, s.light != 0, x, n);
        for (int j = 0; j < n; ++j)   // never let a non-finite value through
            if (!finite_f(x[j]))
                x[j] = 0.0f;
        if (blend)
            lat += dmax(0.0, e->latency(p));
    }
}

}  // namespace vfx

using namespace vfx;

OB_API int ob_vfx_abi() { return vfx::ABI; }

// One effect of kind `kind` (vfx::Kind) at `rate`: its twin of a Python effect. nullptr: no.
OB_API void *ob_vfx_new(int kind, int rate, const double *vals, int nv) {
    if (!good(vals, nv, kind))
        return nullptr;
    Effect *e = make(kind, rate);
    if (e)
        e->reset(vals);
    return e;
}

OB_API void ob_vfx_free(void *h) { delete static_cast<Effect *>(h); }

// One block (mono float32, n frames; y may be x) with these settings (Python's order). 0 ok.
OB_API int ob_vfx_run(void *h, const double *vals, int nv, int light, const float *x, float *y,
                      int n) {
    Effect *e = static_cast<Effect *>(h);
    if (!e || !x || !y || n < 0 || !good(vals, nv, e->kind) || e->kind == K_OUTPUT)
        return -1;
    if (y != x)
        memmove(y, x, sizeof(float) * (size_t)n);
    Denormals den;
    for (int a = 0; a < n; a += MAXB)
        e->run(vals, light != 0, y + a, imin(MAXB, n - a));
    return 0;
}

// Voice blend & output's block: y = its blend of `dry` and `wet` after `latency` seconds.
OB_API int ob_vfx_finish(void *h, const double *vals, int nv, const float *dry, const float *wet,
                         float *y, int n, double latency) {
    Effect *e = static_cast<Effect *>(h);
    if (!e || !dry || !wet || !y || n < 0 || !good(vals, nv, e->kind) || e->kind != K_OUTPUT ||
            !(latency >= 0.0 && latency < 60.0))
        return -1;
    if (y != wet)
        memmove(y, wet, sizeof(float) * (size_t)n);
    Denormals den;
    for (int a = 0; a < n; a += MAXB)
        static_cast<VOut *>(e)->finish(vals, dry + a, y + a, imin(MAXB, n - a), latency);
    return 0;
}

// Seconds it delays the voice with these settings, now.
OB_API double ob_vfx_latency(void *h, const double *vals, int nv) {
    Effect *e = static_cast<Effect *>(h);
    if (!e || !good(vals, nv, e->kind))
        return 0.0;
    return e->latency(vals);
}

// [the pitch shifter's waits for input, its slowed reads] (0s for the others)
OB_API void ob_vfx_stats(void *h, i64 *out) {
    Effect *e = static_cast<Effect *>(h);
    if (!out)
        return;
    out[0] = out[1] = 0;
    if (e && e->kind == K_PITCH) {
        out[0] = static_cast<Pitch *>(e)->pads;
        out[1] = static_cast<Pitch *>(e)->slows;
    }
}

// A chain at `rate`, every slot's effect made up front. nullptr: no memory / a bad rate.
OB_API void *ob_vc_new(int rate) {
    Chain *c = new (std::nothrow) Chain();
    if (!c)
        return nullptr;
    c->rate = rate;
    for (int k = 0; k < SLOTS; ++k) {
        c->fx[k] = make(SLOT_KIND[k], rate);
        if (!c->fx[k]) {
            for (Effect *e : c->fx)
                delete e;
            delete c;
            return nullptr;
        }
    }
    return c;
}

OB_API void ob_vc_free(void *h) {
    Chain *c = static_cast<Chain *>(h);
    if (!c)
        return;
    for (Effect *e : c->fx)
        delete e;
    delete c;
}

// (one writer) The chain's effects in order: slots[i] (voicefx/native.py SLOTS) with vals
// (count rows of MAXP doubles, each row the effect's settings in Python's order). An effect
// not in the last spec starts fresh. 1 taken, 0 refused.
OB_API int ob_vc_set(void *h, const int *slots, const double *vals, int count, int light) {
    Chain *c = static_cast<Chain *>(h);
    if (!c || count < 0 || count > SLOTS || (count && (!slots || !vals)))
        return 0;
    bool seen[SLOTS] = {};
    for (int i = 0; i < count; ++i) {
        int k = slots[i];
        if (k < 0 || k >= SLOTS || seen[k] || !good(vals + (size_t)i * MAXP, NPARAMS[SLOT_KIND[k]],
                                                    SLOT_KIND[k]))
            return 0;
        seen[k] = true;
    }
    Spec &s = c->box[c->back];
    s.count = count;
    s.light = light != 0;
    for (int i = 0; i < count; ++i) {
        s.slot[i] = slots[i];
        memcpy(s.vals[i], vals + (size_t)i * MAXP, sizeof(double) * MAXP);
    }
    int old = c->mid.exchange(c->back | DIRTY, std::memory_order_acq_rel);
    c->back = old & 3;
    return 1;
}

// Every effect starts fresh on the next block (as new Python instances would).
OB_API void ob_vc_reset(void *h) {
    Chain *c = static_cast<Chain *>(h);
    if (c)
        c->want_reset.store(1, std::memory_order_release);
}

// (one reader) A mono block through it, in place (n frames, any length).
OB_API int ob_vc_run(void *h, float *x, int n) {
    Chain *c = static_cast<Chain *>(h);
    if (!c || !x || n < 0)
        return -1;
    Denormals den;
    for (int a = 0; a < n; a += MAXB)
        chain_run(*c, x + a, imin(MAXB, n - a));
    return 0;
}

// The chain's rate (the pump only runs one made at its own).
OB_API int ob_vc_rate(void *h) {
    Chain *c = static_cast<Chain *>(h);
    return c ? c->rate : 0;
}

// The filter designs (tests hold them to dsp.matched_biquad / dsp.butter): kind 0 peak,
// 1 low shelf, 2 high shelf into row (b0 b1 b2 1 a1 a2).
OB_API void ob_vfx_matched(int kind, double f0, double gain_db, double rate, double q,
                           double *row) {
    if (row && kind >= 0 && kind <= 2 && rate > 0)
        vfx::matched(kind, f0, gain_db, rate, q, row);
}

// kind 0 low, 1 high, 2 band: rows of (b0 b1 b2 a0 a1 a2) into out (MAXS rows); how many.
OB_API int ob_vfx_butter(int order, int kind, double w0, double w1, double rate, double *out) {
    if (!out || kind < 0 || kind > 2)
        return 0;
    return vfx::butter(order, kind, w0, w1, rate, (double(*)[6])out);
}
