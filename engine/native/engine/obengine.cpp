// obengine: what you hear, mixed in C++, with no Python on the audio threads.
//
// Three lanes, one per output: the send device (what others hear, LANE_SEND), your
// headphones (LANE_HEAR) and the stream output (LANE_STREAM). Each owns a playback stream
// (miniaudio: WASAPI on Windows, PulseAudio / ALSA on Linux, the null backend for tests)
// at 48 kHz stereo; miniaudio resamples to the device's own rate. A lane mixes:
//   - pad sounds: Python registers each sound's PCM once (ob_eng_load, a pointer to memory
//     Python keeps alive, never copied) and sends play / stop / pause / seek / volume /
//     speed through the lane's single-producer queue; they play at the live speed (a cubic
//     read, lowpassed first when faster) through the live pitch shifter (Pitch: WSOLA), except
//     the app's own playback (F_FIXED);
//   - pushed audio: the radio, your mic and up to MAX_AUX captured programs, written by
//     their own threads into the lane's lock-free rings (one writer and one reader each);
//   - then the lane's chain, as engine/playback/enginebus.py runs it on the Python
//     side: volumes gliding over the block, the EQ, the voice chat shaping
//     (destination.Processor), lowering the sounds while you talk (Ducker), phase-aware
//     mono (SmartMono), the mic and its gate, the limiters. Python sends the chain's
//     settings as one Params block through a triple buffer (ob_eng_params).
// A lane can also run with no device (ob_eng_pull + ob_eng_render): the tests pull blocks
// from it on their own thread, and the mic effect's pump (ob_mp_*, at the end) runs the send
// lane on its own thread, paced by the clean mic the effect publishes.
//
// The audio callback never calls into Python, never allocates, never locks and never waits.
// What it owns (voices, chain state, ring read positions) is touched by it alone; what
// Python reads (peak, counts, a sound's state) are atomics.
//
// engine/playback/nativeengine.py wraps it; engine/native/engine/fuzzhost.cpp stress-tests it.
// The send limiter and phase-aware mono are the same C++ the Python stages run
// (engine/native/dsp/obdsp.cpp, linked in). miniaudio.h is miniaudio 0.11.22 by David Reid,
// public domain or MIT-0 (its own header says so), vendored unchanged;
// engine/native/engine/miniaudio_impl.cpp compiles it.
#include <atomic>
#include <new>
#include <initializer_list>
#include <cstring>
#include <math.h>
#if defined(_WIN32)
#include <windows.h>
#else
#include <pthread.h>
#include <time.h>
#endif
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#if defined(__x86_64__) || defined(_M_X64)
#include <xmmintrin.h>
#endif

#include "miniaudio_config.h"
#include "miniaudio.h"
#include "micpick.h"

#if defined(_WIN32)
#define OB_API extern "C" __declspec(dllexport)
#else
#define OB_API extern "C" __attribute__((visibility("default")))
#endif

typedef int64_t i64;
typedef uint32_t u32;

// engine/native/dsp/obdsp.cpp, compiled into this DLL as well
extern "C" int ob_ring_cubic(const float *buf, i64 cap, int ch, i64 r, i64 avail,
                             const float *last, i64 m, i64 n, float *dst);
extern "C" i64 ob_send_limiter_work(int la, int hold, i64 n);
extern "C" int ob_send_limiter(const float *x, float *out, i64 n, int la, int hold, float ceiling,
                               double rel, float *need, float *box, float *fhist, float *delay,
                               double *env, float *work);
extern "C" int ob_smartmono(const double *coef, double *fstate, double *bands, double k,
                            double flip, double unflip, double max_gain, const float *x,
                            float *out, i64 n, double *work);
extern "C" int ob_cubic(const float *src, i64 len, int ch, double pos0, double step, i64 off,
                        i64 n, float g, int add, float *dst);
extern "C" int ob_fir(const float *x, i64 len, int ch, const float *h, int taps, float *y);
extern "C" int ob_fir_some(const float *x, i64 len, const float *h, int taps, i64 k0, i64 k1,
                           float *y);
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
extern "C" int ob_reverb_rung_out(void *state, i64 bytes, float floor);
// engine/native/engine/miniaudio_impl.cpp: Windows' number for miniaudio's last failed call
int ob_ma_hresult();
// engine/native/engine/obvoice.cpp: the voice changer's chain (your voice, run by the pump)
extern "C" int ob_vc_run(void *chain, float *x, int n);
extern "C" int ob_tidy_levels(const float *x, i64 n, const i64 *edges, i64 pieces, float *lv);
extern "C" int ob_tidy_gate(const float *x, float *y, i64 n, const i64 *edges, i64 pieces,
                            const float *db, const double *decay, double *hist, i64 cap,
                            i64 *count, double *st, double sense, int gate);
extern "C" int ob_vc_rate(void *chain);
// ...its howl guard (howl.HowlGuard), and obdsp.cpp's leveler (sendfx.VoiceLeveler)
extern "C" void *ob_howl_new(int rate);
extern "C" void ob_howl_reset(void *h);
extern "C" int ob_howl_feed(void *h, const float *x, int n);
extern "C" int ob_leveler(const float *x, float *y, i64 n, int ch, int rate, double *st,
                          const double *k);

