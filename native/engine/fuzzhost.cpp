// Stress host for obengine: the fuzz DLL (any undefined behaviour a fault) on miniaudio's
// null backend, its own audio thread mixing, while
//   - one thread (the "Python" side, as nativeengine.py's lock makes it) sends random and
//     hostile commands, loads and unloads sounds, renders offline and closes and reopens the
//     stream mid-sound (a device going away),
//   - two more call what the Python audio thread may (kill, master, peak, voices, running).
// Every sound sits right before a page nobody may touch, so a read past its end is a crash;
// a sound the DLL says it let go of has all its pages locked at once, so a read after that
// is a crash too. Checks the mix stays finite and inside full scale.
// scripts/buildtools/fuzz_engine.py runs it.
//
//   fuzzhost <obengine_fuzz.dll> <seconds> <seed>         exit 0 = clean
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <atomic>
#include <thread>

typedef int64_t i64;
typedef uint32_t u32;

typedef int (*abi_t)();
typedef int (*open_t)(const char *, int, int);
typedef void (*close_t)();
typedef int (*int0_t)();
typedef int (*load_t)(const void *, i64, int);
typedef int (*int1_t)(int);
typedef int (*play_t)(u32, int, float, int, i64, float, float, double);
typedef int (*stop_t)(u32, float);
typedef int (*pause_t)(u32, int);
typedef int (*seek_t)(u32, float);
typedef int (*speed_t)(u32, double);
typedef int (*kill_t)(u32);
typedef void (*master_t)(float);
typedef float (*peak_t)();
typedef void (*stats_t)(i64 *);
typedef int (*render_t)(float *, int);

static abi_t abi;
static open_t eopen;
static close_t eclose;
static int0_t running, epoch, voices;
static load_t load;
static int1_t unload, state, users, forget;
static play_t play;
static stop_t stop;
static pause_t pause_;
static seek_t seek, gain_;
static speed_t speed;
static kill_t kill;
static master_t master;
static peak_t peak;
static stats_t stats;
static render_t render;

static std::atomic<int> failed{0};
static std::atomic<int> done{0};

static void fail(const char *what) {
    if (!failed.exchange(1))
        fprintf(stderr, "FAIL: %s\n", what);
}

struct Rng {
    uint64_t s;
    u32 next() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        return (u32)(s >> 11);
    }
    int below(int n) { return (int)(next() % (u32)n); }
    float unit() { return (float)(next() & 0xFFFFFF) / (float)0x1000000; }
    float hostile() {
        switch (below(12)) {
        case 0: return NAN;
        case 1: return INFINITY;
        case 2: return -INFINITY;
        case 3: return 1e30f;
        case 4: return -1.0f;
        case 5: return 1e-40f;
        default: return unit() * 2.0f;
        }
    }
};

// a sound: its frames end right at a page nobody may touch
struct Buf {
    char *base = nullptr;
    size_t span = 0;     // the readable pages
    void *data = nullptr;
    i64 frames = 0;
    int i16 = 0;
    int id = -1;         // the DLL's id while loaded
};

static SYSTEM_INFO si;

static void make(Buf &b, Rng &r) {
    b.i16 = r.below(2);
    b.frames = 1 + r.below(r.below(4) ? 4000 : 200000);
    size_t bytes = (size_t)b.frames * 2 * (b.i16 ? 2 : 4);
    size_t page = si.dwPageSize;
    b.span = (bytes + page - 1) / page * page;
    b.base = (char *)VirtualAlloc(nullptr, b.span + page, MEM_RESERVE | MEM_COMMIT,
                                  PAGE_READWRITE);
    if (!b.base) {
        fail("VirtualAlloc");
        return;
    }
    DWORD old;
    VirtualProtect(b.base + b.span, page, PAGE_NOACCESS, &old);
    b.data = b.base + b.span - bytes;
    if (b.i16) {
        int16_t *p = (int16_t *)b.data;
        for (i64 k = 0; k < b.frames * 2; ++k)
            p[k] = (int16_t)(r.next() & 0xFFFF);
    } else {
        float *p = (float *)b.data;
        for (i64 k = 0; k < b.frames * 2; ++k)
            p[k] = r.below(50) ? r.unit() * 2 - 1 : r.hostile();
    }
}

