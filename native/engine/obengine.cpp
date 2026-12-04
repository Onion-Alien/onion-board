// obengine: pad sounds played from C++, with no Python on the audio thread.
//
// It owns one playback stream (miniaudio: WASAPI on Windows, PulseAudio / ALSA on Linux, or
// the null backend for tests) and mixes the sounds Python hands it. Python registers each
// sound's PCM once (ob_eng_load: a pointer to memory Python keeps alive, never copied), then
// sends play / stop / pause / seek / volume / speed commands through a single-producer queue
// (Python serialises its callers; the audio thread is the only consumer). ob_eng_kill is the
// one call the Python audio thread may make: a lock-free flag, no queue.
//
// The audio callback never calls into Python, never allocates, never locks and never waits.
// Everything it owns (the voices) is touched by it alone; what Python reads (peak, counts,
// a sound's state) are atomics.
//
// soundboard/audio/nativeengine.py wraps it; native/engine/fuzzhost.cpp stress-tests it.
// miniaudio.h is miniaudio 0.11.22 by David Reid, public domain or MIT-0 (its own header says
// so), vendored unchanged; native/engine/miniaudio_impl.cpp compiles it.
#include <atomic>
#include <math.h>
#include <stdint.h>
#include <string.h>

#include "miniaudio_config.h"
#include "miniaudio.h"

#if defined(_WIN32)
#define OB_API extern "C" __declspec(dllexport)
#else
#define OB_API extern "C" __attribute__((visibility("default")))
#endif

typedef int64_t i64;
typedef uint32_t u32;

namespace {

constexpr int ABI = 1;
constexpr int RATE = 48000;            // what every sound is made at, and the stream runs at
constexpr int CH = 2;
constexpr int MAX_VOICES = 64;
constexpr int MAX_SOUNDS = 1024;
constexpr int QUEUE = 1024;            // commands (a power of two)
constexpr int KILLS = 64;              // ob_eng_kill slots
constexpr int MAX_CMDS_PER_BLOCK = 256;
constexpr float FADE_S = 0.010f;       // pause, resume, seek, stop: never a click
constexpr float LOOP_XF_S = 0.005f;    // a loop's end crossfaded into its start (engineparts)
constexpr float I16_SCALE = 1.0f / 32767.0f;
constexpr float MAX_GAIN = 16.0f;
constexpr int MAX_BLOCK = 1 << 16;     // ob_eng_render's longest block

// a sound's state (Sound::state): Python moves FREE -> READY (load) and RELEASED -> FREE
// (forget); the audio thread moves READY -> RELEASED (an unload command)
enum { FREE = 0, READY = 1, RELEASED = 2 };

struct Sound {
    const void *data = nullptr;    // (n, 2) float32 or int16, interleaved, owned by Python
    i64 n = 0;
    int i16 = 0;
    std::atomic<int> state{FREE};
    std::atomic<int> users{0};     // voices playing it (written by the audio thread)
};

enum Op : int { PLAY = 1, STOP, PAUSE, SEEK, GAIN, SPEED, UNLOAD };

struct Cmd {
    int op;
    u32 handle;     // the voice (0 with STOP: every voice)
    int sound;
    int flag;       // loop (PLAY), paused (PAUSE)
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
    int loop;
    i64 xf;         // loop crossfade frames (0: none)
    double pos;     // frames into the sound
    double speed;
    float gain, gnow;
    float gate, target, step;   // fade gain, where it heads, per frame
    float tail;     // frames of the fade-out before a one-shot's end (0: none)
    int stopping, paused;
};

struct State {
    // the command queue: one producer (Python, under its own lock), one consumer
    Cmd q[QUEUE];
    std::atomic<u32> head{0};   // next to write (producer)
    std::atomic<u32> tail{0};   // next to read (consumer)
    std::atomic<u32> kills[KILLS];
    Sound sounds[MAX_SOUNDS];
    Voice voices[MAX_VOICES];   // the audio thread's alone
    std::atomic<float> master{1.0f};
    float master_now = 1.0f;
    std::atomic<float> peak{0.0f};
    std::atomic<int> active{0};
    std::atomic<i64> callbacks{0}, frames{0}, dropped{0};
    std::atomic<int> running{0};
    std::atomic<int> epoch{0};
    std::atomic<int> rate{0};
    int open = 0;               // a device is open (only the caller's thread touches this)
    ma_context ctx;
    ma_device dev;
};

State g_state;   // made when the library loads (no first-call guard on the audio thread)

State *S() { return &g_state; }

inline float clampf(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }

inline bool finite_f(float x) { return x == x && x - x == 0.0f; }
inline bool finite_d(double x) { return x == x && x - x == 0.0; }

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
        float x = v.i16 ? ((const int16_t *)v.data)[r * CH + c] * I16_SCALE
                        : ((const float *)v.data)[r * CH + c];
        if (v.xf && r >= head) {
            i64 s = r - head;
            float y = v.i16 ? ((const int16_t *)v.data)[s * CH + c] * I16_SCALE
                            : ((const float *)v.data)[s * CH + c];
            x += (y - x) * ((float)(r - head) / (float)v.xf);
        }
        return x;
    }
    if (r >= v.n)
        return 0.0f;
    return v.i16 ? ((const int16_t *)v.data)[r * CH + c] * I16_SCALE
                 : ((const float *)v.data)[r * CH + c];
}