namespace {

constexpr int ABI = 30;
constexpr int RATE = 48000;            // what every sound is made at, and each lane runs at
constexpr int CH = 2;
constexpr int MAX_COPIES = 8;          // Also play on devices (LANE_COPY + k)
constexpr int LANES = 3 + MAX_COPIES;  // LANE_SEND, LANE_HEAR, LANE_STREAM, the copies
constexpr int LANE_HEAR = 1, LANE_COPY = 3;
constexpr int MAX_VOICES = 256;        // per lane
constexpr int MAX_SOUNDS = 1024;
constexpr int QUEUE = 1024;            // commands per lane (a power of two)
constexpr int KILLS = 64;              // ob_eng_kill slots per lane
constexpr int MAX_CMDS_PER_BLOCK = 256;
constexpr int MAX_AUX = 32;            // captured programs
constexpr int RING_RADIO = 0, RING_MIC = 1, RING_AUX = 2;
constexpr int RING_SENT = RING_AUX + MAX_AUX;   // what's sent, for headphones that hear it
constexpr int RINGS = RING_SENT + 1;
constexpr int RING_CAP = 1 << 15;      // frames (0.68 s): past the longest cushion
constexpr int CHUNK = 512;             // the chain runs a callback's block in pieces this long
constexpr float FADE_S = 0.010f;       // pause, resume, seek, stop, a lane coming on: no click
constexpr float LOOP_XF_S = 0.005f;    // a loop's end crossfaded into its start (engineparts)
constexpr float I16_SCALE = 1.0f / 32767.0f;
constexpr float MAX_GAIN = 16.0f;
constexpr int MAX_BLOCK = 1 << 16;     // ob_eng_render's longest block
constexpr int MAX_SEC = 8;             // biquad sections in one Params filter
constexpr int EQ_FADE = 1024;          // dsp.SmoothSos: a new EQ curve crossfades this long
// sendfx: the limiters
constexpr float LOOKAHEAD_S = 0.003f, HOLD_S = 0.015f, RELEASE_DB_S = 40.0f;
constexpr int LA = (int)(LOOKAHEAD_S * RATE), HOLD = (int)(HOLD_S * RATE);
constexpr int LIM_WORK = 2 * LA + CHUNK + LA + CHUNK + HOLD - 1 + CHUNK + CHUNK +
                         2 * (2 * (HOLD + LA) + CHUNK + 2);
constexpr float GATE_S = 0.04f;        // EngineBus.GATE_S: the mic around a sound
// the live speed: the lowpass read ahead of a faster read
// (Redline's 0.1-10x live, times a sound's own 0.25-4x)
constexpr double MIN_SPEED = 0.025, MAX_SPEED = 40.0;
constexpr double MAX_ST = 80.0;   // semitones (Redline + Keep pitch reaches ~76)
constexpr double AA_DB = 70.0;         // (engineparts.AA_DB: aa_own)
constexpr int AA_MAX = 1023;
constexpr int AA_OWN = 8;              // speed filters kept per lane (aa_own), the oldest made over
constexpr int MAX_LINE = 256;          // points in a sound's volume line (more: thinned first)
constexpr int LINE_Q = 64;             // volume lines queued per lane (a power of two)
constexpr int LINE_PEND = 16;          // lines held for a voice whose PLAY hasn't come yet
constexpr double LINE_BEND = 2.5;      // volumeline.BEND
constexpr int LINE_TAB = 128;          // volumeline.TAB: a bent part's curve, looked up between these steps
constexpr int MAX_STAGED = 16;         // sounds with their own live stage, per lane (made when needed)
constexpr int MAX_LIVE = 4;            // Live controls stages on one (soundfx.MAX_LIVE)
constexpr int STAGE_WAIT = 50;         // blocks an F_STAGED voice waits for its StageSet
constexpr float RING_FLOOR = 1e-3f;    // a staged one-shot's tail past its end: rings while
constexpr double TAIL_S = 3.0;         // over this, for at most this long            // its taps, at most (engineparts._aa_taps)
constexpr int WIN = (int)MAX_SPEED * CHUNK + 2 * AA_MAX + 16;   // frames one block reads
// the live pitch (Pitch: WSOLA, stereo, at RATE)
constexpr int PS_SEQ = 1440, PS_SEEK = 480, PS_OVL = 336, PS_XF = 480;
// a step up past this starts afresh (pitch_run): 2.5 st, so whole-semitone steps are clear
const double PS_JUMP_UP = pow(2.0, 2.5 / 12.0);
constexpr int PS_HIST = 16800;         // HIST_S of input kept while it's off
// (room for Redline's farthest: 36 st up at 0.1x with Keep pitch, a ratio of ~80)
// frames: down 80 semitones takes ~112k in per cut; up 80 (a 101.6x read) starts the resampler
// ~195k ahead (ps_prime) and adds up to PS_NEW more before a read
constexpr int PS_INB = 131072, PS_STR = 1 << 18, PS_NEW = 65536;
constexpr int PS_WORK = (PS_SEEK + 2 * PS_OVL) * CH + PS_SEEK + 1;
// the live effects (LiveFx at RATE)
constexpr int FX_FADE = 1024;          // an effect fading out once its knob is at 0, a flush
constexpr int REST_CHECK = 4800;       // silent samples between looks at whether it can rest
constexpr float REST_FLOOR = 1e-6f;
constexpr int OS_TAPS = 48, OS_FACTOR = 4;   // the waveshapers' oversampling
constexpr int ECHO_D = 14400;          // Echo's 300 ms
constexpr int REV_PRE = 480;           // Reverb's 10 ms pre-delay
constexpr int REV_WORDS = 16384;       // a reverb channel's state, in doubles (ob_reverb_bytes)
enum { K_BASS, K_TREBLE, K_MUFFLE, K_REVERB, K_ECHO, K_CRUNCH, K_N };   // the Effects knobs
enum { FX_CRUNCH, FX_ECHO, FX_REVERB, FX_N };
constexpr int CB_BINS = 16;            // a callback's time, log2 of microseconds (ob_eng_lane_counters)

// a sound's state (Sound::state): Python moves FREE -> READY (load) and RELEASED -> FREE
// (forget); the last lane to apply its unload moves READY -> RELEASED
enum { FREE = 0, READY = 1, RELEASED = 2 };

// A long sound read from its file as it plays (sounds.stream): its decoded seconds come and
// go, each a PAGE-frame float32 piece Python owns, published here as it's decoded and taken
// back (null) when it's let go of. A second that isn't in plays as silence (g_page_miss).
constexpr i64 PAGE = 48000;
using PagePtr = std::atomic<const float *>;
std::atomic<i64> g_page_miss{0};

struct Sound {
    const void *data = nullptr;    // (n, 2) float32 or int16, interleaved, owned by Python
    i64 n = 0;
    int i16 = 0;
    PagePtr *pages = nullptr;      // a paged sound's seconds (data nullptr), its stream's
    int npages = 0;
    i64 off = 0;                   // ...from this frame of the stream (a slice of it)
    i64 whole = 0;                 // ...which is this long
    std::atomic<int> state{FREE};
    std::atomic<int> users{0};     // voices playing it, every lane (written by audio threads)
    std::atomic<int> unloads{0};   // lanes still to apply its unload
};

enum Op : int { PLAY = 1, STOP, PAUSE, SEEK, GAIN, SPEED, UNLOAD };
// F_FIXED: the app's own playback (engineparts.is_fixed): no live speed or pitch.
// F_STAGED: it plays with its own live stage (Voice.live): held where it is until its
// StageSet comes in the settings
// F_LINE: it plays with a volume line (sent before it with ob_eng_line)
enum { F_LOOP = 1, F_PREVIEW = 2, F_PAUSED = 4, F_FIXED = 8, F_STAGED = 16, F_LINE = 32 };

// A one-shot's volume line (volumeline.points: placed over the sound, seconds from its
// start; level 0..1; the bend of the part from each point to the next). n 0: none.
struct Line {
    int n;
    int pad_;
    double t[MAX_LINE], lv[MAX_LINE], c[MAX_LINE];
};

// where a voice last was on its line (line_gain): the part, and the bend of part e_i
// (its curve at LINE_TAB + 1 even steps, so a sample costs a lookup, not a pow())
struct LineAt {
    int i, e_i;
    double tab[LINE_TAB + 1];
};

struct LineMsg {
    u32 handle;
    int pad_;
    Line line;
};

struct Cmd {
    int op;
    u32 handle;     // the voice (0 with STOP: every one)
    int sound;
    int flag;       // F_* (PLAY), paused (PAUSE)
    i64 frame;      // start frame (PLAY)
    float a, b, c;  // PLAY: gain, fade_in s, fade_out s; STOP: fade s; SEEK: fraction;
    double speed;   // GAIN: gain; SPEED / PLAY: speed
};

struct Voice {
    u32 handle;     // 0: free
    int sound;
    const void *data;
    i64 n;
    int i16;
    PagePtr *pages;   // a paged sound's (Sound::pages), else nullptr
    int npages;
    i64 off;
    int loop, preview, fixed;
    i64 xf;       // loop crossfade frames (0: none)
    double pos;     // frames into the sound
    double speed;   // its frames read per lane frame before the live speed: a sound at another
                    // rate read as it is (its rate / RATE: its step)
    float gain, gnow;
    float gate, target, step;   // fade gain, where it heads, per frame
    float tail;     // frames of the fade-out before a one-shot's end (0: none)
    int stopping, paused;
    int staged;     // waiting for its StageSet (F_STAGED): blocks waited
    float tail0;    // its fade-out before the end as played (a volume line replaces it)
    int line_n;     // points in its volume line (0: none): the line is Lane::vline[its slot]
    LineAt lc;      // ...where it last was on it
};

// A biquad cascade's coefficients, b0 b1 b2 a1 a2 per section (divided by a0)
struct Sos {
    int n;
    int pad_;
    double c[MAX_SEC][5];
};

// One LiveFx's knobs (missing = default) and the filters Python designs for them
struct FxSet {
    double k[K_N];       // bass, treble (dB), muffle, reverb, echo, crunch (0..1)
    double volume;       // 1 = 100 %
    int on;              // any knob off its default (an empty sound_fx: 0)
    int shelf_key;       // a new shelf design: crossfaded to
    Sos shelf;           // bass / treble / muffle as one cascade (n 0: flat)
    Sos crunch_lp;       // Distortion's tone lowpass at the crunch amount
};

// One sound's own live stage: its voice, the speed
// it's read at on top of the live speed, its pitch, Live controls stages and boost
struct StageSet {
    u32 handle;          // the voice it's for (0: none)
    int nfx;             // its Live controls stages
    double speed;        // read this much faster (times the live speed)
    double pitch_st;     // its pitch shift, semitones
    double gain;         // its boost (1: none)
    int aa_n;            // the lowpass ahead of a faster read, at the speed it's read at
    int pa_key;          // the pitch shifter's lowpass (as Params.pa)
    float aa[AA_MAX];
    int pad_;
    Sos pa;
    FxSet fx[MAX_LIVE];
};

// The radio's or the programs' live pitch and effects
enum { BUS_RADIO, BUS_APPS, BUS_N };
struct BusLive {
    double pitch_st;     // its pitch, semitones
    int pa_key;          // the pitch shifter's lowpass (as Params.pa; -1: none)
    int gen;             // flushes asked for (stop the radio: Engine._fx_gen[bus])
    Sos pa;
    FxSet fx;            // its effects (on 0: none)
};

// The lane's chain settings, from Python (nativeengine.Params mirrors it field by field)
struct Params {
    int size;            // sizeof(Params): a mismatched build is refused
    int send_shape;      // the voice chat shaping (destination, ducking, mono): what's sent
    float sounds;        // the sounds' volume on this bus
    float radio;         // the radio's (0: not on this output)
    float aux[MAX_AUX];  // each captured program's, its make-up for the low cut included
    float bus;           // the whole bus (0: only your voice goes out)
    float mic;           // your mic's (0: not on this output)
    float send;          // after the mic (0: sending is off)
    float out;           // the output's own volume
    int mic_on;          // the mic is on: the ducker hears it
    int mic_gate;        // the mic fades out while a sound plays (mic_gate)
    int loud_bus;        // sounds over 100 %: rounded at the bus (the stream output)
    int loud_send;       // ...after the shaping (what's sent)
    float loud_ceiling;  // where loud_boost rounds the peaks to
    int loud_out;        // the headphones' volume over 100 %: rounded, ceiling 1
    int eq_sounds, eq_voice;   // the EQ on the sounds bus / the mic
    int eq_key;          // a new curve: crossfaded to
    Sos eq;              // its sections (n 0: flat)
    int dest_on;         // a destination mode with something to do
    int dest_key;        // its filters changed (not only amounts): their memory starts over
    float bass, comp;    // its harmonics and compressor amounts
    int dest_mono;       // it sends mono itself
    Sos lp, bp, cut, ceil;   // its filters (n 0: none)
    float duck_db;       // lower the sounds this much while you talk (0: off)
    int mono;            // phase-aware mono on what's sent
    int limiter;         // the send limiter (CEILING_DB)
    int safety;          // the headphones' / stream's SafetyLimiter
    int soft;            // soft_limit at the end (what's sent)
    int pad_;
    double mono_coef[4 * 4 * 5];   // SmartMono's crossover bank at RATE
    double mono_tune[3];           // flip below, unflip above, max gain
    double speed;        // the live speed of every sound but the app's own (F_FIXED)
    double pitch_st;     // the live pitch on the sounds bus, semitones
    int aa_n;            // the lowpass ahead of a read faster than 1 (0: none)
    int pa_key;          // the pitch shifter's lowpass ahead of its resampler (-1: none)
    float aa[AA_MAX];    // ...its taps (engineparts._aa_taps)
    int pad2_;
    Sos pa;              // ...its sections (PitchShift._add_stretched)
    FxSet fx;            // the live effects on the sounds bus (Engine.sound_fx)
    int fx_gen;          // flushes asked for (stop all: Engine._fx_gen["sounds"])
    int bus_new;         // a count: when it moves, the sounds' pitch and effects start over
                         // at once (the headphones gone over to another way)
    Sos fx_echo_lp;      // Echo's tone (7 kHz) and Reverb's highpass (150 Hz): fixed
    Sos fx_rev_hp;
    float fx_os[OS_TAPS];   // the oversampling lowpass
    StageSet stage[MAX_STAGED];   // the sounds playing with their own live stage
    BusLive live[BUS_N];          // the radio's and the programs' live pitch and effects
    int take;            // a play take is recorded from this lane (Engine.start_play_take)
    float take_radio;    // ...the radio in it at this volume (as you hear it, sent or not)
    int tap;             // what the lane plays is handed back too (ob_eng_tap): Also play on,
                         // a test recording, hearing what's sent
    float sent;          // what's sent (RING_SENT, Hear what they hear) at this volume
    float play_radio;    // the playing meter (ob_eng_playing): the radio at this volume
    float play_aux[MAX_AUX];   // ...and each program at its own
    int out_late;        // the output's volume after the send limiter (the headphones hearing
                         // what others get: EngineBus._mon), not before it
    int copies;          // Also play on: bit k = what the lane plays goes into LANE_COPY + k's
                         // RING_SENT (a lane with nothing else, on that device)
    int mic_apart;       // the mic effect's add mode: Windows keeps the real mic, so it isn't
                         // added here (still gated and ducked under: EngineBus._send_bus)
    int hear_sent;       // what the lane plays goes into LANE_HEAR's RING_SENT too (you hear
                         // what they hear), as the copies' does
};

// Python writes into the back slot and swaps it with the middle; the audio thread swaps
// the middle with its front slot when there's a new one. No locks, no waits.
struct ParamBox {
    Params slot[3];
    std::atomic<int> mid{1};
    int back = 2;    // the writer's (under Python's lock)
    int front = 0;   // the audio thread's
    static constexpr int DIRTY = 4;
};

// A pushed source: one writer (its thread), one reader (the lane's audio thread). The
// reader waits for a cushion, follows the
// writer's clock (PI control on the fill, the read stretched to fit), fades over a run dry,
// a skip ahead or a fade out asked for, and grows the cushion each time it runs dry.
struct InRing {
    static constexpr i64 CAP = RING_CAP;
    std::atomic<float *> buf{nullptr};   // RING_CAP frames, made on first use (ring_make)
    std::atomic<i64> w{0};          // frames written (writer)
    std::atomic<i64> r{0};          // frames read (reader)
    std::atomic<int> fade_req{0};   // the source stopped: fade what's queued and drop it
    std::atomic<int> clear_req{0};  // start over (a new source, an output reopened)
    std::atomic<i64> underruns{0}, overflows{0};
    // the reader's own
    int primed = 0, fade_in = 1, drift = 0;
    i64 prefill = 0, base_prefill = 0, max_fill = 0, max_prefill = 0, fade = 1, stop_left = 0;
    double ratio = 1.0, acc = 0.0, integ = 0.0, kp = 0.0, ki = 0.0;
    i64 calm = 0;   // frames read since it last ran dry (the grown cushion shrinks back)
    int mic_aim = 0;
    float last[CH] = {0.0f, 0.0f};
    // auto drift (the mic's, Ring auto_drift): following the writer's clock starts once a
    // fit of the frames written against the frames read says it's off, or after two glitches
    int auto_drift = 0, est_side = 0;
    i64 backed_up = 0, catch_frames = 0;
    i64 est_w0 = 0, est_ex = 0, est_next = 0;
    double sums[6] = {0, 0, 0, 0, 0, 0};
};

// What the lane hands back: one writer (the lane's audio thread), one reader (Python)
struct OutRing {
    // Python reads it when the UI draws (a play take, the send mix's tap): seconds of room
    static constexpr i64 CAP = 1 << 19;   // frames (10.9 s)
    std::atomic<float *> buf{nullptr};   // CAP frames, made when first asked for (ring_make)
    std::atomic<i64> w{0}, r{0};
    std::atomic<i64> dropped{0};   // frames that found it full
};

struct SosState {
    double z[MAX_SEC][CH][2];
};

struct Eq {
    Sos cur, old;
    SosState zc, zo;
    int on = 0, old_on = 0, key = -1, pos = -1;   // pos: samples into a fade, -1: none
    int fresh = 0;   // the first design starts at once (dsp.SmoothSos.fresh), not faded to
};

struct Mono {
    double fstate[4 * 2 * 8];
    double bands[3 * 5];
    double work[10 * CHUNK];
};

struct Limiter {
    float need[2 * LA], box[LA], fhist[HOLD - 1], delay[LA * CH];
    double env[2];
    float work[LIM_WORK];
    int settled;   // at rest (limiter_at_rest): silence needn't run through it
};

struct Dest {
    int key = -1, pw_set = 0;
    SosState lp, bp, cut, ceil;
    double env = 0.0, g = 1.0, pw = 0.0;
    Mono mono;
};

struct Ducker {
    double floor_db = -60.0, gain_db = 0.0, held = 0.0;
    int heard = 0;
};

// a Pitch's working buffers
struct PitchBuf {
    float inb[PS_INB * CH];      // input waiting to be stretched
    float str[PS_STR * CH];      // stretched, waiting for the resampler (str[0]: before 0)
    float made[PS_NEW * CH], tmp[PS_NEW * CH];
    float prev[PS_NEW * CH];     // a big step up: the block as the old pitch played it
};

// The live pitch on the sounds bus (a stereo pitch shift, Mix 100 %, no formants, autotune
// or blur): WSOLA, then a cubic read back at the pitch ratio. While off it
// only keeps the recent input, so switching on starts from real audio and crossfades in.
struct Pitch {
    int running = 0;
    double ratio = 1.0;          // the ratio it runs at (held while it fades out)
    int aa_key = -1;             // ...and its lowpass (Params.pa_key, pa) from then
    Sos aa_sos{};
    double wet_g = 0.0;          // 0 dry .. 1 wet
    float hist[PS_HIST * CH];    // the recent input, a ring: hist_at is its oldest frame
    int hist_at = 0;
    // its working buffers (PitchBuf, 4 MiB): made on Python's thread the first time the pitch
    // is asked for (pitch_make), never on an audio thread; until then it only remembers
    std::atomic<PitchBuf *> buf{nullptr};
    int inb_n = 0;
    int inb_at = 0;              // inb's frames before this are used up (moved down only when
                                 // the end would run out: ps_room)
    float mid[PS_OVL * CH];      // the last sequence's tail
    double skip = 0.0;
    int str_n = 0;
    int str_at = 0;              // str's queue starts at this frame (as inb_at)
    double ph = 0.0;
    Eq aa;                       // the lowpass (dsp.SmoothSos: switched on mid-stream)
    double work[PS_WORK];
    float fade_in[PS_OVL], fade_out[PS_OVL];
    i64 pads = 0, slows = 0, overruns = 0;
};

// LiveFx: the Effects knobs (bass, treble and muffle as one shelf; distortion, echo and
// reverb, each a voicefx effect per channel, faded out over FX_FADE once its knob is at 0),
// then the volume. It rests on silence once every tail has rung out.
struct LiveFx {
    int made = 0, gen = 0;
    Eq shelf;
    int has[FX_N];       // the effect is there (made the first time its knob is up)
    double last[FX_N];   // its last amount (it fades out at that)
    int gone[FX_N];      // samples into its fade-out, -1: none
    int flush = -1;      // samples into a flush's fade, -1: none
    double gain = 1.0;   // the volume the last block ended at
    int resting = 0, still = 0;
    double rest_k[K_N + 2];
    // distortion (one Distortion per channel, the same settings)
    float os_up[CH][OS_TAPS - 1], os_down[CH][OS_TAPS - 1];
    double cg = 1.0, clevel = 0.5;
    Eq crunch_lp;
    double crunch_tone = -1.0;
    int crunch_key = 0;
    Sos crunch_sos;
    // echo
    float line[CH][ECHO_D];
    i64 eat[CH];
    double ez[CH][2];
    // reverb
    double rv[CH][REV_WORDS];
    // scratch
    float dry[CHUNK * CH], wet[CHUNK * CH], d[CHUNK * CH], t[CHUNK * CH], mi[CHUNK], mo[CHUNK];
};

enum { G_SOUNDS, G_RADIO, G_BUS, G_MIC, G_SEND, G_OUT, G_AUX, G_SENT = G_AUX + MAX_AUX,
       G_N };

// A sound's own live stage running: one per staged voice
struct Staged {
    u32 handle;          // its voice (0: free)
    int fresh;           // came on as the sound started: its gains from the first sample
    int nfx;             // LiveFx in use (a stage taken off fades out first)
    double gain;         // the boost the last block ended at
    i64 ring;            // frames played on past a one-shot's end
    StageSet set;        // what it was last sent (kept while its tail rings out)
    i64 set_seq = 0;     // the lane's settings snapshot (Lane::ps_seq) `set` was copied from
    Pitch pitch;
    LiveFx fx[MAX_LIVE];
    float buf[CHUNK * CH];
};

struct Lane {
    int id = 0;
    // the command queue: one producer (Python, under its own lock), one consumer
    Cmd q[QUEUE];
    std::atomic<u32> head{0};   // next to write (producer)
    std::atomic<u32> tail{0};   // next to read (consumer)
    std::atomic<u32> kills[KILLS];
    Voice voices[MAX_VOICES];   // the audio thread's alone
    // voices[k]'s volume line (read only while its line_n > 0): kept out of Voice so the
    // voice scans stay in a compact table
    Line vline[MAX_VOICES];
    // volume lines: one producer (Python, under its lock), one consumer, like the commands
    LineMsg lq[LINE_Q];
    std::atomic<u32> lhead{0}, ltail{0};
    LineMsg lpend[LINE_PEND];   // (the audio thread's) came before their voice's PLAY
    int lpend_at = 0;
    InRing rings[RINGS];
    ParamBox params;
    // the chain (the audio thread's alone)
    float glide[G_N];
    int glide_set[G_N];
    int bus_new = 0;     // Params.bus_new last seen (the audio thread's)
    Eq eq_s, eq_v;
    Dest dest;
    Ducker duck;
    Mono mono;
    Limiter lim, safe;
    Pitch pitch;
    LiveFx fx;
    // made the first time that many are sent (ob_eng_params, Python's thread), kept from then
    std::atomic<Staged *> staged[MAX_STAGED] = {};
    std::atomic<void *> svoice{nullptr};   // a voice on the sounds (ob_eng_sound_voice)
    std::atomic<int> open_err{0};    // why it last didn't open as asked (ob_eng_open_err)
    std::atomic<int> open_hr{0};     // ...and Windows' own number for it (ob_eng_open_hr)
    std::atomic<int> open_way{-1};   // how its device opened (ob_eng_open_way)
    std::atomic<int> nstaged{0};
    int stage_pitched = 0;      // a stage was ever sent pitched (ob_eng_params' thread alone)
    // the radio's and the programs' (BUS_*): the pitch shifter is made the first time it's
    // off 0 and kept from then on
    Pitch bus_pitch[BUS_N];
    int bus_pitch_made[BUS_N];
    LiveFx bus_fx[BUS_N];
    float apps[CHUNK * CH];
    // a play take (EngineBus._bus's `took`): the sounds as you hear them and the radio
    OutRing take;
    float took[CHUNK * CH];
    // what the lane plays, handed back (Params.tap)
    OutRing tapr;
    float tapb[CHUNK * CH];
    float play_now = 0.0f;      // the playing meter over this block (the audio thread's)
    float raw[WIN * CH], filt[WIN * CH];   // a voice's frames read at a speed (mix_voices)
    int lim_fresh = 1, safe_fresh = 1, mono_fresh = 1;
    int no_voices = 0;          // this block's voice scans skipped (mix_in)
    float gate = 1.0f;
    float act = 0.0f;           // the lane's own fade in / out (want_active)
    // the mic effect's pump: this block's mic, handed in (nullptr: the mic ring's)
    const float *mic_feed = nullptr, *mic_cur = nullptr;
    int have_params = 0;        // settings came since the lane opened
    i64 ps_seq = 1;             // the settings snapshot in use: up by one each time new ones
                                // are taken (the audio thread's)
    std::atomic<int> want_active{0};
    // scratch
    float bus[CHUNK * CH], snd[CHUNK * CH], in[CHUNK * CH], mic[CHUNK * CH], tmp[CHUNK * CH];
    double dw[4 * CHUNK];
    // the lowpass for a voice read faster than 1 at a step of its own (aa_own), by its speed
    struct OwnAa {
        int key = -1, n = 0;
        float h[AA_MAX];
    } aa_own[AA_OWN];
    int aa_next = 0;
    // what Python reads
    std::atomic<float> peak{0.0f};
    std::atomic<float> play{0.0f};   // what's playing, before the mic (EngineBus._bus's)
    std::atomic<float> peak_max{0.0f}, play_max{0.0f};   // ...the loudest since ob_eng_meter
    // where each voice is (ob_eng_where): voices[k]'s handle << 32 | its place (0..1, float
    // bits) as the last block ended, 0: none. `applied`: the newest PLAY the lane took then
    std::atomic<uint64_t> where[MAX_VOICES] = {};
    std::atomic<u32> applied_pub{0};
    u32 applied = 0;            // (the audio thread's) the newest PLAY taken
    int where_on = 0;           // (the audio thread's) a voice was published last block
    std::atomic<int> active{0};
    std::atomic<i64> callbacks{0}, frames{0}, dropped{0};
    // only for measuring (ob_eng_lane_counters), written by the audio thread alone
    std::atomic<i64> cb_max_ns{0}, late{0}, aa_miss{0}, idle_skips{0}, lim_skips{0};
    std::atomic<i64> cb_hist[CB_BINS] = {};
    i64 last_ns = 0;            // when the last callback started (0: none since it was reset)
    std::atomic<i64> gap_max{0};   // the longest wait between two callbacks since ob_eng_meter
    std::atomic<i64> last_at{0};   // last_ns, for other threads (ob_eng_since)
    int last_frames = 0;
    // odd while it mixes, one more each time it starts or ends: a sound's second taken back
    // is freed once every lane has been out of mix() since (ob_eng_mixing)
    std::atomic<uint64_t> mixing{0};
    std::atomic<int> running{0};
    std::atomic<int> rate{0};
    std::atomic<int> mode{0};   // 0 closed, 1 a device, 2 pulled (ob_eng_render)
    // the device (only the caller's thread touches these)
    int open = 0;
    ma_context ctx;
    ma_device dev;
};

Sound g_sounds[MAX_SOUNDS];
// Each lane is made the first time Python's side uses it (lane_get, never on an audio thread)
// and kept from then on: a lane is ~5 MB and most of the 11 (the Also play on copies) are
// never used. Made in memory the system hands out as zero pages, so only what's touched is
// really used.
std::atomic<Lane *> g_lane[LANES];
std::atomic<int> g_epoch[LANES];   // one more each time a lane closes (made or not)

// the lane if it's been made (any thread)
inline Lane *lane_if(int k) { return g_lane[k].load(std::memory_order_acquire); }

// only for measuring (ob_eng_counters): big blocks held and their bytes, pitch buffers made
std::atomic<i64> g_big_n{0}, g_big_bytes{0}, g_pitch_bufs{0};

// `bytes` of zeroes (nullptr: no memory): straight from the system for anything big, so its
// untouched pages cost nothing in RAM
void *big_alloc(size_t bytes) {
#if defined(_WIN32)
    void *p = VirtualAlloc(nullptr, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
#else
    void *p = calloc(1, bytes);
#endif
    if (p) {
        g_big_n.fetch_add(1, std::memory_order_relaxed);
        g_big_bytes.fetch_add((i64)bytes, std::memory_order_relaxed);
    }
    return p;
}
void big_free(void *p, size_t bytes) {
    if (!p)
        return;
    g_big_n.fetch_sub(1, std::memory_order_relaxed);
    g_big_bytes.fetch_sub((i64)bytes, std::memory_order_relaxed);
#if defined(_WIN32)
    VirtualFree(p, 0, MEM_RELEASE);
#else
    free(p);
#endif
}

// a steady clock in nanoseconds (callback timing)
inline i64 clock_ns() {
#if defined(_WIN32)
    static const double ns = [] { LARGE_INTEGER v; QueryPerformanceFrequency(&v); return 1e9 / (double)v.QuadPart; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (i64)((double)c.QuadPart * ns);
#else
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (i64)t.tv_sec * 1000000000 + t.tv_nsec;
#endif
}

// a ring's frames, made the first time it's used (Python's threads only); kept from then on.
// false: no memory (it stays silent)
template <class R> bool ring_make(R &g) {
    if (g.buf.load(std::memory_order_acquire))
        return true;
    float *b = (float *)big_alloc(sizeof(float) * (size_t)R::CAP * CH);
    if (!b)
        return false;
    float *none = nullptr;
    if (!g.buf.compare_exchange_strong(none, b, std::memory_order_acq_rel))
        big_free(b, sizeof(float) * (size_t)R::CAP * CH);   // (another thread made it first)
    return true;
}

// a pitch shifter's buffers, made the first time it's switched on (Python's threads only)
void pitch_make(Pitch &s) {
    if (s.buf.load(std::memory_order_acquire))
        return;
    PitchBuf *b = (PitchBuf *)big_alloc(sizeof(PitchBuf));
    if (!b)
        return;   // (then it stays off)
    PitchBuf *none = nullptr;
    if (!s.buf.compare_exchange_strong(none, b, std::memory_order_acq_rel))
        big_free(b, sizeof(PitchBuf));
    else
        g_pitch_bufs.fetch_add(1, std::memory_order_relaxed);
}


inline bool lane_ok(int lane) { return lane >= 0 && lane < LANES; }

inline float clampf(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }
inline bool finite_f(float x) { return x == x && x - x == 0.0f; }

// `frames` frames (interleaved stereo at RATE) into one of a lane's rings (one writer per
// ring at a time); the frames taken (fewer when it's full: the reader skips ahead).
int ring_push(InRing &g, const float *x, int frames) {
    float *buf = g.buf.load(std::memory_order_acquire);
    if (!buf)
        return 0;   // (not made: nothing reads it)
    i64 w = g.w.load(std::memory_order_relaxed);
    i64 space = RING_CAP - (w - g.r.load(std::memory_order_acquire));
    i64 n = frames < space ? frames : space;
    for (i64 i = 0; i < n; ++i) {
        float *d = buf + ((w + i) & (RING_CAP - 1)) * CH;
        float l = x[2 * i], r = x[2 * i + 1];
        d[0] = finite_f(l) ? l : 0.0f;
        d[1] = finite_f(r) ? r : 0.0f;
    }
    g.w.store(w + n, std::memory_order_release);
    return (int)n;
}
inline bool finite_d(double x) { return x == x && x - x == 0.0; }
inline double clamp_d(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }

// ------------------------------------------------------------------ voices

// frame r (inside it) of a voice's sound, one channel: from its array, or the decoded second
// it's in (a paged sound: silence while that isn't in, as sounds.stream's frames())
inline float raw_at(const Voice &v, i64 r, int c) {
    if (v.pages) {
        i64 f = r + v.off, k = f / PAGE;
        const float *p = k < v.npages ? v.pages[k].load(std::memory_order_seq_cst) : nullptr;
        if (!p) {
            g_page_miss.fetch_add(1, std::memory_order_relaxed);
            return 0.0f;
        }
        return p[(f - k * PAGE) * CH + c];
    }
    return v.i16 ? ((const int16_t *)v.data)[r * CH + c] * I16_SCALE
                 : ((const float *)v.data)[r * CH + c];
}

// frame k of a voice's sound as it plays (one channel): a one-shot is silent outside it; a
// loop wraps into [xf, n) with its end blended into its start (engineparts.span)
inline float at(const Voice &v, i64 k, int c) {
    if (k < 0)
        return 0.0f;
    i64 r = k;
    if (v.loop) {
        i64 head = v.n - v.xf;
        if (k >= v.n)
            r = v.xf + (k - v.xf) % head;
        float x = raw_at(v, r, c);
        if (v.xf && r >= head) {
            float y = raw_at(v, r - head, c);
            x += (y - x) * ((float)(r - head) / (float)v.xf);
        }
        return x;
    }
    if (r >= v.n)
        return 0.0f;
    return raw_at(v, r, c);
}

inline double wrap(const Voice &v, double p) {
    if (!v.loop || p < (double)v.n)
        return p;
    double span = (double)(v.n - v.xf);
    return (double)v.xf + fmod(p - (double)v.xf, span);
}

void release_sound(int k) {
    Sound &snd = g_sounds[k];
    if (snd.unloads.fetch_sub(1, std::memory_order_acq_rel) == 1) {
        int ready = READY;
        snd.state.compare_exchange_strong(ready, RELEASED, std::memory_order_acq_rel);
    }
}

void free_voice(Voice &v) {
    if (v.handle && v.sound >= 0 && v.sound < MAX_SOUNDS)
        g_sounds[v.sound].users.fetch_sub(1, std::memory_order_relaxed);
    v.handle = 0;
}

void ramp_to(Voice &v, float target, float secs) {
    float frames = (float)RATE * (secs > FADE_S ? secs : FADE_S);
    v.target = target;
    v.step = 1.0f / frames;
}

// voice v's volume line (v is one of L->voices)
inline Line &line_of(Lane *L, Voice &v) { return L->vline[&v - L->voices]; }

void set_line(Lane *L, Voice &v, const Line &ln) {
    line_of(L, v) = ln;
    v.line_n = ln.n;
    v.lc.i = 0;
    v.lc.e_i = -1;
    v.tail = ln.n ? 0.0f : v.tail0;   // (a line does the fade out itself)
}

// the lines Python sent: to their voice, or held until its PLAY comes
void take_lines(Lane *L) {
    u32 t = L->ltail.load(std::memory_order_relaxed);
    while (t != L->lhead.load(std::memory_order_acquire)) {
        const LineMsg &m = L->lq[t % LINE_Q];
        bool found = false;
        for (auto &v : L->voices)
            if (v.handle && v.handle == m.handle) {
                set_line(L, v, m.line);
                found = true;
            }
        if (!found) {
            LineMsg *slot = nullptr;
            for (auto &p : L->lpend)
                if (p.handle == m.handle) {
                    slot = &p;
                    break;
                }
            if (!slot) {
                slot = &L->lpend[L->lpend_at];
                L->lpend_at = (L->lpend_at + 1) % LINE_PEND;
            }
            *slot = m;
        }
        L->ltail.store(++t, std::memory_order_release);
    }
}

// the line's level at `sec` seconds into a sound `len` seconds long (volumeline.gain_of).
// `lc` remembers the part it was last in, so the next look starts there, not at point 0
inline float line_gain(const Line &ln, double sec, LineAt &lc) {
    const int n = ln.n;
    double at = sec < 0.0 ? 0.0 : (sec > ln.t[n - 1] ? ln.t[n - 1] : sec);
    // searchsorted(ts, at, side="right") - 1, into [0, n - 2]. The points are in order
    // (ob_eng_line), so the last answer is a place to go on from while its point is still at
    // or before `at`; otherwise (a seek back, a loop) from the start
    int i = lc.i;
    if (i < 0 || i >= n || (i > 0 && !(ln.t[i] <= at)))
        i = 0;
    while (i + 1 < n && ln.t[i + 1] <= at)
        ++i;
    lc.i = i;
    if (i > n - 2)
        i = n - 2;
    const double span = ln.t[i + 1] - ln.t[i];
    double u = (at - ln.t[i]) / (span > 0.0 ? span : 1.0);
    u = u < 0.0 ? 0.0 : (u > 1.0 ? 1.0 : u);
    if (ln.c[i] != 0.0) {   // volumeline.shape
        if (lc.e_i != i) {   // (each part's bend, worked out once)
            const double e = pow(2.0, ln.c[i] * LINE_BEND);
            for (int k = 0; k <= LINE_TAB; ++k)
                lc.tab[k] = pow((double)k / (double)LINE_TAB, e);
            lc.e_i = i;
        }
        const double x = u * (double)LINE_TAB;
        int j = (int)x;
        j = j > LINE_TAB - 1 ? LINE_TAB - 1 : j;
        u = lc.tab[j] + (lc.tab[j + 1] - lc.tab[j]) * (x - (double)j);
    }
    return (float)(ln.lv[i] + (ln.lv[i + 1] - ln.lv[i]) * u);
}

// the line's level at frame i of a block that starts at p0, read at sp (in float32:
// at = p_start + vspeed * arange, over per_s = RATE * step)
inline float line_at(Lane *L, Voice &v, float p0, float sp, int i) {
    return line_gain(line_of(L, v), (double)((p0 + sp * (float)i) / (float)(RATE * v.speed)), v.lc);
}

void apply(Lane *L, const Cmd &m) {
    if (m.op == PLAY) {
        L->applied = m.handle;   // (taken, played or not: it never comes later)
        if (m.sound < 0 || m.sound >= MAX_SOUNDS)
            return;
        Sound &snd = g_sounds[m.sound];
        // (being let go of: another lane may finish that before this voice would end)
        if (snd.state.load(std::memory_order_acquire) != READY ||
            snd.unloads.load(std::memory_order_acquire) != 0)
            return;
        Voice *v = nullptr;
        for (auto &x : L->voices)
            if (!x.handle) {
                v = &x;
                break;
            }
        if (!v) {
            L->dropped.fetch_add(1, std::memory_order_relaxed);
            return;
        }
        v->handle = m.handle;
        v->sound = m.sound;
        v->data = snd.data;
        v->n = snd.n;
        v->i16 = snd.i16;
        v->pages = snd.pages;
        v->npages = snd.npages;
        v->off = snd.off;
        v->loop = (m.flag & F_LOOP) != 0;
        v->preview = (m.flag & F_PREVIEW) != 0;
        v->fixed = (m.flag & F_FIXED) != 0;
        v->staged = (m.flag & F_STAGED) != 0;
        i64 xf = (i64)(LOOP_XF_S * RATE);
        v->xf = (v->loop && v->n > 4 * xf) ? xf : 0;
        v->pos = (double)(m.frame < 0 ? 0 : (m.frame >= v->n ? (v->n ? v->n - 1 : 0) : m.frame));
        v->speed = m.speed;
        v->gain = v->gnow = m.a;
        v->stopping = 0;
        v->paused = (m.flag & F_PAUSED) != 0;
        if (v->paused) {   // held silent where it is until resumed (read in from disk)
            v->gate = v->target = 0.0f;
            v->step = 1.0f / ((float)RATE * (m.b > FADE_S ? m.b : FADE_S));
        } else if (m.b > 0.0f) {
            v->gate = 0.0f;
            v->target = 1.0f;
            v->step = 1.0f / ((float)RATE * m.b);
        } else {
            v->gate = v->target = 1.0f;
            v->step = 0.0f;
        }
        v->tail = v->tail0 = (m.c > 0.0f && !v->loop) ? (float)(m.c * RATE * m.speed) : 0.0f;
        v->line_n = 0;
        v->lc.i = 0;
        v->lc.e_i = -1;
        if (m.flag & F_LINE) {   // its line came first (ob_eng_line): it's queued or held
            take_lines(L);
            for (auto &p : L->lpend)
                if (p.handle == m.handle) {
                    set_line(L, *v, p.line);
                    p.handle = 0;
                    break;
                }
        }
        snd.users.fetch_add(1, std::memory_order_relaxed);
        return;
    }
    if (m.op == UNLOAD) {
        if (m.sound < 0 || m.sound >= MAX_SOUNDS)
            return;
        for (auto &v : L->voices)   // (Python only unloads a sound nothing plays)
            if (v.handle && v.sound == m.sound)
                free_voice(v);
        release_sound(m.sound);
        return;
    }
    for (auto &v : L->voices) {
        if (!v.handle || (m.handle && v.handle != m.handle))
            continue;
        switch (m.op) {
        case STOP:
            v.stopping = 1;
            ramp_to(v, 0.0f, m.a);
            break;
        case PAUSE:
            if (!v.stopping) {
                v.paused = m.flag;
                ramp_to(v, m.flag ? 0.0f : 1.0f, FADE_S);
            }
            break;
        case SEEK: {
            double p = (double)m.a * (double)v.n;
            v.pos = p < 0.0 ? 0.0 : (p >= (double)v.n ? (double)(v.n ? v.n - 1 : 0) : p);
            if (!v.stopping && !v.paused) {   // a jump: up from silence, not a click
                v.gate = 0.0f;
                ramp_to(v, 1.0f, FADE_S);
            }
            break;
        }
        case GAIN:
            v.gain = m.a;
            break;
        case SPEED:
            v.speed = m.speed;
            break;
        default:
            break;
        }
    }
}

// the commands Python queued, applied; how many (only a command can start a voice)
int take_commands(Lane *L) {
    take_lines(L);
    u32 t = L->tail.load(std::memory_order_relaxed);
    int k = 0;
    for (; k < MAX_CMDS_PER_BLOCK; ++k) {
        if (t == L->head.load(std::memory_order_acquire))
            break;
        apply(L, L->q[t % QUEUE]);
        L->tail.store(++t, std::memory_order_release);
    }
    for (auto &kill : L->kills) {
        u32 h = kill.load(std::memory_order_acquire);
        if (!h)
            continue;
        for (auto &v : L->voices)
            if (v.handle == h) {
                v.stopping = 1;
                ramp_to(v, 0.0f, FADE_S);
            }
        kill.store(0, std::memory_order_release);
    }
    return k;
}

// a voice's gate (its fade) one frame on
inline float gate_step(Voice &v) {
    float g = v.gate;
    if (g != v.target) {
        g = v.target > g ? (g + v.step > v.target ? v.target : g + v.step)
                         : (g - v.step < v.target ? v.target : g - v.step);
        v.gate = g;
    }
    return g;
}

// engineparts._aa_taps(sp): the lowpass ahead of a read at sp (> 1) for a voice at a step of
// its own (a sound at another rate), made for that voice's own speed; Params' (and
// a stage's) are for the live speed alone. Made on the lane's thread when its speed changes.
double bessel_i0(double x) {   // (numpy.kaiser's)
    double sum = 1.0, term = 1.0, q = x * x / 4.0;
    for (int k = 1; k < 200 && term > 1e-17 * sum; ++k) {
        term *= q / ((double)k * (double)k);
        sum += term;
    }
    return sum;
}

const float *aa_own(Lane *L, double sp, int *n) {
    const int key = (int)floor(sp * 1000.0 + 0.5);   // round(speed, 3)
    for (auto &c : L->aa_own)
        if (c.key == key) {
            *n = c.n;
            return c.h;
        }
    L->aa_miss.fetch_add(1, std::memory_order_relaxed);
    auto &c = L->aa_own[L->aa_next];
    L->aa_next = (L->aa_next + 1) % AA_OWN;
    const double k = key / 1000.0, pi = 3.14159265358979323846;
    const double width = 0.2 / k, beta = 0.1102 * (AA_DB - 8.7);
    int taps = (int)ceil((AA_DB - 8.0) / (2.285 * 2.0 * pi * width)) | 1;
    if (taps > AA_MAX)
        taps = AA_MAX;
    const double i0b = bessel_i0(beta);
    float sum = 0.0f;
    for (int i = 0; i < taps; ++i) {
        const double t = (double)(i - taps / 2) / k;
        const double sinc = t == 0.0 ? 1.0 : sin(pi * t) / (pi * t);
        const double r = taps > 1 ? 2.0 * i / (double)(taps - 1) - 1.0 : 0.0;
        const double win = bessel_i0(beta * sqrt(fmax(0.0, 1.0 - r * r))) / i0b;
        c.h[i] = (float)(sinc / k * win);
        sum += c.h[i];
    }
    for (int i = 0; i < taps; ++i)
        c.h[i] /= sum;
    c.key = key;
    c.n = taps;
    *n = taps;
    return c.h;
}

// a voice read at `sp` source frames per frame: the frames the
// block reads, lowpassed first when faster than 1 (`aa`: engineparts._aa_taps), then dsp.hermite
// at each position; a one-shot's first and last frames continue the line past its ends. Adds
// into out with the voice's envelope (`plain`: as it is, for its own live stage to run on);
// returns its new position (n once a one-shot has ended).
double read_at_speed(Lane *L, Voice &v, float *out, int frames, double p, double sp, float g0,
                     float dg, const float *aa, int aa_n, bool plain = false) {
    const i64 n = v.n;
    if (n < 2)
        return (double)n;
    int m = frames;
    if (!v.loop) {   // the frames before its end (numpy: searchsorted(pos, n - 1))
        m = 0;
        while (m < frames && p + sp * (double)m < (double)(n - 1))
            ++m;
    }
    if (m) {
        const i64 first = (i64)p, last = (i64)(p + sp * (double)(m - 1));
        const bool lowpass = sp > 1.0 + 1e-4 && aa_n > 0;
        const i64 pad = 1 + (lowpass ? aa_n / 2 : 0);
        const i64 lo = first - pad, w = last + 2 + pad - lo;
        if (w > WIN)
            return p;   // (can't happen: the speed is held to MAX_SPEED and aa_n to AA_MAX)
        float *raw = L->raw;
        for (i64 k = 0; k < w; ++k) {
            raw[2 * k] = at(v, lo + k, 0);
            raw[2 * k + 1] = at(v, lo + k, 1);
        }
        const float *src = raw;
        // at 4x and up most filtered frames are never read: make only the ones that are
        const bool some = lowpass && sp >= 4.0;
        if (some)
            src = L->filt;
        else if (lowpass && ob_fir(raw, w, CH, aa, aa_n, L->filt) == 0)
            src = L->filt;
        i64 made = 0;   // (some) raw frames below this are already filtered
        const float pf = (float)p, spf = (float)sp;
        for (int i = 0; i < m; ++i) {
            const double pos = p + sp * (double)i;
            float env = plain ? 1.0f : gate_step(v) * (g0 + dg * (float)(i + 1));
            if (!plain && v.tail > 0.0f) {
                float left = (float)((double)n - pos);
                if (left < v.tail)
                    env *= clampf(left / v.tail, 0.0f, 1.0f);
            }
            if (!plain && v.line_n)
                env *= line_at(L, v, pf, spf, i);
            const i64 ip = (i64)pos;
            const float f = (float)(pos - (double)ip);
            const float hf = 0.5f * f;
            const i64 k0 = ip - lo - 1;   // the four frames this output reads
            if (some) {
                const i64 from = k0 > made ? k0 : made;
                if (ob_fir_some(raw, w, aa, aa_n, from, k0 + 4, L->filt) != 0)
                    return p;   // (can't happen: the pad keeps every read frame inside)
                made = k0 + 4;
            }
            const float *q = src + k0 * CH;
            for (int c = 0; c < CH; ++c) {
                float p0 = q[c], p1 = q[CH + c], p2 = q[2 * CH + c], p3 = q[3 * CH + c];
                if (!v.loop) {   // past either end: the line goes on (a ramp stays a ramp)
                    if (ip == 0)
                        p0 = 2.0f * p1 - p2;
                    if (ip + 2 > n - 1)
                        p3 = 2.0f * p2 - p1;
                }
                // (the same operations in the same order as dsp.hermite)
                const float in = 3.0f * (p1 - p2) + p3 - p0;
                const float mid = 2.0f * p0 - 5.0f * p1 + 4.0f * p2 - p3 + f * in;
                out[2 * i + c] += (p1 + hf * (p2 - p0 + f * mid)) * env;
            }
            if (!plain && v.stopping && v.gate <= 0.0f)
                break;
        }
    }
    p += sp * (double)frames;
    if (v.loop)
        return wrap(v, p);
    return p < (double)(n - 1) ? p : (double)n;
}

struct Staged;
Staged *stage_of(Lane *L, const Params &ps, Voice &v);
void stage_sweep(Lane *L);
bool mix_staged(Lane *L, const Params &ps, Voice &v, Staged &sg, float *out, int frames,
                double sp, float g0, float dg);

// the lane's voices of one kind added into out (frames * 2, zeroed by the caller): the pad
// sounds at the live speed `live`, or with `fixed` the app's own playback (its own speed);
// returns how many play
int mix_voices(Lane *L, float *out, int frames, int *sounding, int fixed, double live,
               const float *aa, int aa_n, const Params *ps = nullptr) {
    int active = 0;
    if (ps)
        stage_sweep(L);
    for (auto &v : L->voices) {
        if (!v.handle || v.fixed != fixed)
            continue;
        if (v.stopping && (v.gate <= 0.0f || v.paused)) {
            free_voice(v);
            continue;
        }
        if (v.paused && v.gate <= 0.0f) {   // held where it is, silent
            ++active;
            continue;
        }
        Staged *sg = nullptr;
        if (ps && (sg = stage_of(L, *ps, v)) == nullptr && v.staged) {
            if (v.stopping) {   // stopped before it was ever heard: nothing to fade out
                free_voice(v);
                continue;
            }
            if (++v.staged > STAGE_WAIT)   // (it never came: as it is)
                v.staged = 0;
            ++active;   // held where it is until its stage comes
            continue;
        }
        v.staged = 0;
        // a sound going out shuts the mic gate: one that ends in this block doesn't (it's
        // done by then)
        const bool loud = !v.preview && !v.paused;
        if (sg && loud)
            *sounding = 1;
        float g0 = v.gnow, g1 = v.gain;
        float dg = (g1 - g0) / (float)frames;
        double sp = fixed ? v.speed : v.speed * live;
        if (sg)
            sp *= sg->set.speed;
        sp = sp < MIN_SPEED ? MIN_SPEED : (sp > MAX_SPEED ? MAX_SPEED : sp);
        double p = v.pos;
        if (sg) {   // read as it is, its stage run on it, then its gain and fades
            ++active;
            if (!mix_staged(L, *ps, v, *sg, out, frames, sp, g0, dg))
                free_voice(v);
            else
                v.gnow = g1;
            if (!v.handle)
                --active;
            continue;
        }
        if (fabs(sp - 1.0) >= 1e-4) {
            int an = aa_n;
            const float *a = (v.speed != 1.0 && sp > 1.0 + 1e-4) ? aa_own(L, sp, &an) : aa;
            p = read_at_speed(L, v, out, frames, p, sp, g0, dg, a, an);
        } else {
            const float pf = (float)p, spf = (float)sp;
            p = (double)(i64)p;   // (whole frames at speed 1)
            for (int i = 0; i < frames; ++i) {
                if (!v.loop && p >= (double)v.n)
                    break;
                float env = gate_step(v) * (g0 + dg * (float)(i + 1));
                if (v.tail > 0.0f) {
                    float left = (float)((double)v.n - p);
                    if (left < v.tail)
                        env *= clampf(left / v.tail, 0.0f, 1.0f);
                }
                if (v.line_n)
                    env *= line_at(L, v, pf, spf, i);
                i64 k = (i64)p;
                out[2 * i] += at(v, k, 0) * env;
                out[2 * i + 1] += at(v, k, 1) * env;
                p = wrap(v, p + 1.0);
                if (v.stopping && v.gate <= 0.0f)
                    break;
            }
        }
        v.gnow = g1;
        v.pos = p;
        if ((!v.loop && p >= (double)v.n) || (v.stopping && v.gate <= 0.0f)) {
            free_voice(v);
        } else {
            ++active;
            if (loud)
                *sounding = 1;
        }
    }
    return active;
}

// ------------------------------------------------------------------ pushed sources

void ring_setup(InRing &g, int kind) {
    // engine.py / engineparts.AuxSource: the radio's, the mic's and a program's rings
    double pre, mx, grow;
    if (kind == RING_RADIO) {
        pre = 0.1, mx = 0.6, grow = 0.3;
        g.drift = 1, g.kp = 0.01, g.ki = 0.0002;
    } else if (kind == RING_MIC) {
        pre = 0.015, mx = 0.08, grow = 0.0;
        g.drift = 0, g.kp = 0.004, g.ki = 0.000005, g.mic_aim = 1, g.auto_drift = 1;
    } else if (kind == RING_SENT) {   // engine.py's ring_sent (SENT_RING_S, auto drift)
        pre = 0.025, mx = 0.14, grow = 0.06;
        g.drift = 0, g.kp = 0.004, g.ki = 0.000005, g.mic_aim = 1, g.auto_drift = 1;
    } else {
        pre = 0.05, mx = 0.6, grow = 0.25;
        g.drift = 1, g.kp = 0.01, g.ki = 0.0002;
    }
    g.base_prefill = g.prefill = (i64)(RATE * pre);
    g.max_fill = (i64)(RATE * mx);
    g.max_prefill = (i64)(RATE * grow) > g.prefill ? (i64)(RATE * grow) : g.prefill;
    g.calm = 0;
    g.backed_up = g.catch_frames = 0;
    g.fade = (i64)(RATE * 0.004);
    g.ratio = 1.0;
    g.acc = g.integ = 0.0;
    g.last[0] = g.last[1] = 0.0f;
    g.underruns.store(0, std::memory_order_relaxed);
    g.overflows.store(0, std::memory_order_relaxed);
}

// Ring._est_reset: the clock fit starts over (a gap, a skip, a restart)
void est_reset(InRing &g, i64 w) {
    g.est_w0 = w;
    g.est_ex = 0;
    for (double &v : g.sums)
        v = 0.0;
    g.est_next = (i64)(RATE * 2.0);   // EST_MIN_S
    g.est_side = 0;
}

// Ring._glitched
void glitched(InRing &g, i64 w) {
    g.backed_up = g.catch_frames = 0;
    est_reset(g, w);
    if (g.auto_drift && !g.drift
        && g.underruns.load(std::memory_order_relaxed) + g.overflows.load(std::memory_order_relaxed) >= 2)
        g.drift = 1;
}

// Ring._estimate, after a read of n frames
void estimate(InRing &g, i64 w, int n) {
    g.est_ex += n;
    double x = (double)g.est_ex, d = (double)(w - g.est_w0 - g.est_ex);
    double *sm = g.sums;
    sm[0] += 1;
    sm[1] += x;
    sm[2] += d;
    sm[3] += x * x;
    sm[4] += x * d;
    sm[5] += d * d;
    if (g.est_ex < g.est_next)
        return;
    g.est_next = g.est_ex + (i64)(RATE * 1.0);   // EST_CHECK_S
    double k = sm[0], sx = sm[1], sd = sm[2], sxx = sm[3], sxd = sm[4], sdd = sm[5];
    double vxx = sxx - sx * sx / k, vxd = sxd - sx * sd / k, vdd = sdd - sd * sd / k;
    if (k < 8 || vxx <= 0)
        return;
    double slope = vxd / vxx;
    double rem = vdd - slope * vxd;
    double se = sqrt((rem > 0 ? rem : 0.0) / (k - 2) / vxx);
    int side = (slope > 0) - (slope < 0);
    double floor_ = 6 * se > 0.00005 ? 6 * se : 0.00005;   // DRIFT_MIN
    if ((slope < 0 ? -slope : slope) < floor_)
        side = 0;
    if (side && side == g.est_side) {
        g.integ = slope < -0.02 ? -0.02 : (slope > 0.02 ? 0.02 : slope);
        g.drift = 1;
    }
    g.est_side = side;
    if (g.est_ex >= (i64)(RATE * 30.0))   // EST_MAX_S: on time so far, a fresh fit
        est_reset(g, w);
}

void ring_restart(InRing &g) {   // (the reader's thread, or with no reader running)
    g.r.store(g.w.load(std::memory_order_acquire), std::memory_order_release);
    g.primed = 0;
    g.fade_in = 1;
    g.stop_left = 0;
    g.backed_up = g.catch_frames = 0;
    est_reset(g, g.w.load(std::memory_order_acquire));
}

inline const float *ring_at(const InRing &g, i64 frame) {
    return g.buf.load(std::memory_order_relaxed) + (frame & (RING_CAP - 1)) * CH;
}

// n frames of the source into out (frames * 2): true if anything came
bool ring_read(InRing &g, float *out, int n) {
    if (!g.buf.load(std::memory_order_acquire))
        return false;   // (not made: nothing was ever written)
    if (g.clear_req.exchange(0, std::memory_order_acq_rel)) {
        ring_restart(g);
        g.prefill = g.base_prefill;
    }
    i64 r = g.r.load(std::memory_order_relaxed);
    const i64 wnow = g.w.load(std::memory_order_acquire);
    i64 count = wnow - r;
    if (g.fade_req.exchange(0, std::memory_order_acq_rel)) {
        if (count && g.primed)
            g.stop_left = g.fade;
        else {
            ring_restart(g);
            return false;
        }
    }
    if (g.stop_left) {   // fading out what's queued, then dropping the rest
        i64 k = count < g.stop_left ? count : g.stop_left;
        k = k < n ? k : n;
        for (i64 i = 0; i < k; ++i) {
            float f = (float)(g.stop_left - 1 - i) / (float)g.fade;
            const float *s = ring_at(g, r + i);
            out[2 * i] = s[0] * f;
            out[2 * i + 1] = s[1] * f;
        }
        for (i64 i = k; i < n; ++i)
            out[2 * i] = out[2 * i + 1] = 0.0f;
        g.r.store(r + k, std::memory_order_release);
        g.stop_left -= k;
        if (k < n || !g.stop_left)
            ring_restart(g);
        return k > 0;
    }
    if (count > g.max_fill) {   // too far behind: skip ahead to the cushion (a jump, faded)
        r = r + count - g.prefill;
        g.r.store(r, std::memory_order_release);
        count = g.prefill;
        g.overflows.fetch_add(1, std::memory_order_relaxed);
        glitched(g, r + count);
        g.fade_in = 1;
    }
    if (!g.primed) {
        if (count < g.prefill + n)
            return false;
        g.primed = 1;
        g.fade_in = 1;
        est_reset(g, r + count);
    }
    i64 m = n;
    if (g.drift) {
        const double lim = 0.02;
        // the mic aims at the cushion plus the read,
        // the others at the bare cushion
        double aim = g.mic_aim ? (double)(g.prefill + n) : (double)(g.prefill > 1 ? g.prefill : 1);
        double err = ((double)count - (g.mic_aim ? aim : (double)g.prefill)) / aim;
        err = err < -1.0 ? -1.0 : (err > 1.0 ? 1.0 : err);
        g.integ += err * g.ki;
        g.integ = g.integ < -lim ? -lim : (g.integ > lim ? lim : g.integ);
        double want = err * g.kp + g.integ;
        want = 1.0 + (want < -lim ? -lim : (want > lim ? lim : want));
        g.ratio += (want - g.ratio) * 0.05;   // glide, no audible warble
        g.acc += n * g.ratio;
        m = (i64)g.acc;
        if (m < 1)
            m = 1;
        g.acc -= (double)m;
    } else if (g.auto_drift) {
        // A short output stall can leave a constant backlog even with identical
        // clocks. Ignore normal block jitter. After a full second over target by
        // 10 ms, ease back at 0.5% until within 5 ms of the cushion.
        i64 extra = count - n - g.prefill;
        if (extra <= RATE / 200 || (g.backed_up < RATE && extra < RATE / 100)) {
            g.backed_up = g.catch_frames = 0;
        } else if (g.backed_up < RATE) {
            g.backed_up += n;
        } else {
            g.catch_frames += n;
            i64 take = g.catch_frames / 200;
            m += take < extra ? take : extra;
            g.catch_frames %= 200;
        }
    }
    if (count < m) {   // ran dry: play out what's left, fading, then wait for a cushion
        g.primed = 0;
        g.acc = 0.0;
        g.calm = 0;
        g.underruns.fetch_add(1, std::memory_order_relaxed);
        glitched(g, r + count);
        i64 grown = (i64)(g.prefill * 1.5);
        g.prefill = grown < g.max_prefill ? grown : g.max_prefill;
        i64 k = count < n ? count : n;
        for (i64 i = 0; i < n; ++i) {
            if (i < k) {
                float f = k > 1 ? 1.0f - (float)i / (float)(k - 1) : 0.0f;
                const float *s = ring_at(g, r + i);
                out[2 * i] = s[0] * f;
                out[2 * i + 1] = s[1] * f;
            } else {
                out[2 * i] = out[2 * i + 1] = 0.0f;
            }
        }
        g.r.store(r + k, std::memory_order_release);
        return k > 0;
    }
    if (m == n) {
        for (int i = 0; i < n; ++i) {
            const float *s = ring_at(g, r + i);
            out[2 * i] = s[0];
            out[2 * i + 1] = s[1];
        }
    } else {   // m frames stretched to n: Ring.read's cubic, from the frame before
        i64 avail = count < m + 2 ? count : m + 2;
        ob_ring_cubic(g.buf.load(std::memory_order_relaxed), RING_CAP, CH, r & (RING_CAP - 1), avail, g.last, m, n, out);
    }
    const float *lf = ring_at(g, r + m - 1);
    g.last[0] = lf[0];
    g.last[1] = lf[1];
    g.r.store(r + m, std::memory_order_release);
    if (g.fade_in) {   // (re)starting or after a skip: no hard edge
        g.fade_in = 0;
        i64 k = g.fade < n ? g.fade : n;
        for (i64 i = 0; i < k; ++i) {
            float f = k > 1 ? (float)i / (float)(k - 1) : 1.0f;
            out[2 * i] *= f;
            out[2 * i + 1] *= f;
        }
    }
    if (g.auto_drift && !g.drift)
        estimate(g, wnow, n);
    // thirty seconds without a gap: a quarter of the extra cushion goes back (Ring._calm_down).
    // The drift loop takes the fill down at 2 % at most, so nothing is heard; a ring without
    // drift tracking uses the smaller cushion from its next priming.
    g.calm += n;
    if (g.prefill > g.base_prefill && g.calm >= (i64)RATE * 30) {
        g.calm = 0;
        const i64 less = g.prefill - (g.prefill - g.base_prefill + 3) / 4;
        g.prefill = less > g.base_prefill ? less : g.base_prefill;
    }
    return true;
}

// ------------------------------------------------------------------ the chain

// x times a volume gliding from where the last block of `what` ended (EngineBus._vol)
void vol(Lane *L, int what, float *x, int n, float v) {
    float g0 = L->glide_set[what] ? L->glide[what] : v;
    L->glide[what] = v;
    L->glide_set[what] = 1;
    if (g0 == v) {
        if (v != 1.0f)
            for (int i = 0; i < n * CH; ++i)
                x[i] *= v;
        return;
    }
    float d = (v - g0) / (float)n;
    for (int i = 0; i < n; ++i) {
        float g = g0 + d * (float)(i + 1);
        x[2 * i] *= g;
        x[2 * i + 1] *= g;
    }
}

// soft_limit: transparent below the knee, a smooth saturation above
inline float soft(float x, float knee) {
    float a = x < 0 ? -x : x;
    if (a <= knee)
        return x;
    float head = 1.0f - knee;
    float y = knee + head * tanhf((a - knee) / head);
    return x < 0 ? -y : y;
}

void loud_boost(float *x, int n, float ceiling) {
    for (int i = 0; i < n * CH; ++i)
        x[i] = soft(x[i] / ceiling, 0.89f) * ceiling;
}

// one biquad cascade over one channel of an interleaved block, in place (transposed
// direct form II, scipy's zi layout)
void sos_run(const Sos &s, double z[][CH][2], float *x, int n, int c) {
    for (int k = 0; k < s.n; ++k) {
        const double *q = s.c[k];
        double z1 = z[k][c][0], z2 = z[k][c][1];
        for (int i = 0; i < n; ++i) {
            double in = x[2 * i + c], o = q[0] * in + z1;
            z1 = q[1] * in - q[3] * o + z2;
            z2 = q[2] * in - q[4] * o;
            x[2 * i + c] = (float)o;
        }
        z[k][c][0] = z1;
        z[k][c][1] = z2;
    }
}

void sos_both(const Sos &s, SosState &st, float *x, int n) {
    if (s.n <= 0)
        return;
    sos_run(s, st.z, x, n, 0);
    sos_run(s, st.z, x, n, 1);
}

// dsp.SmoothSos as eq.EQ runs it: a new curve (or on / off) crossfades from the old one
// over EQ_FADE samples, each running with its own memory meanwhile
void smooth_run(Eq &e, float *x, float *y, int n, bool want, int key, const Sos &sos) {
    bool on = want && sos.n > 0;
    int k = on ? key : -1;
    bool fresh = e.fresh != 0;
    e.fresh = 0;
    if (e.pos < 0 && (k != e.key)) {   // a new curve (or off, or on): fade to it
        if (!(on == false && e.on == false)) {
            e.old = e.cur;
            e.zo = e.zc;
            e.old_on = e.on;
            e.pos = fresh ? -1 : 0;
        }
        e.key = k;
        e.on = on;
        if (on) {   // (dsp.SmoothSos: the new design picks up the old one's memory)
            bool same = e.old_on && e.old.n == sos.n;
            e.cur = sos;
            if (!same)
                memset(&e.zc, 0, sizeof(e.zc));
        }
    }
    if (!e.on && e.pos < 0)
        return;   // straight through
    if (e.pos >= 0) {
        memcpy(y, x, sizeof(float) * (size_t)n * CH);
        if (e.old_on)
            sos_both(e.old, e.zo, y, n);
    }
    if (e.on)
        sos_both(e.cur, e.zc, x, n);
    if (e.pos >= 0) {   // y: the old, x: the new
        for (int i = 0; i < n; ++i) {
            double k = (double)(e.pos + i + 1);
            k = k < (double)EQ_FADE ? k : (double)EQ_FADE;
            float t = (float)(0.5 - 0.5 * cos(3.141592653589793 * k / (double)EQ_FADE));
            x[2 * i] = y[2 * i] + (x[2 * i] - y[2 * i]) * t;
            x[2 * i + 1] = y[2 * i + 1] + (x[2 * i + 1] - y[2 * i + 1]) * t;
        }
        e.pos += n;
        if (e.pos >= EQ_FADE)
            e.pos = -1;
    }
}

void eq_run(Lane *L, Eq &e, float *x, int n, bool want, int key, const Sos &sos) {
    smooth_run(e, x, L->tmp, n, want, key, sos);
}

void mono_reset(Mono &m) {
    memset(m.fstate, 0, sizeof(m.fstate));
    for (int b = 0; b < 3; ++b) {
        double *st = m.bands + b * 5;
        st[0] = st[1] = st[2] = 0.0;
        st[3] = st[4] = 1.0;   // polarity +, gain 1
    }
}

void mono_run(const Params &p, Mono &m, float *x, float *tmp, int n) {
    double k = 1.0 - exp(-(double)n / ((double)RATE * 1.0));   // SmartMono.TAU_S
    if (ob_smartmono(p.mono_coef, m.fstate, m.bands, k, p.mono_tune[0], p.mono_tune[1],
                     p.mono_tune[2], x, tmp, n, m.work) == 0)
        memcpy(x, tmp, sizeof(float) * (size_t)n * CH);
}

// destination.Processor: harmonics, low cut, ceiling, compressor, mono
void dest_run(Lane *L, const Params &p, float *x, int n) {
    Dest &d = L->dest;
    if (!p.dest_on) {
        d.g = 1.0;
        d.pw_set = 0;
        d.key = -1;
        return;
    }
    if (p.dest_key != d.key) {   // its filters changed: their memory starts over
        d.key = p.dest_key;
        memset(&d.lp, 0, sizeof(d.lp));
        memset(&d.bp, 0, sizeof(d.bp));
        memset(&d.cut, 0, sizeof(d.cut));
        memset(&d.ceil, 0, sizeof(d.ceil));
        d.env = 0.0;
    }
    if (p.bass > 0.0f && p.lp.n > 0 && p.bp.n > 0) {
        // the sub-bass's harmonics, normalised by its envelope (Processor._harmonics)
        float *h = L->tmp;
        for (int i = 0; i < n; ++i)
            h[2 * i] = (x[2 * i] + x[2 * i + 1]) * 0.5f;
        sos_run(p.lp, d.lp.z, h, n, 0);
        double a = exp(-1.0 / ((double)RATE * 0.015));
        for (int i = 0; i < n; ++i) {
            double low = h[2 * i];
            d.env = (1.0 - a) * fabs(low) + a * d.env;
            double env = d.env > 1e-5 ? d.env : 1e-5;
            double u = low / env;
            h[2 * i] = (float)((fabs(u) + 0.5 * tanh(1.5 * u)) * env);
        }
        sos_run(p.bp, d.bp.z, h, n, 0);
        float amt = p.bass;
        for (int i = 0; i < n; ++i) {
            float v = h[2 * i] * amt;
            x[2 * i] += v;
            x[2 * i + 1] += v;
        }
    }
    sos_both(p.cut, d.cut, x, n);
    sos_both(p.ceil, d.ceil, x, n);
    if (p.comp > 0.0f) {   // block RMS compressor (Processor._compress)
        double pw = 0.0;
        for (int i = 0; i < n * CH; ++i)
            pw += (double)x[i] * (double)x[i];
        pw /= (double)(n * CH);
        double g;
        if (10.0 * log10(pw + 1e-20) < -50.0) {
            g = d.g;
        } else {
            if (!d.pw_set) {
                d.pw = pw;
                d.pw_set = 1;
            }
            double tau = pw > d.pw ? 0.03 : 0.30;
            double k = exp(-(double)n / ((double)RATE * tau));
            d.pw = k * d.pw + (1.0 - k) * pw;
            double over = 10.0 * log10(d.pw + 1e-20) + 20.0;
            double ratio = 1.0 + 3.0 * p.comp;
            g = over > 0 ? pow(10.0, -over * (1.0 - 1.0 / ratio) / 20.0) : 1.0;
        }
        double g0 = d.g;
        for (int i = 0; i < n; ++i) {
            float gg = (float)(g0 + (g - g0) * (double)(i + 1) / (double)n);
            x[2 * i] *= gg;
            x[2 * i + 1] *= gg;
        }
        d.g = g;
    }
    if (p.dest_mono)
        mono_run(p, d.mono, x, L->tmp, n);
}

// Ducker.process: the sounds' gain this block, ramped into g (n values); false: 1 all along
bool duck_run(Lane *L, const float *mic, int n, float depth_db, float *g) {
    Ducker &k = L->duck;
    double dt = (double)n / RATE;
    if (mic) {
        double sq = 0.0;
        for (int i = 0; i < n * CH; ++i)
            sq += (double)mic[i] * (double)mic[i];
        double lvl = 10.0 * log10(sq / (double)(n * CH) + 1e-12);
        if (!k.heard) {
            k.heard = 1;
            k.floor_db = lvl;
        }
        if (lvl < k.floor_db)
            k.floor_db += (lvl - k.floor_db) * (dt / 0.2 < 1.0 ? dt / 0.2 : 1.0);
        else
            k.floor_db += (lvl - k.floor_db) < 3.0 * dt ? lvl - k.floor_db : 3.0 * dt;
        double need = k.floor_db + 12.0 > -50.0 ? k.floor_db + 12.0 : -50.0;
        if (lvl > need)
            k.held = 0.35;
        else
            k.held = k.held - dt > 0.0 ? k.held - dt : 0.0;
    } else {
        k.held = k.held - dt > 0.0 ? k.held - dt : 0.0;
    }
    double target = (depth_db < 0 && k.held > 0) ? depth_db : 0.0;
    double g0 = k.gain_db;
    if (target == 0.0 && g0 == 0.0)
        return false;
    double tau = target < g0 ? 0.03 : 0.4;
    double g1 = target + (g0 - target) * exp(-dt / tau);
    if (fabs(g1 - target) < 0.05)
        g1 = target;
    k.gain_db = g1;
    if (g1 == g0) {   // held: one gain for the whole block (the same bits the ramp gives)
        const float h = (float)pow(10.0, g0 / 20.0);
        for (int i = 0; i < n; ++i)
            g[i] = h;
        return true;
    }
    for (int i = 0; i < n; ++i)
        g[i] = (float)pow(10.0, (g0 + (g1 - g0) * (double)(i + 1) / (double)n) / 20.0);
    return true;
}

void limiter_reset(Limiter &m) {
    for (auto &v : m.need) v = 1.0f;
    for (auto &v : m.box) v = 1.0f;
    for (auto &v : m.fhist) v = 1.0f;
    for (auto &v : m.delay) v = 0.0f;
    m.env[0] = m.env[1] = 0.0;
    m.settled = 1;
}

// every one of n floats is +0.0 (by its bits: a -0.0 isn't)
bool zero_bits(const float *x, int n) {
    u32 any = 0;
    for (int i = 0; i < n; ++i) {
        u32 b;
        memcpy(&b, x + i, sizeof b);
        any |= b;
    }
    return any == 0;
}

// at rest: what limiter_reset leaves (no gain held back, nothing in its look-ahead). A block
// of +0.0 then comes out as +0.0 and leaves it as it was, so it needn't run
bool limiter_at_rest(const Limiter &m) {
    for (float v : m.need) if (v != 1.0f) return false;
    for (float v : m.box) if (v != 1.0f) return false;
    for (float v : m.fhist) if (v != 1.0f) return false;
    return m.env[0] == 0.0 && m.env[1] == 0.0 && zero_bits(m.delay, LA * CH);
}

// true: skipped (silence into a limiter at rest)
bool limiter_run(Limiter &m, float *x, float *tmp, int n, float ceiling) {
    const bool silent = zero_bits(x, n * CH);
    if (silent && m.settled)
        return true;
    if (ob_send_limiter(x, tmp, n, LA, HOLD, ceiling, (double)RELEASE_DB_S / RATE, m.need,
                        m.box, m.fhist, m.delay, m.env, m.work) == 0)
        memcpy(x, tmp, sizeof(float) * (size_t)n * CH);
    m.settled = silent && limiter_at_rest(m);
    return false;
}

// the mic block faded out while a sound goes out on this lane (EngineBus._gated)
void gated(Lane *L, float *m, int n, bool gate_on, bool sounding) {
    float g0 = L->gate;
    if (!gate_on && g0 >= 1.0f)
        return;
    float target = gate_on && sounding ? 0.0f : 1.0f;
    float step = (float)n / (GATE_S * RATE);
    float g1 = target < g0 ? (g0 - step > target ? g0 - step : target)
                           : (g0 + step < target ? g0 + step : target);
    L->gate = g1;
    if (g0 >= 1.0f && g1 >= 1.0f)
        return;
    for (int i = 0; i < n; ++i) {
        float g = n > 1 ? g0 + (g1 - g0) * (float)i / (float)(n - 1) : g1;
        m[2 * i] *= g;
        m[2 * i + 1] *= g;
    }
}

// one piece (n <= CHUNK) of the lane's output into out
// ------------------------------------------------------------------ the live pitch

void ps_reset(Pitch &s) {
    s.running = 0;
    s.ratio = 1.0;
    s.aa_key = -1;
    std::memset(&s.aa_sos, 0, sizeof s.aa_sos);
    s.wet_g = 0.0;
    std::memset(s.hist, 0, sizeof s.hist);
    s.hist_at = 0;
    s.inb_n = 0;
    s.inb_at = 0;
    std::memset(s.mid, 0, sizeof s.mid);
    s.skip = 0.0;
    s.str_n = 0;
    s.str_at = 0;
    s.ph = 0.0;
    s.aa = Eq();
    for (int i = 0; i < PS_OVL; ++i) {   // np.linspace(0, 1, ovl, endpoint=False) in float32
        s.fade_in[i] = (float)((double)i * (1.0 / PS_OVL));
        s.fade_out[i] = 1.0f - s.fade_in[i];
    }
    s.pads = s.slows = s.overruns = 0;
}

// input the stretcher needs on hand before it can cut the next sequence (PitchShift._need)
int ps_need(double tempo) {
    int a = PS_SEEK + PS_SEQ, b = (int)((double)(PS_SEQ - PS_OVL) * tempo) + 2;
    return a > b ? a : b;
}

void ps_remember(Pitch &s, const float *x, int n) {
    if (n >= PS_HIST) {
        memcpy(s.hist, x + (size_t)(n - PS_HIST) * CH, sizeof s.hist);
        s.hist_at = 0;
        return;
    }
    int k = n < PS_HIST - s.hist_at ? n : PS_HIST - s.hist_at;
    memcpy(s.hist + (size_t)s.hist_at * CH, x, sizeof(float) * (size_t)k * CH);
    memcpy(s.hist, x + (size_t)k * CH, sizeof(float) * (size_t)(n - k) * CH);
    s.hist_at = (s.hist_at + n) % PS_HIST;
}

// a queue of `n` frames from frame `at` of `q` (cap frames) with room for `more` after it:
// moved down to the start only when its end would run past the buffer, not every block
inline void ps_room(float *q, int cap, int &at, int n, i64 more) {
    if (at && (i64)at + n + more > cap) {
        memmove(q, q + (size_t)at * CH, sizeof(float) * (size_t)n * CH);
        at = 0;
    }
}

// consume inb into s.made, (seq - ovl) frames a sequence at 1 / tempo the speed; returns
// the frames made (PitchShift._stretch)
int ps_stretch(Pitch &s, double tempo) {
    PitchBuf &b = *s.buf.load(std::memory_order_relaxed);
    const int body = PS_SEQ - PS_OVL, need = ps_need(tempo);
    int made = 0, off = 0;
    while (s.inb_n - off >= need) {
        if (made + body > PS_NEW) {
            ++s.overruns;
            break;
        }
        const float *in = b.inb + (size_t)(s.inb_at + off) * CH;
        int k = ob_splice(in, CH, s.mid, PS_OVL, PS_SEEK, s.work, PS_WORK);
        if (k < 0)
            k = 0;
        const float *q = in + (size_t)k * CH;
        float *o = b.made + (size_t)made * CH;
        for (int i = 0; i < PS_OVL; ++i)
            for (int c = 0; c < CH; ++c)
                o[i * CH + c] = s.mid[i * CH + c] * s.fade_out[i] + q[i * CH + c] * s.fade_in[i];
        memcpy(o + PS_OVL * CH, q + PS_OVL * CH, sizeof(float) * (size_t)(body - PS_OVL) * CH);
        memcpy(s.mid, q + (size_t)body * CH, sizeof s.mid);
        made += body;
        double adv = (double)body * tempo + s.skip;
        int i = (int)adv;
        s.skip = adv - (double)i;
        off += i;
    }
    s.inb_at += off;
    s.inb_n -= off;
    if (!s.inb_n)
        s.inb_at = 0;
    return made;
}

// what the stretcher made onto the resampler's queue, lowpassed while it reads faster than 1
// (the lowpass fades in and out: PitchShift._add_stretched)
void ps_add(Pitch &s, int k) {
    PitchBuf &b = *s.buf.load(std::memory_order_relaxed);
    bool up = s.ratio > 1.02;
    if (up || s.aa.on || s.aa.pos >= 0)
        smooth_run(s.aa, b.made, b.tmp, k, up, s.aa_key, s.aa_sos);
    if (s.str_n + k > PS_STR) {
        ++s.overruns;
        k = PS_STR - s.str_n;
    }
    ps_room(b.str, PS_STR, s.str_at, s.str_n, k);
    memcpy(b.str + (size_t)(s.str_at + s.str_n) * CH, b.made, sizeof(float) * (size_t)k * CH);
    s.str_n += k;
}

// n frames read from the queue at `ratio` (PitchShift._resample)
void ps_resample(Pitch &s, double ratio, int n, float *y) {
    PitchBuf &b = *s.buf.load(std::memory_order_relaxed);
    const double ph = s.ph;
    i64 need = (i64)(1.0 + ph + (double)(n - 1) * ratio) + 3;
    if (s.str_n < need && n > 1) {
        // a little behind (the pitch went up): this block is read a touch slower to fit
        double fit = ((double)s.str_n - 4.01 - ph) / (double)(n - 1);
        if (fit >= 0.5 * ratio) {
            ratio = fit;
            need = (i64)(1.0 + ph + (double)(n - 1) * ratio) + 3;
            ++s.slows;
        }
    }
    if (s.str_n < need) {   // not ahead yet: it waits on silence
        if (need > PS_STR) {
            ++s.overruns;
            need = PS_STR;
        }
        ps_room(b.str, PS_STR, s.str_at, s.str_n, need - s.str_n);
        std::memset(b.str + (size_t)(s.str_at + s.str_n) * CH, 0,
                    sizeof(float) * (size_t)(need - s.str_n) * CH);
        s.str_n = (int)need;
        ++s.pads;
    }
    if (ob_cubic(b.str + (size_t)s.str_at * CH, s.str_n, CH, 1.0 + ph, ratio, 0, n, 1.0f, 0, y) !=
        0)
        std::memset(y, 0, sizeof(float) * (size_t)n * CH);
    double nph = ph + (double)n * ratio;
    i64 cut = (i64)nph;
    if (cut > s.str_n)
        cut = s.str_n;
    s.str_at += (int)cut;   // (the frame before the queue's start stays below it, as before)
    s.str_n -= (int)cut;
    if (!s.str_n)
        s.str_at = 0;
    s.ph = nph - (double)cut;
}

// start at s.ratio with the recent input already stretched, so the resampler's head start
// is real audio, not silence (PitchShift._reset and _prime)
void ps_prime(Pitch &s) {
    PitchBuf &b = *s.buf.load(std::memory_order_relaxed);
    const double ratio = s.ratio;
    s.inb_n = 0;
    s.inb_at = 0;
    std::memset(s.mid, 0, sizeof s.mid);
    s.skip = 0.0;
    s.str_at = 0;
    const double head = (double)ps_need(1.0 / ratio) * ratio;
    s.str_n = (int)head + 5 < PS_STR - PS_NEW ? (int)head + 5 : PS_STR - PS_NEW;
    std::memset(b.str, 0, sizeof(float) * (size_t)s.str_n * CH);
    s.ph = 0.0;
    const int headn = s.str_n;
    i64 k = ps_need(1.0 / ratio) + (i64)((double)(headn + PS_SEQ) / ratio);
    int take = (int)(k < PS_HIST ? k : PS_HIST);
    int from = ((s.hist_at - take) % PS_HIST + PS_HIST) % PS_HIST;
    int a = take < PS_HIST - from ? take : PS_HIST - from;
    memcpy(b.inb, s.hist + (size_t)from * CH, sizeof(float) * (size_t)a * CH);
    memcpy(b.inb + (size_t)a * CH, s.hist, sizeof(float) * (size_t)(take - a) * CH);
    s.inb_n = take;
    int made = ps_stretch(s, 1.0 / ratio);
    if (made)
        ps_add(s, made);
    i64 keep = headn - (i64)((double)s.inb_n * ratio);
    keep = keep < 0 ? 0 : (keep > s.str_n ? s.str_n : keep);
    memmove(b.str, b.str + (size_t)(s.str_at + s.str_n - keep) * CH,
            sizeof(float) * (size_t)keep * CH);
    s.str_at = 0;
    s.str_n = (int)keep;
}

// x through the stretcher and the resampler at `ratio`, into y
void ps_shift(Pitch &s, PitchBuf *pb, double ratio, const float *x, int n, float *y) {
    int room = PS_INB - s.inb_n, take = n < room ? n : room;
    if (take < n)
        ++s.overruns;
    ps_room(pb->inb, PS_INB, s.inb_at, s.inb_n, take);
    memcpy(pb->inb + (size_t)(s.inb_at + s.inb_n) * CH, x, sizeof(float) * (size_t)take * CH);
    s.inb_n += take;
    int made = ps_stretch(s, 1.0 / ratio);
    if (made)
        ps_add(s, made);
    ps_resample(s, ratio, n, y);
}

// the live pitch on the sounds bus, x in place (pitch_run): off, it only keeps the
// recent input; switched on or off it crossfades over PS_XF
void pitch_run(Pitch &s, double st, int pa_key, const Sos &pa, float *x, int n) {
    PitchBuf *pb = s.buf.load(std::memory_order_acquire);
    const bool on = fabs(st) >= 0.01 && pb;   // (its buffers not made: it stays off)
    if (!on && !s.running) {
        ps_remember(s, x, n);
        return;
    }
    bool jump = false;
    if (on) {
        const double r = pow(2.0, st / 12.0);
        if (s.running && r > s.ratio * PS_JUMP_UP) {
            // a big step up (a click on the slider, a preset): the head start was sized
            // for the old pitch, so a few blocks later the resampler ran dry and played a
            // hole of silence (a click). This block is played at the old pitch (and its
            // lowpass) too, then crossfades to a fresh start at the new one.
            ps_shift(s, pb, s.ratio, x, n, pb->prev);
            jump = true;
        }
        s.ratio = r;
        s.aa_key = pa_key;
        s.aa_sos = pa;
        if (!s.running || jump) {
            s.running = 1;
            ps_prime(s);   // (from the input before this block: not remembered yet)
        }
    }
    const double ratio = s.ratio;   // (switching off: it fades out at the old one)
    ps_remember(s, x, n);
    float *wet = pb->tmp;
    ps_shift(s, pb, ratio, x, n, wet);
    if (jump) {
        const float *old = pb->prev;
        for (int i = 0; i < n; ++i) {
            const float r = (float)(i + 1) / (float)n;
            for (int c = 0; c < CH; ++c)
                wet[i * CH + c] = old[i * CH + c] + (wet[i * CH + c] - old[i * CH + c]) * r;
        }
    }
    const double g0 = s.wet_g, target = on ? 1.0 : 0.0;
    if (g0 == target) {
        memcpy(x, wet, sizeof(float) * (size_t)n * CH);
        return;
    }
    const double step = (1.0 / PS_XF) * (target > g0 ? 1.0 : -1.0);
    float e = (float)g0;
    for (int i = 0; i < n; ++i) {
        double g = g0 + step * (double)(i + 1);
        e = (float)(g < 0.0 ? 0.0 : (g > 1.0 ? 1.0 : g));
        for (int c = 0; c < CH; ++c)
            x[i * CH + c] = x[i * CH + c] + (wet[i * CH + c] - x[i * CH + c]) * e;
    }
    s.wet_g = (double)e;
    if (!on && s.wet_g <= 0.0)
        s.running = 0;
}

// ------------------------------------------------------------------ the live effects

i64 g_rev_bytes = 0;   // ob_reverb_bytes(RATE): a reverb channel's state (0: none fits)

void fx_clear(LiveFx &f) {
    f.made = 0;
    f.shelf = Eq();
    for (int k = 0; k < FX_N; ++k) {
        f.has[k] = 0;
        f.last[k] = 0.0;
        f.gone[k] = -1;
    }
    f.flush = -1;
    f.gain = 1.0;
    f.resting = f.still = 0;
}

// an effect made the first time its knob comes up (fx_make): from silence
void fx_make(LiveFx &f, int key, double a, const Params &p) {
    f.has[key] = 1;
    if (key == FX_CRUNCH) {
        std::memset(f.os_up, 0, sizeof f.os_up);
        std::memset(f.os_down, 0, sizeof f.os_down);
        f.cg = pow(10.0, (6.0 + 24.0 * a) / 20.0);   // (made at its amount: no glide in)
        f.clevel = 0.5;
        f.crunch_lp = Eq();
        f.crunch_lp.fresh = 1;
        f.crunch_tone = -1.0;
    } else if (key == FX_ECHO) {
        std::memset(f.line, 0, sizeof f.line);
        std::memset(f.ez, 0, sizeof f.ez);
        f.eat[0] = f.eat[1] = 0;
    } else {
        const Sos &hp = p.fx_rev_hp;
        for (int c = 0; c < CH; ++c)
            if (!g_rev_bytes || hp.n != 1 ||
                ob_reverb_init(f.rv[c], g_rev_bytes, RATE, REV_PRE, hp.c[0]) != 0)
                f.has[key] = 0;   // (can't: Python never sends it so; it stays dry)
    }
}

inline void split(const float *x, float *m, int n, int c) {
    for (int i = 0; i < n; ++i)
        m[i] = x[i * CH + c];
}

inline void join(float *x, const float *m, int n, int c) {
    for (int i = 0; i < n; ++i)
        x[i * CH + c] = m[i];
}

// one effect (Distortion, Echo or Reverb) at amount a over y (in place)
void fx_effect(LiveFx &f, int key, double a, const FxSet &s, const Params &p, float *y, int n) {
    if (!f.has[key])
        fx_make(f, key, a, p);
    if (!f.has[key])
        return;
    if (key == FX_CRUNCH) {   // Distortion: drive 6 + 24a dB, tone 9 - 3a kHz, level 0.5
        double drive = 6.0 + 24.0 * a;
        drive = drive < 0.0 ? 0.0 : (drive > 36.0 ? 36.0 : drive);
        double g = pow(10.0, drive / 20.0), level = 0.5;
        double g0 = f.cg, l0 = f.clevel;
        f.cg = g;
        f.clevel = level;
        float *d = f.d;
        for (int c = 0; c < CH; ++c) {
            split(y, f.mi, n, c);
            if (ob_shaper(p.fx_os, OS_TAPS, OS_FACTOR, f.os_up[c], f.os_down[c], f.mi, f.mo, n,
                          0, g0, g, l0, level) != 0)
                std::memset(f.mo, 0, sizeof(float) * (size_t)n);
            join(d, f.mo, n, c);
        }
        double tone = 9000.0 - 3000.0 * a;
        tone = tone < 1000.0 ? 1000.0 : (tone > 12000.0 ? 12000.0 : tone);
        if (tone != f.crunch_tone) {   // (its design: sent for the knob's amount)
            f.crunch_tone = tone;
            f.crunch_sos = s.crunch_lp;
            ++f.crunch_key;
        }
        smooth_run(f.crunch_lp, d, f.t, n, true, f.crunch_key, f.crunch_sos);
        const float wa = (float)(1.0 - a), wd = (float)a;
        for (int i = 0; i < n * CH; ++i)
            y[i] = y[i] * wa + d[i] * wd;
    } else if (key == FX_ECHO) {   // Echo: 300 ms, repeats 0.25 + 0.4a, mix 0.75a, 7 kHz
        double fb = 0.25 + 0.4 * a, mix = 0.75 * a;
        fb = fb < 0.0 ? 0.0 : (fb > 0.9 ? 0.9 : fb);
        mix = mix < 0.0 ? 0.0 : (mix > 1.0 ? 1.0 : mix);
        const Sos &lp = p.fx_echo_lp;
        for (int c = 0; c < CH; ++c) {
            split(y, f.mi, n, c);
            if (ob_echo(f.line[c], ECHO_D, &f.eat[c], f.mi, f.mo, n, (float)mix, (float)fb,
                        lp.n > 0 ? &lp.c[0][0] : nullptr, lp.n > 0 ? lp.n : 0, f.ez[c]) != 0)
                std::memcpy(f.mo, f.mi, sizeof(float) * (size_t)n);
            for (double &z : f.ez[c])   // (its tone filter's memory is kept in float32)
                z = (double)(float)z;
            join(y, f.mo, n, c);
        }
    } else {   // Reverb: size 0.5 + 0.35a, brightness 6 kHz, mix a
        double size = 0.5 + 0.35 * a, mix = a;
        size = size < 0.0 ? 0.0 : (size > 1.0 ? 1.0 : size);
        mix = mix < 0.0 ? 0.0 : (mix > 1.0 ? 1.0 : mix);
        const double g = 0.7 + 0.28 * size;
        const double damp = exp(-2.0 * 3.141592653589793 * 6000.0 / (double)RATE);
        for (int c = 0; c < CH; ++c) {
            split(y, f.mi, n, c);
            if (ob_reverb_run(f.rv[c], g_rev_bytes, f.mi, f.mo, n, g, damp, REV_PRE,
                              (float)mix, 8, 4) != 0)
                std::memcpy(f.mo, f.mi, sizeof(float) * (size_t)n);
            join(y, f.mo, n, c);
        }
    }
}

// one knob (fx_knob): at 0 its effect keeps running at its last amount while the output
// crossfades back to the dry y over FX_FADE, then it's dropped
void fx_knob(LiveFx &f, int key, double a, const FxSet &s, const Params &p, float *y, int n) {
    if (a != 0.0) {
        const int pos = f.gone[key];   // > 0: it was fading out, this far along
        f.last[key] = a;
        if (pos <= 0) {
            f.gone[key] = -1;
            fx_effect(f, key, a, s, p, y, n);
            return;
        }
        // raised again mid fade-out: back up the same ramp from where it had got to,
        // instead of jumping straight to the full wet sound (a click)
        float *w = f.wet;
        memcpy(w, y, sizeof(float) * (size_t)n * CH);
        fx_effect(f, key, a, s, p, w, n);
        for (int i = 0; i < n; ++i) {
            float r = 1.0f - ((float)pos - (float)(i + 1)) / (float)FX_FADE;
            r = r < 0.0f ? 0.0f : (r > 1.0f ? 1.0f : r);
            for (int c = 0; c < CH; ++c)
                y[i * CH + c] = y[i * CH + c] + (w[i * CH + c] - y[i * CH + c]) * r;
        }
        f.gone[key] = pos - n > 0 ? pos - n : -1;
        return;
    }
    if (!f.has[key])
        return;
    int pos = f.gone[key] < 0 ? 0 : f.gone[key];
    float *w = f.wet;
    memcpy(w, y, sizeof(float) * (size_t)n * CH);
    fx_effect(f, key, f.last[key], s, p, w, n);
    for (int i = 0; i < n; ++i) {
        float r = 1.0f - ((float)pos + (float)(i + 1)) / (float)FX_FADE;
        r = r < 0.0f ? 0.0f : (r > 1.0f ? 1.0f : r);
        for (int c = 0; c < CH; ++c)
            y[i * CH + c] = y[i * CH + c] + (w[i * CH + c] - y[i * CH + c]) * r;
    }
    if (pos + n >= FX_FADE) {
        f.has[key] = 0;
        f.gone[key] = -1;
    } else {
        f.gone[key] = pos + n;
    }
}

bool under(const float *a, int n, float floor) {
    for (int i = 0; i < n; ++i)
        if (a[i] > floor || a[i] < -floor)
            return false;
    return true;
}

bool eq_rung_out(const Eq &e, float floor) {
    if (e.pos >= 0)
        return false;
    if (!e.on)
        return true;
    for (int k = 0; k < e.cur.n; ++k)
        for (int c = 0; c < CH; ++c)
            for (double z : e.zc.z[k][c])
                if (z > floor || z < -floor)
                    return false;
    return true;
}

// every tail and fade has run its course: silence in gives silence out
bool fx_rung_out(LiveFx &f) {
    if (f.flush >= 0 || !eq_rung_out(f.shelf, REST_FLOOR))
        return false;
    for (int k = 0; k < FX_N; ++k)
        if (f.gone[k] >= 0)
            return false;
    if (f.has[FX_CRUNCH] && !(under(&f.os_up[0][0], CH * (OS_TAPS - 1), REST_FLOOR) &&
                              under(&f.os_down[0][0], CH * (OS_TAPS - 1), REST_FLOOR) &&
                              eq_rung_out(f.crunch_lp, REST_FLOOR)))
        return false;
    if (f.has[FX_ECHO]) {
        if (!under(&f.line[0][0], CH * ECHO_D, REST_FLOOR))
            return false;
        for (int c = 0; c < CH; ++c)
            for (double z : f.ez[c])
                if (z > REST_FLOOR || z < -REST_FLOOR)
                    return false;
    }
    if (f.has[FX_REVERB])
        for (int c = 0; c < CH; ++c)
            if (ob_reverb_rung_out(f.rv[c], g_rev_bytes, REST_FLOOR) != 1)
                return false;
    return true;
}

void fx_snapshot(const FxSet &s, double *out) {
    for (int k = 0; k < K_N; ++k)
        out[k] = s.k[k];
    out[K_N] = s.volume;
    out[K_N + 1] = s.on;
}

bool fx_same(const LiveFx &f, const FxSet &s) {
    double now[K_N + 2];
    fx_snapshot(s, now);
    for (int k = 0; k < K_N + 2; ++k)
        if (now[k] != f.rest_k[k])
            return false;
    return true;
}

// the live effects over x in place
void fx_process(LiveFx &f, const FxSet &s, const Params &p, float *x, int n) {
    bool silent = true;
    for (int i = 0; i < n * CH; ++i)
        if (x[i] != 0.0f) {
            silent = false;
            break;
        }
    if (silent && f.resting && fx_same(f, s))
        return;
    f.resting = 0;
    float *dry = f.dry;
    memcpy(dry, x, sizeof(float) * (size_t)n * CH);
    smooth_run(f.shelf, dry, f.t, n, true, s.shelf_key, s.shelf);
    memcpy(x, dry, sizeof(float) * (size_t)n * CH);
    fx_knob(f, FX_CRUNCH, s.k[K_CRUNCH], s, p, x, n);
    fx_knob(f, FX_ECHO, s.k[K_ECHO], s, p, x, n);
    fx_knob(f, FX_REVERB, s.k[K_REVERB], s, p, x, n);
    if (f.flush >= 0) {   // a flush: the effects fade back to the dry sound, then start over
        int pos = f.flush;
        for (int i = 0; i < n; ++i) {
            float r = 1.0f - ((float)pos + (float)(i + 1)) / (float)FX_FADE;
            r = r < 0.0f ? 0.0f : (r > 1.0f ? 1.0f : r);
            for (int c = 0; c < CH; ++c)
                x[i * CH + c] = dry[i * CH + c] + (x[i * CH + c] - dry[i * CH + c]) * r;
        }
        if (pos + n >= FX_FADE) {
            for (int k = 0; k < FX_N; ++k) {
                f.has[k] = 0;
                f.gone[k] = -1;
            }
            f.flush = -1;
        } else {
            f.flush = pos + n;
        }
    }
    // the volume, glided from the last block's; over 100 % its peaks are rounded off
    const double was = f.gain, to = s.volume;
    f.gain = to;
    if (!(was == 1.0 && to == 1.0) && n) {
        if (was == to) {
            for (int i = 0; i < n * CH; ++i)
                x[i] *= (float)to;
        } else {
            const double step = (to - was) / (double)n;
            for (int i = 0; i < n; ++i) {
                float r = i + 1 == n ? (float)to : (float)((double)(i + 1) * step + was);
                x[i * CH] *= r;
                x[i * CH + 1] *= r;
            }
        }
        if ((was > to ? was : to) > 1.0)
            for (int i = 0; i < n * CH; ++i)
                x[i] = soft(x[i], 0.89f);
    }
    if (silent) {
        f.still += n;
        if (f.still >= REST_CHECK) {
            f.still = 0;
            if (fx_rung_out(f)) {
                f.resting = 1;
                fx_snapshot(s, f.rest_k);
            }
        }
    } else {
        f.still = 0;
    }
}

// nothing left on, nothing fading
bool fx_idle(const LiveFx &f) {
    bool idle = f.gain == 1.0 && !f.shelf.on && f.shelf.pos < 0;
    for (int k = 0; k < FX_N; ++k)
        idle = idle && !f.has[k];
    return idle;
}

// the sounds bus's live effects: made when a knob comes off its default,
// dropped once they're all back and everything has faded out; stop all flushes them
void fx_bus(LiveFx &f, const FxSet &s, int gen, const Params &p, float *x, int n) {
    if (!f.made) {
        if (!s.on)
            return;
        fx_clear(f);
        f.made = 1;
        f.gen = gen;
    }
    if (f.gen != gen) {
        f.gen = gen;
        bool any = false;
        for (int k = 0; k < FX_N; ++k)
            any = any || f.has[k];
        if (any) {
            f.flush = 0;
            f.resting = 0;
        }
    }
    fx_process(f, s, p, x, n);
    if (!s.on && fx_idle(f))
        f.made = 0;
}

// the radio's or the programs' live pitch and effects over x in place
void bus_live(Lane *L, const Params &p, int b, float *x, int n) {
    const BusLive &e = p.live[b];
    Pitch &ps = L->bus_pitch[b];
    if (!L->bus_pitch_made[b] && e.pitch_st != 0.0) {
        ps_reset(ps);
        L->bus_pitch_made[b] = 1;
    }
    if (L->bus_pitch_made[b])
        pitch_run(ps, e.pitch_st, e.pa_key, e.pa, x, n);
    fx_bus(L->bus_fx[b], e.fx, e.gen, p, x, n);
}

// ------------------------------------------------------------------ a sound's own live stage

// its slots let go of once their voice is gone
void stage_sweep(Lane *L) {
    for (int k = 0, m = L->nstaged.load(std::memory_order_acquire); k < m; ++k) {
        Staged &sg = *L->staged[k].load(std::memory_order_relaxed);
        if (!sg.handle)
            continue;
        bool there = false;
        for (auto &v : L->voices)
            if (v.handle == sg.handle) {
                there = true;
                break;
            }
        if (!there)
            sg.handle = 0;
    }
}

// the stage `v` plays with (nullptr: none), its slot taken the first time its StageSet comes
// in (fresh when the sound is at its start)
Staged *stage_of(Lane *L, const Params &ps, Voice &v) {
    const StageSet *e = nullptr;
    for (const auto &c : ps.stage)
        if (c.handle && c.handle == v.handle) {
            e = &c;
            break;
        }
    Staged *sg = nullptr, *free_ = nullptr;
    const int m = L->nstaged.load(std::memory_order_acquire);
    for (int k = 0; k < m; ++k) {
        Staged &c = *L->staged[k].load(std::memory_order_relaxed);
        if (c.handle == v.handle) {
            sg = &c;
            break;
        }
        if (!c.handle && !free_)
            free_ = &c;
    }
    if (!sg && e && !free_) {   // all taken: a tail Python has let go of makes room
        for (int k = 0; k < m; ++k) {
            Staged &c = *L->staged[k].load(std::memory_order_relaxed);
            bool sent = false;
            for (const auto &o : ps.stage)
                sent = sent || (o.handle && o.handle == c.handle);
            if (sent)
                continue;
            for (auto &w : L->voices)
                if (w.handle == c.handle)
                    free_voice(w);
            c.handle = 0;
            free_ = &c;
            break;
        }
    }
    if (!sg) {
        if (!e || !free_)
            return nullptr;   // (none, or no slot to be had: Python plays them then)
        sg = free_;
        sg->handle = v.handle;
        sg->fresh = v.pos == 0.0;
        sg->nfx = 0;
        sg->gain = 1.0;
        sg->ring = 0;
        sg->set_seq = 0;   // (a new sound in the slot: its settings copied below)
        ps_reset(sg->pitch);
    }
    // (once Python lets go of it, the last one it sent: its tail rings on). Copied only
    // when the settings snapshot moved: within one, the same handle finds the same entry
    if (e && sg->set_seq != L->ps_seq) {
        sg->set = *e;
        sg->set_seq = L->ps_seq;
    }
    return sg;
}

// A staged sound's chain: the pitch, each Live controls stage, the boost, the clip
void stage_run(Staged &sg, const Params &ps, float *x, int n) {
    static const FxSet none = [] {
        FxSet f{};
        f.volume = 1.0;
        return f;
    }();
    const StageSet &e = sg.set;
    const bool fresh = sg.fresh != 0;
    sg.fresh = 0;
    if (fresh)
        sg.gain = e.gain;
    pitch_run(sg.pitch, e.pitch_st, e.pa_key, e.pa, x, n);
    const int want = e.nfx < 0 ? 0 : (e.nfx > MAX_LIVE ? MAX_LIVE : e.nfx);
    while (sg.nfx < want) {
        LiveFx &f = sg.fx[sg.nfx];
        fx_clear(f);
        f.made = 1;
        if (fresh)   // (its volume from the first sample, not glided to)
            f.gain = e.fx[sg.nfx].volume;
        ++sg.nfx;
    }
    for (int i = 0; i < sg.nfx; ++i)
        fx_process(sg.fx[i], i < want ? e.fx[i] : none, ps, x, n);
    while (sg.nfx > want && fx_idle(sg.fx[sg.nfx - 1]))
        --sg.nfx;
    const double was = sg.gain, to = e.gain;
    sg.gain = to;
    if (was != to && n) {   // glided over the block, like the volume
        const double step = (to - was) / (double)n;
        for (int i = 0; i < n; ++i) {
            float r = i + 1 == n ? (float)to : (float)((double)(i + 1) * step + was);
            x[i * CH] *= r;
            x[i * CH + 1] *= r;
        }
    } else if (to != 1.0) {
        for (int i = 0; i < n * CH; ++i)
            x[i] *= (float)to;
    }
    for (int i = 0; i < n * CH; ++i)
        x[i] = x[i] < -1.0f ? -1.0f : (x[i] > 1.0f ? 1.0f : x[i]);
}

// a staged voice into out (the shaped path): read as it is at `sp`, its
// stage run on that, then its gain, fade and the fade-out before its end. A one-shot past its
// end plays on while its echo / reverb rings out. False: it's done.
bool mix_staged(Lane *L, const Params &ps, Voice &v, Staged &sg, float *out, int frames,
                double sp, float g0, float dg) {
    float *b = sg.buf;
    memset(b, 0, sizeof(float) * (size_t)frames * CH);
    const double p0 = v.pos;
    double p = p0;
    const bool fast = sp > 1.0 + 1e-4;
    if (fabs(sp - 1.0) >= 1e-4) {
        int an = fast ? sg.set.aa_n : 0;
        const float *a = !fast ? nullptr : (v.speed != 1.0 ? aa_own(L, sp, &an) : sg.set.aa);
        p = read_at_speed(L, v, b, frames, p, sp, 1.0f, 0.0f, a, an, true);
    } else {
        p = (double)(i64)p;
        for (int i = 0; i < frames; ++i) {
            if (!v.loop && p >= (double)v.n)
                break;
            i64 k = (i64)p;
            b[2 * i] = at(v, k, 0);
            b[2 * i + 1] = at(v, k, 1);
            p = wrap(v, p + 1.0);
        }
    }
    v.pos = p;
    stage_run(sg, ps, b, frames);
    bool rings = false;
    if (!v.loop && p >= (double)v.n) {   // past its end: its echo / reverb dies away
        sg.ring += frames;
        float top = 0.0f;
        for (int i = 0; i < frames * CH; ++i)
            top = fabsf(b[i]) > top ? fabsf(b[i]) : top;
        rings = (double)sg.ring < TAIL_S * RATE && top >= RING_FLOOR;
    }
    const float pf = (float)p0, spf = (float)sp, nf = (float)v.n;
    for (int i = 0; i < frames; ++i) {
        float env = gate_step(v) * (g0 + dg * (float)(i + 1));
        if (v.tail > 0.0f) {   // (along the sound as played, in float32)
            float left = nf - (pf + spf * (float)i);
            if (left < v.tail)
                env *= clampf(left / v.tail, 0.0f, 1.0f);
        }
        if (v.line_n)
            env *= line_at(L, v, pf, spf, i);
        out[2 * i] += b[2 * i] * env;
        out[2 * i + 1] += b[2 * i + 1] * env;
    }
    if (v.stopping && v.gate <= 0.0f)
        return false;
    return v.loop || p < (double)v.n || rings;
}

// a block into the take's ring (full: dropped, and counted)
void take_write(OutRing &g, const float *x, int n) {
    float *buf = g.buf.load(std::memory_order_acquire);
    if (!buf)
        return;   // (not made: nobody reads it)
    i64 w = g.w.load(std::memory_order_relaxed);
    if (OutRing::CAP - (w - g.r.load(std::memory_order_acquire)) < n) {
        g.dropped.fetch_add(n, std::memory_order_relaxed);
        return;
    }
    for (int i = 0; i < n; ++i) {
        float *d = buf + ((w + i) & (OutRing::CAP - 1)) * CH;
        d[0] = x[2 * i];
        d[1] = x[2 * i + 1];
    }
    g.w.store(w + n, std::memory_order_release);
}

float chain(Lane *L, const Params &p, float *out, int n, int *active) {
    float *bus = L->bus, *in = L->in;
    size_t bytes = sizeof(float) * (size_t)n * CH;
    memset(bus, 0, bytes);
    int sounding = 0;
    // the pad sounds at the live speed, through the live pitch; then the app's own playback
    // as it is
    float *snd = L->snd;
    memset(snd, 0, bytes);
    if (p.bus_new != L->bus_new) {   // nothing of the old way rings on
        L->bus_new = p.bus_new;
        ps_reset(L->pitch);
        L->fx.made = 0;   // (fx_bus clears it when it's next on)
        for (auto &v : L->voices)   // at their new gains at once (the lane comes in from
            if (v.handle)           // silence), not gliding there through the clean effects
                v.gnow = v.gain;
        // the limiters' and the mono's look-ahead held the old way's last few ms at full
        // volume (the headphones' volume comes after them): emptied, and the new way comes
        // into them from silence too, so nothing old plays on or jumps in after the switch
        L->lim_fresh = L->mono_fresh = 1;   // (not the safety: it comes after the volume)
        L->dest.key = -1;
        mono_reset(L->dest.mono);
        L->glide[G_SEND] = 0.0f;
        L->glide_set[G_SEND] = 1;
    }
    if (!L->no_voices)
        *active += mix_voices(L, snd, n, &sounding, 0, p.speed, p.aa, p.aa_n, &p);
    pitch_run(L->pitch, p.pitch_st, p.pa_key, p.pa, snd, n);
    fx_bus(L->fx, p.fx, p.fx_gen, p, snd, n);
    // the Live controls setup's voice on the sounds: in mono
    // (VoiceChain.process), out on both sides
    if (void *vc = L->svoice.load(std::memory_order_acquire)) {
        float *m = in;   // (free till the radio's read below)
        for (int i = 0; i < n; ++i)
            m[i] = (snd[2 * i] + snd[2 * i + 1]) * 0.5f;
        ob_vc_run(vc, m, n);
        for (int i = 0; i < n; ++i)
            snd[2 * i] = snd[2 * i + 1] = m[i];
    }
    memcpy(bus, snd, bytes);
    if (!L->no_voices)
        *active += mix_voices(L, bus, n, &sounding, 1, 1.0, nullptr, 0);
    // the sounds bus (EngineBus._bus): sounds, the radio, the programs
    vol(L, G_SOUNDS, bus, n, p.sounds);
    if (p.loud_bus)
        loud_boost(bus, n, p.loud_ceiling);
    float play = 0.0f;
    for (int i = 0; i < n * CH; ++i)
        play = fabsf(bus[i]) > play ? fabsf(bus[i]) : play;
    float *took = p.take ? L->took : nullptr;
    if (took)
        memcpy(took, bus, bytes);
    if (ring_read(L->rings[RING_RADIO], in, n)) {
        bus_live(L, p, BUS_RADIO, in, n);
        for (int i = 0; i < n * CH; ++i)
            play = fabsf(in[i]) * p.play_radio > play ? fabsf(in[i]) * p.play_radio : play;
        if (took)
            for (int i = 0; i < n * CH; ++i)
                took[i] += in[i] * p.take_radio;
        vol(L, G_RADIO, in, n, p.radio);
        for (int i = 0; i < n * CH; ++i)
            bus[i] += in[i];
    }
    if (took)
        take_write(L->take, took, n);
    float *apps = L->apps;
    bool any_app = false;
    for (int a = 0; a < MAX_AUX; ++a)
        if (ring_read(L->rings[RING_AUX + a], in, n)) {
            for (int i = 0; i < n * CH; ++i)
                play = fabsf(in[i]) * p.play_aux[a] > play ? fabsf(in[i]) * p.play_aux[a] : play;
            vol(L, G_AUX + a, in, n, p.aux[a]);
            if (!any_app) {
                memcpy(apps, in, bytes);
                any_app = true;
            } else {
                for (int i = 0; i < n * CH; ++i)
                    apps[i] += in[i];
            }
        }
    if (any_app) {   // the programs' sum through their live pitch and effects
        bus_live(L, p, BUS_APPS, apps, n);
        for (int i = 0; i < n * CH; ++i)
            bus[i] += apps[i];
    }
    vol(L, G_BUS, bus, n, p.bus);
    // shaped for whoever listens (EngineBus._send_bus)
    eq_run(L, L->eq_s, bus, n, p.eq_sounds != 0, p.eq_key, p.eq);
    bool have_mic;
    if (L->mic_cur) {   // the pump's: the mic block this block was made from, as it is
        memcpy(L->mic, L->mic_cur, bytes);
        have_mic = true;
    } else {
        have_mic = ring_read(L->rings[RING_MIC], L->mic, n);
    }
    if (p.send_shape) {
        dest_run(L, p, bus, n);
        float *g = L->tmp;
        if (duck_run(L, have_mic && p.mic_on ? L->mic : nullptr, n, p.duck_db, g))
            for (int i = 0; i < n; ++i) {
                bus[2 * i] *= g[i];
                bus[2 * i + 1] *= g[i];
            }
        if (p.mono && !p.dest_mono) {
            if (L->mono_fresh) {
                mono_reset(L->mono);
                L->mono_fresh = 0;
            }
            mono_run(p, L->mono, bus, L->tmp, n);
        }
    }
    if (p.loud_send)
        loud_boost(bus, n, p.loud_ceiling);
    if (have_mic) {
        gated(L, L->mic, n, p.mic_gate != 0, sounding != 0);
        vol(L, G_MIC, L->mic, n, p.mic_on ? p.mic : 0.0f);
        eq_run(L, L->eq_v, L->mic, n, p.eq_voice != 0, p.eq_key, p.eq);
        if (!p.mic_apart)
            for (int i = 0; i < n * CH; ++i)
                bus[i] += L->mic[i];
    }   // (nothing coming: the mic ring fades it in when it does)
    if (L->play_now < play)
        L->play_now = play;
    // what's sent, as the send lane made it, for headphones that hear it (EngineBus._mon_sent)
    if (ring_read(L->rings[RING_SENT], in, n)) {
        vol(L, G_SENT, in, n, p.sent);
        for (int i = 0; i < n * CH; ++i)
            bus[i] += in[i];
    }
    vol(L, G_SEND, bus, n, p.send);
    if (!p.out_late) {
        vol(L, G_OUT, bus, n, p.out);
        if (p.loud_out && p.out > 1.0f)
            loud_boost(bus, n, 1.0f);
    }
    if (p.limiter) {
        if (L->lim_fresh) {
            limiter_reset(L->lim);
            L->lim_fresh = 0;
        }
        if (limiter_run(L->lim, bus, L->tmp, n, powf(10.0f, -3.0f / 20.0f)))
            L->lim_skips.fetch_add(1, std::memory_order_relaxed);
    } else {
        L->lim_fresh = 1;
    }
    if (p.out_late) {
        vol(L, G_OUT, bus, n, p.out);
        if (p.loud_out && p.out > 1.0f)
            loud_boost(bus, n, 1.0f);
    }
    if (p.safety) {
        if (L->safe_fresh) {
            limiter_reset(L->safe);
            L->safe_fresh = 0;
        }
        if (limiter_run(L->safe, bus, L->tmp, n, powf(10.0f, -0.3f / 20.0f)))
            L->lim_skips.fetch_add(1, std::memory_order_relaxed);
    } else {
        L->safe_fresh = 1;
    }
    // the lane's own fade (on, off), then never outside full scale
    float want = L->want_active.load(std::memory_order_relaxed) ? 1.0f : 0.0f;
    float step = 1.0f / (FADE_S * RATE);
    float pk = 0.0f;
    for (int i = 0; i < n; ++i) {
        float a = L->act;
        if (a != want)
            a = want > a ? (a + step > want ? want : a + step) : (a - step < want ? want : a - step);
        L->act = a;
        for (int c = 0; c < CH; ++c) {
            float x = bus[2 * i + c];
            if (!finite_f(x))
                x = 0.0f;
            if (p.soft)
                x = soft(x, 0.89f);
            x = clampf(x, -1.0f, 1.0f);
            float ax = x < 0 ? -x : x;
            if (ax > pk)
                pk = ax;
            out[2 * i + c] = x * a;
            L->tapb[2 * i + c] = x;
        }
    }
    if (p.tap)   // (as the lane makes it, its own fade aside: what's sent)
        take_write(L->tapr, L->tapb, n);
    for (int k = 0; k < MAX_COPIES; ++k)   // Also play on (CableTap): the same, on each device
        if ((p.copies >> k) & 1) {
            Lane *C = lane_if(LANE_COPY + k);
            if (C && C != L && C->mode.load(std::memory_order_acquire) != 0)
                ring_push(C->rings[RING_SENT], L->tapb, n);
        }
    if (p.hear_sent) {   // the headphones hear what's sent: the same, into theirs
        Lane *H = lane_if(LANE_HEAR);
        if (H && H != L && H->mode.load(std::memory_order_acquire) != 0)
            ring_push(H->rings[RING_SENT], L->tapb, n);
    }
    return pk;
}

// Very quiet tails turn into denormal floats, which cost a hundred times as much per
// operation: flushed to zero for the length of a call, and put back after it (as obdsp.cpp's;
// a device's callback already runs so, the pump and a pulled lane's caller don't).
struct Denormals {
#if defined(__x86_64__) || defined(_M_X64)
    unsigned old;
    Denormals() : old(_mm_getcsr()) { _mm_setcsr(old | 0x8040); }
    ~Denormals() { _mm_setcsr(old); }
#else
    Denormals() {}
#endif
};

// where each voice is, for Python (ob_eng_where): the places first, then the newest PLAY
// taken, so a handle at or before that one and not in the table has ended
void publish_where(Lane *L) {
    if (L->where_on || L->active.load(std::memory_order_relaxed)) {
        int on = 0;
        for (int k = 0; k < MAX_VOICES; ++k) {
            const Voice &v = L->voices[k];
            uint64_t w = 0;
            if (v.handle) {
                double f = v.n > 0 ? v.pos / (double)v.n : 0.0;
                float ff = (float)(f < 0.0 ? 0.0 : (f > 1.0 ? 1.0 : f));
                u32 bits;
                memcpy(&bits, &ff, sizeof bits);
                w = ((uint64_t)v.handle << 32) | bits;
                on = 1;
            }
            if (L->where[k].load(std::memory_order_relaxed) != w)
                L->where[k].store(w, std::memory_order_relaxed);
        }
        L->where_on = on;
    }
    L->applied_pub.store(L->applied, std::memory_order_release);
}

// one block of the lane: the whole audio thread's work
void mix_in(Lane *L, float *out, int frames);
void mix(Lane *L, float *out, int frames) {
    Denormals den;
    L->mixing.fetch_add(1, std::memory_order_seq_cst);
    const i64 t0 = clock_ns();
    // late: a device's callback more than 1.5 blocks after the last one started (miniaudio
    // doesn't report underruns; a pulled lane runs whenever it's asked, so isn't counted)
    if (L->last_ns && L->mode.load(std::memory_order_relaxed) == 1 &&
            (t0 - L->last_ns) * 2 > (i64)L->last_frames * 3 * (1000000000 / RATE))
        L->late.fetch_add(1, std::memory_order_relaxed);
    if (L->last_ns && t0 - L->last_ns > L->gap_max.load(std::memory_order_relaxed))
        L->gap_max.store(t0 - L->last_ns, std::memory_order_relaxed);
    L->last_ns = t0;
    L->last_at.store(t0, std::memory_order_relaxed);
    L->last_frames = frames;
    mix_in(L, out, frames);
    const i64 dt = clock_ns() - t0;
    if (dt > L->cb_max_ns.load(std::memory_order_relaxed))
        L->cb_max_ns.store(dt, std::memory_order_relaxed);
    int bin = 0;
    for (i64 us = dt / 1000; us > 1 && bin < CB_BINS - 1; us >>= 1)
        ++bin;
    L->cb_hist[bin].fetch_add(1, std::memory_order_relaxed);
    L->mixing.fetch_add(1, std::memory_order_seq_cst);
}

void mix_in(Lane *L, float *out, int frames) {
    // no voice held when the last block ended and no command since that could start one:
    // nothing for the voice scans to find this block (mix_voices, stage_sweep)
    L->no_voices = take_commands(L) == 0 && L->active.load(std::memory_order_relaxed) == 0;
    if (L->no_voices)
        L->idle_skips.fetch_add(1, std::memory_order_relaxed);
    ParamBox &pb = L->params;
    // (seq_cst, after mix's count: settings sent before ob_eng_mixing read an even count are
    // seen here; EngineNative times the headphones' switch by it)
    if (pb.mid.load(std::memory_order_seq_cst) & ParamBox::DIRTY) {
        pb.front = pb.mid.exchange(pb.front, std::memory_order_acq_rel) & 3;
        ++L->ps_seq;
        if (!L->have_params) {   // the first real settings: no glide from the defaults
            L->have_params = 1;
            for (int k = 0; k < G_N; ++k)
                L->glide_set[k] = 0;
        }
    }
    const Params &p = pb.slot[pb.front];
    int active = 0;
    float pk = 0.0f;
    L->play_now = 0.0f;
    for (int at0 = 0; at0 < frames; at0 += CHUNK) {
        int n = frames - at0 < CHUNK ? frames - at0 : CHUNK;
        int a = 0;
        L->mic_cur = L->mic_feed ? L->mic_feed + (size_t)at0 * CH : nullptr;
        float q = chain(L, p, out + (size_t)at0 * CH, n, &a);
        if (q > pk)
            pk = q;
        active = a;   // (as the block ends)
    }
    L->peak.store(pk, std::memory_order_relaxed);
    L->play.store(L->play_now, std::memory_order_relaxed);
    if (pk > L->peak_max.load(std::memory_order_relaxed))
        L->peak_max.store(pk, std::memory_order_relaxed);
    if (L->play_now > L->play_max.load(std::memory_order_relaxed))
        L->play_max.store(L->play_now, std::memory_order_relaxed);
    L->active.store(active, std::memory_order_relaxed);
    publish_where(L);
    L->callbacks.fetch_add(1, std::memory_order_relaxed);
    L->frames.fetch_add(frames, std::memory_order_relaxed);
}

void on_data(ma_device *dev, void *out, const void *, ma_uint32 frames) {
    mix((Lane *)dev->pUserData, (float *)out, (int)frames);
}

void on_note(const ma_device_notification *n) {
    Lane *L = (Lane *)n->pDevice->pUserData;
    if (n->type == ma_device_notification_type_stopped ||
        n->type == ma_device_notification_type_interruption_began)
        L->running.store(0, std::memory_order_release);
    else if (n->type == ma_device_notification_type_started ||
             n->type == ma_device_notification_type_interruption_ended)
        L->running.store(1, std::memory_order_release);
}

bool push(Lane *L, const Cmd &m);
// onto lane's queue; a lane never made is closed: nothing plays there (1, as a closed lane's
// queue is dropped when it opens)
int push_to(int lane, const Cmd &m) {
    Lane *L = lane_if(lane);
    return L ? push(L, m) : 1;
}
bool push(Lane *L, const Cmd &m) {
    u32 h = L->head.load(std::memory_order_relaxed);
    if (h - L->tail.load(std::memory_order_acquire) >= (u32)QUEUE) {
        L->dropped.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    L->q[h % QUEUE] = m;
    L->head.store(h + 1, std::memory_order_release);
    return true;
}

Params default_params() {
    Params p;
    memset(&p, 0, sizeof(p));
    p.size = (int)sizeof(Params);
    p.sounds = p.bus = p.send = p.out = 1.0f;
    p.loud_ceiling = 1.0f;
    p.mono_tune[0] = -0.35, p.mono_tune[1] = -0.10, p.mono_tune[2] = 1.4125;
    p.speed = 1.0;
    p.pa_key = -1;
    p.fx.volume = 1.0;
    for (auto &e : p.live) {
        e.pa_key = -1;
        e.fx.volume = 1.0;
    }
    return p;
}

// with no audio thread running on it: what's queued is applied here, every voice let go
// of and the chain and rings started over
void reset(Lane *L) {
    u32 t = L->tail.load(std::memory_order_relaxed);
    while (t != L->head.load(std::memory_order_acquire)) {
        apply(L, L->q[t % QUEUE]);
        L->tail.store(++t, std::memory_order_release);
    }
    for (auto &v : L->voices)
        if (v.handle)
            free_voice(v);
    for (auto &k : L->kills)
        k.store(0, std::memory_order_relaxed);
    L->ltail.store(L->lhead.load(std::memory_order_acquire), std::memory_order_release);
    for (auto &p : L->lpend)
        p.handle = 0;
    for (int k = 0; k < RINGS; ++k) {
        ring_setup(L->rings[k], k < RING_AUX || k == RING_SENT ? k : RING_AUX);
        L->rings[k].fade_req.store(0, std::memory_order_relaxed);
        L->rings[k].clear_req.store(0, std::memory_order_relaxed);
        ring_restart(L->rings[k]);
    }
    for (int k = 0; k < G_N; ++k)
        L->glide_set[k] = 0;
    L->eq_s = Eq();
    L->eq_v = Eq();
    ps_reset(L->pitch);
    fx_clear(L->fx);
    for (int b = 0; b < BUS_N; ++b) {
        L->bus_pitch_made[b] = 0;
        fx_clear(L->bus_fx[b]);
        L->bus_fx[b].made = 0;
    }
    for (int k = 0, m = L->nstaged.load(std::memory_order_acquire); k < m; ++k)
        L->staged[k].load(std::memory_order_relaxed)->handle = 0;
    L->dest.key = -1;
    L->dest.pw_set = 0;
    L->dest.g = 1.0;
    L->dest.env = 0.0;
    mono_reset(L->dest.mono);
    L->duck = Ducker();
    L->lim_fresh = L->safe_fresh = L->mono_fresh = 1;
    L->gate = 1.0f;
    L->act = 0.0f;
    L->want_active.store(0, std::memory_order_relaxed);
    L->have_params = 0;
    Params d;   // the defaults (nativeengine.Params()): the last user's settings are gone
    std::memset(&d, 0, sizeof d);
    d.size = (int)sizeof(Params);
    d.sounds = d.bus = d.send = d.out = d.loud_ceiling = 1.0f;
    d.speed = 1.0;
    d.pa_key = -1;
    d.fx.volume = 1.0;
    for (auto &e : d.live) {
        e.pa_key = -1;
        e.fx.volume = 1.0;
    }
    for (auto &sl : L->params.slot)
        sl = d;
    L->params.mid.store(1, std::memory_order_relaxed);
    L->params.back = 2;
    L->params.front = 0;
    L->peak.store(0.0f, std::memory_order_relaxed);
    L->play.store(0.0f, std::memory_order_relaxed);
    L->peak_max.store(0.0f, std::memory_order_relaxed);
    L->play_max.store(0.0f, std::memory_order_relaxed);
    L->active.store(0, std::memory_order_relaxed);
    for (auto &w : L->where)
        w.store(0, std::memory_order_relaxed);
    L->where_on = 0;
    L->applied = 0;   // (a new NativeEngine counts its handles from 1 again)
    L->applied_pub.store(0, std::memory_order_relaxed);
    L->last_ns = 0;
    L->last_at.store(0, std::memory_order_relaxed);
}

#if defined(_WIN32)
// COM on and off for miniaudio, on the thread it asks from: only what it switched on here
// is switched off again. Its own way to a device (ma_context_get_MMDevice) always switches
// COM off, also when Windows refused to switch it on because the thread has the other kind:
// on the window's thread each opened output then took away one of Qt's.
thread_local int t_com = 0;
HRESULT WINAPI com_on(void *reserved, DWORD how) {
    HRESULT hr = CoInitializeEx(reserved, how);
    if (SUCCEEDED(hr))
        ++t_com;
    return hr;
}
void WINAPI com_off(void) {
    if (t_com > 0) {
        --t_com;
        CoUninitialize();
    }
}
#endif

// miniaudio's context switches COM on for the thread that opens it, and off again for the
// one that closes it. A lane is opened on one thread and closed on another: closed on the
// window's, that took away the COM Qt had set up there, and Windows' file window then hung
// the app (it was made on a thread of its own, which waited for the window's). So the opening
// thread is put back as it was straight away and the closing one left alone, with COM's
// multithreaded side kept up for the whole process (the devices' objects live there).
void com_settle(ma_context *ctx) {
#if defined(_WIN32)
    static const bool kept = [] {
        typedef HRESULT(WINAPI * Keep)(void **);
        HMODULE dll = GetModuleHandleW(L"combase.dll");
        Keep keep = dll ? (Keep)(void *)GetProcAddress(dll, "CoIncrementMTAUsage") : nullptr;
        void *cookie = nullptr;   // (never given back: it's for as long as the app runs)
        return keep && SUCCEEDED(keep(&cookie));
    }();
    if (ctx->win32.CoInitializeResult == S_OK) {   // (else miniaudio won't switch it off either)
        ctx->win32.CoInitializeResult = S_FALSE;
        if (kept)
            CoUninitialize();
    }
    ctx->win32.CoInitializeEx = (ma_proc)(void *)com_on;
    ctx->win32.CoUninitialize = (ma_proc)(void *)com_off;
#else
    (void)ctx;
#endif
}

void pump_off(int lane);   // the mic effect's pump (below)

void close_lane(Lane *L) {
    pump_off(L->id);   // it mixes this lane on its own thread: stopped first
    if (L->open) {
        ma_device_uninit(&L->dev);
        ma_context_uninit(&L->ctx);
        L->open = 0;
    }
    L->mode.store(0, std::memory_order_release);
    L->running.store(0, std::memory_order_release);
    L->open_way.store(-1, std::memory_order_relaxed);
    reset(L);
    g_epoch[L->id].fetch_add(1, std::memory_order_acq_rel);
}

bool same_name(const char *a, const char *b) {
    for (; *a && *b; ++a, ++b) {
        char x = *a, y = *b;
        if (x >= 'A' && x <= 'Z')
            x = (char)(x - 'A' + 'a');
        if (y >= 'A' && y <= 'Z')
            y = (char)(y - 'A' + 'a');
        if (x != y)
            return false;
    }
    return *a == *b;
}

struct Init {
    Init() {
        i64 rb = ob_reverb_bytes(RATE);
        g_rev_bytes = rb > 0 && rb <= (i64)sizeof(double) * REV_WORDS ? rb : 0;
    }
} g_init;

// Lane k, made the first time it's wanted (Python's threads only: never an audio thread).
// nullptr: no memory for it.
Lane *lane_get(int k) {
    if (Lane *L = lane_if(k))
        return L;
    void *mem = big_alloc(sizeof(Lane));
    if (!mem)
        return nullptr;
    Lane *L = new (mem) Lane;   // (default-initialised: the rest is the zeroes it came as)
    L->id = k;
    Params d = default_params();
    for (auto &s : L->params.slot)
        s = d;
    for (auto &kk : L->kills)
        kk.store(0, std::memory_order_relaxed);
    for (auto &v : L->voices)
        v.handle = 0;
    reset(L);
    Lane *none = nullptr;
    if (!g_lane[k].compare_exchange_strong(none, L, std::memory_order_acq_rel)) {
        L->~Lane();
        big_free(mem, sizeof(Lane));
        return none;   // (another thread made it first)
    }
    return L;
}

// a lane opened or pulled: the rings every lane reads made now (a program's when it's first
// written): the mic pump and the Also play on copies push into them from audio threads
void open_rings(Lane *L) {
    ring_make(L->rings[RING_RADIO]);
    ring_make(L->rings[RING_MIC]);
    ring_make(L->rings[RING_SENT]);
}

// ------------------------------------------------------------------ the mic effect's pump
//
// What others hear goes into the mic effect (engine/native/directmic/obmic.cpp) through its ring
// file, paced by the clean mic the effect publishes into the same file (the layout:
// engine/mic/directmic.py). Python's pump (micring.DirectMicStream) does it with the
// GIL: whenever the UI held Python's lock past the effect's cushion, the effect filled the
// gap with the clean mic (silence with a voice changer on) and the sounds dropped out.
// This pump does it on its own thread with no Python: each block of clean mic is mixed
// through the send lane (sounds, radio, programs, the whole chain) and written into the
// ring. Python still gets every block, late or not (the meter, mic check, recordings) and
// may hand back its voice effects' version of it (an insert): used when it comes before the
// effect needs the block; otherwise that block's voice is the clean mic, or silence when
// the voice is changed (no real voice let out), and the sounds go on either way. The
// switch between them is an offset ramp, never a step.
//
// Python starts it from a steady state (the clean mic live, at RATE) and takes over again
// once it stops, or hands back by itself (the clean mic stopped, another publisher, a gap):
// Python's pump handles every (re)start, as before.
namespace mp {

constexpr int HEADER = 4096, CAPACITY = 1 << 16, MIC_CAPACITY = 1 << 15;
constexpr int SLOT_OFFSET = 256, SLOTS = 16, SLOT_SIZE = 64;
constexpr u32 MAGIC = 0x434D424F, VERSION = 2;
// header offsets (micring.HEAD)
constexpr int H_MAGIC = 0, H_VERSION = 4, H_RATE = 8, H_CAPACITY = 12, H_WRITE_POS = 16,
              H_BOARD_TICK = 24, H_MIC_CAPACITY = 48, H_PUBLISHER = 52, H_MIC_WRITE_POS = 56,
              H_MIC_RATE = 64, H_LEAD = 68, H_MIC_TICK = 72, H_SYNC_SEQ = 88, H_SYNC_WP = 96,
              H_SYNC_MIC = 104, H_MIC_GAIN = 44;
// slot offsets (micring.SLOT)
constexpr int S_OWNER = 0, S_TICK = 16, S_READ_POS = 24;
constexpr int BLOCK = 480;           // micring.BLOCK: the clean mic taken this much at a time
constexpr int QCAP = 128;            // blocks queued for Python / its answers (a power of two)
constexpr int PENDING = 64;          // blocks taken, waiting for their insert (0.64 s)
constexpr i64 MIC_LIVE_MS = 150, ALIVE_MS = 250, AHEAD_MS = 50;   // micring's
constexpr i64 POS_MAX = (i64)1 << 52;
constexpr i64 GAP_MAX = (i64)1 << 30;   // the most one gap counts for: past it the position is junk
constexpr int DECLICK = 120;         // 2.5 ms: the offset ramp when the voice's source changes
static_assert(PENDING < QCAP);       // (a waiting block's slot is no other waiting block's)
constexpr double MIN_WAIT_S = 0.015; // an insert is waited for at least this long...
constexpr double MAX_WAIT_S = 0.25;  // ...and never longer than this
constexpr int URGENT = 3 * BLOCK + BLOCK / 2;   // the effect wants two blocks ahead when it reads
enum { SRC_CLEAN = 0, SRC_INSERT = 1, SRC_SILENT = 2, SRC_NATIVE = 3 };
enum { OFF = 0, RUNNING = 1, BACK = 2 };
enum { ST_EMITTED, ST_INSERTED, ST_LATE, ST_CLEAN, ST_LOST, ST_HANDBACKS, ST_CLOCK, ST_N };
// (S_LEAD: an instance's lead, micring.SLOT's)
constexpr int S_LEAD = 32;

struct Block {
    i64 seq, mic_end;
    int n;
    int live;                        // 0: made on the pump's own clock (no clean mic in it)
    double t;                        // when it was taken (seconds, the pump's clock)
    float x[BLOCK * CH];
};

constexpr i64 WRITING = -2;          // a Result's seq while an answer is written into it
struct Result {
    std::atomic<i64> seq{-1};        // the block it answers (only ever a newer one)
    int n = 0;
    float y[BLOCK * CH];
};

// The clean mic at another rate (MIC_MIN..MIC_MAX), to RATE: a Kaiser-windowed sinc read from
// a table, streamed (what soxr does for Python's StreamResampler, near enough: flat to 95 % of
// the lower Nyquist, ~-90 dB past it). Output k is the input at k * step source frames.
constexpr int MIC_MIN = 8000, MIC_MAX = 384000;
struct Rs {
    static constexpr int TAB = 256;      // table points per source frame
    static constexpr int ZEROS = 24;     // the sinc's zero crossings each side
    static constexpr int HALF_MAX = (int)(ZEROS * (double)MIC_MAX / RATE / 0.95) + 2;
    static constexpr int HIST = 8192;    // frames kept: 2 * HALF_MAX + a block's worth, with room
    int src = 0;                         // 0: none (the mic is at RATE)
    double step = 1.0, scale = 1.0;      // source frames per output frame; the cutoff (<= 1)
    int half = 0;
    double t = 0.0;                      // the next output's position in buf
    int hn = 0;                          // frames in buf
    i64 made = 0;                        // frames given out since it started
    float tab[2 * HALF_MAX * TAB + 2];
    float buf[HIST * CH];
};

double bessel0(double x) {
    double s = 1.0, t = 1.0;
    for (int k = 1; k < 64; ++k) {
        t *= (x / (2.0 * k)) * (x / (2.0 * k));
        s += t;
        if (t < 1e-17 * s)
            break;
    }
    return s;
}

void rs_init(Rs &r, int src) {
    r.src = src == RATE ? 0 : src;
    r.t = 0.0, r.hn = 0, r.made = 0;
    if (!r.src)
        return;
    r.step = (double)src / RATE;
    r.scale = (src > RATE ? (double)RATE / src : 1.0) * 0.95;
    r.half = (int)ceil(Rs::ZEROS / r.scale);
    const double beta = 9.0, i0b = bessel0(beta);
    const int n = 2 * r.half * Rs::TAB;
    for (int i = 0; i <= n + 1; ++i) {
        double u = (double)i / Rs::TAB - r.half, q = u / r.half;
        double w = q * q < 1.0 ? bessel0(beta * sqrt(1.0 - q * q)) / i0b : 0.0;
        double a = 3.14159265358979323846 * r.scale * u;
        r.tab[i] = (float)(r.scale * (fabs(a) < 1e-12 ? 1.0 : sin(a) / a) * w);
    }
    // history of silence: output 0 is input frame 0, made once `half` frames past it came
    memset(r.buf, 0, sizeof(float) * (size_t)r.half * CH);
    r.hn = r.half;
    r.t = r.half;
}

// Up to `max_out` frames out for the `n` frames in (at most what fits in its history: the
// caller takes the clean mic in pieces that do). The count made.
int rs_run(Rs &r, const float *x, int n, float *y, int max_out) {
    if (r.hn + n > Rs::HIST)
        n = Rs::HIST - r.hn;
    memcpy(r.buf + (size_t)r.hn * CH, x, sizeof(float) * (size_t)n * CH);
    r.hn += n;
    int k = 0;
    while (k < max_out && r.t + r.half < r.hn) {
        int i0 = (int)ceil(r.t - r.half), i1 = (int)floor(r.t + r.half);
        double a0 = 0.0, a1 = 0.0;
        for (int i = i0; i <= i1; ++i) {
            double pos = (r.t - i + r.half) * Rs::TAB;
            int j = (int)pos;
            double f = pos - j;
            double h = r.tab[j] + (r.tab[j + 1] - r.tab[j]) * f;
            a0 += h * r.buf[i * CH];
            a1 += h * r.buf[i * CH + 1];
        }
        y[k * CH] = (float)a0;
        y[k * CH + 1] = (float)a1;
        ++k;
        r.t += r.step;
    }
    r.made += k;
    int drop = (int)floor(r.t) - r.half - 1;   // what no output reads any more
    if (drop > 0) {
        memmove(r.buf, r.buf + (size_t)drop * CH, sizeof(float) * (size_t)(r.hn - drop) * CH);
        r.hn -= drop;
        r.t -= drop;
    }
    return k;
}

struct Pump {
    std::atomic<int> state{OFF};
    std::atomic<int> run{0};
    int lane = 0;
    uint8_t *base = nullptr;
    i64 mic_pos = 0;
    u32 publisher = 0;
    std::atomic<i64> pos_pub{0};
    // to Python (one producer: the pump; one consumer: Python's thread)
    Block q[QCAP];
    std::atomic<i64> qhead{0}, qtail{0};
    Result res[QCAP];                 // Python's answers, by seq
    std::atomic<int> f_insert{0}, f_changed{0};
    // the mic effect's own level for the real mic (add mode, and replace mode's fill-ins:
    // EngineBus._direct_mic_gain), before the gate: written each block times the send lane's
    // gate (-1: not written)
    std::atomic<float> f_gain{-1.0f};
    int mic_rate = 0;                 // the clean mic's (0: not seen yet)
    i64 mic0 = 0;                     // the clean-mic frame the resampler started at
    Rs rs;
    float rin[Rs::HIST * CH];
    static constexpr int ROUT = 4 * BLOCK;   // (a piece's 48 kHz frames, cut into blocks)
    float rout[ROUT * CH];
    // the mic's way in (EngineBus._mic), here: the dead-channel check, Keep my voice at one
    // volume and hearing yourself (mic check, Test voice) with the howl guard
    std::atomic<int> f_level{0}, f_hear{0}, howled{0};
    double tune[9] = {0};             // sendfx.VoiceLeveler's (ob_mp_level)
    double lv[8] = {0};               // ...its state
    double pw[2] = {0.0, 0.0};        // each channel's power, averaged (_mic_channels)
    int dead = -1, hear_was = 0;
    void *howl = nullptr;             // made once, at RATE
    float lvy[BLOCK * CH], heard[BLOCK];
    // your voice's effects, run here (obvoice.cpp's chain; nullptr: Python's insert or none)
    std::atomic<void *> f_voice{nullptr};
    std::atomic<i64> native_blocks{0};
    // Clean mic run here (ob_mp_clean: on, before the voice changer), its settings as Python
    // posts them, and its meters back (ob_mp_clean_meter)
    std::atomic<int> f_clean{0}, c_strength{2}, c_agc{0};
    std::atomic<float> c_volume{1.0f};
    std::atomic<double> c_sense{NAN};
    // Python isn't handed each block (ob_mp_quiet): nothing of its own reads the mic, so its
    // thread only looks now and then for how far the pump got and the mic's peak (qa_*).
    // f_obs: the stream output's lane, fed the voice here meanwhile (-1: none)
    std::atomic<int> f_quiet{0}, f_obs{-1};
    std::atomic<i64> qa_frames{0}, qa_live{0}, qa_blocks{0}, qa_mic_end{-1};
    std::atomic<float> qa_peak{0.0f};
    std::atomic<int> qa_nonzero{0};
    // the pump's own
    Block pend[PENDING];
    int pstart = 0, pn = 0;
    // the next block's number: never starts over, so an answer to a block of the last run is
    // never taken for one of this run's (ob_mp_insert reads it)
    std::atomic<i64> seq{0};
    i64 next_seq() {
        i64 s = seq.load(std::memory_order_relaxed);
        seq.store(s + 1, std::memory_order_release);
        return s;
    }
    float voice[BLOCK * CH], out[BLOCK * CH], mono[BLOCK], vmono[BLOCK];
    float last_v[CH] = {0.0f, 0.0f};
    int last_src = -1;
    float prev_out = 0.0f;
    int declick_out = 0;
    // the clean mic stopped coming: the pump keeps time itself (DirectMicStream's own
    // clock), the rate it runs the clean mic at while it comes (0: it doesn't)
    std::atomic<int> live_rate{0};
    double c_start = 0.0;             // its clock: when it started...
    i64 c_made = 0;                   // ...and the frames made since
    float gate_live = 1.0f;           // the send lane's gate as the clean mic last went
    Block cblk;                       // a block of the pump's own clock
    std::atomic<i64> st[ST_N];
    std::atomic<i64> wakes{0}, live_wakes{0};   // passes of its loop, ...with the clean mic coming
    std::atomic<i64> skipped{0};      // clean-mic frames it never sent: it started over past them
#if defined(_WIN32)
    HANDLE th = nullptr;
#else
    pthread_t th;
    int th_ok = 0;
#endif
};

Pump g_pump;

// Python's mic thread waits on this for the next block it's handed (ob_mp_wait) instead of
// looking every 2 ms: an auto-reset event, made once by ob_mp_start (before the pump's thread
// starts) and kept. Elsewhere: none, Python looks as before.
#if defined(_WIN32)
HANDLE g_bell = nullptr;
inline void ring_bell() {
    if (g_bell)
        SetEvent(g_bell);
}
#else
inline void ring_bell() {}
#endif

inline u32 ld32(int off) { return __atomic_load_n((u32 *)(g_pump.base + off), __ATOMIC_ACQUIRE); }
inline i64 ld64(int off) {
    return (i64)__atomic_load_n((uint64_t *)(g_pump.base + off), __ATOMIC_ACQUIRE);
}
inline void st32(int off, u32 v) { __atomic_store_n((u32 *)(g_pump.base + off), v, __ATOMIC_RELEASE); }
inline void st64(int off, i64 v) {
    __atomic_store_n((uint64_t *)(g_pump.base + off), (uint64_t)v, __ATOMIC_RELEASE);
}

// micring._tick: the clock the effect stamps the ring with
inline i64 tick_ms() {
#if defined(_WIN32)
    return (i64)GetTickCount64();
#else
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (i64)t.tv_sec * 1000 + t.tv_nsec / 1000000;
#endif
}

inline double now_s() {
#if defined(_WIN32)
    static LARGE_INTEGER f = [] { LARGE_INTEGER v; QueryPerformanceFrequency(&v); return v; }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
#else
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec * 1e-9;
#endif
}

inline bool fresh(i64 age, i64 within) { return age > -AHEAD_MS && age < within; }

// The freshest read position of the effect's instances still running (-1: none).
i64 readers_pos() {
    i64 now = tick_ms(), rp = -1;
    for (int k = 0; k < SLOTS; ++k) {
        int off = SLOT_OFFSET + k * SLOT_SIZE;
        if (!ld32(off + S_OWNER) || !fresh(now - ld64(off + S_TICK), ALIVE_MS))
            continue;
        i64 r = ld64(off + S_READ_POS);
        if (r > rp && r <= POS_MAX)
            rp = r;
    }
    return rp;
}

// A block for Python's thread (its voice effects, the meter, the voices' places). One that
// isn't live (the pump's own clock) only keeps time: Python never reads its samples, so none
// are written.
void to_python(const Block &b) {
    Pump &P = g_pump;
    if (P.f_quiet.load(std::memory_order_acquire)) {   // only counted (ob_mp_quiet_take)
        P.qa_frames.fetch_add(b.n, std::memory_order_relaxed);
        if (b.live) {
            float pk = 0.0f;
            int nz = 0;
            for (int i = 0; i < b.n * CH; ++i) {
                float a = fabsf(b.x[i]);
                pk = a > pk ? a : pk;
                nz |= b.x[i] != 0.0f;
            }
            float was = P.qa_peak.load(std::memory_order_relaxed);
            while (pk > was && !P.qa_peak.compare_exchange_weak(was, pk, std::memory_order_relaxed)) {
            }
            if (nz)
                P.qa_nonzero.store(1, std::memory_order_relaxed);
            P.qa_live.fetch_add(b.n, std::memory_order_relaxed);
            P.qa_blocks.fetch_add(1, std::memory_order_relaxed);
            P.qa_mic_end.store(b.mic_end, std::memory_order_release);
        }
        return;
    }
    i64 h = P.qhead.load(std::memory_order_relaxed);
    if (h - P.qtail.load(std::memory_order_acquire) < QCAP) {
        Block &d = P.q[h & (QCAP - 1)];
        d.seq = b.seq, d.mic_end = b.mic_end, d.n = b.n, d.t = b.t, d.live = b.live;
        if (b.live)
            memcpy(d.x, b.x, sizeof(float) * (size_t)b.n * CH);
        P.qhead.store(h + 1, std::memory_order_release);
        ring_bell();
    } else {
        P.st[ST_LOST].fetch_add(1, std::memory_order_relaxed);   // Python is far behind
    }
}

void write_ring(const float *mono, int n);
void emit_ready(bool flush);

// DirectMicStream._catch_up: (re)starting on the clean mic, the effect went on reading
// meanwhile. Silence up to a lead past where it reads, or the board's sounds stay off the mic.
void catch_up() {
    i64 now = tick_ms(), rp = -1;
    u32 lead = 0;
    for (int k = 0; k < SLOTS; ++k) {
        int off = SLOT_OFFSET + k * SLOT_SIZE;
        if (!ld32(off + S_OWNER) || !fresh(now - ld64(off + S_TICK), ALIVE_MS))
            continue;
        i64 r = ld64(off + S_READ_POS);
        u32 l = ld32(off + S_LEAD);
        if (r > rp && r <= POS_MAX)
            rp = r;
        if (l > lead && l <= (u32)CAPACITY)
            lead = l;
    }
    if (rp < 0)
        return;
    i64 wp = ld64(H_WRITE_POS);
    if (wp < 0 || wp > POS_MAX)
        return;
    i64 sh = rp + (i64)lead + 2 * BLOCK - wp;
    static const float zero[BLOCK] = {0};
    if (sh > 0 && sh <= CAPACITY / 4) {
        for (i64 k = 0; k < sh; k += BLOCK)
            write_ring(zero, (int)(sh - k < BLOCK ? sh - k : BLOCK));
        g_pump.prev_out = 0.0f;
    }
}

// The clean mic (re)starts at frame wp of this rate and publisher: as DirectMicStream does
// when it goes live, another effect takes over, the rate changes or the mic jumps. What was
// taken of the old one goes out first.
void restart(i64 wp, int rate, u32 pub) {
    Pump &P = g_pump;
    if (P.live_rate.load(std::memory_order_relaxed))
        emit_ready(true);
    if (P.mic_rate && wp > P.mic_pos) {   // (it had a place in it: what came since is passed over)
        i64 gap = wp - P.mic_pos;
        P.skipped.fetch_add(gap < GAP_MAX ? gap : GAP_MAX, std::memory_order_relaxed);
    }
    P.publisher = pub;
    P.mic_pos = P.mic0 = wp;
    P.mic_rate = rate;
    rs_init(P.rs, rate);
    P.pos_pub.store(wp, std::memory_order_release);
    catch_up();
    P.live_rate.store(rate, std::memory_order_release);
}

// Take the clean mic that came in, a block at a time: queued for its insert and for Python.
// False: it isn't coming (the pump keeps time itself: clock()).
bool take_mic() {
    Pump &P = g_pump;
    i64 now = tick_ms();
    u32 rate = ld32(H_MIC_RATE);
    if (rate < (u32)MIC_MIN || rate > (u32)MIC_MAX || !fresh(now - ld64(H_MIC_TICK), MIC_LIVE_MS))
        return false;
    i64 wp = ld64(H_MIC_WRITE_POS);
    if (wp < 0 || wp > POS_MAX)
        return false;
    u32 pub = ld32(H_PUBLISHER);
    i64 gap = wp - P.mic_pos;
    if (!P.live_rate.load(std::memory_order_relaxed) || pub != P.publisher ||
            P.mic_rate != (int)rate || gap < 0 || gap > MIC_CAPACITY / 2) {
        restart(wp, (int)rate, pub);
        return true;
    }
    const float *mic = (const float *)(P.base + HEADER + (size_t)CAPACITY * 4);
    double t = now_s();
    // (at another rate: a piece is resampled whole, then goes out as blocks of up to BLOCK,
    // so a mic's 10 ms make one block, not a block and a sliver)
    const int most = P.rs.src ? (int)floor((Pump::ROUT - 4) * P.rs.step) : BLOCK;
    while (gap > 0 && P.pn < PENDING) {
        int m = gap < most ? (int)gap : most;
        if (P.rs.src && m > Rs::HIST - P.rs.hn)
            m = Rs::HIST - P.rs.hn;   // (rin and the filter's history hold HIST frames: a very fast mic)
        if (m <= 0)
            break;
        if (P.rs.src && PENDING - P.pn < (int)((m / P.rs.step + 2) / BLOCK) + 1)
            break;   // (room for all it makes)
        float *into = P.rs.src ? P.rin : P.pend[(P.pstart + P.pn) % PENDING].x;
        for (int i = 0; i < m; ++i) {
            const float *s = mic + ((P.mic_pos + i) & (MIC_CAPACITY - 1)) * CH;
            for (int c = 0; c < CH; ++c) {
                // anyone signed in can write this file, and the effect writes it whenever it
                // likes (a ring it laps): read as a relaxed atomic, then checked
                float v;
                __atomic_load(s + c, &v, __ATOMIC_RELAXED);
                into[i * CH + c] = finite_f(v) ? clampf(v, -4.0f, 4.0f) : 0.0f;
            }
        }
        P.mic_pos += m;
        gap -= m;
        int made = m;
        const float *from = nullptr;
        i64 made0 = 0;
        if (P.rs.src) {
            made0 = P.rs.made;
            made = rs_run(P.rs, P.rin, m, P.rout, Pump::ROUT);
            from = P.rout;   // (its first few: none, still filling the filter)
        }
        for (int k = 0; k < made; k += BLOCK) {
            int n = made - k < BLOCK ? made - k : BLOCK;
            Block &b = P.pend[(P.pstart + P.pn) % PENDING];
            i64 end = P.mic_pos;
            if (from) {
                memcpy(b.x, from + (size_t)k * CH, sizeof(float) * (size_t)n * CH);
                // its last frame is the clean mic at (frames made) * step
                end = P.mic0 + (i64)floor((double)(made0 + k + n) * P.rs.step);
                if (end > P.mic_pos)
                    end = P.mic_pos;
            }
            b.n = n;
            b.seq = P.next_seq();
            b.mic_end = end;
            b.t = t;
            b.live = 1;
            P.pn++;
            to_python(b);
        }
    }
    P.pos_pub.store(P.mic_pos, std::memory_order_release);
    return true;
}

// Must block b go out now, insert or not? When waiting longer would make the effect late.
bool urgent(const Block &b) {
    double waited = now_s() - b.t;
    if (waited >= MAX_WAIT_S)
        return true;
    if (waited < MIN_WAIT_S)
        return false;
    i64 rp = readers_pos();
    if (rp < 0) {   // nobody reading the board right now: as long as the lead lasts
        double lead = (double)ld32(H_LEAD) / RATE - 0.02;
        return waited >= lead;
    }
    return ld64(H_WRITE_POS) - rp < URGENT;
}

// The voice changed source (clean, an insert, silence): it starts from where the last one
// ended and moves onto the new one over DECLICK frames.
void declick(float *v, int n) {
    Pump &P = g_pump;
    for (int c = 0; c < CH; ++c) {
        float d = P.last_v[c] - v[c];
        int m = n < DECLICK ? n : DECLICK;
        for (int i = 0; i < m; ++i)
            v[i * CH + c] += d * (1.0f - (float)(i + 1) / (float)DECLICK);
    }
}

// n frames into the ring, after what's there (RingWriter.write): where it ends.
i64 write_ring_at(const float *mono, int n) {
    Pump &P = g_pump;
    float *data = (float *)(P.base + HEADER);
    i64 pos = ld64(H_WRITE_POS);
    if (pos < 0 || pos > POS_MAX)   // junk (the effect ignores it): start counting over
        pos = 0;
    for (int i = 0; i < n; ++i)
        data[(pos + i) & (CAPACITY - 1)] = mono[i];
    st64(H_WRITE_POS, pos + n);
    st64(H_BOARD_TICK, tick_ms());
    return pos + n;
}

void write_ring(const float *mono, int n) { write_ring_at(mono, n); }

// Block b, with this voice, through the send lane and into the ring. Not b.live: the pump's
// own clock, the lane with no mic in (as the pump renders it while the mic is stopped).
void emit(const Block &b) {
    Pump &P = g_pump;
    Lane *L = lane_if(P.lane);   // (made: ob_mp_start needs it pulled)
    int n = b.n;
    L->mic_feed = b.live ? P.voice : nullptr;
    mix(L, P.out, n);
    L->mic_feed = nullptr;
    if (b.live)   // (Python's gate keeps its level while no mic goes in)
        P.gate_live = L->gate;
    float g = P.f_gain.load(std::memory_order_relaxed);
    if (g >= 0.0f) {   // (EngineBus._direct_mic_gain: the gate is this lane's)
        float v = g * P.gate_live;
        u32 bits;
        memcpy(&bits, &v, sizeof bits);
        st32(H_MIC_GAIN, bits);
    }
    for (int i = 0; i < n; ++i)   // as DirectMicStream._render: the two channels' mean
        P.mono[i] = (P.out[2 * i] + P.out[2 * i + 1]) * 0.5f;
    if (P.declick_out) {   // the first block after Python's: from its last sample
        P.declick_out = 0;
        float d = P.prev_out - P.mono[0];
        int m = n < DECLICK ? n : DECLICK;
        for (int i = 0; i < m; ++i)   // (never past full scale on the way)
            P.mono[i] = clampf(P.mono[i] + d * (1.0f - (float)(i + 1) / (float)DECLICK), -1.0f, 1.0f);
    }
    i64 end = write_ring_at(P.mono, n);
    P.prev_out = P.mono[n - 1];
    P.st[ST_EMITTED].fetch_add(1, std::memory_order_relaxed);
    if (!b.live) {   // (no sync pair: cleared when the mic stopped)
        P.st[ST_CLOCK].fetch_add(1, std::memory_order_relaxed);
        return;
    }
    i64 pos = end - n;
    // the sync pair (RingWriter.set_sync): ring frame pos + n is the audio for clean-mic
    // frame mic_end, less what the limiter holds back
    const Params &p = L->params.slot[L->params.front];
    i64 mic = b.mic_end - (p.limiter ? LA : 0);
    u32 s = ld32(H_SYNC_SEQ) | 1u;
    st32(H_SYNC_SEQ, s);
    st64(H_SYNC_WP, pos + n);
    st64(H_SYNC_MIC, mic > 0 ? mic : 0);
    st32(H_SYNC_SEQ, (s + 1) & 0xFFFFFFFEu);
}

// EngineBus._mic_channels: a two-channel mic with one live input (an audio interface's input
// 1, a headset adapter) has the live channel copied over the dead one. The dead one, or -1.
constexpr double MIC_DEAD = 0.01, MIC_ALIVE = 0.05;
int mic_channels(const float *x, int n) {
    Pump &P = g_pump;
    double p0 = 0.0, p1 = 0.0;
    for (int i = 0; i < n; ++i) {
        p0 += (double)x[i * CH] * x[i * CH];
        p1 += (double)x[i * CH + 1] * x[i * CH + 1];
    }
    double *a = P.pw;
    a[0] += (p0 - a[0]) * 0.05;   // ~0.2 s at 10 ms blocks
    a[1] += (p1 - a[1]) * 0.05;
    if (a[0] + a[1] > 1e-6 * n) {   // the mic hears something (about -60 dBFS)
        int d = P.dead;
        if (d >= 0 && a[d] > a[1 - d] * MIC_ALIVE)
            d = -1;
        if (d < 0)
            d = a[0] < a[1] * MIC_DEAD ? 0 : a[1] < a[0] * MIC_DEAD ? 1 : -1;
        P.dead = d;
    }
    return P.dead;
}

// You hear yourself (mic check, Test voice: ring_mon's): the voice as sent goes into the
// headphones' lane, while the howl guard listens to the mic. A howl stops it at once
// (EngineBus._howling); Python sees it in ob_mp_howled and unticks the switch.
void hear(const Block &b, int n, int dead) {
    Pump &P = g_pump;
    Lane *H = lane_if(LANE_HEAR);
    int on = P.f_hear.load(std::memory_order_acquire) && H &&
             H->mode.load(std::memory_order_acquire);
    if (on) {
        if (!P.hear_was && P.howl)
            ob_howl_reset(P.howl);
        int c = dead == 0 ? 1 : 0;   // the real mic, its first channel as fixed
        for (int i = 0; i < n; ++i)
            P.heard[i] = b.x[i * CH + c];
        if (P.howl && ob_howl_feed(P.howl, P.heard, n)) {
            ob_howl_reset(P.howl);
            P.f_hear.store(0, std::memory_order_release);
            P.howled.store(1, std::memory_order_release);
            H->rings[RING_MIC].clear_req.store(1, std::memory_order_release);
            on = 0;
        } else {
            ring_push(H->rings[RING_MIC], P.voice, n);
        }
    }
    P.hear_was = on;
}

// ------------------------------------------------------------------ Clean mic, in the pump
// voicefx.cleanmic.Cleaner at RATE (the pump's rate), Light / Normal / no network ("off"):
// Input volume, RNNoise 480 frames at a time (Light keeps the mic as it was 12 dB under,
// lined up), Tidy (the 80 Hz high-pass and the gate: obdsp's ob_tidy_gate) and Agc. What
// goes out trails what comes in by one frame of silence it starts with, as Python's.
// RNNoise is the rnnoise.dll Python loaded (ob_mp_rnnoise hands over its functions).
// Strong (DeepFilterNet) is the deep_filter.dll LADSPA plugin Python loaded (ob_mp_deepfilter):
// its run() blocks on its own worker thread and panics the process if it falls ~1 s behind,
// so it runs on one dedicated worker thread here (never on the pump's audio thread), talking
// through two lock-free SPSC frame rings. One plugin instance is made and kept for the process
// (closing it leaves its worker thread behind).
typedef void *(*RnCreate)(void *);
typedef float (*RnFrame)(void *, float *, const float *);
typedef void (*RnDestroy)(void *);
RnCreate g_rn_create = nullptr;
RnDestroy g_rn_destroy = nullptr;
std::atomic<RnFrame> g_rn_frame{nullptr};

constexpr int CL_FRAME = 480, CL_DELAY = 960, CL_PIECES = 4, CL_HIST = 256;
constexpr int CL_RN_SILENT_FRAMES = 20;  // 200 ms to drain RNNoise's history and Light's dry delay
constexpr float CL_SCALE = 32768.0f;
constexpr double CL_LIGHT_DRY = 0.25118864315095796;   // 10 ** (-12 / 20)
constexpr int CL_OFF = 0, CL_LIGHT = 1, CL_NORMAL = 2, CL_STRONG = 3;

// LADSPA_Descriptor (exact C ABI matching ladspa.h and voicefx.deepfilter._Descriptor)
struct LadspaDescriptor {
    unsigned long UniqueID;
    const char *Label;
    int Properties;
    const char *Name;
    const char *Maker;
    const char *Copyright;
    unsigned long PortCount;
    const void *PortDescriptors;
    const void *PortNames;
    const void *PortRangeHints;
    void *ImplementationData;
    void *(*instantiate)(const LadspaDescriptor *descriptor, unsigned long sample_rate);
    void (*connect_port)(void *instance, unsigned long port, float *data_location);
    void (*activate)(void *instance);
    void (*run)(void *instance, unsigned long sample_count);
    void *run_adding;
    void *set_run_adding_gain;
    void (*deactivate)(void *instance);
    void (*cleanup)(void *instance);
};
typedef const LadspaDescriptor *(*LadspaDescriptorFn)(unsigned long index);

constexpr int DF_QCAP = 64;             // power of two: 640 ms of 10 ms frames
constexpr int DF_PRIME = 2 * CL_FRAME;  // 20 ms silence prime for worker thread slack
constexpr int DF_GIVE_UP = 40;          // late runs before we stop (plugin panics at ~100)
constexpr double DF_STALL_S = 0.5;      // shortfall with nothing back -> stopped answering
constexpr double DF_START_S = 10.0;     // wait to start -> didn't start
// A stall may be one hold-up of a busy PC: Normal cleans, and Strong is tried again after so
// much mic time, unless it has used its tries up (it gets them back after a good while).
constexpr double DF_AGAIN_S[] = {2.0, 10.0, 30.0};
constexpr int DF_TRIES = 3;
constexpr double DF_GOOD_S = 300.0;
constexpr int DF_OK = 0, DF_NO_DLL = 1, DF_NO_START = 2, DF_TOO_SLOW = 3, DF_STALLED = 4,
              DF_AGAIN = 5,     // (stalled, and it's tried again)
              DF_RESTING = 6;   // (too many late runs: Normal cleans till they're made up for)
// DF_GIVE_UP late runs may be a crowded PC, not a slow plugin. Normal cleans, and after a break
// a fresh plugin is tried on silence, a frame for each of the mic's: Strong is back once it
// kept up for DF_TRIAL runs, else another break. The old one is never run again: its count
// stays under the ~100 that ends the app, and the delay its late runs added never goes (it
// only says so). Left idle it does no harm to the fresh one in its DLL, two at work do.
// Too slow for good: the time after DF_RESTS, or DF_FRESH fresh ones made.
constexpr int DF_RESTS = 3;
constexpr int DF_FRESH = 10;
constexpr int DF_TRIAL = 1000;
constexpr int DF_TRIAL_LATE = 2;                 // late in a trial, at most (its first runs)
constexpr int DF_BREAK = 30 * RATE / CL_FRAME;   // 30 s of the mic's frames

struct DeepWorker {
    std::atomic<LadspaDescriptorFn> desc_fn{nullptr};
    const LadspaDescriptor *desc = nullptr;
    void *inst = nullptr;
    float df_in[CL_FRAME];
    float df_out[CL_FRAME];
    float df_ctl[6];
    int late = 0, calm = 0;
    int rests = 0, fresh = 0, skip = 0;   // worker: rests, fresh plugins, frames of a break left
    std::atomic<int> rest{0};      // worker sets and clears it; the pump sends silence meanwhile

    // pump -> worker SPSC frame ring (pump writes in_head, worker writes in_tail)
    float in_buf[DF_QCAP][CL_FRAME];
    std::atomic<i64> in_head{0}, in_tail{0};
    // worker -> pump SPSC frame ring (worker writes out_head, pump writes out_tail)
    float out_buf[DF_QCAP][CL_FRAME];
    std::atomic<i64> out_head{0}, out_tail{0};

    // session handshake: pump increments want_gen and sets active=1; worker warms up the
    // plugin and stores ready_gen=want_gen. Pump never pushes frames until ready_gen==want_gen.
    std::atomic<int> active{0};
    std::atomic<int> stop_th{0};
    std::atomic<i64> want_gen{0}, ready_gen{0};
    std::atomic<int> broken{DF_OK};   // permanent for this desc_fn (too slow / bad DLL)
    std::atomic<int> err{DF_OK};      // last error for UI / logging

    int th_started = 0;
#if defined(_WIN32)
    HANDLE th = nullptr;
    HANDLE wake_ev = nullptr;
#else
    pthread_t th;
#endif
};

DeepWorker g_deep;

inline void df_wake() {
#if defined(_WIN32)
    if (g_deep.wake_ev)
        SetEvent(g_deep.wake_ev);
#endif
}

// One plugin starts at a time in the whole process, Python's (voicefx.deepfilter._Plugin,
// through ob_df_starting) and this worker's: the DLL's descriptor and instantiate aren't safe
// on two threads at once, and took the app down with an access violation or an abort.
#if defined(_WIN32)
SRWLOCK g_df_start = SRWLOCK_INIT;
void df_start_lock() { AcquireSRWLockExclusive(&g_df_start); }
void df_start_unlock() { ReleaseSRWLockExclusive(&g_df_start); }
#else
pthread_mutex_t g_df_start = PTHREAD_MUTEX_INITIALIZER;
void df_start_lock() { pthread_mutex_lock(&g_df_start); }
void df_start_unlock() { pthread_mutex_unlock(&g_df_start); }
#endif
struct DfStarting {
    DfStarting() { df_start_lock(); }
    ~DfStarting() { df_start_unlock(); }
};

bool df_ensure_inst() {
    DeepWorker &w = g_deep;
    if (w.inst)
        return true;
    LadspaDescriptorFn fn = w.desc_fn.load(std::memory_order_acquire);
    if (!fn) {
        w.err.store(DF_NO_DLL, std::memory_order_release);
        return false;
    }
    DfStarting one_at_a_time;
    const LadspaDescriptor *d = fn(0);
    if (!d || !d->Label || strcmp(d->Label, "deep_filter_mono") != 0 || d->PortCount < 8 ||
        !d->instantiate || !d->connect_port || !d->activate || !d->run) {
        w.broken.store(DF_NO_DLL, std::memory_order_release);
        w.err.store(DF_NO_DLL, std::memory_order_release);
        return false;
    }
    void *h = d->instantiate(d, (unsigned long)RATE);
    if (!h) {
        w.broken.store(DF_NO_START, std::memory_order_release);
        w.err.store(DF_NO_START, std::memory_order_release);
        return false;
    }
    static constexpr float CTL[6] = {100.0f, -10.0f, 30.0f, 20.0f, 0.0f, 0.0f};
    memset(w.df_in, 0, sizeof w.df_in);
    memset(w.df_out, 0, sizeof w.df_out);
    memcpy(w.df_ctl, CTL, sizeof w.df_ctl);
    d->connect_port(h, 0, w.df_in);
    d->connect_port(h, 1, w.df_out);
    for (int i = 0; i < 6; ++i)
        d->connect_port(h, (unsigned long)(2 + i), &w.df_ctl[i]);
    d->activate(h);
    w.desc = d;
    w.inst = h;
    w.late = 0;
    w.calm = 0;
    return true;
}

bool df_run_one(const float *frame) {
    DeepWorker &w = g_deep;
    if (w.broken.load(std::memory_order_acquire) != DF_OK || !w.inst || !w.desc)
        return false;
    if (w.skip > 0)   // given up: run on, its count would get to where it ends the app
        return true;
    for (int i = 0; i < CL_FRAME; ++i) {
        float v = frame[i];
        w.df_in[i] = finite_f(v) ? clampf(v, -4.0f, 4.0f) : 0.0f;
    }
    double t0 = now_s();
    w.desc->run(w.inst, CL_FRAME);
    double took = (now_s() - t0) * ((double)RATE / CL_FRAME);
    for (int i = 0; i < CL_FRAME; ++i) {
        if (!finite_f(w.df_out[i]))
            w.df_out[i] = 0.0f;
    }
    // mirror the plugin's own bookkeeping: a run as long as its frame adds a frame of delay,
    // 1000 quick ones take one back, and at ~100 it panics the process. Stop well before.
    if (took >= 1.0) {
        w.late++;
        w.calm = 0;
        const bool resting = w.rest.load(std::memory_order_relaxed) != 0;
        if (w.late < (resting ? DF_TRIAL_LATE + 1 : DF_GIVE_UP))
            return true;
        if ((resting || w.rests < DF_RESTS) && w.fresh < DF_FRESH) {
            w.skip = DF_BREAK;
            if (!resting) {
                w.rests++;
                w.rest.store(1, std::memory_order_release);
            }
        } else {
            w.rest.store(0, std::memory_order_release);
            w.broken.store(DF_TOO_SLOW, std::memory_order_release);
            w.err.store(DF_TOO_SLOW, std::memory_order_release);
            return false;
        }
    } else {
        w.calm++;
        if (w.calm >= DF_TRIAL && w.rest.load(std::memory_order_relaxed))
            w.rest.store(0, std::memory_order_release);
        if (w.calm > 1000 && took < 0.5 && w.late > 0) {
            w.late--;
            w.calm = 0;
        }
    }
    return true;
}

#if defined(_WIN32)
DWORD WINAPI df_thread_main(LPVOID) {
#else
void *df_thread_main(void *) {
#endif
    DeepWorker &w = g_deep;
    i64 cur_gen = 0;
    bool timer_on = false;
    float zero[CL_FRAME] = {0};
    while (!w.stop_th.load(std::memory_order_acquire)) {
        if (!w.active.load(std::memory_order_acquire)) {
#if defined(_WIN32)
            if (timer_on) {
                timeEndPeriod(1);
                timer_on = false;
            }
            if (w.wake_ev)
                WaitForSingleObject(w.wake_ev, 50);
            else
                Sleep(10);
#else
            timespec d{0, 5000000L};
            nanosleep(&d, nullptr);
#endif
            continue;
        }
#if defined(_WIN32)
        if (!timer_on)
            timer_on = (timeBeginPeriod(1) == TIMERR_NOERROR);
#endif
        i64 wg = w.want_gen.load(std::memory_order_acquire);
        if (wg != cur_gen) {
            cur_gen = wg;
            if (w.broken.load(std::memory_order_acquire) != DF_OK || !df_ensure_inst()) {
                w.active.store(0, std::memory_order_release);
                continue;
            }
            w.in_tail.store(w.in_head.load(std::memory_order_acquire), std::memory_order_release);
            if (!df_run_one(zero)) {   // flush what's left from an earlier use
                w.active.store(0, std::memory_order_release);
                continue;
            }
            w.ready_gen.store(cur_gen, std::memory_order_release);
        }
        i64 tail = w.in_tail.load(std::memory_order_relaxed);
        i64 head = w.in_head.load(std::memory_order_acquire);
        if (tail < head) {
            // after a stall only the newest 8 frames (80 ms): the pump gave out silence in the
            // meantime, so cleaning the older ones would only add their length of delay for good
            if (head - tail > 8)
                tail = head - 8;
            float frame[CL_FRAME];
            memcpy(frame, w.in_buf[tail & (DF_QCAP - 1)], sizeof(float) * CL_FRAME);
            w.in_tail.store(tail + 1, std::memory_order_release);
            if (w.skip > 0) {   // the break
                if (--w.skip == 0) {
                    w.fresh++;
                    w.inst = nullptr;
                    if (!df_ensure_inst())
                        w.active.store(0, std::memory_order_release);
                }
                continue;
            }
            if (!df_run_one(frame)) {
                w.active.store(0, std::memory_order_release);
                continue;
            }
            i64 oh = w.out_head.load(std::memory_order_relaxed);
            if (oh - w.out_tail.load(std::memory_order_acquire) < DF_QCAP) {
                memcpy(w.out_buf[oh & (DF_QCAP - 1)], w.df_out, sizeof(float) * CL_FRAME);
                w.out_head.store(oh + 1, std::memory_order_release);
            }
            continue;
        }
#if defined(_WIN32)
        if (w.wake_ev)
            WaitForSingleObject(w.wake_ev, 50);
        else
            Sleep(1);
#else
        timespec d{0, 1000000L};
        nanosleep(&d, nullptr);
#endif
    }
#if defined(_WIN32)
    if (timer_on)
        timeEndPeriod(1);
    return 0;
#else
    return nullptr;
#endif
}

// False: its thread is still stuck in the plugin after 5 s (it keeps the rings: no new one)
bool df_stop_thread() {
    DeepWorker &w = g_deep;
    if (!w.th_started)
        return true;
    w.stop_th.store(1, std::memory_order_release);
    w.active.store(0, std::memory_order_release);
    df_wake();
#if defined(_WIN32)
    if (w.th) {
        if (WaitForSingleObject(w.th, 5000) != WAIT_OBJECT_0)
            return false;
        CloseHandle(w.th);
        w.th = nullptr;
    }
#else
    pthread_join(w.th, nullptr);
#endif
    w.th_started = 0;
    return true;
}

struct CleanCfg {
    int strength;     // CL_OFF, CL_LIGHT, CL_NORMAL, CL_STRONG
    float volume;     // Input volume (1: as it is)
    double sense;     // Input sensitivity (dB), NaN: automatic
    int agc;
};

struct Clean {
    void *rn = nullptr;                 // its own RNNoise state
    int rn_silent = 0;                  // consecutive zero frames already fed to RNNoise
    int fresh = 1;                      // started over at the next block
    float pend[CL_FRAME];
    int pn = 0;
    float dry[CL_DELAY];                // the input the output trails (Light)
    float fifo[2 * CL_FRAME + BLOCK + 8];
    int fn = 0;
    float frame[CL_FRAME], y[CL_FRAME], g[CL_FRAME];
    double hp_b[3], hp_a[3], hp_z[2];   // Tidy's high-pass (butter(2, 80, "high"))
    double st[6];                       // Tidy's gate: g, open, held, peak_db, floor_db, open_db
    double hist[2 * CL_HIST];
    i64 count = 0, edges[CL_PIECES + 1];
    double decay[2 * CL_PIECES];
    float lv[CL_PIECES], db[CL_PIECES];
    int agc_was = 0, have_level = 0;    // Agc: on, and level_db set (talked once)
    double level_db = 0.0, gain_db = 0.0, ag = 1.0;
    // DeepFilterNet (Strong) session state on the pump thread
    i64 df_gen = 0;
    int df_ready = 0;
    double df_start_t = 0.0, df_short_s = 0.0;
    int df_stalls = 0;                  // stalls since it was picked (or worked for DF_GOOD_S)
    double df_wait_s = 0.0, df_good_s = 0.0;   // mic time: waited since a stall, good since
    float df_have[8 * CL_FRAME];
    int df_have_n = 0;
    std::atomic<float> level{0.0f};     // the cleaned voice's peak (the card's meter)
    std::atomic<float> peak_db{-120.0f}, open_db{-60.0f};
};

void clean_reset(Clean &c) {
    c.fresh = 0;
    c.rn_silent = 0;
    c.pn = 0;
    memset(c.dry, 0, sizeof c.dry);
    memset(c.fifo, 0, sizeof(float) * CL_FRAME);   // its first frame: silence
    c.fn = CL_FRAME;
    const double k = tan(3.14159265358979323846 * 80.0 / RATE), r2 = sqrt(2.0);
    const double norm = 1.0 / (1.0 + r2 * k + k * k);
    c.hp_b[0] = norm, c.hp_b[1] = -2.0 * norm, c.hp_b[2] = norm;
    c.hp_a[0] = 1.0, c.hp_a[1] = 2.0 * (k * k - 1.0) * norm, c.hp_a[2] = (1.0 - r2 * k + k * k) * norm;
    c.hp_z[0] = c.hp_z[1] = 0.0;
    c.st[0] = 1.0, c.st[1] = 0.0, c.st[2] = 0.0, c.st[3] = -120.0, c.st[4] = -70.0, c.st[5] = -60.0;
    c.count = 0;
    for (int i = 0; i <= CL_PIECES; ++i)   // (np.linspace(0, 480, 5): whole numbers)
        c.edges[i] = (i64)i * CL_FRAME / CL_PIECES;
    for (int i = 0; i < CL_PIECES; ++i) {
        const double piece = (double)(c.edges[i + 1] - c.edges[i]) / RATE;
        c.decay[2 * i] = exp(-piece / 0.002);
        c.decay[2 * i + 1] = exp(-piece / 0.06);
    }
    c.agc_was = 0;
    if (c.df_gen) {
        g_deep.active.store(0, std::memory_order_release);
        df_wake();
    }
    c.df_gen = 0;
    c.df_ready = 0;
    c.df_start_t = 0.0;
    c.df_short_s = 0.0;
    c.df_have_n = 0;
    c.level.store(0.0f, std::memory_order_relaxed);
    c.peak_db.store(-120.0f, std::memory_order_relaxed);
    c.open_db.store(-60.0f, std::memory_order_relaxed);
}

// cleanmic.Agc.run on a frame (y, in place), with Tidy's verdict on it
void clean_agc(Clean &c, float *y, int n) {
    const double dt = (double)n / RATE, peak_db = c.st[3];
    const double PEAK = 0.8912509381337456;   // 10 ** (-1 / 20)
    if (peak_db > c.st[5]) {   // talking
        double lv = c.have_level ? c.level_db : peak_db;
        c.level_db = lv + (peak_db - lv) * (1.0 - exp(-dt / 0.4));
        c.have_level = 1;
        double want = -20.0 - c.level_db;
        want = want < -12.0 ? -12.0 : (want > 18.0 ? 18.0 : want);
        double tau = want > c.gain_db ? 1.0 : 0.3;
        c.gain_db = want + (c.gain_db - want) * exp(-dt / tau);
    }
    double g = pow(10.0, c.gain_db / 20.0);
    float pk = 0.0f;
    for (int i = 0; i < n; ++i)
        pk = fabsf(y[i]) > pk ? fabsf(y[i]) : pk;
    if ((double)pk * g > PEAK) {
        g = PEAK / pk;
        c.gain_db = 20.0 * log10(g);
    }
    float top = 0.0f;
    for (int i = 0; i < n; ++i) {   // np.linspace(_g, g, n, dtype=float32)
        double t = n > 1 ? c.ag + (g - c.ag) * (double)i / (double)(n - 1) : c.ag;
        if (n > 1 && i == n - 1)
            t = g;
        y[i] *= (float)t;
        top = fabsf(y[i]) > top ? fabsf(y[i]) : top;
    }
    if (top > PEAK) {   // (the ramp down from a louder gain: not over it either)
        float s = (float)(PEAK / top);
        for (int i = 0; i < n; ++i)
            y[i] *= s;
        double g2 = c.ag * PEAK / top;
        g = g < g2 ? g : g2;
        double gd = 20.0 * log10(g > 1e-6 ? g : 1e-6);
        c.gain_db = c.gain_db < gd ? c.gain_db : gd;
    }
    c.ag = g;
}

// One whole frame of cleaned samples (y) through Tidy, then Agc, onto the fifo
void clean_send(Clean &c, const CleanCfg &cf, float *y) {
    for (int i = 0; i < CL_FRAME; ++i) {   // the high-pass (sosfilt: transposed direct form II)
        double x = y[i], o = c.hp_b[0] * x + c.hp_z[0];
        c.hp_z[0] = c.hp_b[1] * x - c.hp_a[1] * o + c.hp_z[1];
        c.hp_z[1] = c.hp_b[2] * x - c.hp_a[2] * o;
        y[i] = (float)o;
    }
    if (ob_tidy_levels(y, CL_FRAME, c.edges, CL_PIECES, c.lv) == 0) {
        for (int i = 0; i < CL_PIECES; ++i)
            c.db[i] = 20.0f * log10f(c.lv[i]);
        if (c.count + 1 >= CL_HIST) {   // (1.5 s of frames is ~150: never, but kept sound)
            memmove(c.hist, c.hist + 2, sizeof(double) * 2 * (size_t)(c.count - 1));
            c.count--;
        }
        const int gate = cf.strength != CL_LIGHT || cf.sense == cf.sense;
        if (ob_tidy_gate(y, c.g, CL_FRAME, c.edges, CL_PIECES, c.db, c.decay, c.hist, CL_HIST,
                         &c.count, c.st, cf.sense, gate) == 0)
            memcpy(y, c.g, sizeof(float) * CL_FRAME);
        c.peak_db.store((float)c.st[3], std::memory_order_relaxed);
        c.open_db.store((float)c.st[5], std::memory_order_relaxed);
    }
    if (cf.agc) {
        if (!c.agc_was)   // a new Agc: from where Python's starts
            c.have_level = 0, c.gain_db = 0.0, c.ag = 1.0;
        clean_agc(c, y, CL_FRAME);
    }
    c.agc_was = cf.agc;
    if (c.fn + CL_FRAME <= (int)(sizeof c.fifo / sizeof(float))) {
        memcpy(c.fifo + c.fn, y, sizeof(float) * CL_FRAME);
        c.fn += CL_FRAME;
    }
}

// Strong gave nothing back for too long, or didn't get going again after that: Normal cleans
void df_stalled(Clean &c) {
    if (c.df_good_s >= DF_GOOD_S)
        c.df_stalls = 0;
    g_deep.err.store(c.df_stalls++ < DF_TRIES ? DF_AGAIN : DF_STALLED, std::memory_order_release);
    g_deep.active.store(0, std::memory_order_release);
    df_wake();
    c.df_gen = 0;
    c.df_ready = 0;
    c.df_wait_s = 0.0;
    c.df_good_s = 0.0;
}

// A block of n mono samples (n <= BLOCK) cleaned in place (Cleaner.process)
void clean_run(Clean &c, const CleanCfg &cf, float *x, int n) {
    if (c.fresh)
        clean_reset(c);
    if (cf.strength != CL_STRONG) {
        if (c.df_gen) {
            g_deep.active.store(0, std::memory_order_release);
            df_wake();
            c.df_gen = 0;
            c.df_ready = 0;
            c.df_have_n = 0;
            c.df_short_s = 0.0;
        }
    } else {
        c.df_wait_s += (double)n / RATE;
        if (!c.df_gen) {
            if (!g_deep.desc_fn.load(std::memory_order_acquire)) {
                g_deep.err.store(DF_NO_DLL, std::memory_order_release);
            } else {
                int brk = g_deep.broken.load(std::memory_order_acquire);
                const int err = g_deep.err.load(std::memory_order_acquire);
                if (err == DF_OK)   // just picked
                    c.df_stalls = 0;
                if (brk != DF_OK) {
                    g_deep.err.store(brk, std::memory_order_release);
                } else if (err == DF_OK || err == DF_RESTING ||
                           (err == DF_AGAIN &&
                            c.df_wait_s >= DF_AGAIN_S[c.df_stalls > 0 && c.df_stalls <= DF_TRIES
                                                           ? c.df_stalls - 1 : 0])) {
                    i64 ng = g_deep.want_gen.load(std::memory_order_relaxed) + 1;
                    g_deep.want_gen.store(ng, std::memory_order_release);
                    g_deep.active.store(1, std::memory_order_release);
                    df_wake();
                    c.df_gen = ng;
                    c.df_ready = 0;
                    c.df_start_t = now_s();
                    c.df_wait_s = 0.0;
                    c.df_short_s = 0.0;
                    c.df_good_s = 0.0;
                    c.df_have_n = 0;
                }
            }
        }
        if (c.df_gen) {
            int err = g_deep.err.load(std::memory_order_acquire);
            const bool rest = g_deep.rest.load(std::memory_order_acquire) != 0;
            if (rest && (err == DF_OK || err == DF_AGAIN) &&
                g_deep.err.compare_exchange_strong(err, DF_RESTING))
                err = DF_RESTING;
            if (err == DF_RESTING) {   // (its thread may just have said it's too slow)
                c.df_ready = 0;
                c.df_have_n = 0;
                c.df_wait_s = 0.0;
                c.df_start_t = now_s();
            }
            const bool again = (err == DF_AGAIN || err == DF_RESTING) && !c.df_ready;
            if (err != DF_OK && !again) {
                g_deep.active.store(0, std::memory_order_release);
                df_wake();
                c.df_gen = 0;
                c.df_ready = 0;
                c.df_have_n = 0;
            } else if (!c.df_ready && !rest &&
                       (err != DF_RESTING ||   // back once it's through the silence it was sent
                        g_deep.in_tail.load(std::memory_order_acquire) >=
                            g_deep.in_head.load(std::memory_order_relaxed))) {
                if (g_deep.ready_gen.load(std::memory_order_acquire) == c.df_gen) {
                    g_deep.out_tail.store(g_deep.out_head.load(std::memory_order_acquire),
                                          std::memory_order_release);
                    for (int j = 0; j < DF_PRIME; ++j)
                        c.df_have[j] = 0.0f;
                    c.df_have_n = DF_PRIME;
                    c.df_ready = 1;
                    c.df_short_s = 0.0;
                    if (again)   // (unless its thread has just said it's too slow)
                        g_deep.err.compare_exchange_strong(err, DF_OK);
                } else if (again) {   // still held up: that was one of its tries
                    if (c.df_wait_s > DF_START_S)
                        df_stalled(c);
                } else if (now_s() - c.df_start_t > DF_START_S) {
                    g_deep.err.store(DF_NO_START, std::memory_order_release);
                    g_deep.active.store(0, std::memory_order_release);
                    df_wake();
                    c.df_gen = 0;
                }
            }
        }
    }
    RnFrame rn = g_rn_frame.load(std::memory_order_acquire);
    const bool net = cf.strength != CL_OFF && rn && c.rn;
    if (!net)
        c.rn_silent = 0;
    const float mix = cf.strength == CL_LIGHT ? (float)CL_LIGHT_DRY : 0.0f;
    for (int i = 0; i < n; ++i) {
        float v = x[i] * cf.volume;
        c.pend[c.pn++] = v;
        if (c.pn < CL_FRAME)
            continue;
        c.pn = 0;
        if (cf.strength == CL_STRONG && c.df_gen && !c.df_ready &&
            g_deep.rest.load(std::memory_order_acquire)) {   // resting: silence at the mic's pace
            i64 ih = g_deep.in_head.load(std::memory_order_relaxed);
            if (ih - g_deep.in_tail.load(std::memory_order_acquire) < DF_QCAP) {
                memset(g_deep.in_buf[ih & (DF_QCAP - 1)], 0, sizeof(float) * CL_FRAME);
                g_deep.in_head.store(ih + 1, std::memory_order_release);
                df_wake();
            }
        }
        if (cf.strength == CL_STRONG && c.df_ready) {
            c.rn_silent = 0;
            i64 ih = g_deep.in_head.load(std::memory_order_relaxed);
            if (ih - g_deep.in_tail.load(std::memory_order_acquire) < DF_QCAP) {
                memcpy(g_deep.in_buf[ih & (DF_QCAP - 1)], c.pend, sizeof(float) * CL_FRAME);
                g_deep.in_head.store(ih + 1, std::memory_order_release);
                df_wake();
            }
            i64 ot = g_deep.out_tail.load(std::memory_order_relaxed);
            i64 oh = g_deep.out_head.load(std::memory_order_acquire);
            const int cap_have = (int)(sizeof c.df_have / sizeof(float));
            while (ot < oh && c.df_have_n + CL_FRAME <= cap_have) {
                memcpy(c.df_have + c.df_have_n, g_deep.out_buf[ot & (DF_QCAP - 1)],
                       sizeof(float) * CL_FRAME);
                c.df_have_n += CL_FRAME;
                ot++;
            }
            g_deep.out_tail.store(ot, std::memory_order_release);
            if (c.df_have_n >= CL_FRAME) {
                memcpy(c.y, c.df_have, sizeof(float) * CL_FRAME);
                c.df_have_n -= CL_FRAME;
                if (c.df_have_n > 0)
                    memmove(c.df_have, c.df_have + CL_FRAME, sizeof(float) * (size_t)c.df_have_n);
                c.df_short_s = 0.0;
                c.df_good_s += (double)CL_FRAME / RATE;
            } else {
                int have = c.df_have_n, lead = CL_FRAME - have;
                memset(c.y, 0, sizeof(float) * (size_t)lead);
                if (have > 0)
                    memcpy(c.y + lead, c.df_have, sizeof(float) * (size_t)have);
                c.df_have_n = 0;
                c.df_short_s += (double)lead / RATE;
                if (c.df_short_s > DF_STALL_S)
                    df_stalled(c);
            }
        } else if (net) {
            bool silent = true;
            for (int j = 0; j < CL_FRAME; ++j) {
                c.frame[j] = c.pend[j] * CL_SCALE;
                silent &= c.pend[j] == 0.0f;
            }
            // A muted input can send zeros indefinitely. Keep the frame clock and wake on
            // any nonzero sample so quiet speech never has to cross another gate.
            if (silent && c.rn_silent == CL_RN_SILENT_FRAMES) {
                memset(c.y, 0, sizeof c.y);
            } else {
                c.rn_silent = silent ? c.rn_silent + 1 : 0;
                rn(c.rn, c.frame, c.frame);
                for (int j = 0; j < CL_FRAME; ++j) {
                    float o = c.frame[j] * (float)(1.0 / CL_SCALE);
                    if (mix != 0.0f)   // Light: some of the mic as it was, lined up with the output
                        o += c.dry[j] * mix;
                    c.y[j] = o;
                }
                memmove(c.dry, c.dry + CL_FRAME, sizeof(float) * (CL_DELAY - CL_FRAME));
                memcpy(c.dry + CL_DELAY - CL_FRAME, c.pend, sizeof(float) * CL_FRAME);
            }
        } else {
            memcpy(c.y, c.pend, sizeof(float) * CL_FRAME);
        }
        clean_send(c, cf, c.y);
    }
    // n out: what's ready, silence in front of it if the fifo is short
    int have = c.fn < n ? c.fn : n, lead = n - have;
    memset(x, 0, sizeof(float) * (size_t)lead);
    memcpy(x + lead, c.fifo, sizeof(float) * (size_t)have);
    memmove(c.fifo, c.fifo + have, sizeof(float) * (size_t)(c.fn - have));
    c.fn -= have;
    float pk = 0.0f;
    for (int i = 0; i < n; ++i)
        pk = fabsf(x[i]) > pk ? fabsf(x[i]) : pk;
    if (n)
        c.level.store(pk, std::memory_order_relaxed);
}

Clean g_clean;   // the pump's

CleanCfg clean_cfg() {
    Pump &P = g_pump;
    return {P.c_strength.load(std::memory_order_relaxed), P.c_volume.load(std::memory_order_relaxed),
            P.c_sense.load(std::memory_order_relaxed), P.c_agc.load(std::memory_order_relaxed)};
}

// The stream output's lane gets the voice as sent, while Python isn't handed the blocks
void to_obs(int n) {
    Pump &P = g_pump;
    int k = P.f_obs.load(std::memory_order_acquire);
    if (k < 0 || !lane_ok(k) || !P.f_quiet.load(std::memory_order_acquire))
        return;
    Lane *O = lane_if(k);
    if (O && O->mode.load(std::memory_order_acquire))
        ring_push(O->rings[RING_MIC], P.voice, n);
}

// Send the blocks whose voice is ready, or can't wait any longer (`flush`: all of them).
void emit_ready(bool flush) {
    Pump &P = g_pump;
    while (P.pn > 0) {
        Block &b = P.pend[P.pstart];
        int n = b.n, src;
        bool ins = P.f_insert.load(std::memory_order_relaxed) != 0;
        void *vc = P.f_voice.load(std::memory_order_acquire);
        const int cl = P.f_clean.load(std::memory_order_acquire);
        if (!cl) {
            if (g_clean.df_gen) {
                g_deep.active.store(0, std::memory_order_release);
                df_wake();
                g_clean.df_gen = 0;
                g_clean.df_ready = 0;
            }
            g_clean.fresh = 1;   // (on again: from scratch, as a new Cleaner)
        }
        if (vc || cl) {   // Clean mic and / or the voice changer run here: nothing to wait for
            src = SRC_NATIVE;
            P.native_blocks.fetch_add(1, std::memory_order_relaxed);
        } else if (!ins) {
            src = SRC_CLEAN;
            P.st[ST_CLEAN].fetch_add(1, std::memory_order_relaxed);
        } else {
            // (nobody writes it while it's read: the next block with this slot is QCAP later,
            // and none that far is made before this one went out: ob_mp_insert)
            Result &r = P.res[b.seq & (QCAP - 1)];
            if (r.seq.load(std::memory_order_acquire) == b.seq && r.n == n) {
                memcpy(P.voice, r.y, sizeof(float) * (size_t)n * CH);
                src = SRC_INSERT;
                P.st[ST_INSERTED].fetch_add(1, std::memory_order_relaxed);
            } else {
                if (!flush && !urgent(b))
                    break;
                // late: never the real voice in place of a changed one
                src = P.f_changed.load(std::memory_order_relaxed) ? SRC_SILENT : SRC_CLEAN;
                P.st[ST_LATE].fetch_add(1, std::memory_order_relaxed);
            }
        }
        int dead = mic_channels(b.x, n);   // (every block: its averages go on)
        if (src == SRC_CLEAN || src == SRC_NATIVE) {
            memcpy(P.voice, b.x, sizeof(float) * (size_t)n * CH);
            if (dead == 0 || dead == 1)
                for (int i = 0; i < n; ++i)
                    P.voice[i * CH + dead] = P.voice[i * CH + 1 - dead];
        }
        if (src == SRC_NATIVE) {   // VoiceChain.process: the two channels' mean, cleaned, changed
            for (int i = 0; i < n; ++i)
                P.vmono[i] = (P.voice[i * CH] + P.voice[i * CH + 1]) * 0.5f;
            if (cl)
                clean_run(g_clean, clean_cfg(), P.vmono, n);
            if (vc)
                ob_vc_run(vc, P.vmono, n);
            for (int i = 0; i < n; ++i) {
                float v = finite_f(P.vmono[i]) ? clampf(P.vmono[i], -4.0f, 4.0f) : 0.0f;
                P.voice[i * CH] = P.voice[i * CH + 1] = v;
            }
        } else if (src == SRC_SILENT) {
            memset(P.voice, 0, sizeof(float) * (size_t)n * CH);
        }
        // Keep my voice at one volume: after the voice changer, on what's sent. Python's
        // insert has it in already (and while one is wanted, a late block stays as it is)
        if ((src == SRC_NATIVE || (src == SRC_CLEAN && !ins))
            && P.f_level.load(std::memory_order_acquire)) {
            double tune[9];   // (Python's thread may set them meanwhile: ob_mp_level)
            for (int k = 0; k < 9; ++k)
                __atomic_load(&P.tune[k], &tune[k], __ATOMIC_RELAXED);
            if (ob_leveler(P.voice, P.lvy, n, CH, RATE, P.lv, tune) > 0)
                memcpy(P.voice, P.lvy, sizeof(float) * (size_t)n * CH);
        }
        if (P.last_src >= 0 && src != P.last_src)
            declick(P.voice, n);
        hear(b, n, dead);
        to_obs(n);
        P.last_src = src;
        P.last_v[0] = P.voice[(n - 1) * CH];
        P.last_v[1] = P.voice[(n - 1) * CH + 1];
        emit(b);
        P.pstart = (P.pstart + 1) % PENDING;
        P.pn--;
    }
}

#if defined(_WIN32)
struct Napper {
    HANDLE t = CreateWaitableTimerExW(nullptr, nullptr, 0x2 /* HIGH_RESOLUTION */, TIMER_ALL_ACCESS);
    // no high-resolution timer: a 1 ms system tick while the pump runs, so Sleep(1) is ~1 ms
    bool coarse = !t && timeBeginPeriod(1) == TIMERR_NOERROR;
    ~Napper() {
        if (t)
            CloseHandle(t);
        if (coarse)
            timeEndPeriod(1);
    }
    void nap(int us) {
        if (t) {
            LARGE_INTEGER due;
            due.QuadPart = -10LL * us;
            if (SetWaitableTimer(t, &due, 0, nullptr, nullptr, FALSE)) {
                WaitForSingleObject(t, 100);
                return;
            }
        }
        // no high-resolution timer: one scheduler tick (1 ms with the period raised above,
        // else up to ~15.6 ms) whatever was asked, so a longer idle nap never makes it later
        // than it already was here
        Sleep(1);
    }
};
#else
struct Napper {
    void nap(int us) {
        timespec d{0, (long)us * 1000};
        nanosleep(&d, nullptr);
    }
};
#endif

// The clean mic stopped coming (DirectMicStream._pump, `if self.mic_live`): what was taken
// goes out, the sync pair is cleared, and the pump keeps time from here.
void stopped() {
    Pump &P = g_pump;
    emit_ready(true);
    P.live_rate.store(0, std::memory_order_release);
    u32 s = ld32(H_SYNC_SEQ) | 1u;   // (RingWriter.clear_sync)
    st32(H_SYNC_SEQ, s);
    st64(H_SYNC_WP, 0);
    st64(H_SYNC_MIC, 0);
    st32(H_SYNC_SEQ, (s + 1) & 0xFFFFFFFEu);
    P.c_start = now_s();
    P.c_made = 0;
}

// The pump's naps: 1 ms while there's work coming; idle (no clean mic, nothing waiting for an
// insert) until the next block of its own clock is due, at most IDLE_READ_US while the effect
// reads (a mic that comes back is seen that much later) and IDLE_US while nobody does
constexpr int NAP_US = 1000, IDLE_READ_US = 5000, IDLE_US = 10000;

// No clean mic: the pump's own clock, as DirectMicStream keeps it. While the effect reads
// the ring, a whole block ahead as soon as one is started; with nobody reading, whole
// blocks as they come due. A stall (sleep, a hang) isn't caught up. Returns how long it may
// nap (us) before the next block is due.
int clock() {
    Pump &P = g_pump;
    const double t0 = now_s();
    i64 due = (i64)((t0 - P.c_start) * RATE);
    if (due - P.c_made > RATE / 5)
        P.c_made = due - BLOCK;
    i64 need = due - P.c_made;
    i64 now = tick_ms();
    const bool alive = readers_pos() >= 0 || fresh(now - ld64(H_MIC_TICK), ALIVE_MS);   // (effect_alive)
    if (need > 0)
        need += alive ? (BLOCK - need % BLOCK) % BLOCK : -(need % BLOCK);
    Block &b = P.cblk;
    while (need > 0) {
        int k = need < BLOCK ? (int)need : BLOCK;
        b.n = k;
        b.seq = P.next_seq();
        b.mic_end = P.mic_pos;
        b.t = t0;
        b.live = 0;
        to_python(b);   // (only to keep the voices' places: no clean mic in it)
        emit(b);
        P.last_src = SRC_SILENT;   // (the voice comes back from silence)
        P.last_v[0] = P.last_v[1] = 0.0f;
        P.c_made += k;
        need -= k;
    }
    // the next block is due once the clock passes what's made (read ahead) or a whole block
    // past it (nobody reading)
    const double next = P.c_start + (double)(P.c_made + (alive ? 1 : BLOCK)) / RATE;
    const double us = ceil((next - now_s()) * 1e6);
    const int most = alive ? IDLE_READ_US : IDLE_US;
    return us <= NAP_US ? NAP_US : (us >= most ? most : (int)us);
}

void loop() {
    Pump &P = g_pump;
    Napper n;
    while (P.run.load(std::memory_order_acquire)) {
        P.wakes.fetch_add(1, std::memory_order_relaxed);
        int us = NAP_US;
        if (take_mic()) {
            P.live_wakes.fetch_add(1, std::memory_order_relaxed);
            emit_ready(false);
        } else {
            if (P.live_rate.load(std::memory_order_relaxed))
                stopped();
            int idle = clock();
            if (P.pn == 0)   // (nothing waiting for an insert: stopped() sent it all)
                us = idle;
        }
        st64(H_BOARD_TICK, tick_ms());   // (micring.RingWriter.heartbeat)
        n.nap(us);
    }
    emit_ready(true);   // what was taken goes out: the clean mic stays in step
    P.pos_pub.store(P.mic_pos, std::memory_order_release);
    P.state.store(OFF, std::memory_order_release);
    ring_bell();
}

#if defined(_WIN32)
// The pump paces what is sent: scheduled as pro audio (MMCSS) where avrt.dll is there, else
// at the highest ordinary priority. Loaded at run time, as miniaudio loads it.
struct ProAudio {
    typedef HANDLE(WINAPI *SetFn)(LPCWSTR, LPDWORD);
    typedef BOOL(WINAPI *RevertFn)(HANDLE);
    HMODULE avrt = LoadLibraryW(L"avrt.dll");
    HANDLE task = nullptr;
    ProAudio() {
        DWORD idx = 0;
        SetFn set = avrt ? (SetFn)(void (*)())GetProcAddress(avrt, "AvSetMmThreadCharacteristicsW")
                         : nullptr;
        task = set ? set(L"Pro Audio", &idx) : nullptr;
        if (!task)
            SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
    }
    ~ProAudio() {
        RevertFn revert = avrt && task
            ? (RevertFn)(void (*)())GetProcAddress(avrt, "AvRevertMmThreadCharacteristics")
            : nullptr;
        if (revert)
            revert(task);
        if (avrt)
            FreeLibrary(avrt);
    }
};

DWORD WINAPI thread_main(LPVOID) {
    Denormals den;   // (its own work between mixes: the resampler, the hand-over)
    ProAudio sched;
    loop();
    return 0;
}
#else
void *thread_main(void *) {
    Denormals den;
    loop();
    return nullptr;
}
#endif

void join() {
    Pump &P = g_pump;
#if defined(_WIN32)
    if (P.th) {
        WaitForSingleObject(P.th, INFINITE);
        CloseHandle(P.th);
        P.th = nullptr;
    }
#else
    if (P.th_ok) {
        pthread_join(P.th, nullptr);
        P.th_ok = 0;
    }
#endif
}

}  // namespace mp

// Stop the pump if it runs on `lane` (-1: whichever): it lets go of the ring file and the lane.
void pump_off(int lane) {
    mp::Pump &P = mp::g_pump;
    if (lane >= 0 && P.lane != lane)
        return;
    P.run.store(0, std::memory_order_release);
    mp::join();
    mp::g_deep.active.store(0, std::memory_order_release);
    mp::df_wake();
    mp::g_clean.fresh = 1;
    if (P.base) {
        if (Lane *L = lane_if(P.lane))
            L->want_active.store(0, std::memory_order_relaxed);
        P.base = nullptr;
    }
    P.state.store(mp::OFF, std::memory_order_release);
}

}  // namespace

OB_API int ob_eng_abi() { return ABI; }
OB_API int ob_eng_params_size() { return (int)sizeof(Params); }
OB_API int ob_eng_lanes() { return LANES; }
OB_API int ob_eng_max_aux() { return MAX_AUX; }

// Open lane `lane`'s playback stream: `name` a device's name (UTF-8; NULL or "" = the
// default), `null_backend` 1 = no real device (a timer pulls the mix: tests), `period_ms`
// the block. 0 = playing; < 0 = not (-1 a bad lane, -2 no such device, -3 it wouldn't
// open). Opening again closes first.
// One way of opening a lane's device (ob_eng_open tries them in this order till one works)
struct OpenWay {
    int backend;          // 0: miniaudio's own order, else the one backend (ma_backend + 1)
    int share;            // ma_share_mode
    int period_ms;        // 0: as asked
    int conservative;     // a performance profile that asks for less
    int any_device;       // the default device in place of the named one
};
const OpenWay OPEN_WAYS[] = {
    {0, ma_share_mode_shared, 0, 0, 0},                        // as asked
    {0, ma_share_mode_shared, 40, 1, 0},                       // a bigger buffer
#if defined(_WIN32)
    {1 + ma_backend_dsound, ma_share_mode_shared, 40, 1, 0},   // DirectSound
    {1 + ma_backend_winmm, ma_share_mode_shared, 40, 1, 0},    // WinMM (old Windows audio)
#else
    {1 + ma_backend_alsa, ma_share_mode_shared, 40, 1, 0},     // ALSA (under PulseAudio)
#endif
    {0, ma_share_mode_exclusive, 0, 0, 0},                     // exclusive mode
    {0, ma_share_mode_shared, 0, 0, 1},                        // the default device
};
constexpr int SETTLE_MS = 300;   // how long another backend's stream must keep running to count
constexpr int OPEN_N = (int)(sizeof(OPEN_WAYS) / sizeof(OPEN_WAYS[0]));
std::atomic<u32> g_open_fail{0};   // (tests) the ways that fail on purpose, one bit each
constexpr int NULL_REFUSES = 2;   // (open_way's null_backend) the null device, refused by miniaudio
constexpr u32 FAIL_ONCE = 1u << 31;   // ...and "as asked" only the first time

void nap_ms(int ms) {
#if defined(_WIN32)
    Sleep((DWORD)ms);
#else
    timespec d{0, ms * 1000000L};
    nanosleep(&d, nullptr);
#endif
}

// (open_way) miniaudio's own answer, kept for ob_eng_open_err, and Windows' number behind it
// (ob_eng_open_hr); true when it failed
bool open_failed(Lane *L, ma_result r) {
    const int hr = ob_ma_hresult();   // (always read: an older call's is forgotten)
    L->open_err.store((int)r, std::memory_order_relaxed);
    L->open_hr.store(r != MA_SUCCESS ? hr : 0, std::memory_order_relaxed);
    return r != MA_SUCCESS;
}

#if defined(_WIN32)
// "{76e2...}" as the 16 bytes of a GUID; false when it isn't one
bool guid_of(const char *s, unsigned char out[16]) {
    // (its first three numbers are stored low byte first)
    static const int at[16] = {3, 2, 1, 0, 5, 4, 7, 6, 8, 9, 10, 11, 12, 13, 14, 15};
    if (*s++ != '{')
        return false;
    int n = 0;
    for (; n < 32 && *s; ++s) {
        int v = *s >= '0' && *s <= '9' ? *s - '0' : (*s | 32) >= 'a' && (*s | 32) <= 'f'
                    ? (*s | 32) - 'a' + 10 : -1;
        if (v < 0) {
            if (*s != '-')
                return false;
            continue;
        }
        unsigned char &b = out[at[n / 2]];
        b = (unsigned char)(n % 2 ? b | v : v << 4);
        ++n;
    }
    return n == 32 && *s == '}';
}

// `id` is the Windows endpoint `guid`: WASAPI's id ends in it ("{0.0.0.00000000}.{76e2...}"),
// DirectSound's is it. (WinMM only numbers its devices: never.)
bool is_endpoint(ma_backend backend, const ma_device_id &id, const unsigned char guid[16]) {
    if (backend == ma_backend_dsound)
        return memcmp(id.dsound, guid, 16) == 0;
    if (backend != ma_backend_wasapi)
        return false;
    char tail[40] = {0};
    size_t n = wcsnlen(id.wasapi, sizeof(id.wasapi) / sizeof(id.wasapi[0]));
    if (n < 38)
        return false;
    for (int i = 0; i < 38; ++i)
        tail[i] = (char)id.wasapi[n - 38 + i];
    unsigned char got[16];
    return guid_of(tail, got) && memcmp(got, guid, 16) == 0;
}
#endif

// the lane's device opened one way: 0, -2 the named device isn't there, -3 it failed, -4 more
// than one device has that name (which one is meant can't be told). `endpoint`, `only`: see
// ob_eng_open
int open_way(Lane *L, const OpenWay &w, const char *name, const char *endpoint, int only,
             int null_backend, int period_ms) {
    ma_backend nul[] = {ma_backend_null};
    ma_backend one[] = {(ma_backend)(w.backend - 1)};
    const ma_backend *be = null_backend ? nul : (w.backend ? one : nullptr);
    if (open_failed(L, ma_context_init(be, be ? 1 : 0, nullptr, &L->ctx)))
        return -3;
    com_settle(&L->ctx);
    ma_device_config cfg = ma_device_config_init(ma_device_type_playback);
    if (null_backend == NULL_REFUSES)
        cfg.deviceType = ma_device_type_loopback;   // (the null backend has none)
    ma_device_id id;
    if (name && *name && !null_backend && !w.any_device) {
        ma_device_info *outs = nullptr;
        ma_uint32 n_out = 0;
        if (open_failed(L, ma_context_get_devices(&L->ctx, &outs, &n_out, nullptr, nullptr))) {
            ma_context_uninit(&L->ctx);
            return -3;
        }
        int found = -1, hits = 0;
#if defined(_WIN32)
        unsigned char guid[16];
        if (endpoint && guid_of(endpoint, guid)) {
            for (ma_uint32 i = 0; i < n_out && !hits; ++i)
                if (is_endpoint(L->ctx.backend, outs[i].id, guid)) {
                    found = (int)i;
                    hits = 1;
                }
            if (!hits && only) {   // (its name is another device's too: not that one)
                ma_context_uninit(&L->ctx);
                return -2;
            }
        }
#else
        (void)endpoint;
        (void)only;
#endif
        const bool by_id = hits > 0;
        for (ma_uint32 i = 0; i < n_out && !by_id; ++i)
            if (same_name(outs[i].name, name)) {
                if (found < 0)
                    found = (int)i;
                ++hits;
            }
        // else a name one list cut short (some hosts stop at 31 or 63 characters)
        size_t len = strlen(name);
        for (ma_uint32 i = 0; i < n_out && hits == 0 && len >= 24; ++i) {
            size_t m = strlen(outs[i].name);
            if (m >= 24 && (m < len ? strncmp(outs[i].name, name, m) == 0
                                    : strncmp(outs[i].name, name, len) == 0)) {
                if (found < 0)
                    found = (int)i;
                ++hits;
            }
        }
        // (no prefix pass when an exact one matched: that one wins)
        if (hits > 1) {   // two devices answer to this name: say so rather than guess
            ma_context_uninit(&L->ctx);
            return -4;
        }
        if (found < 0) {
            ma_context_uninit(&L->ctx);
            return -2;
        }
        id = outs[found].id;
        cfg.playback.pDeviceID = &id;
    }
    cfg.playback.format = ma_format_f32;
    cfg.playback.channels = CH;
    cfg.playback.shareMode = (ma_share_mode)w.share;
    cfg.sampleRate = RATE;
    int ms = period_ms > 0 && period_ms <= 200 ? period_ms : 10;
    cfg.periodSizeInMilliseconds = (ma_uint32)(w.period_ms > ms ? w.period_ms : ms);
    cfg.performanceProfile = w.conservative ? ma_performance_profile_conservative
                                            : ma_performance_profile_low_latency;
    cfg.wasapi.usage = ma_wasapi_usage_pro_audio;   // (miniaudio registers its thread with MMCSS)
    cfg.dataCallback = on_data;
    cfg.notificationCallback = on_note;
    cfg.pUserData = L;
    cfg.noClip = MA_TRUE;   // (the chain holds it inside full scale itself)
    if (open_failed(L, ma_device_init(&L->ctx, &cfg, &L->dev))) {
        ma_context_uninit(&L->ctx);
        return -3;
    }
    L->open = 1;
    L->mode.store(1, std::memory_order_release);
    L->rate.store((int)L->dev.playback.internalSampleRate, std::memory_order_relaxed);
    L->running.store(1, std::memory_order_release);   // (first: a stop right after isn't lost)
    if (open_failed(L, ma_device_start(&L->dev))) {
        close_lane(L);
        return -3;
    }
    // DirectSound and WinMM say they opened a device another app has to itself, then stop
    // within a tenth of a second: that's not playing
    if (w.backend && !null_backend)
        for (int waited = 0; waited < SETTLE_MS; waited += 10) {
            nap_ms(10);
            if (!L->running.load(std::memory_order_acquire)) {
                close_lane(L);
                L->open_err.store((int)MA_BUSY, std::memory_order_relaxed);
                L->open_hr.store(0, std::memory_order_relaxed);
                return -3;
            }
        }
    return 0;
}

// Play the lane on the device `name` (empty: the default one). When it won't open as asked,
// the engine tries again itself: a bigger buffer, other backends, exclusive mode, then the
// default device (ob_eng_open_way says which one it took). A device that isn't there isn't
// stood in for (the app says so instead). `alone_ok` 0: never exclusive mode, another output
// of ours may be on that device. 0 = playing; -2 = no such device; -3 = it didn't
// open any way; -4 = more than one device has that name.
// `endpoint` (Windows, else NULL): the device's endpoint GUID ("{76e2...}"), as two can share
// a name. Not there (Windows gave the device a new one as it came back): the name finds it,
// unless `only` (that name is known to be another device's too).
OB_API int ob_eng_open(int lane, const char *name, const char *endpoint, int only,
                       int null_backend, int period_ms, int alone_ok) {
    if (!lane_ok(lane))
        return -1;
    Lane *L = lane_get(lane);
    if (!L)
        return -3;
    open_rings(L);
    int r = -3;
    int err = 0;   // miniaudio's answer to the first way that failed: the one that says why
    int hr = 0;    // ...and Windows' own number for it
    bool there = false;   // the named device was found (it won't open): the default may stand in
    for (int k = 0; k < OPEN_N; ++k) {
        close_lane(L);
        L->open_way.store(-1, std::memory_order_relaxed);
        // the default device in place of a named one: only for your headphones, never for
        // what others hear, the stream output or a copy (nativeengine.open says the same)
        if (OPEN_WAYS[k].any_device && (!(name && *name) || !there || lane != LANE_HEAR))
            break;   // (asked for the default: tried already; a device not there: refused)
        u32 fail = g_open_fail.load(std::memory_order_relaxed);
        if (OPEN_WAYS[k].share == ma_share_mode_exclusive) {
            // it stops everything else on the device, and keeps it off for as long as we play
            if (!alone_ok)
                continue;
            // held for a moment only (the ways above take a while)? Then share it after all
            if ((!(fail & 1) || (fail & FAIL_ONCE)) &&
                open_way(L, OPEN_WAYS[0], name, endpoint, only, null_backend, period_ms) == 0) {
                L->open_err.store(err, std::memory_order_relaxed);
                L->open_hr.store(hr, std::memory_order_relaxed);
                L->open_way.store(0, std::memory_order_relaxed);
                return 0;
            }
        }
#if defined(_WIN32)
        // another app has it to itself: WinMM can't open it either, and Windows' own waveOutOpen
        // leaves a handle behind each time it's refused
        if (OPEN_WAYS[k].backend == 1 + ma_backend_winmm && name && *name &&
            err == (int)MA_BUSY)
            continue;
#endif
        bool refuse = (fail >> k) & 1;
        int got = refuse && !null_backend
                      ? -3 : open_way(L, OPEN_WAYS[k], name, endpoint, only,
                                      refuse ? NULL_REFUSES : null_backend, period_ms);
        if (got == -3 && !err) {
            err = L->open_err.load(std::memory_order_relaxed);
            hr = L->open_hr.load(std::memory_order_relaxed);
        }
        L->open_err.store(err, std::memory_order_relaxed);
        L->open_hr.store(hr, std::memory_order_relaxed);
        if (got == 0) {
            L->open_way.store(k, std::memory_order_relaxed);
            return 0;
        }
        // no other way can tell them apart either. (WinMM alone can't, as it has no endpoint
        // ids: then what the ways before it said stands)
        if (got == -4 && k == 0)
            return -4;
        if (got == -3)
            there = true;
        if (k == 0 || got == -3)
            r = got;
    }
    return r;
}

// The way the lane's device opened (0 as asked, 1 a bigger buffer, then ob_eng_open_ways'
// names in order), -1 not open.
OB_API int ob_eng_open_way(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->open_way.load(std::memory_order_relaxed) : -1;
}

// Why the lane's last ob_eng_open didn't open as asked: miniaudio's ma_result (-19 busy, -6
// not allowed, -200 the format, ...), 0 when it did or the device simply isn't there.
OB_API int ob_eng_open_err(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->open_err.load(std::memory_order_relaxed) : 0;
}

// Windows' own number (HRESULT) behind ob_eng_open_err's answer, 0 when there's none: one
// ma_result stands for many of them.
OB_API int ob_eng_open_hr(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->open_hr.load(std::memory_order_relaxed) : 0;
}

// The ways ob_eng_open tries, in order, as a "|"-separated list of names into `out`.
OB_API int ob_eng_open_ways(char *out, int size) {
    static const char *names =
#if defined(_WIN32)
        "as asked|a bigger buffer|DirectSound|WinMM|exclusive mode|the default device";
#else
        "as asked|a bigger buffer|ALSA|exclusive mode|the default device";
#endif
    int n = (int)strlen(names);
    if (!out || size <= n)
        return -1;
    memcpy(out, names, (size_t)n + 1);
    return n;
}

// (tests) Look up the default output as opening it does, without opening it: what that leaves
// of the calling thread's COM is the test's to see. 1: through WASAPI (Windows' own way),
// 0: another backend, -1: none.
OB_API int ob_eng_com_look(void) {
    ma_context ctx;
    if (ma_context_init(nullptr, 0, nullptr, &ctx) != MA_SUCCESS)
        return -1;
    com_settle(&ctx);
    ma_device_info info;
    (void)ma_context_get_device_info(&ctx, ma_device_type_playback, nullptr, &info);
    int wasapi = ctx.backend == ma_backend_wasapi;
    ma_context_uninit(&ctx);
    return wasapi;
}

// (tests) Make the ways in `mask` (bit k: way k) fail on purpose.
OB_API void ob_eng_open_fail(u32 mask) { g_open_fail.store(mask, std::memory_order_relaxed); }

// Close the lane's stream (waits for its thread), then let go of its voices and start its
// chain and rings over.
OB_API void ob_eng_close(int lane) {
    if (!lane_ok(lane))
        return;
    if (Lane *L = lane_if(lane))
        close_lane(L);
    else
        g_epoch[lane].fetch_add(1, std::memory_order_acq_rel);   // (never made: closed already)
}

// The lane with no device: its blocks come from ob_eng_render on the caller's thread.
OB_API int ob_eng_pull(int lane) {
    if (!lane_ok(lane))
        return -1;
    Lane *L = lane_get(lane);
    if (!L)
        return -1;
    close_lane(L);
    open_rings(L);
    L->mode.store(2, std::memory_order_release);
    return 0;
}

OB_API int ob_eng_running(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->running.load(std::memory_order_acquire) : 0;
}
// Seconds since the lane's last callback started (the stall watch's), -1: none yet or no lane
OB_API double ob_eng_since(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    const i64 t = L ? L->last_at.load(std::memory_order_relaxed) : 0;
    return t ? (clock_ns() - t) * 1e-9 : -1.0;
}
OB_API int ob_eng_epoch(int lane) {
    return lane_ok(lane) ? g_epoch[lane].load(std::memory_order_acquire) : 0;
}
OB_API int ob_eng_device_rate(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->rate.load(std::memory_order_relaxed) : 0;
}

// Register a sound: `frames` frames of interleaved stereo at 48 kHz, float32 (i16 = 0) or
// int16 (i16 = 1). Not copied: the caller keeps it alive until ob_eng_state says RELEASED.
// Returns its id (>= 0), or -1 (a bad call, or no room).
OB_API int ob_eng_load(const void *data, i64 frames, int i16) {
    if (!data || frames <= 0 || frames > ((i64)1 << 40) || (i16 != 0 && i16 != 1))
        return -1;
    for (int k = 0; k < MAX_SOUNDS; ++k) {
        Sound &snd = g_sounds[k];
        if (snd.state.load(std::memory_order_acquire) != FREE)
            continue;
        snd.data = data;
        snd.n = frames;
        snd.i16 = i16;
        snd.pages = nullptr;
        snd.npages = 0;
        snd.off = 0;
        snd.whole = 0;
        snd.users.store(0, std::memory_order_relaxed);
        snd.unloads.store(0, std::memory_order_relaxed);
        snd.state.store(READY, std::memory_order_release);
        return k;
    }
    return -1;
}

// Register a paged sound: frames off..off+frames of a stream `whole` frames long, its seconds
// given with ob_eng_page as they're decoded (none yet: silence). Its id, or -1.
OB_API int ob_eng_load_paged(i64 frames, i64 off, i64 whole) {
    if (frames <= 0 || off < 0 || whole <= 0 || whole > ((i64)1 << 40) || off + frames > whole)
        return -1;
    i64 np = (whole + PAGE - 1) / PAGE;
    for (int k = 0; k < MAX_SOUNDS; ++k) {
        Sound &snd = g_sounds[k];
        if (snd.state.load(std::memory_order_acquire) != FREE)
            continue;
        PagePtr *pages = new (std::nothrow) PagePtr[(size_t)np];
        if (!pages)
            return -1;
        for (i64 i = 0; i < np; ++i)
            pages[i].store(nullptr, std::memory_order_relaxed);
        snd.data = nullptr;
        snd.n = frames;
        snd.i16 = 0;
        snd.pages = pages;
        snd.npages = (int)np;
        snd.off = off;
        snd.whole = whole;
        snd.users.store(0, std::memory_order_relaxed);
        snd.unloads.store(0, std::memory_order_relaxed);
        snd.state.store(READY, std::memory_order_release);
        return k;
    }
    return -1;
}

// Second k of a paged sound's stream: `piece` (float32 stereo, at least as many frames as
// that second has; kept alive by the caller), or nullptr: taken back. The caller frees what
// it took back only once ob_eng_mixing says no lane can still be reading it. 1 = done.
OB_API int ob_eng_page(int sound, i64 k, const float *piece, i64 frames) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return 0;
    Sound &snd = g_sounds[sound];
    if (snd.state.load(std::memory_order_acquire) != READY || !snd.pages || k < 0 ||
            k >= snd.npages)
        return 0;
    i64 need = snd.whole - k * PAGE < PAGE ? snd.whole - k * PAGE : PAGE;
    if (piece && frames < need)
        return 0;
    snd.pages[k].store(piece, std::memory_order_seq_cst);
    return 1;
}

// Each lane's mixing count (Lane::mixing) into out[LANES].
OB_API void ob_eng_mixing(uint64_t *out) {
    if (!out)
        return;
    for (int k = 0; k < LANES; ++k)
        out[k] = lane_if(k) ? lane_if(k)->mixing.load(std::memory_order_seq_cst) : 0;
}

// Samples read from paged sounds' seconds that weren't in yet (played as silence).
OB_API i64 ob_eng_page_misses() { return g_page_miss.load(std::memory_order_relaxed); }

// Let go of a sound, on every lane, after every play of it queued so far. 1 = asked (the
// state turns RELEASED once each open lane has let go of it).
OB_API int ob_eng_unload(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return 0;
    Sound &snd = g_sounds[sound];
    if (snd.state.load(std::memory_order_acquire) != READY ||
        snd.unloads.load(std::memory_order_acquire) != 0)
        return 0;   // (gone, or already being let go of)
    // every open lane must take it (one that couldn't would keep playing it after it's
    // let go of): with a queue full, nothing is asked and the caller tries again later.
    // (This thread is the queues' only writer: room found here is still there below.)
    for (int k = 0; k < LANES; ++k) {
        Lane *L = lane_if(k);
        if (L && L->mode.load(std::memory_order_acquire) != 0 &&
            L->head.load(std::memory_order_relaxed) - L->tail.load(std::memory_order_acquire) >=
                (u32)QUEUE)
            return 0;
    }
    Cmd m{};
    m.op = UNLOAD;
    m.sound = sound;
    // one more than the lanes asked, given back below: no lane can finish it meanwhile
    snd.unloads.store(1, std::memory_order_release);
    for (int k = 0; k < LANES; ++k) {
        Lane *L = lane_if(k);
        if (!L || L->mode.load(std::memory_order_acquire) == 0)
            continue;   // closed: none of its voices plays it (reset let them go)
        snd.unloads.fetch_add(1, std::memory_order_acq_rel);
        push(L, m);
    }
    release_sound(sound);
    return 1;
}

// A sound's state (FREE 0, READY 1, RELEASED 2), and FREE again once Python forgets it.
OB_API int ob_eng_state(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return -1;
    return g_sounds[sound].state.load(std::memory_order_acquire);
}

OB_API int ob_eng_users(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return -1;
    return g_sounds[sound].users.load(std::memory_order_relaxed);
}

// The audio threads let go of it: its slot can take another sound. 1 = done.
OB_API int ob_eng_forget(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return 0;
    Sound &snd = g_sounds[sound];
    int rel = RELEASED;
    PagePtr *pages = snd.pages;   // (no voice has it now: RELEASED)
    if (snd.state.load(std::memory_order_acquire) != RELEASED)
        return 0;
    snd.pages = nullptr;
    snd.npages = 0;
    if (!snd.state.compare_exchange_strong(rel, FREE, std::memory_order_acq_rel)) {
        snd.pages = pages;
        return 0;
    }
    delete[] pages;
    return 1;
}

// Play `sound` on `lane` as voice `handle` (non-zero, the caller's own count). `flags`:
// 1 loop, 2 a preview (the mic gate ignores it), 4 start paused. 1 = queued.
OB_API int ob_eng_play(int lane, u32 handle, int sound, float gain, int flags, i64 start,
                       float fade_in, float fade_out, double speed) {
    if (!lane_ok(lane) || !handle || sound < 0 || sound >= MAX_SOUNDS || !finite_f(gain) ||
        !finite_f(fade_in) || !finite_f(fade_out) || !finite_d(speed) || speed < 0.25 ||
        speed > 4.0 || start < 0)
        return 0;
    Cmd m{};
    m.op = PLAY;
    m.handle = handle;
    m.sound = sound;
    m.flag = flags & (F_LOOP | F_PREVIEW | F_PAUSED | F_FIXED | F_STAGED | F_LINE);
    m.frame = start;
    m.a = clampf(gain, 0.0f, MAX_GAIN);
    m.b = clampf(fade_in, 0.0f, 60.0f);
    m.c = clampf(fade_out, 0.0f, 60.0f);
    m.speed = speed;
    return push_to(lane, m);
}

// Voice `handle`'s volume line on `lane` (volumeline.points placed over the sound: `n` rows of
// seconds from its start, level, bend; n 0: none, its plain fades again). Sent before its PLAY
// (with F_LINE), or while it plays (Edit sound's line dragged). 1 = taken.
OB_API int ob_eng_line(int lane, u32 handle, const double *pts, int n) {
    if (!lane_ok(lane) || !handle || n < 0 || n == 1 || n > MAX_LINE || (n && !pts))
        return 0;
    Lane *L = lane_if(lane);
    if (!L)
        return 1;   // (never made: closed, no voice to have it)
    u32 h = L->lhead.load(std::memory_order_relaxed);
    if (h - L->ltail.load(std::memory_order_acquire) >= (u32)LINE_Q)
        return 0;
    LineMsg &m = L->lq[h % LINE_Q];
    m.handle = handle;
    m.line.n = 0;
    double last = 0.0;
    for (int k = 0; k < n; ++k) {
        double t = pts[3 * k], lv = pts[3 * k + 1], c = pts[3 * k + 2];
        if (!finite_d(t) || !finite_d(lv) || !finite_d(c) || t < last || t > 86400.0)
            return 0;
        last = t;
        m.line.t[k] = t;
        m.line.lv[k] = clamp_d(lv, 0.0, 1.0);
        m.line.c[k] = clamp_d(c, -1.0, 1.0);
    }
    m.line.n = n;
    L->lhead.store(h + 1, std::memory_order_release);
    return 1;
}

// Stop voice `handle` (0: every one) over `fade` seconds (at least 10 ms).
OB_API int ob_eng_stop(int lane, u32 handle, float fade) {
    if (!lane_ok(lane) || !finite_f(fade))
        return 0;
    Cmd m{};
    m.op = STOP;
    m.handle = handle;
    m.a = clampf(fade, 0.0f, 60.0f);
    return push_to(lane, m);
}

OB_API int ob_eng_pause(int lane, u32 handle, int paused) {
    if (!lane_ok(lane))
        return 0;
    Cmd m{};
    m.op = PAUSE;
    m.handle = handle;
    m.flag = paused != 0;
    return push_to(lane, m);
}

// Jump to `frac` (0..1) of the way through.
OB_API int ob_eng_seek(int lane, u32 handle, float frac) {
    if (!lane_ok(lane) || !handle || !finite_f(frac))
        return 0;
    Cmd m{};
    m.op = SEEK;
    m.handle = handle;
    m.a = clampf(frac, 0.0f, 1.0f);
    return push_to(lane, m);
}

OB_API int ob_eng_gain(int lane, u32 handle, float gain) {
    if (!lane_ok(lane) || !handle || !finite_f(gain))
        return 0;
    Cmd m{};
    m.op = GAIN;
    m.handle = handle;
    m.a = clampf(gain, 0.0f, MAX_GAIN);
    return push_to(lane, m);
}

// Source frames per output frame (0.25..4), read with a straight line between frames.
OB_API int ob_eng_speed(int lane, u32 handle, double speed) {
    if (!lane_ok(lane) || !handle || !finite_d(speed) || speed < 0.25 || speed > 4.0)
        return 0;
    Cmd m{};
    m.op = SPEED;
    m.handle = handle;
    m.speed = speed;
    return push_to(lane, m);
}

// Fade voice `handle` out at once, from any thread (a Python audio thread too): no queue,
// no lock. 1 = noted, 0 = every slot busy (the next block frees them).
OB_API int ob_eng_kill(int lane, u32 handle) {
    if (!lane_ok(lane) || !handle)
        return 0;
    Lane *KL = lane_if(lane);
    if (!KL)
        return 1;   // (never made: nothing plays there)
    for (auto &k : KL->kills) {
        u32 free_ = 0;
        if (k.compare_exchange_strong(free_, handle, std::memory_order_acq_rel))
            return 1;
    }
    return 0;
}

// The lane's chain settings (a Params, `size` bytes: the caller's idea of its size must
// match). From one thread at a time (Python's lock). 1 = taken.

void clean_sos(Sos &s) {
    for (int k = 0; k < s.n; ++k)
        for (double &c : s.c[k])
            if (!finite_d(c))
                s.n = 0;
}

// a LiveFx's knobs into their ranges (the Effects knobs' and the volume's), its filters finite
void clean_fx(FxSet &f) {
    static const double lo[K_N] = {-12, -12, 0, 0, 0, 0}, hi[K_N] = {18, 12, 1, 1, 1, 1};
    for (int k = 0; k < K_N; ++k)
        f.k[k] = finite_d(f.k[k]) ? clamp_d(f.k[k], lo[k], hi[k]) : 0.0;
    f.volume = finite_d(f.volume) ? clamp_d(f.volume, 0.0, 4.0) : 1.0;
    clean_sos(f.shelf);
    clean_sos(f.crunch_lp);
}

OB_API int ob_eng_params(int lane, const void *params, int size) {
    if (!lane_ok(lane) || !params || size != (int)sizeof(Params) ||
        ((const Params *)params)->size != (int)sizeof(Params))
        return 0;
    const Params *p = (const Params *)params;
    for (const Sos *s : {&p->eq, &p->lp, &p->bp, &p->cut, &p->ceil, &p->pa, &p->fx.shelf,
                         &p->fx.crunch_lp, &p->fx_echo_lp, &p->fx_rev_hp})
        if (s->n < 0 || s->n > MAX_SEC)
            return 0;
    if (p->aa_n < 0 || p->aa_n > AA_MAX || (p->aa_n && !(p->aa_n & 1)))
        return 0;
    for (const StageSet &e : p->stage) {
        if (e.aa_n < 0 || e.aa_n > AA_MAX || (e.aa_n && !(e.aa_n & 1)) || e.pa.n < 0 ||
            e.pa.n > MAX_SEC)
            return 0;
        for (const FxSet &f : e.fx)
            if (f.shelf.n < 0 || f.shelf.n > MAX_SEC || f.crunch_lp.n < 0 ||
                f.crunch_lp.n > MAX_SEC)
                return 0;
    }
    for (const BusLive &e : p->live)
        if (e.pa.n < 0 || e.pa.n > MAX_SEC || e.fx.shelf.n < 0 || e.fx.shelf.n > MAX_SEC ||
            e.fx.crunch_lp.n < 0 || e.fx.crunch_lp.n > MAX_SEC)
            return 0;
    // a slot for each sound sent with its own stage, made here (never on the audio thread)
    Lane *PLp = lane_get(lane);
    if (!PLp)
        return 0;
    Lane &PL = *PLp;
    int want = 0;
    for (const StageSet &e : p->stage)
        want += e.handle != 0;
    for (int k = PL.nstaged.load(std::memory_order_relaxed); k < want; ++k) {
        void *mem = big_alloc(sizeof(Staged));   // (zeroes, untouched pages cost no RAM)
        if (!mem)
            break;   // (then fewer: the rest play as they are)
        Staged *sg = new (mem) Staged;
        // its pitch buffer only once a stage was ever pitched here (the settings still
        // playing may be: then before the slot is seen; otherwise below, if these are)
        if (PL.stage_pitched)
            pitch_make(sg->pitch);
        PL.staged[k].store(sg, std::memory_order_relaxed);
        PL.nstaged.store(k + 1, std::memory_order_release);
    }
    ParamBox &pb = PL.params;
    Params &dst = pb.slot[pb.back];
    dst = *p;
    // anything not a finite number would stay in the chain's filters for good
    float *fs[] = {&dst.sounds, &dst.radio, &dst.bus, &dst.mic, &dst.send, &dst.out,
                   &dst.loud_ceiling, &dst.bass, &dst.comp, &dst.duck_db};
    for (float *f : fs)
        if (!finite_f(*f))
            *f = 0.0f;
    for (float &f : dst.aux)
        f = finite_f(f) ? clampf(f, 0.0f, MAX_GAIN) : 0.0f;
    dst.sounds = clampf(dst.sounds, 0.0f, MAX_GAIN);
    dst.radio = clampf(dst.radio, 0.0f, MAX_GAIN);
    dst.bus = clampf(dst.bus, 0.0f, 1.0f);
    dst.mic = clampf(dst.mic, 0.0f, MAX_GAIN);
    dst.send = clampf(dst.send, 0.0f, 1.0f);
    dst.out = clampf(dst.out, 0.0f, MAX_GAIN);
    dst.loud_ceiling = clampf(dst.loud_ceiling, 0.05f, 1.0f);
    dst.bass = clampf(dst.bass, 0.0f, 1.0f);
    dst.comp = clampf(dst.comp, 0.0f, 1.0f);
    dst.duck_db = clampf(dst.duck_db, -60.0f, 0.0f);
    dst.speed = finite_d(dst.speed) ? (dst.speed < MIN_SPEED ? MIN_SPEED
                                       : (dst.speed > MAX_SPEED ? MAX_SPEED : dst.speed)) : 1.0;
    dst.pitch_st = finite_d(dst.pitch_st) ? (dst.pitch_st < -MAX_ST ? -MAX_ST
                                       : (dst.pitch_st > MAX_ST ? MAX_ST : dst.pitch_st)) : 0.0;
    for (int k = 0; k < dst.aa_n; ++k)
        if (!finite_f(dst.aa[k]))
            dst.aa_n = 0;
    clean_fx(dst.fx);
    for (StageSet &e : dst.stage) {
        e.speed = finite_d(e.speed) ? clamp_d(e.speed, MIN_SPEED, MAX_SPEED) : 1.0;
        e.pitch_st = finite_d(e.pitch_st) ? clamp_d(e.pitch_st, -MAX_ST, MAX_ST) : 0.0;
        e.gain = finite_d(e.gain) ? clamp_d(e.gain, 0.0, (double)MAX_GAIN) : 1.0;
        e.nfx = e.nfx < 0 ? 0 : (e.nfx > MAX_LIVE ? MAX_LIVE : e.nfx);
        for (int k = 0; k < e.aa_n; ++k)
            if (!finite_f(e.aa[k]))
                e.aa_n = 0;
        clean_sos(e.pa);
        for (FxSet &f : e.fx)
            clean_fx(f);
    }
    dst.take = dst.take != 0;
    dst.tap = dst.tap != 0;
    dst.out_late = dst.out_late != 0;
    dst.sent = finite_f(dst.sent) ? clampf(dst.sent, 0.0f, MAX_GAIN) : 0.0f;
    dst.play_radio = finite_f(dst.play_radio) ? clampf(dst.play_radio, 0.0f, MAX_GAIN) : 0.0f;
    for (float &f : dst.play_aux)
        f = finite_f(f) ? clampf(f, 0.0f, MAX_GAIN) : 0.0f;
    dst.take_radio = finite_f(dst.take_radio) ? clampf(dst.take_radio, 0.0f, MAX_GAIN) : 0.0f;
    for (BusLive &e : dst.live) {
        e.pitch_st = finite_d(e.pitch_st) ? clamp_d(e.pitch_st, -MAX_ST, MAX_ST) : 0.0;
        clean_sos(e.pa);
        clean_fx(e.fx);
    }
    for (float &f : dst.fx_os)
        if (!finite_f(f))
            f = 0.0f;
    if (!finite_d(dst.mono_tune[0]) || !finite_d(dst.mono_tune[1]) || !finite_d(dst.mono_tune[2]))
        dst.mono_tune[0] = -0.35, dst.mono_tune[1] = -0.10, dst.mono_tune[2] = 1.4125;
    for (Sos *s : {&dst.eq, &dst.lp, &dst.bp, &dst.cut, &dst.ceil, &dst.pa, &dst.fx.shelf,
                   &dst.fx.crunch_lp, &dst.fx_echo_lp, &dst.fx_rev_hp})
        for (int k = 0; k < s->n; ++k)
            for (double &c : s->c[k])
                if (!finite_d(c))
                    s->n = 0;
    for (double &c : dst.mono_coef)
        if (!finite_d(c))
            c = 0.0;
    // what these settings use, made before the audio thread sees them (never made there)
    if (fabs(dst.pitch_st) >= 0.01)
        pitch_make(PL.pitch);
    for (int b = 0; b < BUS_N; ++b)
        if (dst.live[b].pitch_st != 0.0)
            pitch_make(PL.bus_pitch[b]);
    // a pitched stage: every slot gets its buffer, as the audio thread picks the slot a
    // sound lands in (stage_of); volume-only stages never need one
    bool pitched = false;
    for (const StageSet &e : dst.stage)
        pitched = pitched || (e.handle && fabs(e.pitch_st) >= 0.01);
    if (pitched) {
        PL.stage_pitched = 1;
        for (int k = 0, m = PL.nstaged.load(std::memory_order_relaxed); k < m; ++k)
            pitch_make(PL.staged[k].load(std::memory_order_relaxed)->pitch);
    }
    if (dst.take)
        ring_make(PL.take);
    if (dst.tap)
        ring_make(PL.tapr);
    for (int k = 0; k < MAX_COPIES; ++k)
        if ((dst.copies >> k) & 1) {
            Lane *C = lane_get(LANE_COPY + k);
            if (C)
                ring_make(C->rings[RING_SENT]);
        }
    pb.back = pb.mid.exchange(pb.back | ParamBox::DIRTY, std::memory_order_seq_cst) & 3;
    return 1;
}

// The lane is heard (1) or not (0: Python's own stream is): it fades over 10 ms.
OB_API void ob_eng_active(int lane, int on) {
    if (lane_ok(lane))
        if (Lane *L = lane_if(lane))
            L->want_active.store(on != 0, std::memory_order_relaxed);
}

// Push `frames` frames (interleaved stereo float32 at 48 kHz) into one of the lane's rings
// (0 the radio, 1 the mic, 2.. a captured program): one thread per ring. Returns the frames
// taken (fewer when the ring is full: the reader skips ahead to catch up).
OB_API int ob_eng_write(int lane, int ring, const float *x, int frames) {
    if (!lane_ok(lane) || ring < 0 || ring >= RINGS || !x || frames <= 0 || frames > MAX_BLOCK)
        return 0;
    Lane *L = lane_get(lane);
    if (!L || !ring_make(L->rings[ring]))
        return 0;
    return ring_push(L->rings[ring], x, frames);
}

// The source stopped (1: what's queued fades out over 4 ms) or starts over (2: dropped).
OB_API void ob_eng_ring_end(int lane, int ring, int how) {
    if (!lane_ok(lane) || ring < 0 || ring >= RINGS)
        return;
    Lane *L = lane_if(lane);
    if (!L)
        return;
    InRing &g = L->rings[ring];
    (how == 2 ? g.clear_req : g.fade_req).store(1, std::memory_order_release);
}

// [ran dry, skipped ahead, frames queued] of one ring
OB_API void ob_eng_ring_stats(int lane, int ring, i64 *out) {
    if (!out || !lane_ok(lane) || ring < 0 || ring >= RINGS)
        return;
    Lane *L = lane_if(lane);
    if (!L) {
        out[0] = out[1] = out[2] = 0;
        return;
    }
    InRing &g = L->rings[ring];
    out[0] = g.underruns.load(std::memory_order_relaxed);
    out[1] = g.overflows.load(std::memory_order_relaxed);
    out[2] = g.w.load(std::memory_order_acquire) - g.r.load(std::memory_order_acquire);
}

// Read up to `frames` frames of the play take the lane recorded (interleaved stereo float32
// at 48 kHz) into `out`; returns how many. From one thread at a time (Python's). `dropped`,
// if not null, gets the frames lost to a full ring so far.
int out_read(OutRing &g, float *out, int frames, i64 *dropped) {
    if (dropped)
        *dropped = g.dropped.load(std::memory_order_relaxed);
    const float *buf = g.buf.load(std::memory_order_acquire);
    if (!buf)
        return 0;
    i64 r = g.r.load(std::memory_order_relaxed);
    i64 have = g.w.load(std::memory_order_acquire) - r;
    int n = (int)(have < frames ? have : frames);
    for (int i = 0; i < n; ++i) {
        const float *s = buf + ((r + i) & (OutRing::CAP - 1)) * CH;
        out[2 * i] = s[0];
        out[2 * i + 1] = s[1];
    }
    g.r.store(r + n, std::memory_order_release);
    return n;
}

OB_API int ob_eng_take(int lane, float *out, int frames, i64 *dropped) {
    if (!lane_ok(lane) || frames < 0 || (frames && !out))
        return 0;
    Lane *L = lane_if(lane);
    if (!L) {
        if (dropped)
            *dropped = 0;
        return 0;
    }
    return out_read(L->take, out, frames, dropped);
}

// Read up to `frames` frames of what the lane played since the last call (Params.tap: as it
// makes it, before its own fade in or out; interleaved stereo float32 at 48 kHz). From one
// thread at a time (Python's). `dropped` as ob_eng_take's.
OB_API int ob_eng_tap(int lane, float *out, int frames, i64 *dropped) {
    if (!lane_ok(lane) || frames < 0 || (frames && !out))
        return 0;
    Lane *L = lane_if(lane);
    if (!L) {
        if (dropped)
            *dropped = 0;
        return 0;
    }
    return out_read(L->tapr, out, frames, dropped);
}

OB_API float ob_eng_peak(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->peak.load(std::memory_order_relaxed) : 0.0f;
}
// the loudest of what played on the lane's last block, before the mic (EngineBus._bus's
// `play`: the sounds after their volume, the radio and each program at theirs)
OB_API float ob_eng_playing(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->play.load(std::memory_order_relaxed) : 0.0f;
}

// The meters: the loudest the lane played (out[0]) and the loudest of what played before
// the mic (out[1], as ob_eng_playing) and the longest wait between two of its callbacks in
// seconds (out[2], the stall watch's) since the last call. 1 = read, 0: no such lane.
OB_API int ob_eng_meter(int lane, float *out) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    if (!out)
        return 0;
    out[0] = L ? L->peak_max.exchange(0.0f, std::memory_order_relaxed) : 0.0f;
    out[1] = L ? L->play_max.exchange(0.0f, std::memory_order_relaxed) : 0.0f;
    out[2] = L ? (float)(L->gap_max.exchange(0, std::memory_order_relaxed) * 1e-9) : 0.0f;
    return L ? 1 : 0;
}

// Where voices `handles[0..n)` are on `lane`, into `place`: 0..1 of the way through the
// sound, -1 ended (or never played: refused, or the lane let go of it), -2 not started yet
// (still queued). Read as the lane's last block left them. Returns n, or -1 bad arguments.
OB_API int ob_eng_where(int lane, const u32 *handles, int n, float *place) {
    if (!lane_ok(lane) || n < 0 || (n && (!handles || !place)))
        return -1;
    Lane *L = lane_if(lane);
    if (!L || L->mode.load(std::memory_order_acquire) == 0) {
        for (int i = 0; i < n; ++i)
            place[i] = -1.0f;
        return n;
    }
    const u32 applied = L->applied_pub.load(std::memory_order_acquire);
    for (int i = 0; i < n; ++i)
        place[i] = (int32_t)(handles[i] - applied) > 0 ? -2.0f : -1.0f;
    for (int k = 0; k < MAX_VOICES; ++k) {
        const uint64_t w = L->where[k].load(std::memory_order_relaxed);
        if (!w)
            continue;
        const u32 h = (u32)(w >> 32), bits = (u32)w;
        for (int i = 0; i < n; ++i)
            if (handles[i] == h) {
                memcpy(&place[i], &bits, sizeof bits);
                break;
            }
    }
    return n;
}
// The voice changer's chain (obvoice.cpp, made at RATE) the lane runs its pad sounds through,
// after the live pitch and effects (a voice on your sounds), or nullptr: none. The chain stays
// alive for as long as it may be set, and only this lane runs it. 1 = set, 0 = refused.
OB_API int ob_eng_sound_voice(int lane, void *chain) {
    if (!lane_ok(lane) || (chain && ob_vc_rate(chain) != RATE))
        return 0;
    Lane *L = chain ? lane_get(lane) : lane_if(lane);
    if (!L)
        return chain ? 0 : 1;
    L->svoice.store(chain, std::memory_order_release);
    return 1;
}
OB_API int ob_eng_voices(int lane) {
    Lane *L = lane_ok(lane) ? lane_if(lane) : nullptr;
    return L ? L->active.load(std::memory_order_relaxed) : 0;
}

// [blocks mixed, frames mixed, commands or plays dropped (queue full, no voice free)]
OB_API void ob_eng_stats(int lane, i64 *out) {
    if (!out || !lane_ok(lane))
        return;
    Lane *Lp = lane_if(lane);
    if (!Lp) {
        out[0] = out[1] = out[2] = 0;
        return;
    }
    Lane &L = *Lp;
    out[0] = L.callbacks.load(std::memory_order_relaxed);
    out[1] = L.frames.load(std::memory_order_relaxed);
    out[2] = L.dropped.load(std::memory_order_relaxed);
}

// Numbers for measuring (none of them change what plays), the first `n` of: [lanes made,
// lanes open, big blocks held, their bytes, pitch buffers made, mic pump passes, ...with the
// clean mic coming, clean-mic frames the pump passed over (held up for more than half the
// ring, or the mic stopped, changed or jumped: it goes on from the newest)]. Returns how many
// it wrote.
OB_API int ob_eng_counters(i64 *out, int n) {
    if (!out || n <= 0)
        return 0;
    i64 v[8] = {0};
    for (int k = 0; k < LANES; ++k)
        if (Lane *L = lane_if(k)) {
            ++v[0];
            v[1] += L->mode.load(std::memory_order_acquire) != 0;
        }
    v[2] = g_big_n.load(std::memory_order_relaxed);
    v[3] = g_big_bytes.load(std::memory_order_relaxed);
    v[4] = g_pitch_bufs.load(std::memory_order_relaxed);
    v[5] = mp::g_pump.wakes.load(std::memory_order_relaxed);
    v[6] = mp::g_pump.live_wakes.load(std::memory_order_relaxed);
    v[7] = mp::g_pump.skipped.load(std::memory_order_relaxed);
    int m = n < 8 ? n : 8;
    for (int k = 0; k < m; ++k)
        out[k] = v[k];
    return m;
}

// A lane's, the first `n` of: [mode (0 closed, 1 a device, 2 pulled), stage slots made,
// ...with a pitch buffer, longest callback (ns), late callbacks, speed filters made (cache
// misses), blocks whose voice scans were skipped, limiter blocks skipped, then CB_BINS counts
// of callback time: bin k is [2^k, 2^(k+1)) us (bin 0 under 2 us, the last one and over)].
// Returns how many it wrote (0: no such lane yet).
OB_API int ob_eng_lane_counters(int lane, i64 *out, int n) {
    if (!out || n <= 0 || !lane_ok(lane))
        return 0;
    Lane *L = lane_if(lane);
    if (!L)
        return 0;
    constexpr int N = 8 + CB_BINS;
    i64 v[N] = {0};
    v[0] = L->mode.load(std::memory_order_acquire);
    int ns = L->nstaged.load(std::memory_order_acquire);
    v[1] = ns;
    for (int k = 0; k < ns; ++k)
        if (Staged *sg = L->staged[k].load(std::memory_order_acquire))
            v[2] += sg->pitch.buf.load(std::memory_order_acquire) != nullptr;
    v[3] = L->cb_max_ns.load(std::memory_order_relaxed);
    v[4] = L->late.load(std::memory_order_relaxed);
    v[5] = L->aa_miss.load(std::memory_order_relaxed);
    v[6] = L->idle_skips.load(std::memory_order_relaxed);
    v[7] = L->lim_skips.load(std::memory_order_relaxed);
    for (int k = 0; k < CB_BINS; ++k)
        v[8 + k] = L->cb_hist[k].load(std::memory_order_relaxed);
    int m = n < N ? n : N;
    for (int k = 0; k < m; ++k)
        out[k] = v[k];
    return m;
}

// The lane's mix with no device (ob_eng_pull): one block into `out` (frames * 2 floats),
// on the caller's thread. Refused (-1) unless the lane is pulled.
OB_API int ob_eng_render(int lane, float *out, int frames) {
    if (!lane_ok(lane) || !out || frames <= 0 || frames > MAX_BLOCK)
        return -1;
    Lane *L = lane_if(lane);
    if (!L || L->mode.load(std::memory_order_acquire) != 2 || (mp::g_pump.base && mp::g_pump.lane == lane))
        return -1;   // (the pump mixes it on its own thread)
    mix(L, out, frames);
    return 0;
}

// ------------------------------------------------------------------ the mic effect's pump

// Start the pump on pulled lane `lane`, writing the mic effect's ring file mapped at `ring`
// (micring.FILE_BYTES, kept mapped by the caller until ob_mp_stop), from clean-mic frame
// `mic_pos` on. 0 = running; -2 already running, -1 bad arguments or the lane isn't pulled,
// -3 the ring isn't this version's or not at RATE, -4 no thread.
OB_API int ob_mp_start(int lane, void *ring, i64 mic_pos) {
    using namespace mp;
    Pump &P = g_pump;
    if (P.state.load(std::memory_order_acquire) != OFF || P.base)
        return -2;
    if (!lane_ok(lane) || !ring || mic_pos < -1 || mic_pos > POS_MAX)
        return -1;
    Lane *L = lane_if(lane);
    if (!L || L->mode.load(std::memory_order_acquire) != 2)
        return -1;
    P.base = (uint8_t *)ring;
    if (ld32(H_MAGIC) != MAGIC || ld32(H_VERSION) != VERSION || ld32(H_RATE) != (u32)RATE ||
            ld32(H_CAPACITY) != (u32)CAPACITY || ld32(H_MIC_CAPACITY) != (u32)MIC_CAPACITY) {
        P.base = nullptr;
        return -3;
    }
    P.lane = lane;
    // on the clean mic at its rate now, from Python's frame; or (-1, or a rate it can't
    // take) on its own clock until the clean mic comes
    u32 rate = ld32(H_MIC_RATE);
    bool live = mic_pos >= 0 && rate >= (u32)MIC_MIN && rate <= (u32)MIC_MAX;
    P.mic_pos = P.mic0 = mic_pos < 0 ? 0 : mic_pos;
    P.mic_rate = live ? (int)rate : 0;
    if (live)
        rs_init(P.rs, (int)rate);
    P.live_rate.store(live ? (int)rate : 0, std::memory_order_relaxed);
    P.c_start = now_s();
    P.c_made = 0;
    P.gate_live = 1.0f;
    P.pos_pub.store(P.mic_pos, std::memory_order_relaxed);
    P.publisher = ld32(H_PUBLISHER);
    P.qhead.store(0, std::memory_order_relaxed);
    P.qtail.store(0, std::memory_order_relaxed);
    P.pstart = P.pn = 0;
    P.last_src = -1;
    P.pw[0] = P.pw[1] = 0.0;   // the mic's way in starts over (as a new VoiceLeveler would)
    P.dead = -1;
    P.lv[0] = -60.0, P.lv[1] = 0.0, P.lv[2] = NAN, P.lv[3] = 0.0, P.lv[4] = 0.0;
    P.lv[5] = -65.0, P.lv[6] = 0.0, P.lv[7] = -120.0;
    P.hear_was = 0;
    P.howled.store(0, std::memory_order_relaxed);
    if (!P.howl)
        P.howl = ob_howl_new(RATE);
    P.last_v[0] = P.last_v[1] = 0.0f;
    i64 wp = ld64(H_WRITE_POS);   // Python's last sample: the first block ramps from it
    P.prev_out = wp > 0 && wp <= POS_MAX ? ((const float *)(P.base + HEADER))[(wp - 1) & (CAPACITY - 1)]
                                         : 0.0f;
    if (!finite_f(P.prev_out))
        P.prev_out = 0.0f;
    P.declick_out = 1;
    for (auto &s : P.st)
        s.store(0, std::memory_order_relaxed);
    P.f_quiet.store(0, std::memory_order_relaxed);   // (each block to Python until it says)
    P.f_obs.store(-1, std::memory_order_relaxed);
    P.qa_frames.store(0, std::memory_order_relaxed), P.qa_live.store(0, std::memory_order_relaxed);
    P.qa_blocks.store(0, std::memory_order_relaxed), P.qa_mic_end.store(-1, std::memory_order_relaxed);
    P.qa_peak.store(0.0f, std::memory_order_relaxed), P.qa_nonzero.store(0, std::memory_order_relaxed);
    L->act = 1.0f;   // (no fade in: the ring's ramp does it, from Python's last sample)
    L->want_active.store(1, std::memory_order_relaxed);
    P.state.store(RUNNING, std::memory_order_release);
    P.run.store(1, std::memory_order_release);
#if defined(_WIN32)
    if (!g_bell)
        g_bell = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    P.th = CreateThread(nullptr, 0, thread_main, nullptr, 0, nullptr);
    bool ok = P.th != nullptr;
#else
    P.th_ok = pthread_create(&P.th, nullptr, thread_main, nullptr) == 0;
    bool ok = P.th_ok != 0;
#endif
    if (!ok) {
        P.run.store(0, std::memory_order_release);
        P.state.store(OFF, std::memory_order_release);
        L->want_active.store(0, std::memory_order_relaxed);
        P.base = nullptr;
        return -4;
    }
    return 0;
}

// Stop it (it sends what it took first) and let go of the ring: the clean-mic frame Python
// goes on from (-1: it wasn't started). Safe when it stopped by itself (ob_mp_state 2).
OB_API i64 ob_mp_stop() {
    mp::Pump &P = mp::g_pump;
    if (!P.base)
        return -1;
    pump_off(-1);
    return P.pos_pub.load(std::memory_order_acquire);
}

// 0 off, 1 running, 2 it handed back by itself (ob_mp_stop to let go of the ring).
// Wait up to `ms` (at most 1000) for the pump to hand Python a block (ob_mp_take), without
// Python's lock. 1 = one came (or came since the last wait), 0 = timed out, -1 = can't wait
// here (not started yet, or not on this system): Python sleeps instead.
OB_API int ob_mp_wait(int ms) {
#if defined(_WIN32)
    if (!mp::g_bell || ms < 0)
        return -1;
    return WaitForSingleObject(mp::g_bell, (DWORD)(ms > 1000 ? 1000 : ms)) == WAIT_OBJECT_0 ? 1 : 0;
#else
    (void)ms;
    return -1;
#endif
}

OB_API int ob_mp_state() { return mp::g_pump.state.load(std::memory_order_acquire); }

// The rate it takes the clean mic at, or 0: the clean mic isn't coming, it keeps time itself
// (DirectMicStream.mic_live: the board's mic is back on its own device).
OB_API int ob_mp_live() { return mp::g_pump.live_rate.load(std::memory_order_acquire); }

// The voice as Python has it: `insert` 1 = its voice effects work on the mic (wait for its
// version of each block), `changed` 1 = others hear another voice (a late block's voice is
// silence, never yours). (`dead` isn't read: the pump checks the mic's channels itself.)
OB_API void ob_mp_flags(int insert, int changed, int /*dead*/) {
    mp::Pump &P = mp::g_pump;
    P.f_insert.store(insert != 0, std::memory_order_relaxed);
    P.f_changed.store(changed != 0, std::memory_order_relaxed);
}

// The mic effect's own level for the real mic, before the gate (EngineBus._direct_mic_gain): the
// pump writes it times the send lane's gate with each block. < 0: it doesn't write it.
OB_API void ob_mp_gain(float g) {
    mp::g_pump.f_gain.store(finite_f(g) ? (g < 0.0f ? -1.0f : (g > 16.0f ? 16.0f : g)) : -1.0f,
                            std::memory_order_relaxed);
}

// The clean mic at another rate, to RATE as the pump takes it (a test of the resampler alone):
// n frames of x (stereo) at `src` in, up to max_out frames into y, as one stream from a fresh
// start when `fresh`. The count made, -1 on bad arguments.
OB_API int ob_mp_resample(int src, const float *x, int n, float *y, int max_out, int fresh) {
    static mp::Rs r;
    if (src < mp::MIC_MIN || src > mp::MIC_MAX || n < 0 || max_out < 0 || (n && !x) ||
            (max_out && !y))
        return -1;
    if (fresh || r.src != (src == RATE ? 0 : src))
        mp::rs_init(r, src);
    if (!r.src) {
        int k = n < max_out ? n : max_out;
        memcpy(y, x, sizeof(float) * (size_t)k * CH);
        return k;
    }
    int made = 0;
    while (n > 0) {
        int m = n < 4096 ? n : 4096;
        made += mp::rs_run(r, x, m, y + (size_t)made * CH, max_out - made);
        x += (size_t)m * CH;
        n -= m;
    }
    return made;
}

// Keep my voice at one volume (sendfx.VoiceLeveler, its 9 tuning numbers in `tune`): on, the
// pump levels the voice it sends itself whenever no Python insert is wanted.
OB_API void ob_mp_level(int on, const double *tune) {
    mp::Pump &P = mp::g_pump;
    if (on && tune)
        for (int k = 0; k < 9; ++k)   // (the pump reads them as it goes: atomics)
            __atomic_store(&P.tune[k], &tune[k], __ATOMIC_RELAXED);
    P.f_level.store(on && tune ? 1 : 0, std::memory_order_release);
}

// You hear yourself (mic check, Test voice): the pump feeds the headphones' lane the voice
// it sends, and its howl guard listens. Off: Python empties that ring (ob_eng_ring_end).
OB_API void ob_mp_hear(int on) {
    mp::g_pump.f_hear.store(on != 0, std::memory_order_release);
}

// 1 once: hearing yourself was stopped, the mic howled (EngineBus._howling).
OB_API int ob_mp_howled() { return mp::g_pump.howled.exchange(0, std::memory_order_acq_rel); }

// The voice changer's chain (obvoice.cpp, made at RATE) the pump runs your voice through
// itself, or nullptr: Python's insert (ob_mp_flags) as before. The chain stays alive for as
// long as it may be set. 1 = set, 0 = refused (not at RATE).
OB_API int ob_mp_voice(void *chain) {
    mp::Pump &P = mp::g_pump;
    if (chain && ob_vc_rate(chain) != RATE)
        return 0;
    P.f_voice.store(chain, std::memory_order_release);
    return 1;
}

// Blocks whose voice the pump's chain made.
OB_API i64 ob_mp_voice_blocks() {
    return mp::g_pump.native_blocks.load(std::memory_order_relaxed);
}

// Clean mic's RNNoise: the loaded rnnoise.dll's rnnoise_create, rnnoise_process_frame and
// rnnoise_destroy (voicefx.cleanmic loads it; the DLL stays loaded for the process). The
// pump's own state is made here, once. 1 = it can clean, 0 = not (a function missing, or no
// state made).
OB_API int ob_mp_rnnoise(void *create, void *frame, void *destroy) {
    using namespace mp;
    if (!create || !frame || !destroy)
        return 0;
    if (!g_rn_create) {
        g_rn_create = (RnCreate)create;
        g_rn_destroy = (RnDestroy)destroy;
        g_clean.rn = g_rn_create(nullptr);
    }
    if (!g_clean.rn)
        return 0;
    g_rn_frame.store((RnFrame)frame, std::memory_order_release);
    return 1;
}

// Clean mic's Strong (DeepFilterNet): the loaded deep_filter.dll's ladspa_descriptor
// function, handed over once (nullptr clears it when the pump is off: tests). 1 = ready,
// 0 = refused (pump running with a different descriptor, or cleared / thread failed).
OB_API int ob_mp_deepfilter(void *descriptor_fn) {
    using namespace mp;
    DeepWorker &w = g_deep;
    LadspaDescriptorFn fn = (LadspaDescriptorFn)descriptor_fn;
    LadspaDescriptorFn cur = w.desc_fn.load(std::memory_order_acquire);
    if (fn && fn == cur && w.th_started)
        return 1;
    if (g_pump.state.load(std::memory_order_acquire) == RUNNING && cur != nullptr)
        return 0;   // never swap an active descriptor under a running pump
    if (g_pump.state.load(std::memory_order_acquire) != RUNNING) {
        if (!df_stop_thread())
            return 0;
        w.desc = nullptr;
        w.inst = nullptr;
        w.late = 0;
        w.calm = 0;
        w.rests = 0;
        w.fresh = 0;
        w.skip = 0;
        w.rest.store(0, std::memory_order_release);
        w.broken.store(DF_OK, std::memory_order_release);
        w.err.store(DF_OK, std::memory_order_release);
    }
    w.desc_fn.store(fn, std::memory_order_release);
    if (!fn)
        return 0;
    w.stop_th.store(0, std::memory_order_release);
    w.err.store(DF_OK, std::memory_order_release);
#if defined(_WIN32)
    if (!w.wake_ev)
        w.wake_ev = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    w.th = CreateThread(nullptr, 0, df_thread_main, nullptr, 0, nullptr);
    if (!w.th) {
        w.desc_fn.store(nullptr, std::memory_order_release);
        return 0;
    }
#else
    if (pthread_create(&w.th, nullptr, df_thread_main, nullptr) != 0) {
        w.desc_fn.store(nullptr, std::memory_order_release);
        return 0;
    }
#endif
    w.th_started = 1;
    return 1;
}

// Python is starting (1) or has started (0) a deep_filter.dll plugin of its own: both from
// the same thread. Waits while the pump's worker starts one (DfStarting).
OB_API void ob_df_starting(int on) {
    if (on)
        mp::df_start_lock();
    else
        mp::df_start_unlock();
}

// One run of a plugin Python holds, and how long it took (seconds). Timed in here: Python's
// own clock also counts the wait for its lock after the call, so a busy app read as a plugin
// too slow for this PC.
OB_API double ob_df_run(void *run, void *inst, unsigned int n) {
    double t0 = mp::now_s();
    ((void (*)(void *, unsigned long))run)(inst, (unsigned long)n);
    return mp::now_s() - t0;
}

// Strong (DeepFilterNet) status in the pump: 0 OK, 1 no DLL / bad plugin, 2 didn't start,
// 3 too slow on this PC, 4 stopped answering (stalled) for good, 5 stalled: Normal cleans and
// it's tried again, 6 resting after too many late runs: Normal cleans till it's back.
OB_API int ob_mp_clean_strong_err() {
    return mp::g_deep.err.load(std::memory_order_acquire);
}

// Clean mic in the pump: on (before your voice's effects, which then run here too or not at
// all), with its settings: strength 0 no network, 1 Light, 2 Normal, 3 Strong (DeepFilterNet,
// falls back to Normal on failure); Input volume (1 = as it is); Input sensitivity in dB
// (NaN: automatic); AGC. Off: Python cleans, if anyone does.
// Turned on again, it starts over (as a new Cleaner).
OB_API void ob_mp_clean(int on, int strength, float volume, double sense, int agc) {
    mp::Pump &P = mp::g_pump;
    int s = strength < 0 ? 0 : (strength > mp::CL_STRONG ? mp::CL_STRONG : strength);
    P.c_strength.store(s, std::memory_order_relaxed);
    P.c_volume.store(finite_f(volume) ? clampf(volume, 0.0f, 2.0f) : 1.0f, std::memory_order_relaxed);
    P.c_sense.store(sense == sense ? clamp_d(sense, -100.0, 0.0) : NAN, std::memory_order_relaxed);
    P.c_agc.store(agc != 0, std::memory_order_relaxed);
    if (!on || s != mp::CL_STRONG) {
        if (mp::g_deep.broken.load(std::memory_order_acquire) == mp::DF_OK)
            mp::g_deep.err.store(mp::DF_OK, std::memory_order_release);
    }
    P.f_clean.store(on != 0 && mp::g_rn_frame.load(std::memory_order_acquire) != nullptr,
                    std::memory_order_release);
}

// Clean mic's meters while the pump cleans: [the cleaned voice's last peak, the loudest
// 2.5 ms of the last frame (dB), where the gate opens (dB)] (Cleaner.level, gate_db).
OB_API void ob_mp_clean_meter(float *out) {
    if (!out)
        return;
    out[0] = mp::g_clean.level.load(std::memory_order_relaxed);
    out[1] = mp::g_clean.peak_db.load(std::memory_order_relaxed);
    out[2] = mp::g_clean.open_db.load(std::memory_order_relaxed);
}

// (Tests) n mono samples through a Clean of its own on the caller's thread, as the pump would
// run them in blocks of `block`: `fresh` starts it over. 0, or -1 (bad arguments, or no
// RNNoise when a network strength is asked for).
OB_API int ob_mp_clean_run(float *x, int n, int block, int fresh, int strength, float volume,
                           double sense, int agc) {
    using namespace mp;
    static Clean c;
    if (!x || n < 0 || block < 1 || block > BLOCK)
        return -1;
    if (strength != CL_OFF) {
        if (!g_rn_create || !g_rn_frame.load(std::memory_order_acquire))
            return -1;
        if (fresh && c.rn) {   // (a new Cleaner has a new network state)
            g_rn_destroy(c.rn);
            c.rn = nullptr;
        }
        if (!c.rn)
            c.rn = g_rn_create(nullptr);
        if (!c.rn)
            return -1;
    }
    if (fresh)
        c.fresh = 1;
    // (one user of Strong's worker at a time: not while the pump may be it)
    const int most = g_pump.state.load(std::memory_order_acquire) == RUNNING ? CL_NORMAL : CL_STRONG;
    CleanCfg cf{strength < 0 ? 0 : (strength > most ? most : strength), volume, sense, agc != 0};
    for (int i = 0; i < n; i += block)
        clean_run(c, cf, x + i, n - i < block ? n - i : block);
    return 0;
}

// Python isn't handed each block (`on`): nothing of its own reads the mic. Its thread asks
// now and then how far the pump got (ob_mp_quiet_take); the stream output's lane `obs` (-1:
// none) gets the voice from the pump meanwhile. Turned off, this returns once the pump has
// gone round its loop twice since (or 50 ms passed): it no longer writes that lane, Python may.
OB_API void ob_mp_quiet(int on, int obs) {
    mp::Pump &P = mp::g_pump;
    int was_obs = P.f_quiet.load(std::memory_order_acquire) ? P.f_obs.load(std::memory_order_acquire) : -1;
    P.f_obs.store(on && lane_ok(obs) ? obs : -1, std::memory_order_release);
    P.f_quiet.store(on != 0, std::memory_order_release);
    if (was_obs < 0 || (on && obs == was_obs) || P.state.load(std::memory_order_acquire) != mp::RUNNING)
        return;
    i64 w0 = P.wakes.load(std::memory_order_acquire);
    double t0 = mp::now_s();
    while (P.wakes.load(std::memory_order_acquire) < w0 + 2 && mp::now_s() - t0 < 0.05)
#if defined(_WIN32)
        Sleep(1);
#else
        { timespec d{0, 1000000}; nanosleep(&d, nullptr); }
#endif
}

// (Python's thread, while quiet) What the pump sent since the last call, and zeroed: info[0]
// frames (clean mic or its own clock: the voices moved on over them), [1] frames of clean
// mic, [2] its blocks, [3] the clean-mic frame the last ended at (-1: none), [4] 1 if any
// sample wasn't exactly zero, [5] the mic's dead channel (-1: none). The mic's peak.
OB_API float ob_mp_quiet_take(i64 *info) {
    mp::Pump &P = mp::g_pump;
    if (!info)
        return 0.0f;
    info[0] = P.qa_frames.exchange(0, std::memory_order_acq_rel);
    info[1] = P.qa_live.exchange(0, std::memory_order_acq_rel);
    info[2] = P.qa_blocks.exchange(0, std::memory_order_acq_rel);
    info[3] = P.qa_mic_end.exchange(-1, std::memory_order_acq_rel);
    info[4] = P.qa_nonzero.exchange(0, std::memory_order_acq_rel);
    info[5] = P.dead;
    return P.qa_peak.exchange(0.0f, std::memory_order_acq_rel);
}

// Frames lane `lane` has mixed since it was made (its device's or the pump's), the clock
// Python moves the sounds on by; -1 for a lane never made.
OB_API i64 ob_eng_frames(int lane) {
    if (!lane_ok(lane))
        return -1;
    Lane *L = lane_if(lane);
    return L ? L->frames.load(std::memory_order_relaxed) : -1;
}

// (Python's thread) The next block of clean mic the pump took, into `x` (BLOCK frames of
// stereo at most): its frames (0: none waiting), with info[0] its number, info[1] the
// clean-mic frame it ends at and info[2] 1 if it is clean mic (0: the pump's own clock,
// only to keep the voices' places: no samples are written into `x`).
OB_API int ob_mp_take(float *x, int max_frames, i64 *info) {
    using namespace mp;
    Pump &P = g_pump;
    if (!x || !info || max_frames < BLOCK)
        return 0;
    i64 t = P.qtail.load(std::memory_order_relaxed);
    if (t == P.qhead.load(std::memory_order_acquire))
        return 0;
    const Block &b = P.q[t & (QCAP - 1)];
    int n = b.n;
    if (b.live)   // (not live: no samples, `x` is left as it was)
        memcpy(x, b.x, sizeof(float) * (size_t)n * CH);
    info[0] = b.seq;
    info[1] = b.mic_end;
    info[2] = b.live;
    P.qtail.store(t + 1, std::memory_order_release);
    return n;
}

// (Python's thread) Its voice effects' version of block `seq` (n frames of stereo): used if
// it comes before the block has to go out. 1 = taken, 0 = not: a bad block, or a number that
// wasn't handed out yet or has its answer already (or a newer block's is in its slot). That
// keeps the pump's read of a slot apart from every write to it, whatever the numbers here: a
// newer block of the slot is only made once the pump is done with the one it holds.
OB_API int ob_mp_insert(i64 seq, const float *y, int n) {
    using namespace mp;
    Pump &P = g_pump;
    if (!y || seq < 0 || n <= 0 || n > BLOCK || seq >= P.seq.load(std::memory_order_acquire))
        return 0;
    Result &r = P.res[seq & (QCAP - 1)];
    i64 was = r.seq.load(std::memory_order_acquire);
    if (was == WRITING || was >= seq ||
            !r.seq.compare_exchange_strong(was, WRITING, std::memory_order_acquire))
        return 0;
    for (int i = 0; i < n * CH; ++i) {
        float v = y[i];
        r.y[i] = finite_f(v) ? clampf(v, -4.0f, 4.0f) : 0.0f;
    }
    r.n = n;
    r.seq.store(seq, std::memory_order_release);
    return 1;
}

// [blocks sent, with the insert, late (insert not there in time), with no insert wanted,
//  lost to Python (it was too far behind), handed back (no longer: 0), on its own clock,
//  state, clean-mic position]
OB_API void ob_mp_stats(i64 *out) {
    using namespace mp;
    Pump &P = g_pump;
    if (!out)
        return;
    for (int k = 0; k < ST_N; ++k)
        out[k] = P.st[k].load(std::memory_order_relaxed);
    out[ST_N] = P.state.load(std::memory_order_acquire);
    out[ST_N + 1] = P.pos_pub.load(std::memory_order_acquire);
}

// The mic's way in on its own stream (EngineBus._mic, with no mic pump): a block of `frames`
// frames of `ch` interleaved channels from the device into `out` as two channels (a mono
// mic on both), any NaN / Inf made silent (a driver's effect, or a clean mic someone wrote
// into the ring file, would stay in the voice effects and what's sent for good). A two-
// channel mic with one dead input gets the live one copied over it, as the pump's
// mic_channels does: `pw` (2) and `dead` (-1: none) are the caller's, kept between blocks.
// A mic with more inputs: the first two, or the one that carries the sound (micpick.h: `pick`,
// micpick::STATE ints of the caller's, 0 when the mic is opened).
// Gives the block's peak (after the fix), for the mic meter; -1 for bad arguments.
OB_API float ob_mic_in(const float *in, int frames, int ch, float *out, double *pw, int *dead,
                       int32_t *pick) {
    if (!in || !out || !pw || !dead || !pick || frames < 0 || ch < 1)
        return -1.0f;
    float pk = 0.0f;
    int one = ch > 2 ? micpick::next(in, frames, ch, pick) : 0;
    if (ch == 1 || one) {
        for (int i = 0; i < frames; ++i) {
            float v = in[(i64)i * ch + one];
            v = finite_f(v) ? v : 0.0f;
            out[i * CH] = out[i * CH + 1] = v;
            float a = v < 0.0f ? -v : v;
            pk = a > pk ? a : pk;
        }
        return pk;
    }
    double p0 = 0.0, p1 = 0.0;
    for (int i = 0; i < frames; ++i) {
        float l = in[(i64)i * ch], r = in[(i64)i * ch + 1];
        l = finite_f(l) ? l : 0.0f;
        r = finite_f(r) ? r : 0.0f;
        out[i * CH] = l;
        out[i * CH + 1] = r;
        p0 += (double)l * l;
        p1 += (double)r * r;
    }
    pw[0] += (p0 - pw[0]) * 0.05;   // ~0.2 s at 10 ms blocks
    pw[1] += (p1 - pw[1]) * 0.05;
    int d = *dead;
    if (pw[0] + pw[1] > 1e-6 * frames) {   // the mic hears something (about -60 dBFS)
        if (d >= 0 && pw[d] > pw[1 - d] * mp::MIC_ALIVE)
            d = -1;
        if (d < 0)
            d = pw[0] < pw[1] * mp::MIC_DEAD ? 0 : pw[1] < pw[0] * mp::MIC_DEAD ? 1 : -1;
        *dead = d;
    }
    for (int i = 0; i < frames; ++i) {
        if (d == 0 || d == 1)
            out[i * CH + d] = out[i * CH + 1 - d];
        for (int c = 0; c < CH; ++c) {
            float a = out[i * CH + c] < 0.0f ? -out[i * CH + c] : out[i * CH + c];
            pk = a > pk ? a : pk;
        }
    }
    return pk;
}

// ------------------------------------------------------------------ the live effects on their own
// One LiveFx outside the lanes, on Python's thread: what a sound's Save bakes (soundfx) and
// the start-up warm-up run, the same fx_process the sounds bus runs, over a block of any length.

namespace {

struct SoloFx {
    LiveFx f;
    Params p;            // only fx_echo_lp, fx_rev_hp and fx_os are read
    double busy_vol;     // the volume a block's pieces glide to (scratch)
};

}  // namespace

// echo_lp, rev_hp, os: the fixed filters (Params.fx_echo_lp, fx_rev_hp, fx_os); volume: the
// sound's own volume it starts at (1 = 100 %). nullptr: bad arguments or no memory.
OB_API void *ob_fx_new(const Sos *echo_lp, const Sos *rev_hp, const float *os, double volume) {
    if (!echo_lp || !rev_hp || !os || echo_lp->n < 0 || echo_lp->n > MAX_SEC || rev_hp->n != 1 ||
        !(volume >= 0.0 && volume <= 16.0))
        return nullptr;
    SoloFx *s = new (std::nothrow) SoloFx();
    if (!s)
        return nullptr;
    fx_clear(s->f);
    s->f.made = 1;
    s->f.gain = volume;
    s->p.fx_echo_lp = *echo_lp;
    s->p.fx_rev_hp = *rev_hp;
    std::memcpy(s->p.fx_os, os, sizeof(float) * OS_TAPS);
    return s;
}

OB_API void ob_fx_free(void *h) {
    delete static_cast<SoloFx *>(h);
}

// fx_process: x (n stereo frames) through the effects set by s into y. rest 0: never rests
// (no resting). 1 = y written, 0 = resting (zeros in, y not written: it's x), -1 = bad.
OB_API int ob_fx_run(void *h, const FxSet *s, const float *x, float *y, i64 n, int rest) {
    if (!h || !s || !x || !y || n < 0 || s->shelf.n < 0 || s->shelf.n > MAX_SEC ||
        s->crunch_lp.n < 0 || s->crunch_lp.n > MAX_SEC)
        return -1;
    SoloFx &o = *static_cast<SoloFx *>(h);
    LiveFx &f = o.f;
    if (rest && f.resting && fx_same(f, *s)) {
        bool silent = true;
        for (i64 i = 0; i < n * CH && silent; ++i)
            silent = x[i] == 0.0f;
        if (silent)
            return 0;
    }
    if (n)
        std::memcpy(y, x, sizeof(float) * (size_t)n * CH);
    // the pieces' volumes on the block's one glide (the volume ramps over the whole block)
    const double was = f.gain, to = s->volume;
    FxSet piece = *s;
    for (i64 at = 0; at < n; at += CHUNK) {
        const int m = (int)(n - at < CHUNK ? n - at : CHUNK);
        piece.volume = at + m == n ? to : was + (to - was) * (double)(at + m) / (double)n;
        const bool flushing = f.flush >= 0;
        fx_process(f, piece, o.p, y + at * CH, m);
        if (flushing && f.flush < 0)   // a flush ended inside the block: the effects start
            piece.k[K_CRUNCH] = piece.k[K_ECHO] = piece.k[K_REVERB] = 0.0;   // at the next one
        if (!rest)
            f.resting = f.still = 0;
    }
    if (f.resting)   // (rested on a piece's volume: it's the block's own one now)
        fx_snapshot(*s, f.rest_k);
    return 1;
}

// Flush: the echo and reverb tails fade out, then every effect starts from silence
OB_API void ob_fx_flush(void *h) {
    if (!h)
        return;
    LiveFx &f = static_cast<SoloFx *>(h)->f;
    bool any = false;
    for (int k = 0; k < FX_N; ++k)
        any = any || f.has[k];
    if (any) {
        f.flush = 0;
        f.resting = 0;
    }
}

// bit 0: idle (fx_idle), bit 1: resting at s (s nullptr: at anything)
OB_API int ob_fx_state(void *h, const FxSet *s) {
    if (!h)
        return 0;
    LiveFx &f = static_cast<SoloFx *>(h)->f;
    return (fx_idle(f) ? 1 : 0) | (f.resting && (!s || fx_same(f, *s)) ? 2 : 0);
}

// sendfx.Ducker.process at any rate, on Python's thread. st: floor_db, gain_db, held (s),
// heard, talking (5 doubles, updated). mic: m samples of the mic block (any channels), nullptr
// or m 0: none. n: the block's frames. ramp 0: only the state moves. Returns 0: gain 1 all
// along (g untouched), 1: g[0] all along, 2: g[0..n) a ramp; -1: bad arguments.
OB_API int ob_duck(double *st, const float *mic, i64 m, i64 n, int rate, double depth_db,
                   int ramp, float *g) {
    if (!st || n < 0 || m < 0 || rate <= 0 || (m && !mic) || (ramp && n && !g))
        return -1;
    const double dt = (double)n / (double)rate;
    double &floor_db = st[0], &gain_db = st[1], &held = st[2];
    bool talking = false;
    if (mic && m) {
        double sq = 0.0;
        for (i64 i = 0; i < m; ++i)
            sq += (double)mic[i] * (double)mic[i];
        const double lvl = 10.0 * log10(sq / (double)m + 1e-12);
        if (st[3] == 0.0) {   // the first mic block: the floor starts from it
            st[3] = 1.0;
            floor_db = lvl;
        }
        if (lvl < floor_db)
            floor_db += (lvl - floor_db) * (dt / 0.2 < 1.0 ? dt / 0.2 : 1.0);
        else
            floor_db += (lvl - floor_db) < 3.0 * dt ? lvl - floor_db : 3.0 * dt;   // 3 dB/s
        const double need = floor_db + 12.0 > -50.0 ? floor_db + 12.0 : -50.0;
        talking = lvl > need;
    }
    st[4] = talking ? 1.0 : 0.0;
    held = talking ? 0.35 : (held - dt > 0.0 ? held - dt : 0.0);
    const double target = (depth_db < 0.0 && held > 0.0) ? depth_db : 0.0;
    const double g0 = gain_db;
    if (target == 0.0 && g0 == 0.0)
        return 0;
    const double tau = target < g0 ? 0.03 : 0.4;
    double g1 = target + (g0 - target) * exp(-dt / tau);
    if (fabs(g1 - target) < 0.05)
        g1 = target;
    gain_db = g1;
    if (!ramp)
        return 0;
    if (g1 == g0) {
        g[0] = (float)pow(10.0, g1 / 20.0);
        return 1;
    }
    const double step = (g1 - g0) / (double)n;   // (np.linspace's steps, its end exact)
    for (i64 i = 0; i < n; ++i)
        g[i] = (float)pow(10.0, (i + 1 == n ? g1 : (double)(i + 1) * step + g0) / 20.0);
    return 2;
}