static void lock(Buf &b) {   // the DLL let go: any read now is a crash
    DWORD old;
    VirtualProtect(b.base, b.span, PAGE_NOACCESS, &old);
}

static void drop(Buf &b) {
    VirtualFree(b.base, 0, MEM_RELEASE);
    b = Buf();
}

constexpr int NB = 48;
static std::atomic<u32> last_handle{0};

static void python_side(double secs, uint64_t seed) {
    Rng r{seed * 0x9E3779B97F4A7C15ull + 1};
    static Buf bufs[NB];
    for (auto &b : bufs)
        make(b, r);
    u32 h = 0;
    float blk[2 * 4096];
    DWORD t0 = GetTickCount();
    bool open = eopen(nullptr, 1, 1 + r.below(20)) == 0;
    if (!open)
        fail("the null backend wouldn't open");
    while (GetTickCount() - t0 < secs * 1000 && !failed.load()) {
        int op = r.below(100);
        Buf &b = bufs[r.below(NB)];
        if (op < 30) {   // play (loading it first if it isn't)
            if (b.id < 0)
                b.id = load(b.data, b.frames, b.i16);
            if (b.id >= 0) {
                ++h;
                if (!h)
                    ++h;
                bool hostile = r.below(10) == 0;
                play(h, b.id, hostile ? r.hostile() : r.unit(), r.below(2),
                     r.below(4) ? r.below((int)b.frames) : (i64)r.next() - 100,
                     hostile ? r.hostile() : r.unit() * 0.05f,
                     hostile ? r.hostile() : r.unit() * 0.2f,
                     hostile ? (double)r.hostile() * 3 : 0.25 + r.unit() * 3.75);
                last_handle.store(h);
            }
        } else if (op < 40) {
            stop(r.below(8) ? h - r.below(4) : 0, r.below(5) ? r.unit() * 0.1f : r.hostile());
        } else if (op < 46) {
            pause_(h - r.below(4), r.below(2));
        } else if (op < 52) {
            seek(h - r.below(4), r.below(6) ? r.unit() : r.hostile());
        } else if (op < 58) {
            gain_(h - r.below(4), r.below(6) ? r.unit() : r.hostile());
        } else if (op < 62) {
            speed(h - r.below(4), r.below(6) ? 0.25 + r.unit() * 3.75 : (double)r.hostile());
        } else if (op < 72) {   // let go of a sound nothing plays, as nativeengine does
            if (b.id >= 0 && users(b.id) == 0)
                unload(b.id);
        } else if (op < 80) {   // a let-go sound: locked, freed, made again
            if (b.id >= 0 && state(b.id) == 2) {
                if (!forget(b.id))
                    fail("forget refused a released sound");
                lock(b);
                Sleep(0);
                drop(b);
                make(b, r);
            }
        } else if (op < 83) {   // the device goes away mid-sound, comes back
            eclose();
            open = false;
            for (auto &x : bufs)   // everything was let go of
                if (x.id >= 0) {
                    if (state(x.id) != 2)
                        fail("a sound not released by close");
                    forget(x.id);
                    lock(x);
                    drop(x);
                    make(x, r);
                }
            if (r.below(2)) {   // offline for a while: the mix runs here
                for (int k = 0; k < 20; ++k) {
                    int n = r.below(8) ? 1 + r.below(4096) : (r.below(2) ? 0 : -5);
                    if (render(blk, n) == 0)
                        for (int i = 0; i < 2 * n; ++i)
                            if (!(blk[i] >= -1.0f && blk[i] <= 1.0f))
                                fail("the offline mix left full scale");
                }
                if (render(nullptr, 64) == 0 || render(blk, 1 << 20) == 0)
                    fail("a bad render was accepted");
            }
            open = eopen(r.below(10) ? nullptr : "no such device", 1, 1 + r.below(20)) == 0;
            if (!open && eopen(nullptr, 1, 10) == 0)
                open = true;
            if (!open)
                fail("the null backend wouldn't reopen");
        } else if (op < 85) {   // nonsense ids
            load(nullptr, r.below(100), 0);
            load(b.data, -1, 0);
            load(b.data, b.frames, 3);
            state(-1);
            state(1 << 20);
            unload(-7);
            forget(5000);
            play(1, 5000, 1, 0, 0, 0, 0, 1);
        } else {
            Sleep(r.below(3));
        }
        if (!open && render(blk, 64) != 0)
            fail("offline render refused with no device");
    }
    eclose();
    for (auto &b : bufs) {
        if (b.id >= 0) {
            if (state(b.id) != 2)
                fail("a sound not released at the end");
            forget(b.id);
        }
        lock(b);
        drop(b);
    }
}