inline double wrap(const Voice &v, double p) {
    if (!v.loop || p < (double)v.n)
        return p;
    double span = (double)(v.n - v.xf);
    return (double)v.xf + fmod(p - (double)v.xf, span);
}

void free_voice(State *s, Voice &v) {
    if (v.handle && v.sound >= 0 && v.sound < MAX_SOUNDS)
        s->sounds[v.sound].users.fetch_sub(1, std::memory_order_relaxed);
    v.handle = 0;
}

void ramp_to(Voice &v, float target, float secs) {
    float frames = (float)RATE * (secs > FADE_S ? secs : FADE_S);
    v.target = target;
    v.step = 1.0f / frames;
}

void apply(State *s, const Cmd &m) {
    if (m.op == PLAY) {
        if (m.sound < 0 || m.sound >= MAX_SOUNDS)
            return;
        Sound &snd = s->sounds[m.sound];
        if (snd.state.load(std::memory_order_acquire) != READY)
            return;
        Voice *v = nullptr;
        for (auto &x : s->voices)
            if (!x.handle) {
                v = &x;
                break;
            }
        if (!v) {
            s->dropped.fetch_add(1, std::memory_order_relaxed);
            return;
        }
        v->handle = m.handle;
        v->sound = m.sound;
        v->data = snd.data;
        v->n = snd.n;
        v->i16 = snd.i16;
        v->loop = m.flag != 0;
        i64 xf = (i64)(LOOP_XF_S * RATE);
        v->xf = (v->loop && v->n > 4 * xf) ? xf : 0;
        v->pos = (double)(m.frame < 0 ? 0 : (m.frame >= v->n ? (v->n ? v->n - 1 : 0) : m.frame));
        v->speed = m.speed;
        v->gain = v->gnow = m.a;
        v->stopping = v->paused = 0;
        if (m.b > 0.0f) {
            v->gate = 0.0f;
            v->target = 1.0f;
            v->step = 1.0f / ((float)RATE * m.b);
        } else {
            v->gate = v->target = 1.0f;
            v->step = 0.0f;
        }
        v->tail = (m.c > 0.0f && !v->loop) ? m.c * RATE : 0.0f;
        snd.users.fetch_add(1, std::memory_order_relaxed);
        return;
    }
    if (m.op == UNLOAD) {
        if (m.sound < 0 || m.sound >= MAX_SOUNDS)
            return;
        for (auto &v : s->voices)   // (Python only unloads a sound nothing plays)
            if (v.handle && v.sound == m.sound)
                free_voice(s, v);
        int ready = READY;
        s->sounds[m.sound].state.compare_exchange_strong(ready, RELEASED,
                                                         std::memory_order_acq_rel);
        return;
    }
    for (auto &v : s->voices) {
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

// one block of the mix into out (frames * 2 floats): the whole audio thread's work
void mix(State *s, float *out, int frames) {
    memset(out, 0, sizeof(float) * (size_t)frames * CH);
    // commands first, a bounded number per block
    u32 t = s->tail.load(std::memory_order_relaxed);
    for (int k = 0; k < MAX_CMDS_PER_BLOCK; ++k) {
        if (t == s->head.load(std::memory_order_acquire))
            break;
        apply(s, s->q[t % QUEUE]);
        s->tail.store(++t, std::memory_order_release);
    }
    for (auto &kill : s->kills) {
        u32 h = kill.load(std::memory_order_acquire);
        if (!h)
            continue;
        for (auto &v : s->voices)
            if (v.handle == h) {
                v.stopping = 1;
                ramp_to(v, 0.0f, FADE_S);
            }
        kill.store(0, std::memory_order_release);
    }
    int active = 0;
    for (auto &v : s->voices) {
        if (!v.handle)
            continue;
        if (v.stopping && (v.gate <= 0.0f || v.paused)) {
            free_voice(s, v);
            continue;
        }
        if (v.paused && v.gate <= 0.0f) {   // held where it is, silent
            ++active;
            continue;
        }
        float g0 = v.gnow, g1 = v.gain;
        float dg = (g1 - g0) / (float)frames;
        double p = v.pos;
        bool unit = v.speed == 1.0;
        for (int i = 0; i < frames; ++i) {
            if (!v.loop && p >= (double)v.n)
                break;
            float g = v.gate;
            if (g != v.target) {
                g = v.target > g ? (g + v.step > v.target ? v.target : g + v.step)
                                 : (g - v.step < v.target ? v.target : g - v.step);
                v.gate = g;
            }
            float env = g * (g0 + dg * (float)(i + 1));
            if (v.tail > 0.0f) {
                float left = (float)((double)v.n - p);
                if (left < v.tail)
                    env *= clampf(left / v.tail, 0.0f, 1.0f);
            }
            float l, r;
            if (unit) {
                i64 k = (i64)p;
                l = at(v, k, 0);
                r = at(v, k, 1);
            } else {
                i64 k = (i64)p;
                float f = (float)(p - (double)k);
                l = at(v, k, 0) + (at(v, k + 1, 0) - at(v, k, 0)) * f;
                r = at(v, k, 1) + (at(v, k + 1, 1) - at(v, k, 1)) * f;
            }
            out[2 * i] += l * env;
            out[2 * i + 1] += r * env;
            p = wrap(v, p + v.speed);
            if (v.stopping && v.gate <= 0.0f)
                break;
        }
        v.gnow = g1;
        v.pos = p;
        if ((!v.loop && p >= (double)v.n) || (v.stopping && v.gate <= 0.0f))
            free_voice(s, v);
        else
            ++active;
    }
    // the volume (its slider glides over the block), then held inside full scale
    float m0 = s->master_now, m1 = s->master.load(std::memory_order_relaxed);
    float dm = (m1 - m0) / (float)frames;
    float pk = 0.0f;
    for (int i = 0; i < frames; ++i) {
        float m = m0 + dm * (float)(i + 1);
        for (int c = 0; c < CH; ++c) {
            float x = out[2 * i + c] * m;
            if (!finite_f(x))
                x = 0.0f;
            x = clampf(x, -1.0f, 1.0f);
            out[2 * i + c] = x;
            float a = x < 0 ? -x : x;
            if (a > pk)
                pk = a;
        }
    }
    s->master_now = m1;
    s->peak.store(pk, std::memory_order_relaxed);
    s->active.store(active, std::memory_order_relaxed);
    s->callbacks.fetch_add(1, std::memory_order_relaxed);
    s->frames.fetch_add(frames, std::memory_order_relaxed);
}

void on_data(ma_device *dev, void *out, const void *, ma_uint32 frames) {
    mix((State *)dev->pUserData, (float *)out, (int)frames);
}

void on_note(const ma_device_notification *n) {
    State *s = (State *)n->pDevice->pUserData;
    if (n->type == ma_device_notification_type_stopped ||
        n->type == ma_device_notification_type_interruption_began)
        s->running.store(0, std::memory_order_release);
    else if (n->type == ma_device_notification_type_started ||
             n->type == ma_device_notification_type_interruption_ended)
        s->running.store(1, std::memory_order_release);
}

bool push(const Cmd &m) {
    State *s = S();
    u32 h = s->head.load(std::memory_order_relaxed);
    if (h - s->tail.load(std::memory_order_acquire) >= (u32)QUEUE) {
        s->dropped.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    s->q[h % QUEUE] = m;
    s->head.store(h + 1, std::memory_order_release);
    return true;
}

// with no device running: what's queued is applied here, and every voice and sound let go
void reset(State *s) {
    u32 t = s->tail.load(std::memory_order_relaxed);
    while (t != s->head.load(std::memory_order_acquire)) {
        apply(s, s->q[t % QUEUE]);
        s->tail.store(++t, std::memory_order_release);
    }
    for (auto &v : s->voices)
        if (v.handle)
            free_voice(s, v);
    for (auto &k : s->kills)
        k.store(0, std::memory_order_relaxed);
    for (auto &snd : s->sounds) {
        int ready = READY;
        snd.state.compare_exchange_strong(ready, RELEASED, std::memory_order_acq_rel);
        snd.users.store(0, std::memory_order_relaxed);
    }
    s->peak.store(0.0f, std::memory_order_relaxed);
    s->active.store(0, std::memory_order_relaxed);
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

}  // namespace

OB_API int ob_eng_abi() { return ABI; }

// Open the playback stream: `name` a device's name (UTF-8; NULL or "" = the default),
// `null_backend` 1 = no real device (a timer pulls the mix: tests), `period_ms` the block.
// 0 = playing; < 0 = not (-2 no such device, -3 it wouldn't open). Opening again closes first.
OB_API int ob_eng_open(const char *name, int null_backend, int period_ms) {
    State *s = S();
    if (s->open) {
        ma_device_uninit(&s->dev);
        ma_context_uninit(&s->ctx);
        s->open = 0;
    }
    s->running.store(0, std::memory_order_release);
    reset(s);
    s->epoch.fetch_add(1, std::memory_order_acq_rel);
    ma_backend nul[] = {ma_backend_null};
    if (ma_context_init(null_backend ? nul : nullptr, null_backend ? 1 : 0, nullptr, &s->ctx) !=
        MA_SUCCESS)
        return -3;
    ma_device_config cfg = ma_device_config_init(ma_device_type_playback);
    ma_device_id id;
    if (name && *name && !null_backend) {
        ma_device_info *outs = nullptr;
        ma_uint32 n_out = 0;
        if (ma_context_get_devices(&s->ctx, &outs, &n_out, nullptr, nullptr) != MA_SUCCESS) {
            ma_context_uninit(&s->ctx);
            return -3;
        }
        int found = -1;
        for (ma_uint32 i = 0; i < n_out && found < 0; ++i)
            if (same_name(outs[i].name, name))
                found = (int)i;
        // a name one list cut short (some hosts stop at 31 or 63 characters)
        size_t len = strlen(name);
        for (ma_uint32 i = 0; i < n_out && found < 0 && len >= 24; ++i) {
            size_t m = strlen(outs[i].name);
            if (m >= 24 && (m < len ? strncmp(outs[i].name, name, m) == 0
                                    : strncmp(outs[i].name, name, len) == 0))
                found = (int)i;
        }
        if (found < 0) {
            ma_context_uninit(&s->ctx);
            return -2;
        }
        id = outs[found].id;
        cfg.playback.pDeviceID = &id;
    }
    cfg.playback.format = ma_format_f32;
    cfg.playback.channels = CH;
    cfg.sampleRate = RATE;
    cfg.periodSizeInMilliseconds = (ma_uint32)(period_ms > 0 && period_ms <= 200 ? period_ms : 10);
    cfg.performanceProfile = ma_performance_profile_low_latency;
    cfg.dataCallback = on_data;
    cfg.notificationCallback = on_note;
    cfg.pUserData = s;
    cfg.noClip = MA_TRUE;   // (mix() holds it inside full scale itself)
    if (ma_device_init(&s->ctx, &cfg, &s->dev) != MA_SUCCESS) {
        ma_context_uninit(&s->ctx);
        return -3;
    }
    s->open = 1;
    s->rate.store((int)s->dev.playback.internalSampleRate, std::memory_order_relaxed);
    if (ma_device_start(&s->dev) != MA_SUCCESS) {
        ma_device_uninit(&s->dev);
        ma_context_uninit(&s->ctx);
        s->open = 0;
        return -3;
    }
    s->running.store(1, std::memory_order_release);
    return 0;
}

// Close the stream (waits for its thread), then let go of every voice and sound.
OB_API void ob_eng_close() {
    State *s = S();
    if (s->open) {
        ma_device_uninit(&s->dev);
        ma_context_uninit(&s->ctx);
        s->open = 0;
    }
    s->running.store(0, std::memory_order_release);
    reset(s);
    s->epoch.fetch_add(1, std::memory_order_acq_rel);
}

OB_API int ob_eng_running() { return S()->running.load(std::memory_order_acquire); }
OB_API int ob_eng_epoch() { return S()->epoch.load(std::memory_order_acquire); }
OB_API int ob_eng_device_rate() { return S()->rate.load(std::memory_order_relaxed); }

// Register a sound: `frames` frames of interleaved stereo at 48 kHz, float32 (i16 = 0) or
// int16 (i16 = 1). Not copied: the caller keeps it alive until ob_eng_state says RELEASED.
// Returns its id (>= 0), or -1 (a bad call, or no room).
OB_API int ob_eng_load(const void *data, i64 frames, int i16) {
    if (!data || frames <= 0 || frames > ((i64)1 << 40) || (i16 != 0 && i16 != 1))
        return -1;
    State *s = S();
    for (int k = 0; k < MAX_SOUNDS; ++k) {
        Sound &snd = s->sounds[k];
        if (snd.state.load(std::memory_order_acquire) != FREE)
            continue;
        snd.data = data;
        snd.n = frames;
        snd.i16 = i16;
        snd.users.store(0, std::memory_order_relaxed);
        snd.state.store(READY, std::memory_order_release);
        return k;
    }
    return -1;
}

// Let go of a sound (after every play of it queued so far). 1 = queued.
OB_API int ob_eng_unload(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return 0;
    Cmd m{};
    m.op = UNLOAD;
    m.sound = sound;
    return push(m);
}

// A sound's state (FREE 0, READY 1, RELEASED 2), and FREE again once Python forgets it.
OB_API int ob_eng_state(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return -1;
    return S()->sounds[sound].state.load(std::memory_order_acquire);
}

OB_API int ob_eng_users(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return -1;
    return S()->sounds[sound].users.load(std::memory_order_relaxed);
}

// The audio thread let go of it: its slot can take another sound. 1 = done.
OB_API int ob_eng_forget(int sound) {
    if (sound < 0 || sound >= MAX_SOUNDS)
        return 0;
    int rel = RELEASED;
    return S()->sounds[sound].state.compare_exchange_strong(rel, FREE,
                                                            std::memory_order_acq_rel);
}

// Play `sound` as voice `handle` (non-zero, the caller's own count). 1 = queued.
OB_API int ob_eng_play(u32 handle, int sound, float gain, int loop, i64 start, float fade_in,
                       float fade_out, double speed) {
    if (!handle || sound < 0 || sound >= MAX_SOUNDS || !finite_f(gain) || !finite_f(fade_in) ||
        !finite_f(fade_out) || !finite_d(speed) || speed < 0.25 || speed > 4.0 || start < 0)
        return 0;
    Cmd m{};
    m.op = PLAY;
    m.handle = handle;
    m.sound = sound;
    m.flag = loop != 0;
    m.frame = start;
    m.a = clampf(gain, 0.0f, MAX_GAIN);
    m.b = clampf(fade_in, 0.0f, 60.0f);
    m.c = clampf(fade_out, 0.0f, 60.0f);
    m.speed = speed;
    return push(m);
}

// Stop voice `handle` (0: every one) over `fade` seconds (at least 10 ms).
OB_API int ob_eng_stop(u32 handle, float fade) {
    if (!finite_f(fade))
        return 0;
    Cmd m{};
    m.op = STOP;
    m.handle = handle;
    m.a = clampf(fade, 0.0f, 60.0f);
    return push(m);
}

OB_API int ob_eng_pause(u32 handle, int paused) {
    Cmd m{};
    m.op = PAUSE;
    m.handle = handle;
    m.flag = paused != 0;
    return push(m);
}

// Jump to `frac` (0..1) of the way through.
OB_API int ob_eng_seek(u32 handle, float frac) {
    if (!handle || !finite_f(frac))
        return 0;
    Cmd m{};
    m.op = SEEK;
    m.handle = handle;
    m.a = clampf(frac, 0.0f, 1.0f);
    return push(m);
}

OB_API int ob_eng_gain(u32 handle, float gain) {
    if (!handle || !finite_f(gain))
        return 0;
    Cmd m{};
    m.op = GAIN;
    m.handle = handle;
    m.a = clampf(gain, 0.0f, MAX_GAIN);
    return push(m);
}

// Source frames per output frame (0.25..4), read with a straight line between frames.
OB_API int ob_eng_speed(u32 handle, double speed) {
    if (!handle || !finite_d(speed) || speed < 0.25 || speed > 4.0)
        return 0;
    Cmd m{};
    m.op = SPEED;
    m.handle = handle;
    m.speed = speed;
    return push(m);
}

// Fade voice `handle` out at once, from any thread (the Python audio thread too): no queue,
// no lock. 1 = noted, 0 = every slot busy (the next block frees them).
OB_API int ob_eng_kill(u32 handle) {
    if (!handle)
        return 0;
    State *s = S();
    for (auto &k : s->kills) {
        u32 free_ = 0;
        if (k.compare_exchange_strong(free_, handle, std::memory_order_acq_rel))
            return 1;
    }
    return 0;
}

// The stream's volume (0..16), glided over the next block.
OB_API void ob_eng_master(float v) {
    if (finite_f(v))
        S()->master.store(clampf(v, 0.0f, MAX_GAIN), std::memory_order_relaxed);
}

OB_API float ob_eng_peak() { return S()->peak.load(std::memory_order_relaxed); }
OB_API int ob_eng_voices() { return S()->active.load(std::memory_order_relaxed); }

// [blocks mixed, frames mixed, commands or plays dropped (queue full, no voice free)]
OB_API void ob_eng_stats(i64 *out) {
    if (!out)
        return;
    State *s = S();
    out[0] = s->callbacks.load(std::memory_order_relaxed);
    out[1] = s->frames.load(std::memory_order_relaxed);
    out[2] = s->dropped.load(std::memory_order_relaxed);
}

// The mix with no device: one block into `out` (frames * 2 floats), on the caller's thread.
// Refused (-1) while a stream is open, which runs it on its own thread.
OB_API int ob_eng_render(float *out, int frames) {
    State *s = S();
    if (s->open || !out || frames <= 0 || frames > MAX_BLOCK)
        return -1;
    mix(s, out, frames);
    return 0;
}
