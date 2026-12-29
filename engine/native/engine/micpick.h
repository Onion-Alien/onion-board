// Which inputs of a mic with three or more are heard. An audio interface can be one mic to
// Windows with an input for each of its sockets: with the mic in the third one, the first two
// carry nothing. Used on the app's own mic stream (obengine.cpp ob_mic_in) and in the mic
// effect (directmic/obmic.cpp), so the meter shows what others hear.
//
// The first two, as on any other mic, unless they carry nothing while another input does:
// then that one, the loudest, on both sides. It changes at most twice for as long as the mic
// is open: to the other input once that had 0.1 s of sound with the first two empty, and
// back, for good, once the first two had as much. So it never goes back and forth, and an
// empty input is never mixed in. Its state is plain ints, all 0 to begin with.
#pragma once
#include <stdint.h>
#include <string.h>

namespace micpick {

constexpr int MOST = 64;           // inputs looked at
constexpr int STATE = 1 + MOST;    // [0]: the input used (0: the first two), [n]: frames of
                                   // sound counted on input n alone, [1]: on the first two
constexpr int NEED = 4800;         // frames of sound (0.1 s at 48 kHz)
constexpr double SOUND = 1e-6;     // power over this is sound (about -60 dBFS)...
constexpr double SOUND_FIRST = 1e-5;   // ...and on the first two, over a socket's own hum
constexpr double EMPTY = 0.01;     // 20 dB under the loudest input: nothing of its own

inline float clean(float v) {   // (NaN / Inf: nothing; by its bits, whatever the build's maths)
    uint32_t u;
    memcpy(&u, &v, 4);
    return (u & 0x7f800000u) == 0x7f800000u ? 0.0f : v;
}

// The next block (`frames` frames of `ch` >= 3 interleaved inputs): the input to use from here
// on, 0 for the first two.
inline int next(const float *in, int frames, int ch, int32_t *st) {
    if (st[1] >= NEED || frames <= 0)   // the first two carry sound: nothing more to find out
        return st[0] = st[1] >= NEED ? 0 : st[0];
    int n = ch < MOST ? ch : MOST, top = 0;
    double p[MOST] = {};
    for (int i = 0; i < frames; ++i, in += ch)
        for (int c = 0; c < n; ++c) {
            double v = clean(in[c]);
            p[c] += v * v;
        }
    for (int c = 1; c < n; ++c)
        top = p[c] > p[top] ? c : top;
    double first = p[0] > p[1] ? p[0] : p[1];
    if (first >= p[top] * EMPTY) {
        if (first > SOUND_FIRST * frames && (st[1] += frames) >= NEED)
            st[0] = 0;
    } else if (!st[0] && p[top] > SOUND * frames && (st[top + 1] += frames) >= NEED) {
        st[0] = top;
    }
    return st[0];
}

}  // namespace micpick