static void audio_side(uint64_t seed) {
    Rng r{seed * 31 + 7};
    while (!done.load() && !failed.load()) {
        int op = r.below(6);
        if (op == 0)
            kill(last_handle.load() - r.below(4));
        else if (op == 1)
            master(r.below(5) ? r.unit() * 2 : r.hostile());
        else if (op == 2) {
            float p = peak();
            if (!(p >= 0.0f && p <= 1.0f))
                fail("peak outside full scale");
        } else if (op == 3) {
            int v = voices();
            if (v < 0 || v > 64)
                fail("voice count");
        } else if (op == 4) {
            i64 st[3];
            stats(st);
            running();
            epoch();
        } else {
            std::this_thread::yield();
        }
    }
}

#define GET(var, type, name)                                     \
    var = (type)(void *)GetProcAddress(dll, name);               \
    if (!var) {                                                  \
        fprintf(stderr, "no %s in the DLL\n", name);             \
        return 2;                                                \
    }

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "fuzzhost <obengine_fuzz.dll> <seconds> <seed>\n");
        return 2;
    }
    GetSystemInfo(&si);
    HMODULE dll = LoadLibraryA(argv[1]);
    if (!dll) {
        fprintf(stderr, "can't load %s\n", argv[1]);
        return 2;
    }
    GET(abi, abi_t, "ob_eng_abi");
    GET(eopen, open_t, "ob_eng_open");
    GET(eclose, close_t, "ob_eng_close");
    GET(running, int0_t, "ob_eng_running");
    GET(epoch, int0_t, "ob_eng_epoch");
    GET(voices, int0_t, "ob_eng_voices");
    GET(load, load_t, "ob_eng_load");
    GET(unload, int1_t, "ob_eng_unload");
    GET(state, int1_t, "ob_eng_state");
    GET(users, int1_t, "ob_eng_users");
    GET(forget, int1_t, "ob_eng_forget");
    GET(play, play_t, "ob_eng_play");
    GET(stop, stop_t, "ob_eng_stop");
    GET(pause_, pause_t, "ob_eng_pause");
    GET(seek, seek_t, "ob_eng_seek");
    GET(gain_, seek_t, "ob_eng_gain");
    GET(speed, speed_t, "ob_eng_speed");
    GET(kill, kill_t, "ob_eng_kill");
    GET(master, master_t, "ob_eng_master");
    GET(peak, peak_t, "ob_eng_peak");
    GET(stats, stats_t, "ob_eng_stats");
    GET(render, render_t, "ob_eng_render");
    if (abi() != 1) {
        fprintf(stderr, "ABI %d\n", abi());
        return 2;
    }
    double secs = atof(argv[2]);
    uint64_t seed = (uint64_t)strtoull(argv[3], nullptr, 10);
    std::thread a(audio_side, seed), b(audio_side, seed + 1);
    python_side(secs, seed);
    done.store(1);
    a.join();
    b.join();
    i64 st[3];
    stats(st);
    printf("blocks %lld, frames %lld, dropped %lld\n", (long long)st[0], (long long)st[1],
           (long long)st[2]);
    if (failed.load())
        return 1;
    if (st[0] < 10) {
        fprintf(stderr, "FAIL: the audio thread hardly ran (%lld blocks)\n", (long long)st[0]);
        return 1;
    }
    return 0;
}
