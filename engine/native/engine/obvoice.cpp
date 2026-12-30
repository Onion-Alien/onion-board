// The voice changer's effects in C++ (engine/dsp/voicefx/builtin): Compressor, Tone, Radio,
// Distortion, Echo, Reverb, Chorus, Pitch, Parametric equalizer, Voice blend & output,
// Wobble, Flanger, Wah-wah, Helmet, Shout blowout, Bit crusher, Glitch, Ring modulator,
// Monster growl, Studio polish, Robot, Singing monk and Harmony, with the Effects pop-up's
// copies of Radio, Echo, Reverb, Autotune, Robot and Bit crusher.
//
// Each one is the Python effect's run() in C++, step for step: the same filters (designed
// here the way engine/dsp/dsp.py designs them, rounded to float32 like the Python's),
// the same glides, the same float32 / double roundings where they show, and the kernels
// both already share (engine/native/dsp/obdsp.cpp: the compressor, echo line, reverb, chorus,
// waveshaper, splice search, cubic read, YIN, wobble, flanger, bit crusher, vocoder, the
// monk's buzz, de-esser and limiter). tests/engine/test_nativevoice.py holds each to
// its saved output (tests/golden/nativevoice.json).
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

constexpr int ABI = 7;
constexpr int MAXB = 8192;          // the longest block one call runs (a longer one: in pieces)
constexpr int MAXP = 12;            // settings of one effect
constexpr int MAXS = 4;             // biquad sections in one filter
constexpr int MIN_RATE = 8000, MAX_RATE = 192000;
constexpr double PI = 3.141592653589793;

// what Python's effect types are, in the chain's slots (voicefx/native.py SLOTS)
enum Kind { K_COMP, K_TONE, K_RADIO, K_DIST, K_ECHO, K_REVERB, K_CHORUS, K_PITCH, K_EQ,
            K_OUTPUT, K_WOBBLE, K_FLANGER, K_WAH, K_HELMET, K_SHOUT, K_CRUSH, K_GLITCH, K_RING,
            K_GROWL, K_POLISH, K_ROBOT, K_MONK, K_HARMONY, K_CAT, K_DOG, K_GOAT, K_SHEEP,
            K_COW, K_DUCK, K_PIG, K_FARM, K_FART, K_CHATTER, K_DRUMS, K_WHISTLE, K_KAZOO,
            K_NASAL, K_ARCADE, K_BG, K_PWAVE, K_PSLIDE, K_PHOP, K_PLOUD, K_N };
constexpr int SLOTS = 49;
constexpr int MAXL = 8;                     // mixed-in voices (voicefx/layers.py MAX_LAYERS)
constexpr int ENTRIES = SLOTS + MAXL;       // a spec's steps: effects, then layers
constexpr int SLOT_KIND[SLOTS] = {K_COMP, K_TONE, K_RADIO, K_DIST, K_ECHO, K_REVERB, K_CHORUS,
                                  K_PITCH, K_EQ, K_OUTPUT, K_RADIO, K_ECHO, K_REVERB, K_PITCH,
                                  K_WOBBLE, K_FLANGER, K_WAH, K_HELMET, K_SHOUT, K_CRUSH,
                                  K_GLITCH, K_RING, K_GROWL, K_POLISH, K_ROBOT, K_MONK, K_HARMONY,
                                  K_ROBOT, K_CRUSH, K_CAT, K_DOG, K_GOAT, K_SHEEP, K_COW,
                                  K_DUCK, K_PIG, K_FARM, K_FART, K_CHATTER, K_DRUMS, K_WHISTLE,
                                  K_KAZOO, K_NASAL, K_ARCADE, K_BG, K_PWAVE,
                                  K_PSLIDE, K_PHOP, K_PLOUD};
constexpr int NPARAMS[K_N] = {5, 4, 5, 4, 4, 4, 4, 8, 9, 2, 3, 4, 4, 3, 2, 3, 2, 2, 2, 3, 4, 5, 6,
                              5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 2, 3, 4, 4, 3, 8, 3, 4, 5, 4};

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

// a float32 ramp: numpy.linspace(a, b, n + 1, dtype=float32)[1:]
void glide(double a, double b, int n, float *out) {
    double step = (b - a) / (double)n;
    for (int i = 0; i < n; ++i)
        out[i] = f32((double)(i + 1) * step + a);
    if (n)
        out[n - 1] = f32(b);
}

// a float32 glide or a float32 constant
struct Glide32 {
    bool ramp = false;
    float v = 0;
    float r[MAXB];
    void set(double a, double b, int n) {
        ramp = a != b;
        if (ramp)
            glide(a, b, n, r);
        else
            v = f32(b);
    }
    float at(int i) const { return ramp ? r[i] : v; }
};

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
    double A[GRID][3], B[GRID], target[GRID], cosv[GRID], wt[GRID];   // ~14 KB: on the stack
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
// dsp.SmoothSos as an effect's filter runs it: the state in double, rounded to float32 after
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

// An effect's filter: redesigned when its key changes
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
                cd w = tw[q * k * unit];   // q < p, k < m, unit = n / (p * m): always below n
                if (inv)
                    w = std::conj(w);
                t[q] = out[q * m + k] * w;
            }
            const int np = n / p;
            for (int r = 0; r < p; ++r) {
                cd s = 0.0;
                int idx = 0;   // (q * r) % p, stepped: q * r * (n / p) % n == idx * (n / p)
                for (int q = 0; q < p; ++q) {
                    cd w = tw[idx * np];
                    if (inv)
                        w = std::conj(w);
                    s += t[q] * w;
                    idx += r;
                    if (idx >= p)
                        idx -= p;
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
// STFT, stage and envelope shift: the voice's envelope moved by a factor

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
            int step = j % n, idx = 0;   // (k * j) % n, stepped as k rises
            for (int k = 0; k < bins; ++k) {
                double wk = (k == 0 || k == bins - 1) ? 1.0 : 2.0;
                s += mag[k] * (wk * cosn[idx] / (double)n);
                idx += step;
                if (idx >= n)
                    idx -= n;
            }
            cep[j] = s;
        }
        for (int k = 0; k < bins; ++k) {
            double s = 0.0;
            int step = k % n, idx = 0;   // (k * j) % n, stepped as j rises
            for (int j = 0; j < lifter; ++j) {
                s += cep[j] * ((j == 0 ? 1.0 : 2.0) * cosn[idx]);
                idx += step;
                if (idx >= n)
                    idx -= n;
            }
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
    virtual struct Banks *banks() { return nullptr; }   // what Python hands over (the critters)
    bool made = false;
};

// scratch shared by one effect's block (each effect owns its own: no sharing between threads)
struct Scratch {
    float a[MAXB];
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
                matched(EQ_LOWSHELF, 160, rate, b, 0.707, rows[0]);   // (q 0.707)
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

// The oversampling lowpass: a Kaiser-windowed sinc, TAPS long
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

// --- Echo: a delay line (a ring: `at` its oldest sample) and the tone lowpass
struct Echo : Effect {
    float *line = nullptr, *line2 = nullptr;
    int cap = 0, d = 0;
    i64 at = 0;
    Filt lp;
    Scratch s;
    float del[MAXB], y[MAXB];
    double fb_was = 0.0, mix_was = 0.0;
    bool has_fm = false;
    Glide32 fbs, mixs;
    bool alloc() {
        cap = (int)(rate * 1.0) + 2;
        line = take<float>((size_t)cap), line2 = take<float>((size_t)cap);
        return line && line2;
    }
    ~Echo() override { ::free(line), ::free(line2); }
    // held inside the one-second line, whatever the delay asked for
    int len_of(const double *p) const {
        // (clamped both ways first: a huge negative setting would overflow the int)
        return imin(cap - 2, imax(1, (int)(rate * dmax(0.0, dmin(p[0], 1000.0)) / 1000.0)));
    }
    void reset(const double *p) override {
        d = len_of(p);
        memset(line, 0, sizeof(float) * (size_t)cap);
        at = 0;
        lp = Filt();
        has_fm = false;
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
        fbs.set(has_fm ? fb_was : p[1], p[1], n);   // last block's to this block's
        mixs.set(has_fm ? mix_was : p[2], p[2], n);
        has_fm = true, fb_was = p[1], mix_was = p[2];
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
                x[i + j] = in + mixs.at(i + j) * del[j];
                del[j] = in + fbs.at(i + j) * del[j];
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
    double phase = 0.0, depth = 0.0, mix_was = 0.0;
    bool has_depth = false, has_mix = false;
    double depths[MAXB];
    float y[MAXB];
    Glide32 mixs;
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
        has_depth = has_mix = false;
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
        mixs.set(has_mix ? mix_was : p[2], p[2], n);
        has_mix = true, mix_was = p[2];
        if (voices == 2) {
            // gliding: the wet half alone (mix 1), blended here
            ob_chorus(hist, h, x, y, n, &phase, w, gl ? 0.0 : dn, gl ? depths : nullptr,
                      1.0 * rate / 1000.0, mixs.ramp ? 1.0f : mixs.v);
            if (mixs.ramp)
                for (int i = 0; i < n; ++i)
                    y[i] = x[i] * (1.0f - mixs.r[i]) + y[i] * mixs.r[i];
            memcpy(x, y, sizeof(float) * (size_t)n);
            return;
        }
        memcpy(buf, hist, sizeof(float) * (size_t)h);
        memcpy(buf + h, x, sizeof(float) * (size_t)n);
        float per = f32(1.0 / voices);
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
            float mix = mixs.at(i);
            y[i] = x[i] * (1.0f - mix) + f32(wet) * (mix * per);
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
    float *line = nullptr, *line2 = nullptr;
    int cap = 0, d = 0;
    i64 at = 0;
    double mix = 1.0, gain = 1.0;
    float al[MAXB], am[MAXB], vo[MAXB], ol[MAXB];
    bool alloc() {
        cap = (int)(rate * 2.0) + 2;
        line = take<float>((size_t)cap), line2 = take<float>((size_t)cap);
        return line && line2;
    }
    ~VOut() override { ::free(line), ::free(line2); }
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
            int od = 0;
            i64 oat = at;
            if (d != delay) {   // as Echo's: the newest min(d, delay) samples kept, at 0
                if (d) {
                    memcpy(line2, line, sizeof(float) * (size_t)d);
                    int k = imin(delay, d);
                    for (int i = 0; i < k; ++i)
                        line[delay - k + i] = line2[(at + (d - k) + i) % d];
                    for (int i = 0; i < delay - k; ++i)
                        line[i] = 0.0f;
                    od = d;
                } else {
                    memset(line, 0, sizeof(float) * (size_t)delay);
                }
                d = delay;
                at = 0;
            }
            for (int a = 0; a < n; a += d) {
                int c = imin(d, n - a);
                Echo::line_take(line, d, at, c, al + a);
                if (od) {   // take_after: from the old line's take, crossfaded
                    int k = imin(c, od);
                    Echo::line_take(line2, od, oat, k, ol);
                    for (int j = 0; j < k; ++j)
                        al[a + j] += (ol[j] - al[a + j])
                                     * f32((double)j * (-1.0 / (double)k) + 1.0);
                    od = 0;
                }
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
    float *hist = nullptr;  int hist_n = 0, hist_at = 0;   // (a ring: the oldest at hist_at)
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
    // the formant stages (made with the effect, switched on when first wanted)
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
    float wet[MAXB], dry[MAXB], room[MAXB], gm[MAXB];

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
        hist_at = 0;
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
    // the last hist_n samples heard, written at a moving index (no shifting every block)
    void remember(const float *x, int n) {
        if (n >= hist_n) {
            memcpy(hist, x + (n - hist_n), sizeof(float) * (size_t)hist_n);
            hist_at = 0;
            return;
        }
        int k = imin(n, hist_n - hist_at);
        memcpy(hist + hist_at, x, sizeof(float) * (size_t)k);
        memcpy(hist, x + k, sizeof(float) * (size_t)(n - k));
        hist_at = (hist_at + n) % hist_n;
    }
    // the history's samples [from, from + count) in time order (0: the oldest) into out
    void hist_copy(float *out, int from, int count) const {
        int at = (hist_at + from) % hist_n;
        int k = imin(count, hist_n - at);
        memcpy(out, hist + at, sizeof(float) * (size_t)k);
        memcpy(out + k, hist, sizeof(float) * (size_t)(count - k));
    }
    void prime(double r, const double *p) {
        reset_stretch(r, p);
        hist_copy(dhist, hist_n - dhist_n, dhist_n);
        int head = str_n;
        int k = need(1.0 / r) + (int)((double)(head + seq) / r);
        int take_n = imin(k, hist_n);
        hist_copy(inb, hist_n - take_n, take_n);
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
            hist_copy(recent, 0, hist_n);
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
        double lag = (Pitch::latency(p) + 0.0073 * log2(1.0 / ratio)) * rate - (dst_on ? dst.n : 0);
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

// --- Pitch wave: Pitch with its pitch swept slowly between two ends (a sine: low, middle,
// high, middle, low, ...), a new pitch every block. The sweep keeps going in silence.
constexpr int W_LOW = 0, W_HIGH = 1, W_CYCLE = 2;
struct PitchWave : Pitch {
    double pos = 0.0;   // where in one sweep (0..1: low at 0, high at 0.5)
    double pp[8] = {0, 0, 0, 0, 1, 1, 0, 0};
    // the pitch's settings for semitones `st` (the rest: Pitch's defaults)
    const double *as_pitch(double st) {
        pp[P_ST] = st;
        return pp;
    }
    static double now_st(const double *p, double at) {
        double lo = p[W_LOW], hi = p[W_HIGH];
        if (fabs(lo) < 0.01 && fabs(hi) < 0.01)
            return 0.0;
        double st = lo + (hi - lo) * 0.5 * (1.0 - cos(2.0 * PI * at));
        if (fabs(st) < 0.01)   // (passing 0 st mustn't switch the shifter off)
            st = hi >= lo ? 0.01 : -0.01;
        return st;
    }
    void reset(const double *p) override {
        pos = 0.0;
        Pitch::reset(as_pitch(now_st(p, 0.0)));
    }
    double latency(const double *p) const override {
        double lo = p[W_LOW], hi = p[W_HIGH];
        double st = fabs(lo) < 0.01 && fabs(hi) < 0.01 ? 0.0 : dmin(lo, hi);
        if (fabs(st) < 0.01 && st != 0.0)
            st = 0.01;
        double q[8] = {st, 0, 0, 0, 1, 1, 0, 0};
        return Pitch::latency(q);
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        Pitch::run(as_pitch(now_st(p, pos)), light_on, x, n);
        double cyc = dmax(p[W_CYCLE], 0.05) * rate;
        pos += (double)n / cyc;
        pos -= floor(pos);
    }
};

// --- Pitch slide: Pitch with its pitch gliding from a start to an end the longer you talk
// (a toy whose battery is running down). Only talk counts: a level gate on the input (a
// fast-attack, slow-release envelope over a threshold); in silence the pitch holds, and a
// pause of `reset` seconds puts it back at the start for the next word. The pitch for a
// block comes from the talk counted before it.
constexpr int S_START = 0, S_END = 1, S_TALK = 2, S_RESET = 3;
constexpr double SLIDE_GATE = 0.01;                    // ~-40 dBFS
constexpr double SLIDE_ATTACK_S = 0.002, SLIDE_RELEASE_S = 0.08;
struct PitchSlide : Pitch {
    double env = 0.0, talked = 0.0, quiet = 0.0;   // (seconds)
    double pp[8] = {0, 0, 0, 0, 1, 1, 0, 0};
    const double *as_pitch(double st) {
        pp[P_ST] = st;
        return pp;
    }
    static double now_st(const double *p, double talked) {
        double a = p[S_START], b = p[S_END];
        if (fabs(a) < 0.01 && fabs(b) < 0.01)
            return 0.0;
        double u = dmin(talked / dmax(p[S_TALK], 0.05), 1.0);
        double st = a + (b - a) * u;
        if (fabs(st) < 0.01)   // (passing 0 st mustn't switch the shifter off)
            st = b >= a ? 0.01 : -0.01;
        return st;
    }
    void reset(const double *p) override {
        env = talked = quiet = 0.0;
        Pitch::reset(as_pitch(now_st(p, 0.0)));
    }
    double latency(const double *p) const override {
        double a = p[S_START], b = p[S_END];
        double st = fabs(a) < 0.01 && fabs(b) < 0.01 ? 0.0 : dmin(a, b);
        if (fabs(st) < 0.01 && st != 0.0)
            st = 0.01;
        double q[8] = {st, 0, 0, 0, 1, 1, 0, 0};
        return Pitch::latency(q);
    }
    void listen(const double *p, const float *x, int n) {
        double up = 1.0 - exp(-1.0 / (SLIDE_ATTACK_S * rate));
        double down = 1.0 - exp(-1.0 / (SLIDE_RELEASE_S * rate));
        double dt = 1.0 / rate, pause = dmax(p[S_RESET], 0.05);
        for (int i = 0; i < n; ++i) {
            double v = fabs((double)x[i]);
            env += (v - env) * (v > env ? up : down);
            if (env > SLIDE_GATE) {
                talked += dt;
                quiet = 0.0;
            } else {
                quiet += dt;
                if (quiet >= pause)
                    talked = 0.0;
            }
        }
        talked = dmin(talked, 3600.0);
        quiet = dmin(quiet, 3600.0);
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        double st = now_st(p, talked);
        listen(p, x, n);   // (before the shifter writes over x)
        Pitch::run(as_pitch(st), light_on, x, n);
    }
};

// --- Pitch hop: Pitch with a new pitch for every word. A word starts when the level comes
// back up after a pause of at least Pause between words; the pitch then glides to its new
// value in 30 ms and holds there till the next word. Random: anywhere from Lowest to Highest
// pitch, never within 3 st of the last one (a seeded xorshift, so voicelegacy's PitchHop draws
// the same). Steps: one Step up each word from Lowest, back to Lowest past Highest or after
// 1.5 s of quiet. The level is read on a 5 ms grid that runs on across blocks; a block is cut
// where the pitch moves, so both twins hand the shifter the same pieces.
constexpr int H_LOW = 0, H_HIGH = 1, H_STEP = 2, H_MODE = 3, H_GAP = 4;
constexpr int HOP_GLIDE = 6;              // hops (30 ms) to glide into a new pitch
constexpr double HOP_LONG_S = 1.5;        // quiet that takes Steps back to the bottom
constexpr uint32_t HOP_SEED = 0x2545F491u;
struct PitchHop : Pitch {
    int hop = 240, in_hop = 0, quiet = 0, glide = 0;
    double acc = 0.0, peak = 0.0, st = 0.0, goal = 0.0, from = 0.0;
    bool loud = false, fresh = true;
    uint32_t rng = HOP_SEED;
    double pp[8] = {0, 0, 0, 0, 1, 1, 0, 0};
    const double *as_pitch(double s) {
        pp[P_ST] = s;
        return pp;
    }
    static bool off(const double *p) { return fabs(p[H_LOW]) < 0.01 && fabs(p[H_HIGH]) < 0.01; }
    static double shown_st(const double *p, double s) {
        if (off(p))
            return 0.0;
        if (fabs(s) < 0.01)   // (passing 0 st mustn't switch the shifter off)
            s = s >= 0.0 ? 0.01 : -0.01;
        return s;
    }
    double draw() {   // xorshift32: 0..1, 24 bits
        rng ^= rng << 13;
        rng ^= rng >> 17;
        rng ^= rng << 5;
        return (double)(rng >> 8) * (1.0 / 16777216.0);
    }
    double first_goal(const double *p) {
        double lo = dmin(p[H_LOW], p[H_HIGH]), hi = dmax(p[H_LOW], p[H_HIGH]);
        if (p[H_MODE] >= 0.5)
            return lo;
        return lo + draw() * (hi - lo);
    }
    double next_goal(const double *p) {
        double lo = dmin(p[H_LOW], p[H_HIGH]), hi = dmax(p[H_LOW], p[H_HIGH]);
        if (p[H_MODE] >= 0.5) {
            double g = goal + dmax(p[H_STEP], 0.1);
            return g > hi + 1e-9 ? lo : g;
        }
        double a = dmax(0.0, goal - 3.0 - lo), b = dmax(0.0, hi - (goal + 3.0)), u = draw();
        if (a + b <= 0.0)
            return goal - lo >= hi - goal ? lo : hi;
        double v = u * (a + b);
        return v < a ? lo + v : goal + 3.0 + (v - a);
    }
    void to(double g) {
        goal = g, from = st, glide = HOP_GLIDE;
    }
    // one 5 ms step of the word finder and the glide
    void step(const double *p, double ms) {
        peak = dmax(ms, peak * 0.995);
        double on = dmax(1e-4, peak * 0.02), offt = dmax(2.5e-5, peak * 0.005);
        loud = ms > on ? true : ms < offt ? false : loud;
        // (clamped first: a huge setting would overflow the int)
        int gap = imax(1, (int)pyround(dmin(dmax(p[H_GAP], 40.0), 400.0) / 5.0));
        if (loud) {
            if (quiet >= gap) {
                if (fresh)
                    fresh = false;
                else
                    to(next_goal(p));
            }
            quiet = 0;
        } else if (quiet < 1000000) {
            quiet++;
            if (p[H_MODE] >= 0.5 && quiet == (int)pyround(HOP_LONG_S * 200.0)) {
                double lo = dmin(p[H_LOW], p[H_HIGH]);
                fresh = true;
                if (goal != lo)
                    to(lo);
            }
        }
        if (glide > 0) {
            glide--;
            st = goal + (from - goal) * glide / HOP_GLIDE;
        }
    }
    void reset(const double *p) override {
        hop = imax(16, rate / 200);
        in_hop = 0, quiet = 1000000, glide = 0;
        acc = 0.0, peak = 0.0;
        loud = false, fresh = true;
        rng = HOP_SEED;
        goal = st = from = first_goal(p);
        Pitch::reset(as_pitch(shown_st(p, st)));
    }
    double latency(const double *p) const override {
        double s = off(p) ? 0.0 : dmin(p[H_LOW], p[H_HIGH]);
        if (fabs(s) < 0.01 && s != 0.0)
            s = 0.01;
        double q[8] = {s, 0, 0, 0, 1, 1, 0, 0};
        return Pitch::latency(q);
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        int seg = 0;
        double cur = shown_st(p, st);
        for (int i = 0; i < n; i++) {
            acc += (double)x[i] * (double)x[i];
            if (++in_hop < hop)
                continue;
            step(p, acc / hop);
            acc = 0.0, in_hop = 0;
            double now = shown_st(p, st);
            if (now != cur) {   // the pitch moves after this sample: hand over what's before
                Pitch::run(as_pitch(cur), light_on, x + seg, i + 1 - seg);
                seg = i + 1, cur = now;
            }
        }
        if (seg < n)
            Pitch::run(as_pitch(cur), light_on, x + seg, n - seg);
    }
};

// --- Loudness pitch: Pitch with its pitch set by how loud you are, a new pitch every block.
// Your level (5 ms windows, in dB) is followed by an envelope that rises in ~50 ms and falls
// in ~200 ms, then mapped from the quiet level..the loud level onto the quiet..loud pitch.
// Below the quiet level - 15 dB (a pause) the envelope holds, and so does the pitch.
constexpr int L_QUIET = 0, L_LOUD = 1, L_QDB = 2, L_LDB = 3;
constexpr double L_ATTACK = 0.05, L_RELEASE = 0.2, L_WIN = 0.005, L_GATE = 15.0;
struct PitchLoud : Pitch {
    double env = 0.0, acc = 0.0;   // the envelope (dB); the window's energy so far
    int cnt = 0;                   // the window's samples so far
    double pp[8] = {0, 0, 0, 0, 1, 1, 0, 0};
    const double *as_pitch(double st) {
        pp[P_ST] = st;
        return pp;
    }
    static double st_at(const double *p, double db) {
        double lo = p[L_QUIET], hi = p[L_LOUD];
        if (fabs(lo) < 0.01 && fabs(hi) < 0.01)
            return 0.0;
        double q = p[L_QDB], l = dmax(p[L_LDB], q + 1.0);
        double t = dmin(dmax((db - q) / dmax(l - q, 1.0), 0.0), 1.0);
        double st = lo + (hi - lo) * t;
        if (fabs(st) < 0.01)   // (passing 0 st mustn't switch the shifter off)
            st = hi >= lo ? 0.01 : -0.01;
        return st;
    }
    void reset(const double *p) override {
        env = p[L_QDB], acc = 0.0, cnt = 0;
        Pitch::reset(as_pitch(st_at(p, env)));
    }
    double latency(const double *p) const override {
        double lo = p[L_QUIET], hi = p[L_LOUD];
        double st = fabs(lo) < 0.01 && fabs(hi) < 0.01 ? 0.0 : dmin(lo, hi);
        if (fabs(st) < 0.01 && st != 0.0)
            st = 0.01;
        double q[8] = {st, 0, 0, 0, 1, 1, 0, 0};
        return Pitch::latency(q);
    }
    void follow(const double *p, const float *x, int n) {
        for (int i = 0; i < n; i++)
            acc += (double)x[i] * x[i];
        cnt += n;
        if (cnt < (int)(L_WIN * rate))
            return;
        double db = 10.0 * log10(acc / cnt + 1e-20);
        if (db >= p[L_QDB] - L_GATE) {
            double tau = db > env ? L_ATTACK : L_RELEASE;
            env += (db - env) * (1.0 - exp(-(double)cnt / (rate * tau)));
        }
        acc = 0.0, cnt = 0;
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        follow(p, x, n);
        Pitch::run(as_pitch(st_at(p, env)), light_on, x, n);
    }
};

// ------------------------------------------------------------------ the rest of the voice changer
// (phase 2 of the port: Wobble, Flanger, Wah-wah, Helmet, Shout blowout, Bit crusher, Glitch,
// Ring modulator, Monster growl, Studio polish, Robot, Singing monk and Harmony, with the
// Effects pop-up's Robot and Bit crusher)

extern "C" int ob_wobble(float *hist, i64 h, const float *x, float *y, i64 n, double *phase,
                         double w, double depth, const double *depths, double trem,
                         const double *trems);
extern "C" int ob_flanger(const float *xf, float *yf, i64 h, i64 n, const double *delay,
                          const float *fbs);
extern "C" int ob_bitcrush(const float *x, float *y, i64 n, double *phase, float *held,
                           double inc, const double *incs, float step, const float *steps,
                           float mix, const float *mixes);
extern "C" int ob_vocoder(const float *x, float *y, i64 n, const float *table, i64 size,
                          double *phase, double step, double scale, double nz,
                          const double *noise, const double *bank, int bands, int sections,
                          double *bstate, const double *env, float *estate);
extern "C" int ob_buzz(i64 n, int rate, int kind, const double *p, double *state, int count,
                       const double *old, double *amps, const double *table, int rows, int cols,
                       const double *hz, double *wave, double *gain, const float *add,
                       float add_scale, float knee, float *out);
extern "C" int ob_deess(const float *top, const float *rest, float *y, i64 n, int chunk, int rate,
                        double *lvl, double *dg, double allow, double floor, double gate,
                        double rise, double fall, double attack, double release);
extern "C" int ob_limiter(const float *x, float *y, i64 n, int look, double ceiling, int rate,
                          double attack, double release, double *lg, float *need_hist,
                          float *min_hist, float *held, float *work, i64 work_len);

// numpy's float32 sum (np.add.reduce: pairwise, eight running sums under 128), so a level
// compared against a threshold lands on the same side as numpy's
float np_sum32(const float *a, int n) {
    if (n < 8) {
        float r = 0.0f;
        for (int i = 0; i < n; ++i)
            r += a[i];
        return r;
    }
    if (n <= 128) {
        float r[8];
        for (int j = 0; j < 8; ++j)
            r[j] = a[j];
        int i = 8;
        for (; i < n - (n % 8); i += 8)
            for (int j = 0; j < 8; ++j)
                r[j] += a[i + j];
        float res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for (; i < n; ++i)
            res += a[i];
        return res;
    }
    int n2 = n / 2;
    n2 -= n2 % 8;
    return np_sum32(a, n2) + np_sum32(a + n2, n - n2);
}

// float(np.sqrt(np.mean(x * x))): the block's RMS as numpy works it out (float32 all along)
double np_rms32(const float *x, int n, float *sq) {
    for (int i = 0; i < n; ++i)
        sq[i] = x[i] * x[i];
    float m = np_sum32(sq, n) / (float)n;
    return (double)sqrtf(m);
}

// numpy.linspace(a, b, n + 1)[1:] in float64
void dglide(double a, double b, int n, double *out) {
    double step = (b - a) / (double)n;
    for (int i = 0; i < n; ++i)
        out[i] = (double)(i + 1) * step + a;
    if (n)
        out[n - 1] = b;
}

// numpy's float32 tanh rounds like this to within an ulp
inline float tanh32(float v) { return (float)tanh((double)v); }

// The pitch tracker on the C++ YIN (obdsp's ob_yin)
struct Tracker {
    int dec = 1, tmin = 2, tmax = 2, len = 0;
    double sr = 0, f0 = 0;
    float *hist = nullptr;
    double *work = nullptr;
    bool make(int rate) {
        dec = imax(1, rate / 12000);
        sr = (double)rate / dec;
        tmin = imax(2, (int)(sr / 1000.0));
        tmax = (int)(sr / 65.0) + 1;
        len = 2 * tmax * dec;
        hist = take<float>((size_t)len);
        work = take<double>((size_t)(3 * (len / dec + 1)));
        return hist && work;
    }
    void free_all() { ::free(hist), ::free(work); hist = nullptr, work = nullptr; }
    void clear() {
        memset(hist, 0, sizeof(float) * (size_t)len);
        f0 = 0;
    }
    // the history alone (no analysis): a block whose pitch nobody reads
    void feed(const float *x, int n) {
        if (n >= len) {
            memcpy(hist, x + (n - len), sizeof(float) * (size_t)len);
        } else {
            memmove(hist, hist + n, sizeof(float) * (size_t)(len - n));
            memcpy(hist + (len - n), x, sizeof(float) * (size_t)n);
        }
    }
    double update(const float *x, int n) {
        feed(x, n);
        f0 = ob_yin(hist, len, dec, tmin, tmax, sr, work);
        if (f0 < 0)
            f0 = 0;
        return f0;
    }
};

// --- Wobble
struct Wobble : Effect {
    float *hist = nullptr;
    int h = 0;
    double phase = 0.0, depth = 0.0, trem = 0.0;
    bool has = false;
    double deps[MAXB], trs[MAXB];
    float y[MAXB];
    bool alloc() {
        h = (int)(rate * 42.0 / 1000.0) + 2;
        hist = take<float>((size_t)h);
        return hist != nullptr;
    }
    ~Wobble() override { ::free(hist); }
    void reset(const double *) override {
        memset(hist, 0, sizeof(float) * (size_t)h);
        phase = 0.0;
        has = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        double dn = dmin(p[1], 42.0 - 1.5) * rate / 1000.0;
        double d0 = has ? depth : dn, t0 = has ? trem : p[2];
        has = true, depth = dn, trem = p[2];
        bool gd = d0 != dn, gt = t0 != p[2];
        if (gd)
            dglide(d0, dn, n, deps);
        if (gt)
            dglide(t0, p[2], n, trs);
        ob_wobble(hist, h, x, y, n, &phase, 2.0 * PI * p[0] / rate, gd ? 0.0 : dn,
                  gd ? deps : nullptr, gt ? 0.0 : p[2], gt ? trs : nullptr);
        memcpy(x, y, sizeof(float) * (size_t)n);
    }
};

// --- Flanger
struct Flanger : Effect {
    int h = 0;
    float *xf = nullptr, *yf = nullptr;
    double phase = 0.0, depth = 0.0, fb = 0.0, mix_was = 0.0;
    bool has_d = false, has_fb = false, has_mix = false;
    double delay[MAXB];
    Glide32 fbs, mixs;
    float fball[MAXB];
    bool alloc() {
        h = (int)(rate * 8.0 / 1000.0) + 2;
        xf = take<float>((size_t)(h + MAXB));
        yf = take<float>((size_t)(h + MAXB));
        return xf && yf;
    }
    ~Flanger() override { ::free(xf), ::free(yf); }
    void reset(const double *) override {
        memset(xf, 0, sizeof(float) * (size_t)h);
        memset(yf, 0, sizeof(float) * (size_t)h);
        phase = 0.0;
        has_d = has_fb = has_mix = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        memcpy(xf + h, x, sizeof(float) * (size_t)n);
        memset(yf + h, 0, sizeof(float) * (size_t)n);
        double w = 2.0 * PI * p[0] / rate;
        double dn = dmin(p[1], 8.0 - 1.0 - 0.1) * rate / 1000.0;
        double d0 = has_d ? depth : dn;
        has_d = true, depth = dn;
        double base = 1.0 * rate / 1000.0;
        double step = (dn - d0) / (double)n;
        for (int i = 0; i < n; ++i) {
            double ph = phase + w * (double)(i + 1);
            double dep = d0 != dn ? (i == n - 1 ? dn : (double)(i + 1) * step + d0) : dn;
            delay[i] = base + dep * (1.0 + sin(ph)) * 0.5;
        }
        double last = phase + w * (double)n;
        phase = fmod(last, 2.0 * PI);
        fbs.set(has_fb ? fb : p[2], p[2], n);
        has_fb = true, fb = p[2];
        for (int i = 0; i < n; ++i)
            fball[i] = fbs.at(i);
        ob_flanger(xf, yf, h, n, delay, fball);
        mixs.set(has_mix ? mix_was : p[3], p[3], n);
        has_mix = true, mix_was = p[3];
        for (int i = 0; i < n; ++i) {
            float mix = mixs.at(i);
            x[i] = x[i] * (1.0f - mix) + yf[h + i] * mix;
        }
        memmove(xf, xf + n, sizeof(float) * (size_t)h);
        memmove(yf, yf + n, sizeof(float) * (size_t)h);
    }
};

// --- Wah-wah: the TPT state-variable filter, run sample by sample (Python works the same
// recursion out in closed form, a cell of STEP samples at a time)
struct Wah : Effect {
    static constexpr int STEP = 32;
    double phase = 0.0, ic1 = 0.0, ic2 = 0.0, mix = 0.0;
    int rem = 0;
    bool has_mix = false;
    double a1 = 0, a2 = 0, a3 = 0, scale = 0;
    Glide32 m;
    void reset(const double *) override {
        phase = ic1 = ic2 = 0.0;
        rem = 0;
        has_mix = false;
    }
    void design(const double *p) {
        double hi = dmin(2400.0, rate * 0.42);
        double lo = dmin(350.0, hi * 0.5);
        double lfo = 0.5 + 0.5 * p[1] * sin(phase);
        double fc = lo * pow(hi / lo, lfo);
        double q = dmax(p[2], 1.0);
        double k = 1.0 / q;
        double g = tan(PI * dmin(fc, rate * 0.45) / rate);
        a1 = 1.0 / (1.0 + g * (g + k));
        a2 = g * a1;
        a3 = g * a2;
        scale = k * (1.0 + 0.12 * q);
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        float wet[MAXB];
        for (int i = 0; i < n; ++i) {
            if (rem == 0) {
                design(p);
                phase = fmod(phase + 2.0 * PI * p[0] * STEP / rate, 2.0 * PI);
                rem = STEP;
            }
            double v0 = (double)x[i];
            double v3 = v0 - ic2;
            double v1 = a1 * ic1 + a2 * v3;
            double v2 = ic2 + a2 * ic1 + a3 * v3;
            ic1 = 2.0 * v1 - ic1;
            ic2 = 2.0 * v2 - ic2;
            wet[i] = f32(v1 * scale);
            --rem;
        }
        m.set(has_mix ? mix : p[3], p[3], n);
        has_mix = true, mix = p[3];
        for (int i = 0; i < n; ++i) {
            float g = m.at(i);
            x[i] = x[i] * (1.0f - g) + wet[i] * g;
        }
    }
};

// --- Helmet: a short comb (a delay line) fed back on itself
struct Helmet : Effect {
    float *line = nullptr, *line2 = nullptr;
    int cap = 0, d = 0;
    i64 at = 0;
    float v[MAXB], o[MAXB];
    double mix_was = 0.0;
    bool has_mix = false;
    Glide32 mixs;
    bool alloc() {
        cap = (int)(rate * 8.0 / 1000.0) + 2;
        line = take<float>((size_t)cap), line2 = take<float>((size_t)cap);
        return line && line2;
    }
    ~Helmet() override { ::free(line), ::free(line2); }
    // held inside the 8 ms line, whatever the delay asked for
    int len_of(const double *p) const {
        // (clamped both ways first: a huge negative setting would overflow the int)
        return imin(cap - 2, imax(2, (int)(rate * dmax(0.0, dmin(p[0], 8.0)) / 1000.0)));
    }
    void reset(const double *p) override {
        d = len_of(p);
        memset(line, 0, sizeof(float) * (size_t)cap);
        at = 0;
        has_mix = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        int nd = len_of(p), od = d;
        i64 oat = at;
        bool moved = false;
        if (nd != d) {
            memcpy(line2, line, sizeof(float) * (size_t)d);
            int k = imin(nd, d);
            for (int i = 0; i < k; ++i)
                line[nd - k + i] = line2[(at + (d - k) + i) % d];
            for (int i = 0; i < nd - k; ++i)
                line[i] = 0.0f;
            d = nd;
            at = 0;
            moved = true;
        }
        float fb = f32(p[1]);
        float wet_g = f32(1.0 - (double)fb * 0.7);
        mixs.set(has_mix ? mix_was : p[2], p[2], n);
        has_mix = true, mix_was = p[2];
        for (int i = 0; i < n;) {
            int c = imin(d, n - i);
            Echo::line_take(line, d, at, c, v);
            if (moved) {
                int k = imin(c, od);
                Echo::line_take(line2, od, oat, k, o);
                for (int j = 0; j < k; ++j)
                    v[j] += (o[j] - v[j]) * f32((double)j * (-1.0 / (double)k) + 1.0);
                moved = false;
            }
            for (int j = 0; j < c; ++j)
                v[j] = x[i + j] + fb * v[j];
            int k = imin(c, d - (int)at);
            memcpy(line + at, v, sizeof(float) * (size_t)k);
            if (c > k)
                memcpy(line, v + k, sizeof(float) * (size_t)(c - k));
            at = (at + c) % d;
            for (int j = 0; j < c; ++j) {
                float wet = v[j] * wet_g, mix = mixs.at(i + j);
                x[i + j] = x[i + j] * (1.0f - mix) + wet * mix;
            }
            i += c;
        }
    }
};

// --- Shout blowout
struct Shout : Effect {
    static constexpr int KEEP = 2000;
    Filt bp;
    double env = -90.0, amt = 0.0, g = 1.0, normal = 0.0;
    bool has_g = false, has_normal = false;
    double heard[KEEP], sorted_[KEEP];
    int heard_n = 0, heard_at = 0, heard_since = 0;
    Scratch s;
    Glide32 a, gg;
    float y[MAXB];
    void reset(const double *) override {
        bp = Filt();
        env = -90.0, amt = 0.0;
        has_g = has_normal = false;
        heard_n = heard_at = heard_since = 0;
    }
    double median() {
        memcpy(sorted_, heard, sizeof(double) * (size_t)heard_n);
        int m = heard_n;
        // (insertion sort is too slow at 2000: a heap sort, no allocation)
        auto sift = [&](int start, int end) {
            int root = start;
            while (2 * root + 1 <= end) {
                int child = 2 * root + 1, sw = root;
                if (sorted_[sw] < sorted_[child])
                    sw = child;
                if (child + 1 <= end && sorted_[sw] < sorted_[child + 1])
                    sw = child + 1;
                if (sw == root)
                    return;
                double t = sorted_[root];
                sorted_[root] = sorted_[sw];
                sorted_[sw] = t;
                root = sw;
            }
        };
        for (int st = (m - 2) / 2; st >= 0; --st)
            sift(st, m - 1);
        for (int end = m - 1; end > 0; --end) {
            double t = sorted_[end];
            sorted_[end] = sorted_[0];
            sorted_[0] = t;
            sift(0, end - 1);
        }
        if (m % 2)
            return sorted_[m / 2];
        return (sorted_[m / 2 - 1] + sorted_[m / 2]) / 2.0;   // (np.median's mean of the two)
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        float mx = 0.0f;
        for (int i = 0; i < n; ++i)
            mx = fabsf(x[i]) > mx ? fabsf(x[i]) : mx;
        double level = 20.0 * log10((double)mx + 1e-9);
        double tau = level > env ? 0.01 : 0.25;
        env = level + (env - level) * exp(-(double)n / (rate * tau));
        if (env > -55 && amt < 0.5) {
            heard[heard_at] = env;
            heard_at = (heard_at + 1) % KEEP;
            if (heard_n < KEEP)
                ++heard_n;
            if (++heard_since >= 25) {   // (the length stops at KEEP: count instead)
                heard_since = 0;
                normal = median();
                has_normal = true;
            }
        }
        double kick = p[0];
        if (has_normal && heard_n >= 100)
            kick = dmin(kick, normal + 5 + (kick + 16) / 3);
        double target = dmin(dmax((env - kick) / 4.0, 0.0), 1.0);
        a.set(amt, target, n);
        if (!a.ramp) {   // (linspace even when it stays put)
            a.ramp = true;
            glide(amt, target, n, a.r);
        }
        amt = target;
        double key[1] = {0.0};
        if (filt_new(bp, key, 1))
            bp.none = !butter_sos(bp.sos, 2, BT_BAND, 500, dmin(4000, 0.45 * rate), rate);
        filt_run(bp, x, y, n, s.a);
        double gn = pow(10.0, p[1] / 20.0);
        gg.set(has_g ? g : gn, gn, n);
        has_g = true, g = gn;
        for (int i = 0; i < n; ++i) {
            float wet = tanh32(y[i] * gg.at(i)) * 0.5f;
            float ai = a.at(i);
            x[i] = x[i] * (1.0f - ai) + wet * ai;
        }
    }
};

// --- Bit crusher
struct BitCrush : Effect {
    static constexpr double GRID = (double)(1 << 20);
    double phase = 0.0, step = 0, inc = 0, mix = 0;
    float held = 0.0f;
    bool has = false;
    Glide32 st, mx;
    float ga[MAXB];
    double incs[MAXB];
    float y[MAXB];
    void reset(const double *) override {
        phase = 0.0, held = 0.0f;
        has = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        double sn = pow(2.0, 1.0 - p[0]);
        double in = pyround(dmin(1.0, p[1] / rate) * GRID) / GRID, mn = p[2];
        double s0 = has ? step : sn, i0 = has ? inc : in, m0 = has ? mix : mn;
        has = true, step = sn, inc = in, mix = mn;
        bool gi = in != i0;
        if (gi) {
            glide(i0, in, n, ga);
            for (int i = 0; i < n; ++i)
                incs[i] = pyround((double)ga[i] * GRID) / GRID;
        }
        st.set(s0, sn, n);
        mx.set(m0, mn, n);
        ob_bitcrush(x, y, n, &phase, &held, in, gi ? incs : nullptr, st.ramp ? 0.0f : st.v,
                    st.ramp ? st.r : nullptr, mx.ramp ? 0.0f : mx.v, mx.ramp ? mx.r : nullptr);
        memcpy(x, y, sizeof(float) * (size_t)n);
    }
};

// --- Glitch (its own random numbers: how often and which kind match Python's odds, not
// its samples)
struct Glitch : Effect {
    float *hist = nullptr, *slice = nullptr;
    int len = 0, edge = 1, slice_n = 0;
    bool playing = false;
    i64 pos = 0, total = 0;
    Rng rng;
    float sq[MAXB];
    bool alloc() {
        len = (int)(rate * 0.5);
        edge = imax(1, (int)(rate * 0.002));
        hist = take<float>((size_t)len);
        slice = take<float>((size_t)len);
        return hist && slice;
    }
    ~Glitch() override { ::free(hist), ::free(slice); }
    void reset(const double *) override {
        memset(hist, 0, sizeof(float) * (size_t)len);
        playing = false;
        pos = total = 0;
        rng.seed((uint64_t)(uintptr_t)this ^ 0x5851F42D4C957F2Dull);
    }
    void start(const double *p) {
        double amount = p[0];
        double want = p[1] / 1000.0 * (0.6 + 0.8 * rng.uniform()) * rate;
        int n = (int)dmin(dmax(want, 4.0 * edge), (double)len);
        double u = rng.uniform();
        int kind = u < 0.55 ? 0 : u < 0.70 ? 1 : u < 0.85 ? 2 : 3;
        int hi = 4 + (int)(4 * amount);
        int repeats = 2 + (int)(rng.uniform() * (hi - 2));
        const float *s = hist + (len - n);
        if (kind == 1) {
            for (int i = 0; i < n; ++i)
                slice[i] = s[n - 1 - i];
            repeats = imax(1, repeats / 2);
        } else if (kind == 2) {
            int m = (n + 1) / 2;
            for (int i = 0; i < m; ++i)
                slice[i] = s[2 * i];
            n = m;
            repeats *= 2;
        } else if (kind == 3) {
            memset(slice, 0, sizeof(float) * (size_t)n);
            repeats = 1;
        } else {
            memcpy(slice, s, sizeof(float) * (size_t)n);
        }
        slice_n = n;
        pos = 0;
        total = (i64)n * repeats;
        playing = true;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        if (n >= len) {
            memcpy(hist, x + (n - len), sizeof(float) * (size_t)len);
        } else {
            memmove(hist, hist + n, sizeof(float) * (size_t)(len - n));
            memcpy(hist + (len - n), x, sizeof(float) * (size_t)n);
        }
        if (!playing && p[0] > 0) {
            bool talking = np_rms32(x, n, sq) > 0.004;
            if (talking && rng.uniform() < p[0] * 4.0 * n / rate)
                start(p);
        }
        if (!playing)
            return;
        double e = (double)(float)edge;
        for (int k = 0; k < n; ++k) {
            i64 i = pos + k;
            bool on = i < total;
            i64 j = i % slice_n;
            double rep = (double)(j < slice_n - 1 - j ? j : slice_n - 1 - j) / e;
            rep = rep < 0 ? 0 : rep > 1 ? 1 : rep;
            double ww = (double)(i < total - 1 - i ? i : total - 1 - i) / e;
            double w = on ? (ww < 0 ? 0 : ww > 1 ? 1 : ww) : 0.0;
            x[k] = f32((double)x[k] * (1 - w) + (double)slice[j] * rep * w);
        }
        pos += n;
        if (pos >= total)
            playing = false;
    }
};

// --- Ring modulator
struct RingMod : Effect {
    double phase = 0.0, f = 0.0, mix = 0.0;
    bool has_mix = false;
    Glide32 m;
    double hz[MAXB];
    void reset(const double *p) override {
        phase = 0.0;
        f = p[0];
        has_mix = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        double fn = p[0], f0 = f;
        f = fn;
        if (f0 != fn)
            dglide(f0, fn, n, hz);
        double acc = 0.0, ph = phase;
        m.set(has_mix ? mix : p[1], p[1], n);
        has_mix = true, mix = p[1];
        for (int i = 0; i < n; ++i) {
            acc += (f0 != fn ? hz[i] : fn) / rate;
            ph = phase + 2.0 * PI * acc;
            float wet = x[i] * f32(sin(ph));
            float g = m.at(i);
            x[i] = x[i] * (1.0f - g) + wet * g;
        }
        phase = fmod(ph, 2.0 * PI);
    }
};

// --- Monster growl
struct Growl : Effect {
    Filt track, tone;
    double sign = 1.0, amount = 0.0;
    int parity = 0;
    bool has = false;
    Scratch s;
    Glide32 g;
    float lo[MAXB], sub[MAXB];
    void reset(const double *) override {
        track = tone = Filt();
        sign = 1.0, parity = 0;
        has = false;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        double k0[1] = {0.0};
        if (filt_new(track, k0, 1))
            track.none = !butter_sos(track.sos, 2, BT_LOW, 350, 0, rate);
        filt_run(track, x, lo, n, s.a);
        float lv = (float)np_rms32(lo, n, sub) + 1e-9f;
        double level = (double)lv;
        float thr = f32(level * 0.3);   // (numpy compares float32 with the threshold as float32)
        // the held sign (hysteresis), its rises, the square at half the voice's pitch
        double s_last = sign;
        int flips = parity;
        for (int i = 0; i < n; ++i) {
            double si = fabsf(lo[i]) > thr ? (lo[i] > 0 ? 1.0 : lo[i] < 0 ? -1.0 : 0.0) : 0.0;
            if (i == 0 && si == 0.0)
                si = sign;
            if (si == 0.0)
                si = s_last;
            if (si - s_last > 0)
                ++flips;
            s_last = si;
            sub[i] = x[i] * (flips % 2 == 0 ? 1.0f : -1.0f);
        }
        sign = s_last, parity = flips % 2;
        double tn = p[1];
        double key[1] = {pyround(tn)};
        if (filt_new(tone, key, 1))
            tone.none = !butter_sos(tone.sos, 2, BT_LOW, dmin(tn, rate * 0.45), 0, rate);
        filt_run(tone, sub, sub, n, s.a);
        double an = 1.6 * p[0];
        g.set(has ? amount : an, an, n);
        has = true, amount = an;
        for (int i = 0; i < n; ++i)
            x[i] = x[i] + sub[i] * g.at(i);
    }
};

// --- Studio polish: de-ess, warmth, lookahead limiter (obdsp's kernels)
struct Polish : Effect {
    Filt top_f, rest_f;
    Sos top_sos, rest_sos;
    double dg = 1.0, lvl = 0.0, drive = 0.0, lg = 1.0;
    int look = 1;
    float h[OS_TAPS], up[OS_TAPS - 1], down[OS_TAPS - 1];
    float *need = nullptr, *mins = nullptr, *held = nullptr, *work = nullptr;
    i64 work_len = 0;
    Scratch s;
    float top[MAXB], rest[MAXB], y[MAXB];
    bool alloc() {
        double hz = dmin(5000.0, 0.45 * rate);
        double rows[MAXS][6];
        int k = butter(2, BT_HIGH, hz, 0, rate, rows);
        if (k != 1)
            return false;
        memcpy(rows[1], rows[0], sizeof rows[0]);
        sos_from(top_sos, rows, 2);
        if (butter(2, BT_LOW, hz, 0, rate, rows) != 1)
            return false;
        memcpy(rows[1], rows[0], sizeof rows[0]);
        sos_from(rest_sos, rows, 2);
        os_taps(h);
        look = imax(1, (int)(rate * 0.0015));
        need = take<float>((size_t)(2 * look));
        mins = take<float>((size_t)look);
        held = take<float>((size_t)look);
        work_len = 2 * (i64)MAXB + 5 * (i64)look;
        work = take<float>((size_t)work_len);
        return need && mins && held && work;
    }
    ~Polish() override { ::free(need), ::free(mins), ::free(held), ::free(work); }
    void reset(const double *p) override {
        top_f = rest_f = Filt();
        dg = 1.0, lvl = 0.0, lg = 1.0;
        drive = 3 * p[1];
        memset(up, 0, sizeof up);
        memset(down, 0, sizeof down);
        for (int i = 0; i < 2 * look - 1; ++i)
            need[i] = 1.0f;
        for (int i = 0; i < look - 1; ++i)
            mins[i] = 1.0f;
        memset(held, 0, sizeof(float) * (size_t)look);
    }
    double latency(const double *) const override {
        return (double)look / rate + (OS_TAPS - 1) / (double)OS_FACTOR / rate;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        // de-ess (its filters always run)
        double k0[1] = {0.0};
        if (filt_new(top_f, k0, 1))
            top_f.sos = top_sos, top_f.none = false;
        if (filt_new(rest_f, k0, 1))
            rest_f.sos = rest_sos, rest_f.none = false;
        filt_run(top_f, x, top, n, s.a);
        filt_run(rest_f, x, rest, n, s.a);
        double amount = p[0];
        if (!amount && dg == 1.0) {
            for (int i = 0; i < n; ++i)
                y[i] = rest[i] + top[i];
        } else {
            ob_deess(top, rest, y, n, imax(1, (int)(rate * 0.002)), rate, &lvl, &dg,
                     amount ? pow(10.0, (-3 - 12 * amount) / 20) : 1e9, 0.25, pow(10.0, -45.0 / 20),
                     0.005, 0.3, 1e-4, 0.03);
        }
        // warmth
        double d = 3 * p[1], d0 = drive;
        drive = d;
        ob_shaper(h, OS_TAPS, OS_FACTOR, up, down, y, top, n, 1, d0, d, 1.0, 1.0);
        // the limiter
        double c = pow(10.0, p[2] / 20.0);
        if (look > 1) {
            ob_limiter(top, x, n, look, c, rate, 1e-5, 0.05, &lg, need, mins, held, work,
                       work_len);
        } else {
            memcpy(x, top, sizeof(float) * (size_t)n);   // (a rate under 1334 Hz: never)
        }
    }
};

// --- Robot (channel vocoder; the buzz's cycle tables made by an inverse FFT)
struct Robot : Effect {
    static constexpr int TABLE = 16384, TABLES = 16, MAXBANDS = 16, KCAP = 256;
    int bands = 0;
    double bank[MAXBANDS * 2 * 5];
    int sections = 2;
    double env[5];
    double *bstate = nullptr;
    float estate[2 * MAXBANDS * 2];
    float *tables = nullptr;            // TABLES x (TABLE + 1)
    int table_k[TABLES];
    int ntables = 0;
    // the tables warm() made ahead on a writer's thread, by harmonic count (k < KCAP: a buzz
    // of 30 Hz and up): never wiped or changed once published, so run() only reads them. The
    // same for every Robot, so kept for the process: made again for each, a voice that snaps
    // to notes took 40 ms to pick
    static inline std::atomic<float *> ready[KCAP] = {};
    Fft fft;
    cd *spec = nullptr;
    double *cyc = nullptr;
    double phase = 0.0, f = 100.0;
    Tracker tr;
    bool tracking = false;
    Rng rng;
    double noise[MAXB];
    float y[MAXB];
    double mix_was = 0.0;
    bool has_mix = false;
    Glide32 mixs;
    bool alloc() {
        bstate = take<double>((size_t)MAXBANDS * 2 * 2 * 2);
        tables = take<float>((size_t)TABLES * (TABLE + 1));
        spec = take<cd>((size_t)TABLE / 2 + 1);
        cyc = take<double>((size_t)TABLE);
        if (!bstate || !tables || !spec || !cyc || !fft.make(TABLE) || !tr.make(rate))
            return false;
        Sos e;
        if (!butter_sos(e, 1, BT_LOW, 40.0, 0, rate))
            return false;
        for (int j = 0; j < 5; ++j)
            env[j] = e.c[0][j];
        return true;
    }
    ~Robot() override {
        ::free(bstate), ::free(tables), ::free(spec), ::free(cyc);
        fft.free_all();
        tr.free_all();
    }
    void make_bands(int nb) {
        double hi = dmin(7500.0, rate * 0.42);
        double lo = 120.0;
        for (int i = 0; i < nb; ++i) {
            // numpy.geomspace(lo, hi, nb + 1): 10 ** linspace(log10 lo, log10 hi), ends exact
            auto edge = [&](int j) {
                if (j == 0)
                    return lo;
                if (j == nb)
                    return hi;
                double a = log10(lo), b = log10(hi);
                return pow(10.0, (double)j * ((b - a) / nb) + a);
            };
            Sos s;
            butter_sos(s, 2, BT_BAND, edge(i), edge(i + 1), rate);
            sections = s.n;
            for (int k = 0; k < s.n; ++k)
                for (int j = 0; j < 5; ++j)
                    bank[(i * s.n + k) * 5 + j] = s.c[k][j];
        }
        bands = nb;
        memset(bstate, 0, sizeof(double) * (size_t)MAXBANDS * 2 * 2 * 2);
        memset(estate, 0, sizeof estate);
    }
    void reset(const double *p) override {
        make_bands(16);
        ntables = 0;
        phase = 0.0;
        f = p[0];
        tracking = false;
        tr.clear();
        light = false;
        has_mix = false;
        rng.seed((uint64_t)(uintptr_t)this ^ 0x9E3779B97F4A7C15ull);
    }
    // one cycle of the buzz with harmonics 1..k into t (TABLE + 1)
    static void fill(Fft &ft, cd *sp, double *cy, int k, float *t) {
        for (int j = 0; j <= TABLE / 2; ++j)
            sp[j] = 0.0;
        for (int j = 1; j <= k && j <= TABLE / 2; ++j)
            sp[j] = cd(0.0, -0.5 * TABLE / j * (2 / PI));
        ft.irfft(sp, cy);
        for (int j = 0; j < TABLE; ++j)
            t[j] = f32(cy[j]);
        t[TABLE] = f32(cy[0]);
    }
    // (a writer's thread, never the audio thread) every table run() can ask for with these
    // settings, made now: the knob's, and with follow-my-pitch on, one for each note it can
    // snap to. Its own scratch, so it can run while the audio thread runs the effect.
    void warm(const double *p) {
        double hi = dmin(7500.0, rate * 0.42);
        Fft ft;
        cd *sp = nullptr;
        double *cy = nullptr;
        bool bad = false;
        auto one = [&](double fr) {
            double kd = hi / fr;
            if (bad || !(kd >= 0.0 && kd < (double)KCAP))
                return;
            int k = (int)kd;
            if (ready[k].load(std::memory_order_acquire))
                return;
            if (!ft.n) {
                sp = take<cd>((size_t)TABLE / 2 + 1);
                cy = take<double>((size_t)TABLE);
                if (!sp || !cy || !ft.make(TABLE)) {
                    bad = true;   // (no memory: run() makes it, as before)
                    return;
                }
            }
            float *t = take<float>((size_t)TABLE + 1);
            if (!t) {
                bad = true;
                return;
            }
            fill(ft, sp, cy, k, t);
            float *none = nullptr;
            if (!ready[k].compare_exchange_strong(none, t, std::memory_order_acq_rel))
                ::free(t);   // (another writer made it first)
        };
        one(p[0]);
        if (p[1] >= 0.5)   // run()'s snap: 440 * 2^(st / 12) held to 40..400 Hz
            for (int st = -44; st <= 1; ++st)
                one(dmin(dmax(440.0 * pow(2.0, (double)st / 12), 40.0), 400.0));
        ft.free_all();
        ::free(sp), ::free(cy);
    }
    const float *table(int k) {
        if (k >= 0 && k < KCAP) {
            const float *w = ready[k].load(std::memory_order_acquire);
            if (w)
                return w;
        }
        // not made ahead (no writer warmed these settings): made here
        for (int i = 0; i < ntables; ++i)
            if (table_k[i] == k)
                return tables + (size_t)i * (TABLE + 1);
        if (ntables >= TABLES)
            ntables = 0;   // (Python clears its dict too)
        int slot = ntables++;
        table_k[slot] = k;
        float *t = tables + (size_t)slot * (TABLE + 1);
        fill(fft, spec, cyc, k, t);
        return t;
    }
    void run(const double *p, bool light_on, float *x, int n) override {
        if (light_on != light) {
            light = light_on;
            make_bands(light ? 8 : 16);
        }
        if (p[1] >= 0.5) {
            tracking = true;   // (made the first time, kept after: Python's _PitchTracker)
            double f0 = tr.update(x, n);
            if (f0 > 0) {
                double sn = 440.0 * pow(2.0, pyround(12 * log2(f0 / 440.0)) / 12);
                f = dmin(dmax(sn, 40.0), 400.0);
            }
        } else {
            f = p[0];
        }
        if (!n)
            return;
        const float *t = table((int)(dmin(7500.0, rate * 0.42) / f));
        double nz = p[2];
        for (int i = 0; i < n; ++i)
            noise[i] = rng.normal() * 0.35;
        ob_vocoder(x, y, n, t, TABLE, &phase, 2 * PI * f / rate, TABLE / (2 * PI), nz, noise, bank,
                   bands, sections, bstate, env, estate);
        mixs.set(has_mix ? mix_was : p[3], p[3], n);
        has_mix = true, mix_was = p[3];
        if (!mixs.ramp && mixs.v >= 1.0f) {
            memcpy(x, y, sizeof(float) * (size_t)n);
            return;
        }
        for (int i = 0; i < n; ++i) {
            float mix = mixs.at(i);
            x[i] = x[i] * (1.0f - mix) + y[i] * mix;
        }
    }
};
// The monk vowels' levels in dB at MONK_HZ, one row per vowel ("oo" .. "ee")
const double MONK_DB[11][72] = {
    {-36, -36, -35, -35, -34, -34, -34, -34, -34, -34, -34, -34, -33, -33, -32, -31, -31, -31, -30, -29, -29, -29, -28, -27, -26, -25, -24, -23, -22, -21, -18, -15, -8, -5, -10, -18, -21, -16, -8, -11, -21, -26, -29, -34, -38, -43, -50, -65, -65, -67, -64, -47, -39, -33, -17, -21, -36, -47, -38, -31, -47, -56, -34, -34, -56, -73, -80, -83, -83, -88, -87, -86},
    {-44, -43, -43, -42, -42, -41, -40, -40, -40, -39, -39, -39, -38, -38, -37, -36, -36, -35, -35, -34, -33, -32, -32, -31, -30, -29, -28, -27, -27, -26, -24, -22, -21, -19, -14, -5, -12, -20, -20, -11, -9, -21, -26, -30, -34, -39, -45, -56, -66, -64, -64, -49, -40, -34, -18, -21, -36, -47, -39, -32, -47, -56, -34, -34, -55, -72, -80, -81, -87, -85, -86, -84},
    {-45, -45, -44, -43, -43, -43, -43, -44, -44, -43, -42, -41, -40, -39, -38, -39, -39, -39, -38, -37, -36, -36, -35, -34, -33, -31, -31, -30, -30, -29, -27, -26, -25, -23, -19, -13, -3, -10, -19, -21, -15, -9, -18, -26, -30, -35, -40, -47, -56, -68, -66, -48, -40, -34, -17, -22, -36, -48, -39, -31, -47, -56, -35, -34, -56, -73, -80, -86, -81, -90, -87, -84},
    {-45, -45, -44, -43, -43, -42, -42, -41, -41, -40, -40, -39, -38, -38, -37, -37, -36, -36, -36, -35, -34, -33, -33, -32, -31, -30, -29, -29, -28, -28, -25, -24, -22, -20, -15, -6, -9, -16, -21, -22, -23, -22, -16, -10, -20, -28, -32, -37, -43, -52, -58, -48, -40, -33, -16, -22, -37, -48, -39, -31, -47, -55, -34, -34, -55, -73, -80, -82, -84, -87, -84, -89},
    {-36, -36, -35, -35, -34, -34, -34, -34, -34, -34, -34, -34, -33, -32, -32, -32, -32, -32, -31, -30, -29, -29, -28, -27, -26, -25, -24, -23, -22, -21, -19, -13, -7, -5, -10, -18, -22, -25, -28, -31, -33, -33, -31, -28, -22, -10, -16, -27, -33, -38, -51, -49, -37, -31, -14, -26, -39, -51, -38, -31, -48, -56, -34, -35, -56, -72, -80, -85, -87, -89, -87, -82},
    {-30, -29, -29, -28, -28, -27, -27, -28, -28, -28, -27, -27, -26, -26, -25, -25, -25, -25, -24, -23, -23, -22, -22, -21, -19, -16, -14, -13, -9, -3, -4, -13, -18, -22, -24, -27, -29, -31, -35, -39, -46, -56, -45, -39, -34, -30, -26, -12, -17, -29, -36, -45, -37, -28, -14, -29, -41, -52, -38, -32, -48, -56, -35, -35, -56, -72, -76, -82, -77, -81, -85, -86},
    {-29, -29, -29, -29, -28, -28, -27, -26, -25, -25, -24, -24, -23, -23, -22, -21, -20, -19, -19, -18, -17, -14, -13, -10, -5, -1, -2, -8, -14, -17, -20, -22, -25, -28, -30, -33, -36, -38, -41, -44, -51, -56, -54, -49, -44, -39, -34, -29, -20, -11, -26, -33, -34, -27, -14, -30, -41, -53, -39, -32, -47, -56, -35, -34, -56, -73, -80, -85, -88, -78, -89, -88},
    {-30, -30, -29, -28, -27, -26, -25, -24, -24, -23, -23, -22, -21, -20, -19, -18, -16, -15, -15, -14, -11, -6, -1, 0, -3, -6, -10, -15, -19, -21, -23, -25, -28, -31, -33, -36, -38, -41, -46, -50, -62, -74, -68, -61, -50, -44, -38, -34, -29, -15, -13, -29, -31, -27, -13, -29, -41, -53, -38, -31, -48, -55, -33, -33, -55, -73, -81, -80, -88, -81, -90, -85},
    {-28, -28, -27, -26, -25, -25, -24, -23, -22, -21, -20, -19, -19, -18, -17, -16, -14, -12, -9, -6, -4, -1, 0, -3, -10, -14, -16, -18, -21, -23, -24, -27, -29, -32, -34, -37, -40, -43, -47, -53, -64, -68, -64, -69, -54, -47, -41, -36, -31, -23, -10, -25, -31, -30, -15, -26, -38, -50, -39, -31, -47, -55, -34, -33, -55, -71, -81, -83, -86, -85, -83, -90},
    {-28, -27, -26, -25, -25, -24, -23, -22, -22, -21, -20, -19, -17, -16, -15, -14, -14, -12, -9, -5, -2, 0, -1, -6, -12, -15, -17, -18, -21, -24, -25, -27, -30, -32, -34, -38, -40, -43, -48, -54, -62, -64, -63, -70, -57, -47, -41, -36, -31, -24, -10, -24, -32, -32, -17, -23, -37, -48, -39, -31, -47, -55, -34, -34, -55, -73, -82, -83, -87, -83, -90, -90},
    {-27, -26, -26, -25, -24, -23, -23, -22, -21, -21, -20, -19, -17, -15, -14, -14, -14, -12, -9, -5, -1, 0, -2, -6, -12, -15, -17, -18, -20, -23, -25, -27, -29, -32, -34, -38, -40, -43, -48, -55, -61, -63, -61, -68, -59, -47, -42, -37, -31, -24, -10, -23, -32, -34, -20, -18, -35, -45, -39, -31, -47, -55, -34, -34, -55, -72, -81, -83, -88, -86, -85, -79},
};

// --- Singing monk
const int MONK_SCALE[6] = {0, 3, 5, 7, 10, 12};
struct MonkHz {
    double v[72];
    MonkHz() {
        // numpy.geomspace(60, 9000, 72) as float32, its float32 log, read as doubles
        double a = log10(60.0), b = log10(9000.0);
        for (int i = 0; i < 72; ++i) {
            double h = i == 0 ? 60.0 : i == 71 ? 9000.0 : pow(10.0, (double)i * ((b - a) / 71) + a);
            v[i] = (double)logf(f32(h));
        }
    }
};

const double *monk_loghz() {
    static const MonkHz hz;   // (made once, thread-safe)
    return hz.v;
}

struct Monk : Effect {
    static constexpr double BASE = 130.81, VIB_HZ = 4.7, VIB_DEPTH = 0.015, GLIDE_S = 0.025,
                            HOLD_S = 0.1, GAP_S = 0.12, GATE = 0.004, EE = 6.0, AA = 3.0, II = 5.0,
                            YA_S = 0.05, MOUTH_S = 0.06, PAUSE_S = 0.4, PHRASE_S = 4.0,
                            LONG_HOLD_S = 1.0;
    static constexpr float KNEE = 0.9f;
    Tracker tr;
    int spec_n = 0;
    float *hist = nullptr, *win = nullptr, *fw = nullptr;
    cd *spec = nullptr;
    Fft fft;
    int band_lo = 0, band_hi = 0;   // the bins of 200..3500 Hz
    Filt hiss;
    double phase = 0, vib = 0, f = 0, target = 0, cand = 0, cand_n = 0, home = 0, amp = 0,
           vowel = AA, peak = 0, dip = 0, since = 0, quiet = 1e9;
    i64 heard = 0, filled = 0;
    bool pitched = false;
    double amps[2048], old[2048];
    int count = 0;    // amps' harmonics (0: none yet)
    double *work = nullptr;
    Scratch s;
    float hs[MAXB], wet[MAXB];
    bool alloc() {
        if (!tr.make(rate))
            return false;
        monk_loghz();   // (its table made here, off the audio thread)
        spec_n = 1 << (int)ceil(log2(rate * 0.021));
        hist = take<float>((size_t)spec_n);
        win = take<float>((size_t)spec_n);
        fw = take<float>((size_t)spec_n);
        spec = take<cd>((size_t)spec_n / 2 + 1);
        work = take<double>((size_t)2 * MAXB);
        if (!hist || !win || !fw || !spec || !work || !fft.make(spec_n))
            return false;
        for (int i = 0; i < spec_n; ++i)
            win[i] = f32(0.5 - 0.5 * cos(2.0 * PI * i / (spec_n - 1)));
        band_lo = band_hi = 0;
        for (int k = 0; k <= spec_n / 2; ++k) {
            double hz = (double)k * rate / spec_n;
            if (hz > 200 && !band_lo)
                band_lo = k;
            if (hz < 3500)
                band_hi = k;
        }
        return true;
    }
    ~Monk() override {
        ::free(hist), ::free(win), ::free(fw), ::free(spec), ::free(work);
        fft.free_all();
        tr.free_all();
    }
    void reset(const double *) override {
        tr.clear();
        memset(hist, 0, sizeof(float) * (size_t)spec_n);
        hiss = Filt();
        phase = vib = f = target = cand = cand_n = home = amp = 0;
        vowel = AA;
        peak = dip = since = 0;
        quiet = 1e9;
        heard = filled = 0;
        pitched = false;
        count = 0;
    }
    double note_of(const double *p, double f0) {
        double st = 12 * log2(f0);
        ++heard;
        if (heard == 1)
            home = st;
        else
            home += (st > home ? 1.0 : st < home ? -1.0 : 0.0) *
                    dmax(0.02, 2.0 / pow((double)heard, 0.75));
        double semis = (st - home) * p[1];
        double oct = 12 * floor(semis / 12);
        double best = 0, bd = 1e300;
        for (int i = 0; i < 6; ++i) {
            double v = oct + MONK_SCALE[i], d = fabs(v - semis);
            if (d < bd)
                bd = d, best = v;
        }
        return BASE * pow(2.0, (p[0] + best) / 12);
    }
    double vowel_of() {
        for (int i = 0; i < spec_n; ++i)
            fw[i] = hist[i] * win[i];
        fft.rfft(fw, spec);
        double num = 0, den = 0;
        for (int k = band_lo; k <= band_hi; ++k) {
            double m = std::abs(spec[k]);
            num += (double)k * rate / spec_n * m;
            den += m;
        }
        double c = num / dmax(den, 1e-9);
        double lc = log(dmax(c, 1.0));
        double x0 = log(500.0), x1 = log(900.0), x2 = log(2000.0);
        if (lc <= x0)
            return 1;
        if (lc >= x2)
            return 9;
        if (lc < x1)
            return 1 + (lc - x0) / (x1 - x0) * 2;
        return 3 + (lc - x1) / (x2 - x1) * 6;
    }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        if (n >= spec_n) {
            memcpy(hist, x + (n - spec_n), sizeof(float) * (size_t)spec_n);
        } else {
            memmove(hist, hist + n, sizeof(float) * (size_t)(spec_n - n));
            memcpy(hist + (spec_n - n), x, sizeof(float) * (size_t)n);
        }
        double f0 = tr.update(x, n);
        filled += n;
        if (filled < tr.len)
            f0 = 0.0;
        double level = np_rms32(x, n, wet);
        bool loud = level > GATE;
        peak = dmax(peak, level);
        dip = dmin(dip, level);
        since += (double)n / rate;
        double c = p[3];
        double gap = quiet;
        quiet = loud ? 0.0 : quiet + (double)n / rate;
        bool fresh = loud && ((amp < GATE && (gap >= c * PAUSE_S || f == 0)) ||
                              (since > GAP_S + c * (PHRASE_S - GAP_S) && dip < 0.5 * peak &&
                               level > 2 * dip));
        if (fresh || !loud)
            peak = dip = level;
        if (fresh) {
            since = 0.0;
            pitched = false;
        }
        if (loud && f0 > 0) {
            double note = note_of(p, f0);
            if (f == 0 || fresh || !pitched) {
                pitched = true;
                target = cand = note;
                if (f == 0 || amp < GATE)
                    f = note;
                cand_n = 0.0;
            } else if (note != cand) {
                cand = note, cand_n = (double)n / rate;
            } else if (note != target) {
                cand_n += (double)n / rate;
                if (cand_n >= HOLD_S + c * (LONG_HOLD_S - HOLD_S))
                    target = note;
            }
        } else if (fresh && (f == 0 || amp < GATE)) {
            f = target = cand = BASE * pow(2.0, p[0] / 12);
            cand_n = 0.0;
        }
        if (f == 0) {
            float g = f32(1 - p[4]);
            for (int i = 0; i < n; ++i)
                x[i] = x[i] * g;
            return;
        }
        double goal = loud ? level * 1.4 : 0.0;
        double tau = goal > amp ? 0.011 : 0.015;
        double k = 1 - exp(-(double)n / rate / tau);
        double amp0 = amp;
        amp = amp + k * (goal - amp);
        if (!loud) {
            goal = II;
        } else {
            double v = fabs(vowel_of() - 3) / 4;
            goal = AA + 0.35 * (v < 0 ? 0 : v > 1 ? 1 : v);
            if (since < YA_S)
                goal += (EE - goal) * (1 - since / YA_S);
        }
        vowel += (1 - exp(-(double)n / rate / MOUTH_S)) * (goal - vowel);
        // his voice (ob_buzz, as synth.Monk._sing_native calls it)
        double f_last = target + (f - target) * exp(-((double)n / rate) / GLIDE_S);
        double top = dmin(7000.0, rate * 0.45);
        int kn = imax(1, (int)(top / (f_last * 1.03)));
        if (kn > 2048 || !(phase - phase == 0) || !(vib - vib == 0) || !(f - f == 0)) {
            memset(x, 0, sizeof(float) * (size_t)n);
            return;
        }
        double st[3] = {phase, vib, f};
        double pp[8] = {f, target, GLIDE_S, VIB_HZ, VIB_DEPTH, amp0, amp, vowel};
        double words = p[2];
        const float *add = nullptr;
        if (words > 0) {
            double key[1] = {0.0};
            if (filt_new(hiss, key, 1))
                hiss.none = !butter_sos(hiss.sos, 2, BT_HIGH, 2500, 0, rate);
            filt_run(hiss, x, hs, n, s.a);
            add = hs;
        }
        const double *o = count == kn ? old : nullptr;
        int over = ob_buzz(n, rate, 0, pp, st, kn, o, amps, &MONK_DB[0][0], 11, 72, monk_loghz(),
                           work, work + MAXB, add, f32(2.5 * words), KNEE, wet);
        memcpy(old, amps, sizeof(double) * (size_t)kn);
        count = kn;
        phase = st[0], vib = st[1], f = st[2];
        if (over > 0) {
            for (int i = 0; i < n; ++i) {
                float a = fabsf(wet[i]);
                if (a > KNEE) {
                    float t = tanh32((a - KNEE) / (1.0f - KNEE));
                    float v = KNEE + (1.0f - KNEE) * t;
                    wet[i] = wet[i] < 0 ? -v : v;
                }
            }
        }
        float mix = f32(p[4]);
        if (mix >= 1.0f) {
            memcpy(x, wet, sizeof(float) * (size_t)n);
            return;
        }
        for (int i = 0; i < n; ++i)
            x[i] = x[i] * (1.0f - mix) + wet[i] * mix;
    }
};

// --- Harmony: four pitch shifters on copies of your voice, your own voice held back to meet
// them
struct Harmony : Effect {
    Pitch *sh[4] = {};
    float *line = nullptr;
    int len = 1;
    i64 at = 0;
    double gain[4];
    bool has[4] = {}, started = false, fresh_[4] = {};
    double pv[4][8];
    Glide32 g;
    float held[MAXB], y[MAXB];
    bool alloc() {
        for (auto &s : sh) {
            s = new (std::nothrow) Pitch();
            if (!s)
                return false;
            s->rate = rate;
            s->kind = K_PITCH;
            if (!s->alloc())
                return false;
        }
        double low[8] = {-12, 0, 0, 0, 1, 1, 0, 0};
        sh[0]->reset(low);
        len = imax(1, (int)(sh[0]->latency(low) * rate));
        line = take<float>((size_t)len);
        return line != nullptr;
    }
    ~Harmony() override {
        for (auto *s : sh)
            delete s;
        ::free(line);
    }
    void vals(const double *p, int i) {
        double v[8] = {p[1 + i], 0, 0, 0, 1, 1, 0, 0};
        memcpy(pv[i], v, sizeof v);
    }
    void reset(const double *p) override {
        for (int i = 0; i < 4; ++i) {
            vals(p, i);
            sh[i]->reset(pv[i]);
            has[i] = false;
        }
        memset(line, 0, sizeof(float) * (size_t)len);
        at = 0;
        started = false;
    }
    double latency(const double *) const override { return (double)len / rate; }
    void run(const double *p, bool, float *x, int n) override {
        if (!n)
            return;
        // held = the oldest n of (line + x); line = the newest len of it
        for (int i = 0; i < n; ++i) {
            if (i < len) {
                held[i] = line[(at + i) % len];
            } else {
                held[i] = x[i - len];
            }
        }
        if (n >= len) {
            memcpy(line, x + (n - len), sizeof(float) * (size_t)len);
            at = 0;
        } else {
            for (int i = 0; i < n; ++i)
                line[(at + i) % len] = x[i];
            at = (at + n) % len;
        }
        int cnt = (int)pyround(p[0]);
        double each = p[5] / cnt;
        for (int i = 0; i < 4; ++i) {
            double want = i < cnt ? each : 0.0;
            double was = has[i] ? gain[i] : (started ? 0.0 : want);
            vals(p, i);
            if (want == 0.0 && was == 0.0) {
                if (has[i]) {   // just faded out: clean next time
                    sh[i]->reset(pv[i]);
                    has[i] = false;
                }
                continue;
            }
            g.set(was, want, n);
            has[i] = true, gain[i] = want;
            memcpy(y, x, sizeof(float) * (size_t)n);
            sh[i]->run(pv[i], false, y, n);   // (Harmony never tells its shifters Use less CPU)
            for (int j = 0; j < n; ++j)
                held[j] += y[j] * g.at(j);
        }
        started = true;
        memcpy(x, held, sizeof(float) * (size_t)n);
    }
};

// ------------------------------------------------------------------ the voices that listen
// The animals, Fart, Critter chatter, Drum kit, Whistle, Kazoo, Nasal hum, Arcade melody
// (builtin/animals.py, syllables.py, tunes.py: your voice only listened to, a sound made or
// played back in its place) and the Background (builtin/background.py).
//
// What they play that Python makes: the recorded calls, the made-up drum takes and the
// background loops are Python's arrays, handed over as pointers (a Bank: ob_vfx_bank /
// ob_vc_bank). Python keeps every set it handed over alive for a while after replacing it
// (voicefx/native.py), so a call still playing here never reads freed memory.
//
// Their random numbers (which call, a blip's note, the breath) are this file's own: they
// match Python's by odds, not draw for draw. ob_vfx_still makes every draw a fixed one, as
// the tests' stand-in for numpy's generator does, so the rest is held to Python exactly.

extern "C" int ob_harmonics(const double *ph, i64 n, int count, const double *old,
                            const double *amps, double *wave);

std::atomic<int> g_still{0};
std::atomic<uint64_t> g_seeds{0};

// the tests' fixed "normal" draws: the k-th one
inline double still_z(i64 k) { return sin((double)k * 0.7071 + 0.3); }

struct CRng {
    Rng r;
    i64 k = 0;
    void seed() {
        r.seed(g_seeds.fetch_add(1, std::memory_order_relaxed) * 0x9E3779B97F4A7C15ull ^
               (uint64_t)(uintptr_t)this);
        k = 0;
    }
    static bool still() { return g_still.load(std::memory_order_relaxed) != 0; }
    double z() { return still() ? still_z(k++) : r.normal(); }                 // normal(0, 1)
    double u01() { return still() ? 0.5 : r.uniform(); }                       // random()
    double uni(double a, double b) { return a + (b - a) * (still() ? 0.5 : r.uniform()); }
    int integers(int n) {
        if (n <= 1 || still())
            return 0;
        int v = (int)(r.uniform() * n);
        return v < n ? v : n - 1;
    }
};

// numpy's float64 sum (pairwise, as np_sum32)
double np_sum64(const double *a, int n) {
    if (n < 8) {
        double r = 0.0;
        for (int i = 0; i < n; ++i)
            r += a[i];
        return r;
    }
    if (n <= 128) {
        double r[8];
        for (int j = 0; j < 8; ++j)
            r[j] = a[j];
        int i = 8;
        for (; i < n - (n % 8); i += 8)
            for (int j = 0; j < 8; ++j)
                r[j] += a[i + j];
        double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for (; i < n; ++i)
            res += a[i];
        return res;
    }
    int n2 = n / 2;
    n2 -= n2 % 8;
    return np_sum64(a, n2) + np_sum64(a + n2, n - n2);
}

// numpy.linspace(a, b, n, endpoint=False) in float64, its i-th value
inline double lin_open(double a, double b, int n, int i) {
    double step = (b - a) / (double)n;
    return step == 0.0 ? a + ((double)i / (double)n) * (b - a) : (double)i * step + a;
}

// ------------------------------------------------------------------ what Python hands over

constexpr int MAXCALLS = 256;

struct Bank {
    int count = 0;
    const float *ptr[MAXCALLS];
    i64 len[MAXCALLS];
    int tag[MAXCALLS];
    double level[MAXCALLS];
};

// one writer (Python), one reader (the block): the newest set, triple-buffered
struct Banks {
    Bank box[3];
    std::atomic<int> mid{1};
    int back = 2, front = 0;
    bool put(const i64 *ptrs, const i64 *lens, const int *tags, const double *levels, int count) {
        if (count < 0 || count > MAXCALLS || (count && (!ptrs || !lens || !tags || !levels)))
            return false;
        for (int i = 0; i < count; ++i)
            if (!ptrs[i] || lens[i] < 1 || tags[i] < 0 || !(levels[i] - levels[i] == 0.0))
                return false;
        Bank &b = box[back];
        b.count = count;
        for (int i = 0; i < count; ++i) {
            b.ptr[i] = reinterpret_cast<const float *>((uintptr_t)ptrs[i]);
            b.len[i] = lens[i];
            b.tag[i] = tags[i];
            b.level[i] = levels[i];
        }
        int old = mid.exchange(back | 4, std::memory_order_acq_rel);
        back = old & 3;
        return true;
    }
    const Bank &take() {
        int m = mid.load(std::memory_order_acquire);
        if (m & 4) {
            m = mid.exchange(front, std::memory_order_acq_rel);
            front = m & 3;
        }
        return box[front];
    }
};

// The harmonics' levels at f through a mouth with these peaks (rows of
// float32 centre Hz, width Hz, gain), the highs rolling off
void formants(const double *f, int k, const float *peaks, int rows, double *out) {
    for (int i = 0; i < k; ++i) {
        double res = 0.0;
        for (int r = 0; r < rows; ++r) {
            const float *q = peaks + 3 * r;
            double d = (f[i] - (double)q[0]) / (double)(0.5f * q[1]);
            double v = (double)q[2] / (1.0 + d * d);
            res = r == 0 ? v : res + v;
        }
        out[i] = (res + 0.02) / sqrt(1.0 + f[i] / 4000.0);
    }
}

// Shots: sounds made whole played out block by block
struct Shot {
    const float *buf;
    i64 len;
    double pos, gain, age, step;
};

struct Shots {
    Shot v[32];
    int count = 0;
    void start(const float *buf, i64 len, double gain, double step) {
        if (count == 32) {
            memmove(v, v + 1, sizeof(Shot) * 31);
            --count;
        }
        v[count++] = Shot{buf, len, 0.0, gain, 0.0, step};
    }
    void louder(double want, double until) {
        for (int i = 0; i < count; ++i)
            if (v[i].age < until)
                v[i].gain = dmax(v[i].gain, want);
    }
    // out (n, zeroed) += every shot's next n samples
    void run(float *out, int n, int rate) {
        int keep = 0;
        for (int i = 0; i < count; ++i) {
            Shot s = v[i];
            float g = f32(s.gain);
            if (s.step == 1.0) {
                i64 p = (i64)s.pos;
                i64 m = s.len - p;
                if (m > n)
                    m = n;
                for (i64 j = 0; j < m; ++j)
                    out[j] += s.buf[p + j] * g;
            } else {
                double end = (double)(s.len - 1);
                for (int j = 0; j < n; ++j) {
                    double idx = s.pos + s.step * (double)j;
                    if (!(idx < end))
                        break;
                    i64 i0 = (i64)idx;
                    float fr = f32(idx - (double)i0);
                    out[j] += (s.buf[i0] * (1.0f - fr) + s.buf[i0 + 1] * fr) * g;
                }
            }
            s.pos = s.pos + s.step * (double)n;
            s.age += (double)n / rate;
            if (s.pos < (double)(s.len - 1))
                v[keep++] = s;
        }
        count = keep;
    }
};

// --- the critters

enum { V_CAT, V_DOG, V_GOAT, V_SHEEP, V_COW, V_DUCK, V_PIG, V_FARM, V_FART, V_CHATTER, V_DRUMS,
       V_WHISTLE, V_KAZOO, V_NASAL, V_ARCADE };

// their mouths, float32 like Python's: rows of three (centre Hz, width Hz, gain)
const float CAT_MOUTHS[3 * 9] = {450, 250, 0.6f, 2700, 500, 1.0f, 4200, 700, 0.5f,
                                 1200, 400, 1.0f, 2100, 500, 0.8f, 4300, 700, 0.5f,
                                 600, 300, 1.0f, 1300, 400, 0.6f, 3800, 700, 0.3f};
const float DOG_MOUTHS[2 * 9] = {350, 200, 1.0f, 800, 300, 0.6f, 2400, 600, 0.2f,
                                 750, 300, 1.0f, 1350, 400, 0.9f, 2700, 600, 0.4f};
const float FART_MOUTHS[2 * 9] = {220, 200, 1.0f, 550, 300, 0.6f, 1400, 500, 0.25f,
                                  300, 250, 1.0f, 800, 400, 0.5f, 1800, 600, 0.2f};
const float CHAT_VOWELS[5 * 9] = {1100, 400, 1.0f, 1900, 500, 0.7f, 3600, 700, 0.3f,
                                  650, 300, 1.0f, 2600, 500, 0.8f, 3900, 700, 0.3f,
                                  450, 250, 0.8f, 3200, 500, 1.0f, 4300, 700, 0.4f,
                                  700, 300, 1.0f, 1200, 400, 0.6f, 3300, 700, 0.2f,
                                  450, 250, 1.0f, 1000, 400, 0.5f, 3100, 700, 0.15f};
const float KAZOO_PEAKS[4 * 3] = {550, 300, 0.5f, 1250, 450, 1.0f, 2600, 700, 0.8f,
                                  4200, 1200, 0.35f};
const float NASAL_PEAKS[3 * 3] = {300, 130, 1.2f, 1050, 260, 1.0f, 2350, 450, 0.45f};
const double PENTA[5] = {0.0, 2, 4, 7, 9};
const int MELODY[16] = {0, 7, 12, 10, 7, 5, 7, 3, 0, 3, 7, 10, 12, 10, 7, 5};
// the Farm's: whose call each tag is (goat duck pig sheep cow, then the cowbell and donkey)
const double FARM_HOLD[7] = {0.6, 0.18, 0.22, 0.65, 0.8, 0.2, 2.5};
const double FARM_OFTEN[2] = {0.12, 0.08};
// the Drum kit's: a recording's loudness against a made-up drum's
const double REC_LEVEL[4] = {0.6, 0.6, 0.6, 0.35};

enum { CALL_CAT, CALL_DOG, CALL_FART };
enum { VOICE_PLAIN, VOICE_DOG, VOICE_LONG, VOICE_FART };

struct CritCfg {
    double base, hold, gap, open, close, rise, fall, vib_hz, vib_depth, breath, b_lo, b_hi, top;
    const float *mouths;
    int rows;
    double bark, again, drop;
    int call, voice;
};

CritCfg crit_cfg(int v) {
    // _Critter's defaults, then each class's own (as the critters' settings)
    CritCfg c{500, 0.3, 0.12, 0.14, 0.22, 3.0, -6.0, 6.0, 0.012, 0.05, 2000, 7000, 9000,
              CAT_MOUTHS, 3, 0.18, 0.32, -5.0, CALL_CAT, VOICE_PLAIN};
    switch (v) {
    case V_CAT: c.base = 560, c.hold = 0.6, c.gap = 0.35; break;
    case V_GOAT: c.base = 420, c.hold = 0.6, c.gap = 0.35, c.vib_hz = 9.0, c.vib_depth = 0.05,
                 c.voice = VOICE_LONG; break;
    case V_SHEEP: c.base = 300, c.hold = 0.65, c.gap = 0.35, c.vib_hz = 7.0, c.vib_depth = 0.03,
                  c.voice = VOICE_LONG; break;
    case V_COW: c.base = 140, c.hold = 0.8, c.gap = 0.45, c.open = 0.3, c.close = 0.35,
                c.rise = 2.0, c.fall = -4.0, c.voice = VOICE_LONG; break;
    case V_FARM: c.base = 300, c.hold = 0.2, c.gap = 0.35, c.vib_hz = 7.0, c.vib_depth = 0.03,
                 c.voice = VOICE_LONG; break;
    case V_DOG: case V_DUCK: case V_PIG:
        c.base = 330, c.hold = 0.18, c.mouths = DOG_MOUTHS, c.rows = 2, c.breath = 0.3,
        c.b_lo = 500, c.b_hi = 3500, c.top = 6000, c.vib_depth = 0.0, c.call = CALL_DOG,
        c.voice = VOICE_DOG;
        if (v == V_DUCK)
            c.base = 500, c.hold = 0.18, c.bark = 0.14, c.again = 0.26;
        if (v == V_PIG)
            c.base = 200, c.hold = 0.22, c.bark = 0.2, c.again = 0.34;
        break;
    case V_FART: c.base = 75, c.hold = 0.14, c.mouths = FART_MOUTHS, c.rows = 2, c.breath = 0.35,
                 c.b_lo = 150, c.b_hi = 1500, c.top = 3000, c.vib_depth = 0.0, c.call = CALL_FART,
                 c.voice = VOICE_FART; break;
    case V_WHISTLE: c.base = 1250, c.vib_hz = 5.2, c.vib_depth = 0.006; break;
    case V_KAZOO: c.base = 1.0, c.vib_hz = 5.0, c.vib_depth = 0.004; break;
    case V_NASAL: c.base = 125, c.vib_hz = 4.2, c.vib_depth = 0.007; break;
    case V_ARCADE: c.base = 440, c.vib_hz = 6.0, c.vib_depth = 0.004; break;
    default: break;
    }
    return c;
}

constexpr double GATE = 0.004, MOST = 0.2, SETTLE_S = 0.04, MOUTH_S = 0.015, TUNE_S = 0.15,
                 SWAP_S = 0.015, FOLLOW_ST = 7.0, PAUSE_S = 0.4, PHRASE_S = 4.0, CALL_RMS = 0.1,
                 CALL_RATE = 48000.0;
constexpr int MAXH = 2048;   // ob_buzz's most harmonics
constexpr int SPEC = 1024;   // the Drum kit's spectrum
constexpr int POOL = 8;      // Critter chatter's blips in flight

struct Crit : Effect {
    int var = 0;
    CritCfg cfg;
    Banks bank;
    CRng rng;
    Tracker tr;
    i64 filled = 0, heard = 0;
    double home = 0, rel = 0, level = 0, peak = 0, dip = 0, since = 1e9, quiet = 1e9, gap = 1e9;
    bool talking = false;
    double phase = 0, vib = 0, f = 0, amp = 0, mouth = 0;
    int namps = 0;                       // 0: no last block's levels (None)
    double amps_old[MAXH], amps_new[MAXH], fk[MAXH];
    double st3[3] = {0, 0, 0};
    double mouths_d[3 * 9];
    Filt breath, words;
    // recorded calls: [samples, position, step, gain, fade]
    struct Play {
        const float *rec;
        i64 len;
        double pos, step, gain;
        i64 fade;
    } playing[16];
    int nplay = 0;
    double played = 1e9, hold = 0.3;
    int last = -1, last_kind = -1;
    double held = 0;                     // Cat's / Fart's
    double jit = 0, sub_phase = 0, flap = 0;
    // Critter chatter
    Shots shots;
    double clock = 0, last_start = -1e9, free_at = 0;
    bool pending = false;
    float *pool[POOL] = {};
    int pool_len = 0, pool_at = 0;
    double *bph = nullptr, *bwave = nullptr;
    // Drum kit
    float hist[SPEC], win[SPEC], tw[SPEC], s2[SPEC / 2 + 1];
    double fr[SPEC / 2 + 1], fs[SPEC / 2 + 1];
    cd spec[SPEC / 2 + 1];
    Fft fft;
    double hit_at = 0, run_loud = 0, quiet_s = 0;
    int run_hits = 0;
    // tunes
    bool has_st = false;
    double st = 0, voiced = 0;
    int note_idx = -1;
    double note_age = 0, step_at = 0;
    // a block's work
    float a[MAXB], c[MAXB], d[MAXB], sq[MAXB];
    double w0[MAXB], w1[MAXB], ph[MAXB], fa[MAXB];

    Banks *banks() override { return &bank; }

    bool alloc() {
        cfg = crit_cfg(var);
        for (int i = 0; i < cfg.rows * 9; ++i)
            mouths_d[i] = (double)cfg.mouths[i];
        if (!tr.make(rate))
            return false;
        if (var == V_CHATTER) {
            pool_len = (int)(0.1 * rate) + 16;
            for (float *&p : pool)
                if (!(p = take<float>((size_t)pool_len)))
                    return false;
            bph = take<double>((size_t)pool_len);
            bwave = take<double>((size_t)pool_len);
            if (!bph || !bwave)
                return false;
        }
        if (var == V_DRUMS) {
            if (!fft.make(SPEC))
                return false;
            for (int j = 0; j < SPEC; ++j) {   // np.hanning: 0.5 + 0.5 cos(pi n / (M - 1))
                double nn = (double)(1 - SPEC + 2 * j);
                win[j] = f32(0.5 + 0.5 * cos(PI * nn / (double)(SPEC - 1)));
            }
            double val = 1.0 / ((double)SPEC * (1.0 / (double)rate));
            for (int k = 0; k <= SPEC / 2; ++k)
                fr[k] = (double)k * val;
        }
        return true;
    }
    ~Crit() override {
        tr.free_all();
        for (float *p : pool)
            ::free(p);
        ::free(bph), ::free(bwave);
        fft.free_all();
    }

    void reset(const double *) override {
        rng.seed();
        tr.clear();
        filled = heard = 0;
        home = rel = level = peak = dip = 0;
        since = gap = 1e9;
        quiet = var == V_CAT || var == V_GOAT || var == V_SHEEP || var == V_COW || var == V_FARM
                    ? 0.0 : 1e9;   // (Cat sets its own)
        talking = false;
        phase = vib = f = amp = mouth = 0;
        namps = 0;
        st3[0] = st3[1] = st3[2] = 0;
        breath = Filt();
        words = Filt();
        nplay = 0;
        played = 1e9;
        hold = cfg.hold;
        last = last_kind = -1;
        held = jit = sub_phase = flap = 0;
        shots.count = 0;
        clock = 0, last_start = -1e9, free_at = 0, pending = false;
        memset(hist, 0, sizeof hist);
        hit_at = run_loud = quiet_s = 0;
        run_hits = 0;
        has_st = false;
        st = voiced = 0;
        note_idx = -1;
        note_age = step_at = 0;
    }

    double sec(int n) const { return (double)n / rate; }

    // _Critter._listen: your loudness and pitch this block; true when a syllable starts
    bool listen(const float *x, int n) {
        double lv = np_rms32(x, n, sq);
        bool loud = lv > GATE;
        // the pitch is only read while you're loud (here and run_tune's `talking`): a quiet
        // block just goes into the tracker's history, so the first word after it is right
        double f0 = 0.0;
        if (loud) {
            f0 = tr.update(x, n);
        } else {
            tr.feed(x, n);
            tr.f0 = 0.0;
        }
        filled += n;
        if (filled < tr.len)
            f0 = 0.0;
        peak = dmax(peak, lv);
        dip = dmin(dip, lv);
        since += sec(n);
        bool fresh = loud && (!talking || (since > cfg.gap && dip < 0.5 * peak && lv > 2 * dip));
        if (fresh || !loud)
            peak = dip = lv;
        if (loud) {
            gap = !talking ? quiet : 0.0;
            quiet = 0.0;
        } else {
            quiet += sec(n);
        }
        talking = loud;
        if (fresh)
            since = 0.0;
        if (loud && f0 > 0 && since >= SETTLE_S) {
            double s = 12 * log2(f0);
            heard += 1;
            if (heard == 1) {
                home = s;
            } else {
                double sg = s > home ? 1.0 : s < home ? -1.0 : 0.0;
                home += sg * dmax(0.02, 2.0 / pow((double)heard, 0.75));
            }
            rel = dmin(dmax(s - home, -12.0), 12.0);
        }
        double tau = lv > level ? 0.01 : 0.04;
        level += (1 - exp(-(double)n / rate / tau)) * (lv - level);
        if (var == V_FART)   // (Fart._listen: how long this syllable's been held)
            held = talking && !fresh ? held + sec(n) : 0.0;
        return fresh;
    }

    void mixed(float *x, const float *wet, int n, float m) {
        if (m >= 1.0f) {
            memcpy(x, wet, sizeof(float) * (size_t)n);
            return;
        }
        float k = 1.0f - m;
        for (int i = 0; i < n; ++i)
            x[i] = x[i] * k + wet[i] * m;
    }

    void run(const double *p, bool, float *x, int n) override {
        if (n <= 0)
            return;
        switch (var) {
        case V_CHATTER: run_chatter(p, x, n); break;
        case V_DRUMS: run_drums(p, x, n); break;
        case V_WHISTLE: case V_KAZOO: case V_NASAL: run_tune(p, x, n); break;
        case V_ARCADE: run_arcade(p, x, n); break;
        default: run_animal(p, x, n); break;
        }
    }

    // ---- the animals and Fart

    bool has_recs(const Bank &b) const {
        if (var != V_FARM)
            return b.count > 0;
        for (int i = 0; i < b.count; ++i)
            if (b.tag[i] >= 0 && b.tag[i] < 5)
                return true;
        return false;
    }

    void call(double s, bool loud, double r, double dt, double &semis, double &gain,
              double &mo) {
        if (s > 1e8) {
            semis = r, gain = 0.0, mo = 0.0;
            return;
        }
        if (cfg.call == CALL_CAT) {
            if (loud) {
                quiet = 0.0;
                double o = dmin(s / cfg.open, 1.0);
                held = o;
                semis = r + cfg.rise * o, gain = 0.35 + 0.65 * dmin(s / 0.03, 1.0), mo = o;
                return;
            }
            quiet += dt;
            double cc = dmin(quiet / cfg.close, 1.0);
            semis = r + cfg.rise * held + cfg.fall * cc, gain = 1.0 - cc,
            mo = held + (2 - held) * dmin(1.5 * cc, 1.0);
        } else if (cfg.call == CALL_DOG) {
            if (loud && s >= cfg.again)
                since = s = fmod(s, cfg.again);
            double b = s / cfg.bark;
            if (b >= 1) {
                semis = r + cfg.drop, gain = 0.0, mo = 1.0;
                return;
            }
            double attack = dmin(s / 0.006, 1.0);
            gain = attack * (b < 0.25 ? 1.0 : exp(-(b - 0.25) * 4.5)) * 1.6;
            jit = dmin(dmax(jit + rng.z() * 0.35, -0.8), 0.8);
            semis = r + 2.0 + cfg.drop * b + jit, mo = dmin(s / 0.03, 1.0);
        } else {
            const double FART_S = 0.3;
            if (loud) {
                gain = dmin(s / 0.01, 1.0);
            } else {
                gain = s < FART_S ? dmax(0.0, 1.0 - (s - held) / 0.08) : 0.0;
                gain = dmin(gain, dmax(0.0, 1.0 - s / FART_S * 0.5));
            }
            flap = dmin(dmax(flap + rng.z() * 0.5, -2.5), 2.5);
            semis = r - 3.0 * dmin(s / 0.4, 1.0) + flap, gain = gain * 1.4,
            mo = dmin(s / 0.1, 1.0);
        }
    }

    void run_animal(const double *p, float *x, int n) {
        bool fresh = listen(x, n);
        const Bank &b = bank.take();
        if (has_recs(b)) {
            play(p, b, x, n, fresh);
            return;
        }
        double semis, gain, mo;
        call(since, talking, rel * p[1], sec(n), semis, gain, mo);
        double f_goal = cfg.base * pow(2.0, (p[0] + semis) / 12);
        double a_goal = gain * dmin(level, MOST) * 1.4;
        float mix = f32(p[4]);
        if (amp < 1e-5 && a_goal < 1e-5) {
            amp = 0.0;
            namps = 0;
            float k = 1.0f - mix;
            for (int i = 0; i < n; ++i)
                x[i] = x[i] * k;
            return;
        }
        double f0 = f != 0.0 ? f : f_goal;
        f = f_goal;
        double amp0 = amp;
        amp = a_goal;
        mouth += (1 - exp(-(double)n / rate / MOUTH_S)) * (mo - mouth);
        int kn = imax(1, (int)(dmin(cfg.top, rate * 0.45) / (f_goal * 1.03)));
        if (kn > MAXH)
            kn = MAXH;
        // ob_buzz kind 1
        double pp[8] = {f0, f_goal, 1.0, cfg.vib_hz, cfg.vib_depth, amp0, amp, mouth};
        st3[0] = phase, st3[1] = vib;
        ob_buzz(n, rate, 1, pp, st3, kn, namps == kn ? amps_old : nullptr, amps_new, mouths_d,
                cfg.rows, 9, nullptr, w0, w1, nullptr, 0.0f, 2.0f, nullptr);
        memcpy(amps_old, amps_new, sizeof(double) * (size_t)kn);
        namps = kn;
        phase = st3[0], vib = st3[1];
        // the breath
        for (int i = 0; i < n; ++i)
            a[i] = f32(rng.z());
        if (breath.nkey < 0) {
            double key = 1.0;
            filt_new(breath, &key, 1);
            breath.none = !butter_sos(breath.sos, 2, BT_BAND, cfg.b_lo,
                                      dmin(cfg.b_hi, 0.45 * rate), rate);
        }
        filt_run(breath, a, a, n, c);
        float bk = f32(2 * cfg.breath);
        switch (cfg.voice) {
        case VOICE_PLAIN:
            for (int i = 0; i < n; ++i)
                a[i] = f32((w0[i] + (double)(a[i] * bk)) * w1[i]);
            break;
        case VOICE_DOG: {
            // rough: a growl an octave down under it, then pushed into a soft clip
            double step = PI * f / rate, cs = 0.0, phv = 0.0;
            for (int i = 0; i < n; ++i) {
                cs += step;
                phv = sub_phase + cs;
                float sn = 0.5f * f32(sin(phv));
                double rough = w0[i] + (double)sn * (1.0 + 0.5 * w0[i]);
                float vv = f32(tanh(rough * (double)1.6f)) * 0.9f;
                a[i] = f32((double)(vv + a[i] * bk) * w1[i]);
            }
            sub_phase = fmod(phv, 2 * PI);
            break;
        }
        case VOICE_LONG:
            for (int i = 0; i < n; ++i) {
                float vv = f32(2.5 * tanh(w0[i] * (double)0.4f));
                a[i] = f32((double)(vv + a[i] * bk) * w1[i]);
            }
            break;
        default: {   // Fart: the buzz chopped by a fast, uneven flutter, then pushed rough
            double step = 2 * PI * 28 / rate, cs = 0.0;
            double u = rng.uni(0.0, 2 * PI);
            for (int i = 0; i < n; ++i) {
                cs += step;
                float fl = f32(0.6 + 0.4 * sin(cs + u));
                float vv = f32(tanh(w0[i] * (double)fl * (double)1.8f));
                a[i] = f32((double)(vv + a[i] * bk) * w1[i]);
            }
            break;
        }
        }
        mixed(x, a, n, mix);
    }

    double stepf(const double *p) const {
        double s = p[0] + dmin(dmax(rel * p[1], -FOLLOW_ST), FOLLOW_ST);
        return pow(2.0, s / 12) * CALL_RATE / rate;
    }

    int pick(const Bank &b) {
        if (var != V_FARM) {
            int k = rng.integers(b.count);
            if (b.count > 1 && k == last)
                k = (k + 1) % b.count;
            return k;
        }
        bool have[7] = {};
        for (int i = 0; i < b.count; ++i)
            if (b.tag[i] >= 0 && b.tag[i] < 7)
                have[b.tag[i]] = true;
        double roll = rng.u01();
        int kind = -1;
        for (int e = 0; e < 2; ++e) {
            if (have[5 + e] && roll < FARM_OFTEN[e]) {
                kind = 5 + e;
                break;
            }
            roll -= FARM_OFTEN[e];
        }
        if (kind < 0) {
            int animals[5], na = 0;
            for (int t = 0; t < 5; ++t)
                if (have[t])
                    animals[na++] = t;
            int j = rng.integers(na);
            kind = animals[j];
            if (na > 1 && kind == last_kind)
                kind = animals[(j + 1) % na];
        }
        last_kind = kind;
        hold = FARM_HOLD[kind];
        int picks[MAXCALLS], np_ = 0;
        for (int i = 0; i < b.count; ++i)
            if (b.tag[i] == kind)
                picks[np_++] = i;
        return picks[rng.integers(np_)];
    }

    // _Critter._play: the recorded calls
    void play(const double *p, const Bank &b, float *x, int n, bool fresh) {
        played += sec(n);
        bool idle = nplay == 0;
        double cc = p[2];
        double hold_now = hold + cc * (PHRASE_S - hold);
        bool phrase = fresh && gap >= cc * PAUSE_S && played >= hold;
        if (talking && (fresh || idle) && (played >= hold_now || phrase)) {
            i64 cut = (i64)(SWAP_S * rate);
            for (int i = 0; i < nplay; ++i)
                if (playing[i].fade > cut)
                    playing[i].fade = cut;
            int k = pick(b);
            last = k, played = 0.0;
            if (nplay == 16) {
                memmove(playing, playing + 1, sizeof(Play) * 15);
                --nplay;
            }
            playing[nplay++] = Play{b.ptr[k], b.len[k], 0.0, stepf(p), 0.0, (i64)1 << 30};
        }
        double want = dmin(dmax(level, GATE), MOST) / CALL_RMS;
        memset(a, 0, sizeof(float) * (size_t)n);
        int keep = 0;
        const i64 NEVER = (i64)1 << 30;
        for (int i = 0; i < nplay; ++i) {
            Play v = playing[i];
            if (v.pos < TUNE_S * CALL_RATE) {
                v.gain = dmax(v.gain, want);
                v.step = stepf(p);
            }
            double end = (double)(v.len - 1);
            int m = 0;
            float g0 = f32(v.gain);
            for (; m < n; ++m) {
                double idx = v.pos + v.step * (double)m;
                if (!(idx < end))
                    break;
                i64 i0 = (i64)idx;
                float fr_ = f32(idx - (double)i0);
                float seg = v.rec[i0] * (1.0f - fr_) + v.rec[i0 + 1] * fr_;
                float g = g0;
                if (v.fade < NEVER) {
                    double r = (double)(v.fade - m) / (SWAP_S * rate);
                    g = f32((double)g0 * dmin(dmax(r, 0.0), 1.0));
                }
                a[m] += seg * g;
            }
            v.pos = v.pos + v.step * (double)n;
            v.fade = v.fade < NEVER ? v.fade - n : v.fade;
            if (m == n && v.fade > 0)
                playing[keep++] = v;
        }
        nplay = keep;
        mixed(x, a, n, f32(p[4]));
    }

    // ---- Critter chatter

    // _blip: a new blip into a free pool slot; its samples and length
    const float *blip(const double *p, int &m, double &secs) {
        secs = rng.uni(0.05, 0.1);
        m = imax(16, (int)(secs * rate));
        if (m > pool_len)
            m = pool_len;
        double semis = p[0] + dmin(dmax(rel * p[1] * 1.5, -12.0), 12.0);
        semis += rng.uni(-2.0, 2.0);
        double notes[6];
        double base = 12 * floor(semis / 12);
        for (int i = 0; i < 5; ++i)
            notes[i] = base + PENTA[i];
        notes[5] = notes[0] + 12;
        int best = 0;
        for (int i = 1; i < 6; ++i)
            if (fabs(notes[i] - semis) < fabs(notes[best] - semis))
                best = i;
        double f0 = 600.0 * pow(2.0, notes[best] / 12);
        double cs = 0.0;
        for (int i = 0; i < m; ++i) {
            double t = (double)i / rate;
            double fi = f0 * pow(2.0, (1.0 - 2.5 * t / secs) / 12);
            cs += 2 * PI * fi / rate;
            bph[i] = cs;
        }
        double top = dmin(7000.0, 0.45 * rate);
        int kc = imax(1, (int)(top / (f0 * 1.1)));
        if (kc > MAXH)
            kc = MAXH;
        for (int k = 0; k < kc; ++k)
            fk[k] = (double)(k + 1) * f0;
        int vowel = rng.integers(5);
        formants(fk, kc, CHAT_VOWELS + 9 * vowel, 3, amps_new);
        ob_harmonics(bph, m, kc, amps_new, amps_new, bwave);
        int at = imax(1, (int)(0.006 * rate)), r = imax(1, (int)(0.35 * m));
        for (int i = 0; i < m; ++i) {
            double env = 1.0;
            if (i >= m - r) {
                int j = i - (m - r);
                double ang = r > 1 ? (j == r - 1 ? PI : (double)j * (PI / (double)(r - 1))) : 0.0;
                env = 0.5 + 0.5 * cos(ang);
            } else if (i < at) {
                env = at > 1 ? (i == at - 1 ? 1.0 : (double)i * (1.0 / (double)(at - 1))) : 0.0;
            }
            bwave[i] *= env;
            bph[i] = bwave[i] * bwave[i];
        }
        double rms = sqrt(np_sum64(bph, m) / (double)m);
        double div = dmax(rms, 1e-9);
        float *out = pool[pool_at];
        pool_at = (pool_at + 1) % POOL;
        for (int i = 0; i < m; ++i)
            out[i] = f32(bwave[i] / div);
        return out;
    }

    // the syllables' mix
    void shot_mix(float *x, int n, float m) {
        for (int i = 0; i < n; ++i)
            a[i] = 0.0f;
        if (shots.count)
            shots.run(a, n, rate);
        for (int i = 0; i < n; ++i)
            a[i] = tanh32(a[i]);
        mixed(x, a, n, m);
    }

    void run_chatter(const double *p, float *x, int n) {
        bool fresh = listen(x, n);
        clock += sec(n);
        double want = dmin(dmax(level, GATE), MOST) * 1.6;
        if (fresh && clock - last_start >= 0.05)
            pending = true;
        bool first = pending && (since >= 0.05 || !talking);
        if (first || (talking && !pending && clock >= free_at)) {
            pending = false;
            int m;
            double secs;
            const float *buf = blip(p, m, secs);
            shots.start(buf, m, want, 1.0);
            last_start = clock;
            free_at = clock + secs + 0.012;
        }
        shots.louder(want, 0.03);
        shot_mix(x, n, f32(p[2]));
    }

    // ---- Drum kit

    enum { KICK, SNARE, HAT, CRASH };

    void hit(const Bank &b, const double *p, int drum, double want) {
        int idx[MAXCALLS], cnt = 0;
        for (int i = 0; i < b.count; ++i)
            if (b.tag[i] == drum)
                idx[cnt++] = i;
        if (cnt) {
            double step = pow(2.0, p[0] / 12) * CALL_RATE / rate;
            int k = idx[rng.integers(cnt)];
            shots.start(b.ptr[k], b.len[k], want * REC_LEVEL[drum] / CALL_RMS, step);
            return;
        }
        for (int i = 0; i < b.count; ++i)
            if (b.tag[i] == 4 + drum)
                idx[cnt++] = i;
        if (cnt) {
            int k = idx[rng.integers(cnt)];
            shots.start(b.ptr[k], b.len[k], want, 1.0);
        }
    }

    int which() {
        for (int j = 0; j < SPEC; ++j)
            tw[j] = hist[j] * win[j];
        fft.rfft(tw, spec);
        const int bins = SPEC / 2 + 1;
        for (int k = 0; k < bins; ++k) {
            float mag = hypotf((float)spec[k].real(), (float)spec[k].imag());
            s2[k] = mag * mag;
        }
        double total = (double)np_sum32(s2, bins);
        if (total < 1e-12)
            return KICK;
        for (int k = 0; k < bins; ++k)
            fs[k] = fr[k] * (double)s2[k];
        double centre = np_sum64(fs, bins) / total;
        float lowbuf[SPEC / 2 + 1];
        int nl = 0;
        for (int k = 0; k < bins; ++k)
            if (fr[k] < 300)
                lowbuf[nl++] = s2[k];
        double low = (double)(np_sum32(lowbuf, nl) / (float)total);
        if (centre > 3800)
            return HAT;
        if (centre > 1600 || low < 0.12)
            return SNARE;
        return KICK;
    }

    void run_drums(const double *p, float *x, int n) {
        if (n >= SPEC) {
            memcpy(hist, x + (n - SPEC), sizeof hist);
        } else {
            memmove(hist, hist + n, sizeof(float) * (size_t)(SPEC - n));
            memcpy(hist + (SPEC - n), x, sizeof(float) * (size_t)n);
        }
        bool fresh = listen(x, n);
        const Bank &b = bank.take();
        double want = dmin(dmax(level, GATE), MOST) * 1.5;
        if (fresh)
            hit_at = 0.0;
        bool again = talking && since - hit_at >= 0.3;
        if (fresh || again) {
            hit(b, p, which(), want);
            hit_at = since;
            run_hits += 1;
            run_loud = dmax(run_loud, want);
        }
        quiet_s = talking ? 0.0 : quiet_s + sec(n);
        if (quiet_s >= 0.2 && run_hits) {
            if (run_hits >= 3)
                hit(b, p, CRASH, run_loud * 0.7);
            run_hits = 0, run_loud = 0.0;
        }
        shots.louder(want, 0.03);
        shot_mix(x, n, f32(p[1]));
    }

    // ---- the tunes

    // the glide, vibrato and phase of a held tone from st0 to st across the block (into ph);
    // the last pitch in Hz
    double tone_phase(double st0, int n) {
        double dt = sec(n);
        dglide(st0, st, n, fa);
        double cs = 0.0, fl = 0.0;
        for (int i = 0; i < n; ++i) {
            double t = (double)(i + 1) / rate;
            double fi = cfg.base * pow(2.0, fa[i] / 12);
            fi = fi * (1 + cfg.vib_depth * sin(vib + 2 * PI * cfg.vib_hz * t));
            cs += 2 * PI * fi / rate;
            ph[i] = phase + cs;
            fl = fi;
        }
        vib = fmod(vib + 2 * PI * cfg.vib_hz * dt, 2 * PI);
        phase = fmod(ph[n - 1], 2 * PI);
        return fl;
    }

    // _harmonics of ph with levels amps_new[:kc], gliding from the last block's
    void harm(int kc, int n) {
        const double *old = namps == kc ? amps_old : amps_new;
        ob_harmonics(ph, n, kc, old, amps_new, w0);
        memcpy(amps_old, amps_new, sizeof(double) * (size_t)kc);
        namps = kc;
    }

    // the tune's sound into a (float32)
    void sound(double fl, const float *x, int n) {
        if (var == V_WHISTLE) {
            for (int i = 0; i < n; ++i)
                d[i] = f32(rng.z());
            if (breath.nkey < 0) {
                double key = 2.0;
                filt_new(breath, &key, 1);
                breath.none = !butter_sos(breath.sos, 2, BT_BAND, dmin(1500.0, 0.3 * rate),
                                          dmin(7000.0, 0.45 * rate), rate);
            }
            filt_run(breath, d, d, n, c);
            const float ka = f32(0.12 * 2.5);
            for (int i = 0; i < n; ++i) {
                double tone = sin(ph[i]) + 0.05 * sin(2 * ph[i]);
                a[i] = f32(tone * 1.4 + (double)(d[i] * ka));
            }
            return;
        }
        if (var == V_ARCADE) {
            double top = dmin(7000.0, rate * 0.45);
            int kc = imax(1, imin(7, (int)(top / dmax(fl * 1.03, 1.0))));
            float am[7], s = 0.0f;
            for (int k = 0; k < kc; ++k) {
                int kk = k + 1;
                am[k] = kk % 2 == 1 ? f32(1.0 / kk) : 0.0f;
                s += am[k] * am[k];
            }
            double norm = sqrt(0.5 * (double)s);
            for (int k = 0; k < kc; ++k)
                amps_new[k] = (double)am[k] / norm;
            harm(kc, n);
            for (int i = 0; i < n; ++i)
                a[i] = f32(w0[i]);
            (void)x;
            return;
        }
        bool kazoo = var == V_KAZOO;
        double top = dmin(kazoo ? 7500.0 : 4500.0, rate * 0.45);
        int kc = imax(1, (int)(top / (kazoo ? fl * 1.03 : dmax(fl * 1.03, 1.0))));
        if (kc > MAXH)
            kc = MAXH;
        for (int k = 0; k < kc; ++k)
            fk[k] = (double)(k + 1) * fl;
        formants(fk, kc, kazoo ? KAZOO_PEAKS : NASAL_PEAKS, kazoo ? 4 : 3, amps_new);
        double ex = kazoo ? 0.15 : 0.35;
        for (int k = 0; k < kc; ++k) {
            amps_new[k] = amps_new[k] / pow((double)(k + 1), ex);
            fk[k] = amps_new[k] * amps_new[k];
        }
        double norm = sqrt(0.5 * np_sum64(fk, kc));
        if (kazoo || norm > 1e-12)
            for (int k = 0; k < kc; ++k)
                amps_new[k] = amps_new[k] / norm;
        harm(kc, n);
        if (kazoo) {
            double flut = 1 + 0.08 * rng.z();
            for (int i = 0; i < n; ++i)
                a[i] = f32(tanh(w0[i] * 0.9) * 1.25 * flut);
        } else {
            for (int i = 0; i < n; ++i)
                a[i] = f32(tanh(w0[i] * 0.85) * 1.25);
        }
    }

    // _WordsTune._words into d; false: none (0)
    bool words_in(const double *p, int wi, const float *x, int n) {
        double w = p[wi];
        if (w <= 0)
            return false;
        if (words.nkey < 0) {
            double key = 3.0;
            filt_new(words, &key, 1);
            words.none = !butter_sos(words.sos, 2, BT_HIGH, dmin(2500.0, 0.4 * rate), 0, rate);
        }
        filt_run(words, x, d, n, c);
        double cap = dmin(1.0, MOST / dmax(np_rms32(x, n, sq), 1e-9));
        float k = f32(2.5 * w * cap);
        for (int i = 0; i < n; ++i)
            d[i] = d[i] * k;
        return true;
    }

    // the end of a tune's block: wet = tanh(sound * gain + words), mixed
    void tune_out(const double *p, int wi, int mi, double amp0, double fl, float *x, int n) {
        sound(fl, x, n);
        for (int i = 0; i < n; ++i)
            a[i] = a[i] * f32(lin_open(amp0, amp, n, i));
        if (wi >= 0 && words_in(p, wi, x, n))
            for (int i = 0; i < n; ++i)
                a[i] = a[i] + d[i];
        else
            for (int i = 0; i < n; ++i)
                a[i] = a[i] + 0.0f;
        for (int i = 0; i < n; ++i)
            a[i] = tanh32(a[i]);
        double mix = p[mi];
        if (mix >= 1) {
            memcpy(x, a, sizeof(float) * (size_t)n);
            return;
        }
        float k = f32(1 - mix), m = f32(mix);
        for (int i = 0; i < n; ++i)
            x[i] = x[i] * k + a[i] * m;
    }

    void run_tune(const double *p, float *x, int n) {
        listen(x, n);
        double dt = sec(n);
        double unvoiced = var == V_WHISTLE ? 0.3 : var == V_KAZOO ? 0.15 : 0.25;
        double glide_s = var == V_NASAL ? 0.035 : 0.03;
        int mi = var == V_WHISTLE ? 2 : 3, wi = var == V_WHISTLE ? -1 : 2;
        bool pitched = talking && tr.f0 > 0 && filled >= tr.len;
        double v_goal = pitched ? 1.0 : unvoiced;
        voiced += (1 - exp(-dt / 0.02)) * (v_goal - voiced);
        double goal = talking ? dmin(level, MOST) * 1.4 * voiced : 0.0;
        if (amp < 1e-5 && goal < 1e-5) {
            amp = 0.0, has_st = false;
            float k = f32(1 - p[mi]);
            for (int i = 0; i < n; ++i)
                x[i] = x[i] * k;
            return;
        }
        double base_st = 0.0;
        if (var == V_KAZOO)
            base_st = dmax(heard ? home : 0.0, 12 * log2(150.0));
        double st_goal = base_st + p[0] + rel * p[1];
        double st0 = has_st ? st : st_goal;
        st = st0 + (1 - exp(-dt / glide_s)) * (st_goal - st0);
        has_st = true;
        double tau = goal > amp ? 0.012 : 0.04;
        double amp0 = amp;
        amp += (1 - exp(-dt / tau)) * (goal - amp);
        double fl = tone_phase(st0, n);
        tune_out(p, wi, mi, amp0, fl, x, n);
    }

    void run_arcade(const double *p, float *x, int n) {
        bool fresh = listen(x, n);
        double dt = sec(n);
        if (fresh) {
            note_idx = (note_idx + 1) % 16;
            note_age = 0.0, step_at = 0.0;
        } else if (talking && since - step_at >= 0.28) {
            note_idx = (note_idx + 1) % 16;
            note_age = 0.0, step_at = since;
        } else {
            note_age += dt;
        }
        double pluck = 0.55 + 0.45 * exp(-note_age / 0.07);
        double goal = talking ? dmin(level, MOST) * 1.4 * pluck : 0.0;
        if (amp < 1e-5 && goal < 1e-5) {
            amp = 0.0, has_st = false;
            float k = f32(1 - p[2]);
            for (int i = 0; i < n; ++i)
                x[i] = x[i] * k;
            return;
        }
        int idx = imax(0, note_idx);
        double st_goal = (double)MELODY[idx] + p[0];
        double st0 = has_st ? st : st_goal;
        st = st0 + (1 - exp(-dt / 0.003)) * (st_goal - st0);
        has_st = true;
        double tau = goal > amp ? 0.006 : 0.035;
        double amp0 = amp;
        amp += (1 - exp(-dt / tau)) * (goal - amp);
        double fl = tone_phase(st0, n);
        tune_out(p, 1, 2, amp0, fl, x, n);
    }
};

template <int V> Effect *crit(int rate, bool &ok) {
    Crit *r = new (std::nothrow) Crit();
    if (r) {
        r->var = V;
        r->rate = rate;
        ok = r->alloc();
    }
    return r;
}

// --- Background: loops made by Python (voicefx.backdrop) behind your voice

struct Bg : Effect {
    Banks bank;
    double g_gate = 0, quiet = 0.4;
    double lv[7] = {}, lpos[7] = {};
    struct Snd {
        int tag;
        double level, pos;
    } snd[MAXCALLS], nsnd_buf[MAXCALLS];
    int nsnd = 0;
    float y[MAXB], seg[MAXB], sq[MAXB];
    Glide32 g;

    Banks *banks() override { return &bank; }

    void reset(const double *) override {
        g_gate = 0.0, quiet = 0.4;
        for (int k = 0; k < 7; ++k)
            lv[k] = 0.0, lpos[k] = 0.0;
        nsnd = 0;
    }

    // the next n samples of a loop made at 48 kHz, stepped to the mic's rate
    void bed(double &pos, const float *loop, i64 size, int n) {
        double step = 48000.0 / rate;
        for (int i = 0; i < n; ++i) {
            double idx = pos + step * (double)i;
            i64 i0 = (i64)idx;
            float fr = f32(idx - (double)i0);
            float av = loop[i0 % size], bv = loop[(i0 + 1) % size];
            seg[i] = av + (bv - av) * fr;
        }
        pos = fmod(pos + step * (double)n, (double)size);
    }

    void add(int n) {
        for (int i = 0; i < n; ++i)
            y[i] += seg[i] * g.at(i);
    }

    void run(const double *p, bool, float *x, int n) override {
        const Bank &b = bank.take();
        memset(y, 0, sizeof(float) * (size_t)n);
        const double L = 0.08;
        for (int k = 0; k < 7; ++k) {
            double want = p[k], was = lv[k];
            lv[k] = want;
            if (want <= 0 && was <= 0)
                continue;
            int at = -1;
            for (int i = 0; i < b.count; ++i)
                if (b.tag[i] == k) {
                    at = i;
                    break;
                }
            if (at >= 0) {
                g.set(was * was * L, want * want * L, n);
                bed(lpos[k], b.ptr[at], b.len[at], n);
                add(n);
            } else {
                lv[k] = 0.0;
            }
        }
        int nn = 0;
        for (int i = 0; i < b.count; ++i) {
            if (b.tag[i] < 16)
                continue;
            Snd s{b.tag[i], 0.0, 0.0};
            for (int j = 0; j < nsnd; ++j)
                if (snd[j].tag == s.tag) {
                    s = snd[j];
                    break;
                }
            double want = b.level[i], was = s.level;
            s.level = want;
            if (!(want <= 0 && was <= 0)) {
                g.set(was * was * L, want * want * L, n);
                bed(s.pos, b.ptr[i], b.len[i], n);
                add(n);
            }
            if (nn < MAXCALLS)
                nsnd_buf[nn++] = s;
        }
        memcpy(snd, nsnd_buf, sizeof(Snd) * (size_t)nn);
        nsnd = nn;
        bool any = false;
        for (int i = 0; i < n && !any; ++i)
            any = y[i] != 0.0f;
        if (!any)
            return;
        if (p[7] >= 0.5) {
            double was = g_gate;
            double level = 20 * log10(np_rms32(x, n, sq) + 1e-9);
            if (level > -45)
                quiet = 0.0;
            else
                quiet += (double)n / rate;
            double want = quiet < 0.4 ? 1.0 : 0.0;
            if (want > g_gate)
                g_gate = want;
            else
                g_gate = dmax(want, g_gate - (double)n / rate / 0.5);
            g.set(was, g_gate, n);
            for (int i = 0; i < n; ++i)
                y[i] = y[i] * g.at(i);
        }
        for (int i = 0; i < n; ++i)
            x[i] = x[i] + y[i];
    }
};

template <class T> T *made(int rate, bool &ok) {
    T *r = new (std::nothrow) T();
    if (r) {
        r->rate = rate;
        ok = r->alloc();
    }
    return r;
}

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
    case K_WOBBLE: e = made<Wobble>(rate, ok); break;
    case K_FLANGER: e = made<Flanger>(rate, ok); break;
    case K_WAH: e = new (std::nothrow) Wah(); break;
    case K_HELMET: e = made<Helmet>(rate, ok); break;
    case K_SHOUT: e = new (std::nothrow) Shout(); break;
    case K_CRUSH: e = new (std::nothrow) BitCrush(); break;
    case K_GLITCH: e = made<Glitch>(rate, ok); break;
    case K_RING: e = new (std::nothrow) RingMod(); break;
    case K_GROWL: e = new (std::nothrow) Growl(); break;
    case K_POLISH: e = made<Polish>(rate, ok); break;
    case K_ROBOT: e = made<Robot>(rate, ok); break;
    case K_MONK: e = made<Monk>(rate, ok); break;
    case K_HARMONY: e = made<Harmony>(rate, ok); break;
    case K_CAT: e = crit<V_CAT>(rate, ok); break;
    case K_DOG: e = crit<V_DOG>(rate, ok); break;
    case K_GOAT: e = crit<V_GOAT>(rate, ok); break;
    case K_SHEEP: e = crit<V_SHEEP>(rate, ok); break;
    case K_COW: e = crit<V_COW>(rate, ok); break;
    case K_DUCK: e = crit<V_DUCK>(rate, ok); break;
    case K_PIG: e = crit<V_PIG>(rate, ok); break;
    case K_FARM: e = crit<V_FARM>(rate, ok); break;
    case K_FART: e = crit<V_FART>(rate, ok); break;
    case K_CHATTER: e = crit<V_CHATTER>(rate, ok); break;
    case K_DRUMS: e = crit<V_DRUMS>(rate, ok); break;
    case K_WHISTLE: e = crit<V_WHISTLE>(rate, ok); break;
    case K_KAZOO: e = crit<V_KAZOO>(rate, ok); break;
    case K_NASAL: e = crit<V_NASAL>(rate, ok); break;
    case K_ARCADE: e = crit<V_ARCADE>(rate, ok); break;
    case K_BG: e = new (std::nothrow) Bg(); break;
    case K_PWAVE: e = made<PitchWave>(rate, ok); break;
    case K_PSLIDE: e = made<PitchSlide>(rate, ok); break;
    case K_PHOP: e = made<PitchHop>(rate, ok); break;
    case K_PLOUD: e = made<PitchLoud>(rate, ok); break;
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

// (the writers' side, never the audio thread) what an effect would otherwise make on the
// audio thread for these settings, made now
void warm_fx(Effect *e, const double *v) {
    if (e && e->kind == K_ROBOT)
        static_cast<Robot *>(e)->warm(v);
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
    int slot[ENTRIES];            // an effect's slot, or SLOTS + i: mixed-in voice i
    double vals[ENTRIES][MAXP];   // (a mixed-in voice's: its amount)
};

struct Chain {
    int rate = 0;
    // each slot's effect, made by the writer the first time a spec or bank asks for it
    // (slot_fx), never on the audio thread; let go of there too (let_go)
    std::atomic<Effect *> fx[SLOTS] = {};
    bool present[SLOTS] = {};
    double last[SLOTS][MAXP] = {};
    Spec box[3];
    std::atomic<int> mid{1};
    int back = 2, front = 0;
    Spec cur;
    bool has = false;
    // (the writer's) what the last spec published plays, and the one the reader had then
    bool put[ENTRIES] = {}, held[ENTRIES] = {};
    std::atomic<int> want_reset{0};
    std::atomic<long long> ran{0};   // frames run (ob_vc_ran: a bank's set kept till well past)
    float dry[MAXB];
    // mixed-in voices (layers.Layer): each a chain of its own (effects made as asked for),
    // its amount and the line that delays what went in to line up with it (a ring of
    // lcap + MAXB samples, written at lw: up to lcap of delay behind a block)
    Chain *sub[MAXL] = {};
    bool lpresent[MAXL] = {};
    double lamount[MAXL] = {};
    float *lring[MAXL] = {};
    int ldl[MAXL] = {}, lcap[MAXL] = {}, lw[MAXL] = {};
    float ly[MAXB];
};

constexpr int DIRTY = 4;

// (the reader) the newest spec, if one came
void chain_take(Chain &c) {
    if (c.want_reset.exchange(0, std::memory_order_acq_rel)) {
        for (bool &p : c.present)
            p = false;
        for (bool &p : c.lpresent)
            p = false;
    }
    int m = c.mid.load(std::memory_order_acquire);
    if (!(m & DIRTY))
        return;
    m = c.mid.exchange(c.front, std::memory_order_acq_rel);
    c.front = m & 3;
    const Spec &s = c.box[c.front];
    bool now[ENTRIES] = {};
    for (int i = 0; i < s.count; ++i)
        now[s.slot[i]] = true;
    for (int k = 0; k < SLOTS; ++k)
        if (!now[k])
            c.present[k] = false;   // gone: made fresh if it comes back
    for (int k = 0; k < MAXL; ++k)
        if (!now[SLOTS + k])
            c.lpresent[k] = false;
    c.cur = s;
    c.has = true;
}

void chain_run(Chain &c, float *x, int n);

// the seconds a mixed-in voice's effects delay it (layers.Layer.latency), as last run
double chain_latency(const Chain &c) {
    double total = 0.0;
    for (int i = 0; i < c.cur.count; ++i) {
        int k = c.cur.slot[i];
        const Effect *e = k < SLOTS ? c.fx[k].load(std::memory_order_acquire) : nullptr;
        if (e)
            total += dmax(0.0, e->latency(c.cur.vals[i]));
    }
    return c.has ? total : 0.0;
}

// layers.Layer.run: mixed-in voice li over x (in place), blended by its amount
void layer_run(Chain &c, int li, double amount, float *x, int n) {
    Chain *sc = c.sub[li];
    if (!sc)
        return;
    if (!c.lpresent[li]) {   // new (or back): as a new Layer
        c.lamount[li] = 1.0;
        c.ldl[li] = 0;
        sc->want_reset.store(1, std::memory_order_release);
        c.lpresent[li] = true;
    }
    float *y = c.ly;
    memcpy(y, x, sizeof(float) * (size_t)n);
    chain_run(*sc, y, n);
    double a0 = c.lamount[li], a1 = amount;
    c.lamount[li] = a1;
    if (a0 >= 1.0 && a1 >= 1.0) {
        c.ldl[li] = 0;
        memcpy(x, y, sizeof(float) * (size_t)n);
        return;
    }
    int delay = imax(0, (int)pyround(chain_latency(*sc) * c.rate));
    if (delay > c.lcap[li])
        delay = c.lcap[li];
    // dry: x delayed by `delay` (the ring's last `delay` samples, then x), read from `at`
    const float *ring = nullptr;
    int size = c.lcap[li] + MAXB, at = 0;
    if (delay == 0) {
        c.ldl[li] = 0;
    } else {
        float *r = c.lring[li];
        int w = c.lw[li];
        at = w - delay < 0 ? w - delay + size : w - delay;
        if (c.ldl[li] != delay) {   // a new delay: what's behind it starts silent
            int k = imin(delay, size - at);
            memset(r + at, 0, sizeof(float) * (size_t)k);
            memset(r, 0, sizeof(float) * (size_t)(delay - k));
            c.ldl[li] = delay;
        }
        int k = imin(n, size - w);
        memcpy(r + w, x, sizeof(float) * (size_t)k);
        memcpy(r, x + k, sizeof(float) * (size_t)(n - k));
        c.lw[li] = w + n >= size ? w + n - size : w + n;
        ring = r;
    }
    // numpy.linspace(a0, a1, n, dtype=float32), or a1
    double step = n > 1 ? (a1 - a0) / (double)(n - 1) : 0.0;
    for (int i = 0; i < n; ++i) {
        float am = a0 == a1 ? f32(a1)
                   : i == n - 1 && n > 1 ? f32(a1)
                   : f32(step == 0.0 && n > 1 ? a0 + ((double)i / (double)(n - 1)) * (a1 - a0)
                                              : (double)i * step + a0);
        float d = x[i];
        if (ring) {
            d = ring[at];
            if (++at == size)
                at = 0;
        }
        x[i] = d + (y[i] - d) * am;
    }
}

void chain_run(Chain &c, float *x, int n) {
    c.ran.fetch_add(n, std::memory_order_relaxed);
    chain_take(c);
    if (!c.has || !c.cur.count)
        return;
    const Spec &s = c.cur;
    int tail = s.slot[s.count - 1];
    bool blend = tail < SLOTS && SLOT_KIND[tail] == K_OUTPUT;
    memcpy(c.dry, x, sizeof(float) * (size_t)n);
    double lat = 0.0;
    for (int i = 0; i < s.count; ++i) {
        int k = s.slot[i];
        if (k >= SLOTS) {   // a mixed-in voice
            int li = k - SLOTS;
            layer_run(c, li, s.vals[i][0], x, n);
            for (int j = 0; j < n; ++j)
                if (!finite_f(x[j]))
                    x[j] = 0.0f;
            if (blend && c.sub[li])
                lat += dmax(0.0, chain_latency(*c.sub[li]));
            continue;
        }
        Effect *e = c.fx[k].load(std::memory_order_acquire);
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
    warm_fx(e, vals);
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
    if (e && (e->kind == K_PITCH || e->kind == K_PWAVE || e->kind == K_PSLIDE ||
              e->kind == K_PHOP || e->kind == K_PLOUD)) {
        out[0] = static_cast<Pitch *>(e)->pads;
        out[1] = static_cast<Pitch *>(e)->slows;
    }
}

// slot k's effect in chain c, made now if it isn't yet (the writers' side: Python's threads,
// never the audio thread). nullptr: no memory.
Effect *slot_fx(Chain *c, int k) {
    Effect *e = c->fx[k].load(std::memory_order_acquire);
    if (e)
        return e;
    Effect *made = make(SLOT_KIND[k], c->rate);
    if (!made)
        return nullptr;
    if (!c->fx[k].compare_exchange_strong(e, made, std::memory_order_acq_rel)) {
        delete made;   // (another writer made it first: e is theirs)
        return e;
    }
    return made;
}

// A chain at `rate`. Its effects are made as specs and banks first ask for them, and let go
// of when neither this voice nor the one before has them (a chain is ~47 MB with every one
// made, and a voice uses a few). nullptr: no memory.
OB_API void *ob_vc_new(int rate) {
    if (rate < MIN_RATE || rate > MAX_RATE)   // it sizes the chain's buffers (as make's)
        return nullptr;
    Chain *c = new (std::nothrow) Chain();
    if (!c)
        return nullptr;
    c->rate = rate;
    return c;
}

void chain_free(Chain *c) {
    if (!c)
        return;
    for (auto &f : c->fx)
        delete f.load(std::memory_order_relaxed);
    for (int i = 0; i < MAXL; ++i) {
        chain_free(c->sub[i]);
        ::free(c->lring[i]);
    }
    delete c;
}

// (the writer) Lets go of the effects and mixed-in voices in neither the spec the reader may
// still be on nor the newest one: it can't get to any other.
void let_go(Chain *c) {
    for (int k = 0; k < SLOTS; ++k)
        if (!c->held[k] && !c->put[k])
            delete c->fx[k].exchange(nullptr, std::memory_order_acq_rel);
    for (int i = 0; i < MAXL; ++i)
        if (c->sub[i] && !c->held[SLOTS + i] && !c->put[SLOTS + i]) {
            chain_free(c->sub[i]);
            ::free(c->lring[i]);
            c->sub[i] = nullptr;
            c->lring[i] = nullptr;
        }
}

OB_API void ob_vc_free(void *h) { chain_free(static_cast<Chain *>(h)); }

// Frames the chain has run, all told: a bank's replaced set can go once the chain has run
// long enough past it that nothing it started can still be playing.
OB_API long long ob_vc_ran(void *h) {
    Chain *c = static_cast<Chain *>(h);
    return c ? c->ran.load(std::memory_order_relaxed) : -1;
}

// publish a spec (count rows; already checked) to chain c
void spec_put(Chain *c, const int *slots, const double *vals, int count, int light) {
    Spec &s = c->box[c->back];
    s.count = count;
    s.light = light != 0;
    for (int i = 0; i < count; ++i) {
        s.slot[i] = slots[i];
        memcpy(s.vals[i], vals + (size_t)i * MAXP, sizeof(double) * MAXP);
    }
    int old = c->mid.exchange(c->back | DIRTY, std::memory_order_acq_rel);
    c->back = old & 3;
    if (!(old & DIRTY))   // the reader took the last one (else it never will: it's on `held`)
        memcpy(c->held, c->put, sizeof c->held);
    memset(c->put, 0, sizeof c->put);
    for (int i = 0; i < count; ++i)
        c->put[slots[i]] = true;
    let_go(c);
}

// (one writer) The chain's effects in order: slots[i] (voicefx/native.py SLOTS) with vals
// (count rows of MAXP doubles, each row the effect's settings in Python's order). An effect
// not in the last spec starts fresh. 1 taken, 0 refused.
// Mixed-in voice i: slot SLOTS + i in a spec, its row's first value its amount (0..1), after
// ob_vc_layer has given it its effects.
OB_API int ob_vc_set(void *h, const int *slots, const double *vals, int count, int light) {
    Chain *c = static_cast<Chain *>(h);
    if (!c || count < 0 || count > ENTRIES || (count && (!slots || !vals)))
        return 0;
    bool seen[ENTRIES] = {};
    for (int i = 0; i < count; ++i) {
        int k = slots[i];
        const double *v = vals + (size_t)i * MAXP;
        if (k < 0 || k >= ENTRIES || seen[k])
            return 0;
        if (k >= SLOTS ? !(c->sub[k - SLOTS] && v[0] >= 0.0 && v[0] <= 1.0)
                       : !good(v, NPARAMS[SLOT_KIND[k]], SLOT_KIND[k]))
            return 0;
        seen[k] = true;
    }
    for (int i = 0; i < count; ++i)   // (made before the reader can see them in the spec)
        if (slots[i] < SLOTS && !slot_fx(c, slots[i]))
            return 0;
    for (int i = 0; i < count; ++i)
        if (slots[i] < SLOTS)
            warm_fx(c->fx[slots[i]].load(std::memory_order_acquire), vals + (size_t)i * MAXP);
    spec_put(c, slots, vals, count, light);
    return 1;
}

// (one writer) Mixed-in voice `index`'s effects, as ob_vc_set takes them (no Voice blend &
// output, no mixed-in voices of its own). Its chain and effects are made here the first time
// they're asked for. 1 taken, 0 refused (no memory, a bad spec).
OB_API int ob_vc_layer(void *h, int index, const int *slots, const double *vals, int count,
                       int light) {
    Chain *c = static_cast<Chain *>(h);
    if (!c || index < 0 || index >= MAXL || count < 0 || count > SLOTS ||
            (count && (!slots || !vals)))
        return 0;
    bool seen[SLOTS] = {};
    for (int i = 0; i < count; ++i) {
        int k = slots[i];
        if (k < 0 || k >= SLOTS || seen[k] || SLOT_KIND[k] == K_OUTPUT ||
                !good(vals + (size_t)i * MAXP, NPARAMS[SLOT_KIND[k]], SLOT_KIND[k]))
            return 0;
        seen[k] = true;
    }
    if (!c->sub[index]) {
        int cap = 2 * c->rate;   // (it lines up with up to 2 s of its effects' delay)
        float *ring = take<float>((size_t)cap + MAXB);
        Chain *s = new (std::nothrow) Chain();
        if (!ring || !s) {
            ::free(ring);
            delete s;
            return 0;
        }
        s->rate = c->rate;
        c->lring[index] = ring, c->lcap[index] = cap, c->lw[index] = 0;
        c->sub[index] = s;
    }
    Chain *s = c->sub[index];
    for (int i = 0; i < count; ++i)
        if (!slot_fx(s, slots[i]))
            return 0;
    for (int i = 0; i < count; ++i)
        warm_fx(s->fx[slots[i]].load(std::memory_order_acquire), vals + (size_t)i * MAXP);
    spec_put(s, slots, vals, count, light);
    return 1;
}

// (one writer per effect) What an effect plays that Python made (vfx::Bank): `count` arrays
// of float32 samples (their addresses, lengths, a tag each and a level each). Python keeps
// them alive (voicefx/native.py). layer -1: the chain's own effect in `slot`, else mixed-in
// voice `layer`'s. 1 taken, 0 refused.
OB_API int ob_vc_bank(void *h, int layer, int slot, const i64 *ptrs, const i64 *lens,
                      const int *tags, const double *levels, int count) {
    Chain *c = static_cast<Chain *>(h);
    if (!c || layer < -1 || layer >= MAXL || slot < 0 || slot >= SLOTS)
        return 0;
    Chain *t = layer < 0 ? c : c->sub[layer];
    Effect *e = t ? slot_fx(t, slot) : nullptr;
    Banks *b = e ? e->banks() : nullptr;
    return b && b->put(ptrs, lens, tags, levels, count) ? 1 : 0;
}

// The same for one effect's twin.
OB_API int ob_vfx_bank(void *h, const i64 *ptrs, const i64 *lens, const int *tags,
                       const double *levels, int count) {
    Effect *e = static_cast<Effect *>(h);
    Banks *b = e ? e->banks() : nullptr;
    return b && b->put(ptrs, lens, tags, levels, count) ? 1 : 0;
}

// Tests: every random draw of the critters a fixed one (on), or random again (off).
OB_API void ob_vfx_still(int on) { g_still.store(on != 0, std::memory_order_relaxed); }

// Every effect starts fresh on the next block (as new Python instances would).
OB_API void ob_vc_reset(void *h) {
    Chain *c = static_cast<Chain *>(h);
    if (c)
        c->want_reset.store(1, std::memory_order_release);   // (its layers start fresh too)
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

// ------------------------------------------------------------------ the howl guard
// howl.HowlGuard: catches the squeal of a mic hearing its own speakers while you hear
// yourself (the mic pump's: obengine.cpp). Fed the mic (mono, at `rate`); a howl is one loud,
// pure note held HOLD_S, or the mic pinned at full scale for most of CLIP_S.

namespace vfx {

struct Howl {
    static constexpr double LOUD = 0.1, PURE = 0.8, LOW_HZ = 250.0, HIGH_HZ = 8000.0,
                            HOLD_S = 0.7, CLIP = 0.95, DENSE = 0.25, CLIP_S = 2.0,
                            CLIP_SHARE = 0.9;
    int rate = 0, n = 0, hop = 0, lo = 0, hi = 0, need = 0, clip_hops = 0;
    int fill = 0, bin = -1, run = 0, clip_at = 0;
    i64 hops = 0;
    float *buf = nullptr, *win = nullptr, *xw = nullptr;
    unsigned char *clips = nullptr;
    cd *spec = nullptr;
    Fft fft;

    bool make(int r) {
        rate = r;
        n = rate >= 32000 ? 2048 : 1024;
        hop = n / 2;
        double hz = (double)rate / n;
        lo = imax(1, (int)(LOW_HZ / hz));
        hi = imin(n / 2, (int)(HIGH_HZ / hz) + 1);
        double hop_s = (double)hop / rate;
        need = imax(2, (int)pyround(HOLD_S / hop_s));
        clip_hops = imax(2, (int)pyround(CLIP_S / hop_s));
        buf = take<float>((size_t)n);
        win = take<float>((size_t)n);
        xw = take<float>((size_t)n);
        clips = take<unsigned char>((size_t)clip_hops);
        spec = take<cd>((size_t)(n / 2 + 1));
        if (!buf || !win || !xw || !clips || !spec || !fft.make(n))
            return false;
        for (int j = 0; j < n; ++j)   // np.hanning(n), as float32
            win[j] = (float)(0.5 - 0.5 * cos(2.0 * PI * j / (double)(n - 1)));
        reset();
        return true;
    }
    void free_all() {
        ::free(buf), ::free(win), ::free(xw), ::free(clips), ::free(spec);
        ::free(fft.tw), ::free(fft.a), ::free(fft.b);
    }
    void reset() {
        fill = 0, bin = -1, run = 0, clip_at = 0, hops = 0;
        memset(clips, 0, (size_t)clip_hops);
    }
    bool feed(const float *x, int len) {
        bool howl = false;
        int i = 0;
        while (i < len) {
            int t = imin(len - i, n - fill);
            memcpy(buf + fill, x + i, sizeof(float) * (size_t)t);
            fill += t;
            i += t;
            if (fill == n) {
                howl = step() || howl;
                memcpy(buf, buf + hop, sizeof(float) * (size_t)hop);   // half overlap
                fill = hop;
            }
        }
        return howl;
    }
    bool step() {
        float top = 0.0f;
        double ss = 0.0;
        for (int j = 0; j < n; ++j) {
            float a = fabsf(buf[j]);
            if (a > top)
                top = a;
            ss += (double)buf[j] * buf[j];
        }
        hops++;
        clips[clip_at] = top >= CLIP && sqrt(ss / n) >= DENSE;
        clip_at = (clip_at + 1) % clip_hops;
        if (hops >= clip_hops) {
            int c = 0;
            for (int j = 0; j < clip_hops; ++j)
                c += clips[j];
            if (c >= CLIP_SHARE * clip_hops)
                return true;
        }
        if (top < LOUD) {
            run = 0, bin = -1;
            return false;
        }
        for (int j = 0; j < n; ++j)
            xw[j] = buf[j] * win[j];
        fft.rfft(xw, spec);
        double total = 0.0, best = -1.0;
        int k = 0;
        for (int j = lo; j < hi; ++j) {
            float a = (float)std::abs(spec[j]);
            double p = (double)(a * a);
            total += p;
            if (p > best)
                best = p, k = j - lo;
        }
        double note = 0.0;
        for (int j = imax(0, k - 1); j < imin(hi - lo, k + 2); ++j) {
            float a = (float)std::abs(spec[lo + j]);
            note += (double)(a * a);
        }
        if (total <= 0.0 || note < PURE * total) {
            run = 0, bin = -1;
            return false;
        }
        // a ringing note sits in one bin; at a bin's edge it may flip to the next one.
        // Measured from where the run started, so a slow slide (a whistle) can't creep
        if (bin >= 0 && abs(k - bin) <= 1) {
            run++;
        } else {
            run = 1, bin = k;
        }
        return run >= need;
    }
};

}  // namespace vfx

OB_API void *ob_howl_new(int rate) {
    if (rate < 8000 || rate > 384000)
        return nullptr;
    vfx::Howl *g = new (std::nothrow) vfx::Howl();
    if (g && !g->make(rate)) {
        g->free_all();
        delete g;
        return nullptr;
    }
    return g;
}

OB_API void ob_howl_free(void *h) {
    vfx::Howl *g = static_cast<vfx::Howl *>(h);
    if (g) {
        g->free_all();
        delete g;
    }
}

OB_API void ob_howl_reset(void *h) {
    if (h)
        static_cast<vfx::Howl *>(h)->reset();
}

// A block of the mic (mono): 1 = the stretch that just ended was a howl.
OB_API int ob_howl_feed(void *h, const float *x, int n) {
    vfx::Howl *g = static_cast<vfx::Howl *>(h);
    if (!g || !x || n < 0)
        return 0;
    vfx::Denormals den;
    return g->feed(x, n) ? 1 : 0;
}

// A whole clip (mono, n frames, in place) through chain h, `block` frames at a time, the way
// a voice was run over a clip block by block (voicefx.VoiceChain.render): the effects that
// read a block at a time hear the same blocks. One call for the clip. 0 done, -1 refused.
OB_API int ob_vc_render(void *h, float *x, long long n, int block) {
    vfx::Chain *c = static_cast<vfx::Chain *>(h);
    if (!c || !x || n < 0 || block < 1 || block > vfx::MAXB)
        return -1;
    vfx::Denormals den;
    for (long long a = 0; a < n; a += block)
        vfx::chain_run(*c, x + a, static_cast<int>(n - a < block ? n - a : block));
    return 0;
}
