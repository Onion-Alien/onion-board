// Stress host for obengine: the fuzz DLL (any undefined behaviour a fault), its three lanes
// on miniaudio's null backend or pulled, while
//   - one thread (the "Python" side, as nativeengine.py's lock makes it) sends random and
//     hostile commands and settings to every lane, loads and unloads sounds, renders the
//     pulled lanes and closes, pulls and reopens lanes mid-sound (a device going away),
//   - one thread per lane pushes the radio, the mic and captured programs into its rings
//     (the radio's, the mic's and the capture threads), in bursts, with gaps and stops,
//   - two more call what the Python audio threads may (kill, active, peak, voices,
//     running, ring stats),
//   - one stands in for the mic effect and for Python's side of the mic pump: it publishes
//     hostile clean mic into a fake ring file (junk, NaN, positions out of range, another
//     publisher or rate, stalls), takes the pump's blocks and hands back inserts (some
//     garbage, some late, some for blocks that never were), while the "Python" thread
//     starts and stops the pump and pulls, opens and closes its lane under it,
//   - one drives the voice chain on its own chains and effects (obvoice.cpp's ob_vc_* and
//     ob_vfx_*): hostile rates, any setting across its slider's range (Echo's delay and
//     Helmet's size far past it too), NaN, banks with bad tags, layers, resets and blocks
//     of any length.
// Every sound sits right before a page nobody may touch, so a read past its end is a crash;
// a sound the DLL says it let go of has all its pages locked at once, so a read after that
// is a crash too. Checks every mix it renders stays finite and inside full scale.
// tools/buildtools/fuzz_engine.py runs it.
//
//   fuzzhost <obengine_fuzz.dll> <seconds> <seed>         exit 0 = clean
//
// Also builds on Linux (tools/buildtools/build_engine.py --tsan), against the engine under
// ThreadSanitizer: the few Windows calls below are stood in for with their POSIX equivalents.
#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <dlfcn.h>
#include <sched.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef void *HMODULE;
typedef unsigned long DWORD;
struct SYSTEM_INFO {
    DWORD dwPageSize;
};
enum { MEM_COMMIT = 0, MEM_RESERVE = 0, MEM_RELEASE = 0 };
enum { PAGE_READWRITE = PROT_READ | PROT_WRITE, PAGE_NOACCESS = PROT_NONE };

static void GetSystemInfo(SYSTEM_INFO *s) { s->dwPageSize = (DWORD)sysconf(_SC_PAGESIZE); }
static unsigned long long GetTickCount64() {   // (the engine's tick_ms clock)
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (unsigned long long)t.tv_sec * 1000 + (unsigned long long)t.tv_nsec / 1000000;
}
static DWORD GetTickCount() { return (DWORD)GetTickCount64(); }
static void Sleep(DWORD ms) {
    if (ms)
        usleep((useconds_t)ms * 1000);
    else
        sched_yield();
}
static HMODULE LoadLibraryA(const char *path) { return dlopen(path, RTLD_NOW); }
#define GetProcAddress dlsym
static void *VirtualAlloc(void *, size_t bytes, int, int prot) {
    void *p = mmap(nullptr, bytes, prot, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return p == MAP_FAILED ? nullptr : p;
}
static int VirtualProtect(void *p, size_t bytes, int prot, DWORD *) {
    return mprotect(p, bytes, prot) == 0;
}
#endif
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <atomic>
#include <thread>

typedef int64_t i64;
typedef uint32_t u32;
typedef uint64_t u64;

// the ways there are to open the default device (ob_eng_open_ways, less its last)
#if defined(_WIN32)
constexpr unsigned EVERY_WAY = 31;
#else
constexpr unsigned EVERY_WAY = 15;
#endif
constexpr int LANES = 11, RINGS = 35, ABI = 30;   // (3 outputs + 8 Also play on)

typedef int (*int0_t)();
typedef int (*open_t)(int, const char *, const char *, int, int, int, int);
typedef void (*lane_v_t)(int);
typedef int (*lane_i_t)(int);
typedef int (*load_t)(const void *, i64, int);
typedef int (*load_paged_t)(i64, i64, i64);
typedef int (*page_t)(int, i64, const float *, i64);
typedef void (*mixing_t)(uint64_t *);
typedef i64 (*page_misses_t)();
typedef int (*int1_t)(int);
typedef int (*play_t)(int, u32, int, float, int, i64, float, float, double);
typedef int (*hf_t)(int, u32, float);
typedef int (*pause_t)(int, u32, int);
typedef int (*speed_t)(int, u32, double);
typedef int (*line_t)(int, u32, const double *, int);
typedef int (*take_t)(int, float *, int, i64 *);
typedef int (*kill_t)(int, u32);
typedef int (*params_t)(int, const void *, int);
typedef void (*active_t)(int, int);
typedef int (*write_t)(int, int, const float *, int);
typedef void (*ring_end_t)(int, int, int);
typedef void (*ring_stats_t)(int, int, i64 *);
typedef float (*peak_t)(int);
typedef void (*stats_t)(int, i64 *);
typedef int (*render_t)(int, float *, int);
typedef int (*mp_start_t)(int, void *, i64);
typedef i64 (*mp_stop_t)();
typedef int (*mp_state_t)();
typedef int (*mp_live_t)();
typedef void (*mp_flags_t)(int, int, int);
typedef void (*mp_level_t)(int, const double *);
typedef void (*mp_gain_t)(float);
typedef void *(*vc_new_t)(int);
typedef int (*sound_voice_t)(int, void *);
typedef void (*open_fail_t)(unsigned);
typedef int (*lane_way_t)(int);
typedef int (*mp_resample_t)(int, const float *, int, float *, int, int);
typedef int (*mp_take_t)(float *, int, i64 *);
typedef int (*mp_insert_t)(i64, const float *, int);
typedef void (*mp_stats_t)(i64 *);
typedef int (*counters_t)(i64 *, int);
typedef int (*lane_counters_t)(int, i64 *, int);
typedef void (*vc_free_t)(void *);
typedef int (*vc_set_t)(void *, const int *, const double *, int, int);
typedef int (*vc_layer_t)(void *, int, const int *, const double *, int, int);
typedef int (*vc_bank_t)(void *, int, int, const i64 *, const i64 *, const int *,
                         const double *, int);
typedef int (*vc_run_t)(void *, float *, int);
typedef void *(*vfx_new_t)(int, int, const double *, int);
typedef int (*vfx_run_t)(void *, const double *, int, int, const float *, float *, int);
typedef int (*vfx_finish_t)(void *, const double *, int, const float *, const float *, float *,
                            int, double);
typedef double (*vfx_latency_t)(void *, const double *, int);
typedef int (*vfx_bank_t)(void *, const i64 *, const i64 *, const int *, const double *, int);
typedef void (*vfx_stats_t)(void *, i64 *);
typedef int (*meter_t)(int, float *);
typedef double (*since_t)(int);
typedef int (*where_t)(int, const u32 *, int, float *);
typedef void (*mp_clean_t)(int, int, float, double, int);
typedef void (*mp_clean_meter_t)(float *);
typedef int (*mp_rnnoise_t)(void *, void *, void *);
typedef int (*mp_deepfilter_t)(void *);
typedef int (*mp_clean_strong_err_t)();

// Minimal fake RNNoise and DeepFilterNet LADSPA plugin so fuzzing exercises Clean mic
// (including Strong's worker thread and lock-free SPSC rings) under UBSan / TSan.
struct FakeLadspa {
    unsigned long UniqueID;
    const char *Label;
    int Properties;
    const char *Name, *Maker, *Copyright;
    unsigned long PortCount;
    const void *PortDescriptors, *PortNames, *PortRangeHints;
    void *ImplementationData;
    void *(*instantiate)(const FakeLadspa *, unsigned long);
    void (*connect_port)(void *, unsigned long, float *);
    void (*activate)(void *);
    void (*run)(void *, unsigned long);
    void *run_adding, *set_run_adding_gain;
    void (*deactivate)(void *);
    void (*cleanup)(void *);
};
struct FakeDfInst {
    float *in = nullptr;
    float *out = nullptr;
};
static void *fake_rn_create(void *) { static int dummy = 1; return &dummy; }
static float fake_rn_frame(void *, float *out, const float *in) {
    for (int i = 0; i < 480; ++i)
        out[i] = in[i] * 0.9f;
    return 1.0f;
}
static void fake_rn_destroy(void *) {}
static void *fake_df_inst(const FakeLadspa *, unsigned long) {
    static FakeDfInst inst;
    return &inst;
}
static void fake_df_connect(void *h, unsigned long port, float *p) {
    FakeDfInst *f = (FakeDfInst *)h;
    if (port == 0)
        f->in = p;
    else if (port == 1)
        f->out = p;
}
static void fake_df_activate(void *) {}
static void fake_df_run(void *h, unsigned long n) {
    FakeDfInst *f = (FakeDfInst *)h;
    if (f->in && f->out)
        for (unsigned long i = 0; i < n; ++i)
            f->out[i] = f->in[i] * 0.5f;
}
static const FakeLadspa *fake_df_desc(unsigned long idx) {
    static const FakeLadspa d = {
        0, "deep_filter_mono", 0, "FakeDF", "Test", "MIT", 8,
        nullptr, nullptr, nullptr, nullptr,
        fake_df_inst, fake_df_connect, fake_df_activate, fake_df_run,
        nullptr, nullptr, nullptr, nullptr
    };
    return idx == 0 ? &d : nullptr;
}

static int0_t abi, params_size;
static open_t eopen;
static lane_v_t eclose;
static lane_i_t pull, running, epoch, voices;
static load_t load;
static int1_t unload, state, users, forget;
static play_t play;
static hf_t stop, seek, gain_;
static pause_t pause_;
static speed_t speed;
static line_t line_;
static take_t take_, tap_;
static kill_t kill;
static params_t params;
static active_t active;
static write_t write_;
static ring_end_t ring_end;
static ring_stats_t ring_stats;
static peak_t peak;
static meter_t meter;
static since_t since;
static where_t where;
static mp_clean_t mp_clean;
static mp_clean_meter_t mp_clean_meter;
static mp_rnnoise_t mp_rnnoise;
static mp_deepfilter_t mp_deepfilter;
static mp_clean_strong_err_t mp_clean_strong_err;
static stats_t stats;
static render_t render;
static mp_start_t mp_start;
static mp_stop_t mp_stop;
static mp_state_t mp_state;
static mp_live_t mp_live;
static mp_flags_t mp_flags;
static mp_level_t mp_level;
static mp_gain_t mp_gain;
static vc_new_t vc_new;
static sound_voice_t sound_voice;
static open_fail_t open_fail;
static lane_way_t open_way;
static void *svc[LANES], *svc_foreign;   // (a voice on the sounds: one per lane, never freed)
static mp_resample_t mp_resample;
static lane_v_t mp_hear;
static int0_t mp_howled;
static mp_take_t mp_take;
static mp_insert_t mp_insert;
static mp_stats_t mp_stats;
static counters_t counters;
static lane_counters_t lane_counters;
static load_paged_t load_paged;
static page_t page_;
static mixing_t mixing;
static page_misses_t page_misses;
static int0_t vfx_abi;
static vc_free_t vc_free, vfx_free;
static vc_set_t vc_set;
static vc_layer_t vc_layer;
static vc_bank_t vc_bank;
static vc_run_t vc_run;
static vc_free_t vc_reset_;
static vfx_new_t vfx_new;
static vfx_run_t vfx_run;
static vfx_finish_t vfx_finish;
static vfx_latency_t vfx_latency;
static vfx_bank_t vfx_bank;
static vfx_stats_t vfx_stats;
// the mic effect's ring file (micring's layout)
constexpr int RING_HEADER = 4096, RING_CAP = 1 << 16, RING_MIC_CAP = 1 << 15;
constexpr size_t RING_BYTES = RING_HEADER + (size_t)RING_CAP * 4 + (size_t)RING_MIC_CAP * 8;
static uint8_t *ring_file;
static bool pump_on = false;   // started and not stopped (the "Python" thread's own)
static int pump_lane = -1;

static std::atomic<int> failed{0};
static std::atomic<int> done{0};
static std::atomic<int> mode[LANES];   // 0 closed, 1 a null device, 2 pulled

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
    int gone = 0;        // asked to let go of: never played again (as nativeengine does)
    int paged = 0;       // loaded as a stream's seconds (float32 only), from frame `off`
    i64 off = 0;
};

constexpr i64 PAGE = 48000;   // (obengine.cpp's: a stream's decoded second)

// Second k of a paged buffer given to the DLL, or taken back.
static void set_page(Buf &b, i64 k, bool on) {
    i64 have = b.frames - k * PAGE;
    if (page_(b.id, k, on ? (const float *)b.data + k * PAGE * 2 : nullptr,
              have < PAGE ? have : PAGE) != 1)
        fail("a stream's second was refused");
}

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
#if defined(_WIN32)
    VirtualFree(b.base, 0, MEM_RELEASE);
#else
    munmap(b.base, b.span + si.dwPageSize);
#endif
    b = Buf();
}

static void check_mix(const float *x, int n, const char *what) {
    for (int i = 0; i < 2 * n; ++i)
        if (!(x[i] >= -1.0f && x[i] <= 1.0f)) {
            fail(what);
            return;
        }
}

// obengine.cpp's Params, field by field (checked against ob_eng_params_size)
struct Sos {
    int n, pad_;
    double c[8][5];
};
struct Params {
    int size, send_shape;
    float sounds, radio, aux[32], bus, mic, send, out;
    int mic_on, mic_gate, loud_bus, loud_send;
    float loud_ceiling;
    int loud_out, eq_sounds, eq_voice, eq_key;
    Sos eq;
    int dest_on, dest_key;
    float bass, comp;
    int dest_mono;
    Sos lp, bp, cut, ceil;
    float duck_db;
    int mono, limiter, safety, soft, pad_;
    double mono_coef[80];
    double mono_tune[3];
    double speed, pitch_st;
    int aa_n, pa_key;
    float aa[1023];
    int pad2_;
    Sos pa;
    double fx_k[6], fx_volume;
    int fx_on, fx_shelf_key;
    Sos fx_shelf, fx_crunch_lp;
    int fx_gen, bus_new;
    Sos fx_echo_lp, fx_rev_hp;
    float fx_os[48];
    struct Stage {
        u32 handle;
        int nfx;
        double speed, pitch_st, gain;
        int aa_n, pa_key;
        float aa[1023];
        int pad_;
        Sos pa;
        struct {
            double k[6], volume;
            int on, shelf_key;
            Sos shelf, crunch_lp;
        } fx[4];
    } stage[16];
    struct BusLive {
        double pitch_st;
        int pa_key, gen;
        Sos pa;
        double k[6], volume;
        int on, shelf_key;
        Sos shelf, crunch_lp;
    } live[2];
    int take;
    float take_radio;
    int tap;
    float sent, play_radio, play_aux[32];
    int out_late;
    int copies;
    int mic_apart, hear_sent;
};

// a filter: mostly gentle stable sections, now and then any numbers at all
static void make_sos(Rng &r, Sos &s) {
    s.n = r.below(4) ? r.below(9) : r.below(20) - 5;
    for (auto &row : s.c) {
        if (r.below(30)) {
            double rad = 0.2 + 0.79 * r.unit(), th = 3.14159 * r.unit();
            row[0] = 0.5 + r.unit();
            row[1] = (r.unit() - 0.5) * 2;
            row[2] = (r.unit() - 0.5);
            row[3] = -2 * rad * cos(th);
            row[4] = rad * rad;
        } else {
            for (double &c : row)
                c = r.below(3) ? (double)r.hostile() * 1e3 : (r.unit() - 0.5) * 8;
        }
    }
}

static std::atomic<u32> last_handle{0};

// Settings for a lane: mostly what Python sends, now and then any bytes at all (the DLL
// refuses or cleans them).
static void make_params(Rng &r, Params &p) {
    unsigned char *b = (unsigned char *)&p;
    if (r.below(8) == 0) {
        for (size_t i = 0; i < sizeof p; ++i)
            b[i] = (unsigned char)r.next();
        p.size = (int)sizeof p;
        return;
    }
    memset(&p, 0, sizeof p);
    p.size = (int)sizeof p;
    auto vol = [&](float top) { return r.below(12) ? r.unit() * top : r.hostile(); };
    p.send_shape = r.below(2);
    p.sounds = vol(3);
    p.radio = vol(2);
    for (float &a : p.aux)
        a = r.below(2) ? vol(2) : 0.0f;
    p.bus = r.below(2) ? 1.0f : vol(1);
    p.mic = vol(2);
    p.send = r.below(3) ? 1.0f : 0.0f;
    p.out = vol(3);
    p.mic_on = r.below(2), p.mic_gate = r.below(2);
    p.loud_bus = r.below(2), p.loud_send = r.below(2), p.loud_out = r.below(2);
    p.loud_ceiling = r.below(10) ? 0.3f + r.unit() * 0.7f : r.hostile();
    p.eq_sounds = r.below(2), p.eq_voice = r.below(2), p.eq_key = r.below(4);
    make_sos(r, p.eq);
    p.dest_on = r.below(2), p.dest_key = r.below(4), p.dest_mono = r.below(2);
    p.bass = vol(1), p.comp = vol(1);
    make_sos(r, p.lp), make_sos(r, p.bp), make_sos(r, p.cut), make_sos(r, p.ceil);
    p.duck_db = r.below(10) ? -r.unit() * 30 : r.hostile() * 100;
    p.mono = r.below(2), p.limiter = r.below(2), p.safety = r.below(2), p.soft = r.below(2);
    for (double &c : p.mono_coef)
        c = r.below(40) ? (r.unit() - 0.5) * 0.5 : (double)r.hostile();
    p.mono_tune[0] = -0.35, p.mono_tune[1] = -0.10, p.mono_tune[2] = 1.4125;
    if (r.below(10) == 0)
        p.mono_tune[r.below(3)] = r.hostile();
    // the live speed and pitch: mostly in range, now and then anything
    p.speed = r.below(3) ? 1.0 : (r.below(8) ? 0.025 + r.unit() * 39.975 : (double)r.hostile());
    p.pitch_st = r.below(3) ? 0.0 : (r.below(8) ? (r.unit() - 0.5) * 160 : (double)r.hostile());
    p.aa_n = r.below(3) ? 0 : (r.below(8) ? 2 * r.below(512) + 1 : r.below(2400) - 100);
    for (int k = 0; k < 1023; ++k)
        p.aa[k] = r.below(50) ? (r.unit() - 0.5) * 0.1f : r.hostile();
    p.pa_key = r.below(2) ? -1 : r.below(30000);
    make_sos(r, p.pa);
    // the live effects: mostly off or in range, now and then anything
    static const double top[6] = {18, 12, 1, 1, 1, 1};
    p.fx_on = r.below(3) != 0;
    for (int k = 0; k < 6; ++k)
        p.fx_k[k] = r.below(2) ? 0.0 : (r.below(10) ? r.unit() * top[k] : (double)r.hostile());
    p.fx_volume = r.below(2) ? 1.0 : (r.below(10) ? r.unit() * 4 : (double)r.hostile());
    p.fx_shelf_key = r.below(6);
    make_sos(r, p.fx_shelf);
    make_sos(r, p.fx_crunch_lp);
    p.fx_gen = r.below(3);
    make_sos(r, p.fx_echo_lp);
    if (r.below(4))   // (the echo's tone and the reverb's highpass: one section, usually)
        p.fx_echo_lp.n = 1;
    make_sos(r, p.fx_rev_hp);
    if (r.below(4))
        p.fx_rev_hp.n = 1;
    for (int k = 0; k < 48; ++k)
        p.fx_os[k] = r.below(50) ? (r.unit() - 0.2f) * 0.1f : r.hostile();
    // sounds with their own live stage: the last few played, mostly
    for (auto &e : p.stage) {
        if (r.below(2))
            continue;
        e.handle = r.below(8) ? last_handle.load() - r.below(6) : r.next();
        e.nfx = r.below(10) ? r.below(5) : r.below(20) - 5;
        e.speed = r.below(8) ? 0.5 + r.unit() * 1.5 : (double)r.hostile();
        e.pitch_st = r.below(3) ? 0.0 : (r.below(8) ? (r.unit() - 0.5) * 160 : (double)r.hostile());
        e.gain = r.below(8) ? r.unit() * 3 : (double)r.hostile();
        e.aa_n = r.below(3) ? 0 : (r.below(8) ? 2 * r.below(512) + 1 : r.below(2400) - 100);
        for (int k = 0; k < 1023; ++k)
            e.aa[k] = r.below(50) ? (r.unit() - 0.5) * 0.1f : r.hostile();
        e.pa_key = r.below(2) ? -1 : r.below(30000);
        make_sos(r, e.pa);
        for (auto &f : e.fx) {
            for (int k = 0; k < 6; ++k)
                f.k[k] = r.below(2) ? 0.0 : (r.below(10) ? r.unit() * top[k] : (double)r.hostile());
            f.volume = r.below(2) ? 1.0 : (r.below(10) ? r.unit() * 4 : (double)r.hostile());
            f.on = r.below(3) != 0;
            f.shelf_key = r.below(6);
            make_sos(r, f.shelf);
            make_sos(r, f.crunch_lp);
        }
    }
    // the radio's and the programs' live pitch and effects
    for (auto &e : p.live) {
        e.pitch_st = r.below(3) ? 0.0 : (r.below(8) ? (r.unit() - 0.5) * 160 : (double)r.hostile());
        e.pa_key = r.below(2) ? -1 : r.below(30000);
        e.gen = r.below(3);
        make_sos(r, e.pa);
        for (int k = 0; k < 6; ++k)
            e.k[k] = r.below(2) ? 0.0 : (r.below(10) ? r.unit() * top[k] : (double)r.hostile());
        e.volume = r.below(2) ? 1.0 : (r.below(10) ? r.unit() * 4 : (double)r.hostile());
        e.on = r.below(3) != 0;
        e.shelf_key = r.below(6);
        make_sos(r, e.shelf);
        make_sos(r, e.crunch_lp);
    }
    // a play take recorded from the lane (now and then anything)
    p.take = r.below(3) ? 0 : (r.below(10) ? 1 : (int)r.next());
    p.take_radio = r.below(10) ? r.unit() * 2 : r.hostile();
    // what the lane plays handed back, what's sent heard, the playing meter's gains
    p.tap = r.below(3) ? 0 : (r.below(10) ? 1 : (int)r.next());
    p.sent = r.below(10) ? r.unit() * 2 : r.hostile();
    p.play_radio = r.below(10) ? r.unit() * 2 : r.hostile();
    for (float &f : p.play_aux)
        f = r.below(10) ? r.unit() * 2 : r.hostile();
    p.out_late = r.below(2) ? 0 : (r.below(10) ? 1 : (int)r.next());
    p.copies = r.below(3) ? 0 : (r.below(10) ? (int)r.below(16) : (int)r.next());
}

constexpr int NB = 48;

// a volume line for voice h: mostly a real one (rising seconds, levels and bends in range),
// now and then too long, out of order or not numbers
static void send_line(Rng &r, int lane, u32 h) {
    static double pts[3 * 300];
    int n = r.below(8) ? 2 + r.below(10) : r.below(300);
    double t = 0.0;
    for (int k = 0; k < n; ++k) {
        bool hostile = r.below(20) == 0;
        t += r.unit() * 0.3;
        pts[3 * k] = hostile ? (double)r.hostile() : t;
        pts[3 * k + 1] = hostile ? (double)r.hostile() : r.unit();
        pts[3 * k + 2] = hostile ? (double)r.hostile() : (r.unit() - 0.5) * 2.0;
    }
    line_(lane, h, r.below(30) ? pts : nullptr, n);
}

static void python_side(double secs, uint64_t seed) {
    Rng r{seed * 0x9E3779B97F4A7C15ull + 1};
    static Buf bufs[NB];
    for (auto &b : bufs)
        make(b, r);
    u32 h = 0;
    static float blk[2 * 4096];
    static Params pbuf;
    const int psize = (int)sizeof(Params);
    DWORD t0 = GetTickCount();
    for (int k = 0; k < LANES; ++k) {
        if (r.below(2)) {
            unsigned fails = r.below(2) ? 0u : (unsigned)r.below(32);
            open_fail(fails);
            if ((fails & EVERY_WAY) == EVERY_WAY) {   // refused, twice: then it opens as ever
                for (int again = 0; again < 2; ++again)
                    if (eopen(k, nullptr, nullptr, 0, 1, 10, 1) == 0 || open_way(k) != -1)
                        fail("a lane opened with every way failing");
                open_fail(fails = 0);
            }
            if (eopen(k, nullptr, nullptr, 0, 1, 1 + r.below(20), 1) != 0)
                fail("the null backend wouldn't open");
            int way = open_way(k);
            if (way < 0 || ((fails >> way) & 1u) || (way > 0 && !((fails >> (way - 1)) & 1u)))
                fail("the lane opened a way it shouldn't have");
            open_fail(0);
            mode[k].store(1);
        } else {
            pull(k);
            mode[k].store(2);
        }
    }
    while (GetTickCount() - t0 < secs * 1000 && !failed.load()) {
        int op = r.below(100);
        int lane = r.below(LANES);
        Buf &b = bufs[r.below(NB)];
        if (op < 26) {   // play (loading it first if it isn't)
            if (b.id < 0) {
                b.paged = !b.i16 && r.below(3) == 0;
                if (b.paged) {   // a stream (or a slice of one): some of its seconds in
                    b.off = r.below(2) ? 0 : r.below((int)b.frames);
                    b.id = load_paged(b.frames - b.off, b.off, b.frames);
                    if (b.id >= 0)
                        for (i64 k = 0; k * PAGE < b.frames; ++k)
                            if (r.below(3))
                                set_page(b, k, true);
                } else {
                    b.id = load(b.data, b.frames, b.i16);
                }
                b.gone = 0;
            }
            if (b.id >= 0 && !b.gone) {
                ++h;
                if (!h)
                    ++h;
                bool hostile = r.below(10) == 0;
                if (r.below(3) == 0)   // its volume line first (F_LINE: 32)
                    send_line(r, lane, h);
                play(lane, h, b.id, hostile ? r.hostile() : r.unit(), r.below(64),
                     r.below(4) ? r.below((int)b.frames) : (i64)r.next() - 100,
                     hostile ? r.hostile() : r.unit() * 0.05f,
                     hostile ? r.hostile() : r.unit() * 0.2f,
                     hostile ? (double)r.hostile() * 3 : 0.25 + r.unit() * 3.75);
                last_handle.store(h);
            }
        } else if (op < 34) {
            stop(lane, r.below(8) ? h - r.below(4) : 0, r.below(5) ? r.unit() * 0.1f : r.hostile());
        } else if (op < 38) {
            pause_(lane, h - r.below(4), r.below(2));
        } else if (op < 42) {
            seek(lane, h - r.below(4), r.below(6) ? r.unit() : r.hostile());
        } else if (op < 46) {
            if (r.below(8) == 0) {   // a voice on the sounds on, off, or one made at another rate
                int k = r.below(4);
                if (sound_voice(lane, k == 0 ? nullptr : (k == 1 ? svc_foreign : svc[lane]))
                    != (k != 1))
                    fail("a voice on the sounds was refused, or one at another rate taken");
            } else {
                gain_(lane, h - r.below(4), r.below(6) ? r.unit() : r.hostile());
            }
        } else if (op < 48) {
            speed(lane, h - r.below(4), r.below(6) ? 0.25 + r.unit() * 3.75 : (double)r.hostile());
        } else if (op < 49 && r.below(2)) {   // a play take read off a lane (or asked wrongly)
            static float tk[2 * 20000];
            i64 dropped = 0;
            int want = r.below(20) ? r.below(20000) : r.below(40000) - 20000;
            (r.below(2) ? take_ : tap_)(lane, want <= 20000 && want >= 0 ? tk : nullptr, want,
                                        r.below(2) ? &dropped : nullptr);
        } else if (op < 49) {   // a playing voice's line dragged (or one for no voice at all)
            send_line(r, lane, r.below(8) ? h - r.below(4) : r.next());
        } else if (op < 53 && b.paged && b.id >= 0 && !b.gone) {   // a second comes or goes
            set_page(b, r.below((int)((b.frames + PAGE - 1) / PAGE)), r.below(2));
            if (r.below(10) == 0) {   // and nonsense
                if (page_(b.id, -1, nullptr, 0) || page_(b.id, 1 << 30, nullptr, 0) ||
                        page_(-3, 0, nullptr, 0) || page_(b.id, 0, (const float *)b.data, 0) ||
                        load_paged(0, 0, 10) >= 0 || load_paged(10, 5, 12) >= 0)
                    fail("a bad paged call was taken");
                uint64_t mx[LANES];
                mixing(mx);
                if (page_misses() < 0)
                    fail("a negative miss count");
            }
        } else if (op < 57) {   // let go of a sound nothing plays, as nativeengine does
            if (b.id >= 0 && !b.gone && users(b.id) == 0 && unload(b.id))
                b.gone = 1;
        } else if (op < 63) {   // a let-go sound: locked, freed, made again
            if (b.id >= 0 && state(b.id) == 2) {
                if (!forget(b.id))
                    fail("forget refused a released sound");
                lock(b);
                Sleep(0);
                drop(b);
                make(b, r);
            }
        } else if (op < 73) {   // new settings
            make_params(r, pbuf);
            params(lane, &pbuf, r.below(20) ? psize : psize - 4);
        } else if (op < 76) {   // the device goes away mid-sound, comes back (or pulled)
            if (pump_on && lane == pump_lane && r.below(10))
                lane = (lane + 1) % LANES;   // (now and then: the pump gets to send blocks)
            eclose(lane);
            mode[lane].store(0);
            if (lane == pump_lane)   // (it stopped the pump first)
                pump_on = false;
            bool all_closed = true;
            for (int k = 0; k < LANES; ++k)
                if (mode[k].load())
                    all_closed = false;
            if (all_closed)   // nothing can hold a sound that was asked to be let go of
                for (auto &x : bufs)
                    if (x.id >= 0 && x.gone && state(x.id) != 2)
                        fail("a sound not released with every lane closed");
            int how = r.below(3);
            if (how == 0) {
                pull(lane);
                mode[lane].store(2);
            } else if (how == 1) {
                bool ok = eopen(lane, r.below(10) ? nullptr : "no such device", nullptr, 0, 1,
                                1 + r.below(20), 1) == 0;
                if (!ok && eopen(lane, nullptr, nullptr, 0, 1, 10, 1) != 0)
                    fail("the null backend wouldn't reopen");
                mode[lane].store(1);
            }   // else: stays closed for a while
        } else if (op < 82) {   // a pulled lane mixed here
            int n = r.below(8) ? 1 + r.below(4096) : (r.below(2) ? 0 : -5);
            int res = render(lane, blk, n);
            bool pumped = lane == pump_lane && pump_on;   // the pump mixes it: nobody else may
            if (pumped && res == 0)
                fail("a lane the mic pump runs rendered here too");
            if (mode[lane].load() == 2 && n > 0 && res != 0 && !pumped)
                fail("a pulled lane refused to render");
            if (mode[lane].load() != 2 && res == 0)
                fail("a lane with a device rendered here");
            if (res == 0)
                check_mix(blk, n, "a rendered mix left full scale");
            if (render(lane, nullptr, 64) == 0 || render(lane, blk, 1 << 20) == 0)
                fail("a bad render was accepted");
        } else if (op < 83) {   // the mic pump starts or stops (or is asked wrongly)
            if (!pump_on) {
                i64 pos = (i64)__atomic_load_n((uint64_t *)(ring_file + 56), __ATOMIC_ACQUIRE);
                int pl = r.below(8) ? 0 : r.below(5) - 1;
                // (from Python's clean-mic frame, on its own clock (-1), or nonsense)
                int res = mp_start(pl, r.below(30) ? ring_file : nullptr,
                                   r.below(10) ? (r.below(3) ? pos : -1) : (i64)r.next() << 20);
                if (res == 0) {
                    pump_on = true;
                    pump_lane = pl;
                }
                else if (res == -2)
                    fail("the pump said it ran while it was stopped");
            } else if (r.below(40) == 0) {   // (it runs a while: blocks go out)
                if (mp_stop() < -1)
                    fail("the pump stopped at a negative clean-mic frame");
                pump_on = false;
                if (mp_state() != 0)
                    fail("the pump still ran after it was stopped");
            } else {
                if (mp_start(0, ring_file, 0) != -2)
                    fail("a second pump started");
            }
        } else if (op < 85) {   // a source stops or starts over
            ring_end(lane, r.below(RINGS + 2) - 1, 1 + r.below(2));
        } else if (op < 88) {   // nonsense
            load(nullptr, r.below(100), 0);
            load(b.data, -1, 0);
            load(b.data, b.frames, 3);
            state(-1);
            state(1 << 20);
            unload(-7);
            forget(5000);
            play(lane, 1, 5000, 1, 0, 0, 0, 0, 1);
            play(LANES, 1, 0, 1, 0, 0, 0, 0, 1);
            play(lane, 0, 0, 1, 0, 0, 0, 0, 1);
            params(-1, &pbuf, psize);
            params(lane, nullptr, psize);
            eopen(LANES + 2, nullptr, nullptr, 0, 1, 10, 1);
            pull(-2);
            eclose(LANES + 2);
        } else {
            Sleep(r.below(3));
        }
    }
    for (int k = 0; k < LANES; ++k) {
        eclose(k);
        mode[k].store(0);
    }
    pump_on = false;
    if (mp_state() != 0 || mp_stop() != -1)
        fail("the pump outlived its lane");
    for (auto &b : bufs) {
        if (b.id >= 0) {
            if (b.gone && state(b.id) != 2)
                fail("a sound not released at the end");
            if (!b.gone) {   // never asked: let go of now (no lane is open)
                if (!unload(b.id) || state(b.id) != 2)
                    fail("a sound not let go of with no lane open");
            }
            forget(b.id);
        }
        lock(b);
        drop(b);
    }
}

// a lane's pushed sources: the radio, the mic and captured programs, each ring one writer
static void writer_side(int lane, uint64_t seed) {
    Rng r{seed * 77 + 13 + (uint64_t)lane};
    static thread_local float x[2 * 9000];   // (room for the longest n below)
    while (!done.load() && !failed.load()) {
        int ring = r.below(RINGS + 1) - (r.below(20) == 0 ? 1 : 0);
        int n = r.below(10) ? 1 + r.below(1024) : r.below(9000) - 100;
        for (int i = 0; i < 2 * 9000; ++i)
            x[i] = r.below(200) ? r.unit() * 2 - 1 : r.hostile();
        // (the headphones' mic ring is the mic pump's while you hear yourself, which the
        // Python side turns on: its mic thread writes it only while the pump doesn't)
        if (lane == 1 && ring == 1)
            ring = 0;
        write_(lane, ring, r.below(50) ? x : nullptr, n);
        if (r.below(4) == 0)
            Sleep(r.below(12));   // a stall: the ring runs dry
        else
            std::this_thread::yield();
    }
}

// A steady mic, each block answered at once, and then again and again while the pump picks it
// up: with its own number, or one that shares its slot (128 of them) from rounds before or after.
// On its own, before the rest starts: there the pump seldom has an answer to wait for.
static void answer_twice(uint64_t seed) {
    Rng r{seed * 131 + 6};
    static float y[2 * 480];
    uint8_t *h = ring_file;
    pull(0);
    mp_flags(1, 1, 0);
    __atomic_store_n((uint64_t *)(h + 72), (uint64_t)GetTickCount64(), __ATOMIC_RELEASE);
    if (mp_start(0, ring_file, 0) != 0) {
        fail("the pump didn't start");
        return;
    }
    for (int k = 0; k < 200 && !failed.load(); ++k) {
        u64 wp = __atomic_load_n((uint64_t *)(h + 56), __ATOMIC_ACQUIRE);
        __atomic_store_n((u32 *)(h + 64), 48000u, __ATOMIC_RELEASE);
        __atomic_store_n((uint64_t *)(h + 72), (uint64_t)GetTickCount64(), __ATOMIC_RELEASE);
        __atomic_store_n((uint64_t *)(h + 56), wp + 480, __ATOMIC_RELEASE);
        Sleep(1);
        i64 info[3] = {0, 0, 0};
        int n = 0;
        for (int m; (m = mp_take(y, 480, info)) > 0; n = m)
            mp_insert(info[0], y, m);
        for (int j = 0; n > 0 && j < 400; ++j)
            mp_insert(info[0] + 128 * (i64)(r.below(5) - 2), y, n);
    }
    i64 st[9];
    mp_stats(st);
    if (st[1] < 20)
        fail("the pump hardly used an answer");
    mp_stop();
    eclose(0);
}

// The mic effect (publishing clean mic into the ring file) and Python's side of the pump.
static void mic_side(uint64_t seed) {
    Rng r{seed * 131 + 5};
    static float x[2 * 1024];
    static float blk[2 * 480];
    u32 publisher = 7;
    while (!done.load() && !failed.load()) {
        int op = r.below(100);
        uint8_t *h = ring_file;
        if (op < 50) {   // a block of clean mic (now and then something odd)
            int n = 1 + r.below(r.below(10) ? 480 : 1024);
            u64 wp = __atomic_load_n((uint64_t *)(h + 56), __ATOMIC_ACQUIRE);
            float *mic = (float *)(h + RING_HEADER + (size_t)RING_CAP * 4);
            for (int i = 0; i < n; ++i)
                for (int c = 0; c < 2; ++c) {   // (the pump reads them as atomics)
                    float v = r.below(100) ? r.unit() - 0.5f : r.hostile();
                    __atomic_store(&mic[((wp + i) & (RING_MIC_CAP - 1)) * 2 + c], &v,
                                   __ATOMIC_RELAXED);
                }
            int odd = r.below(60);
            if (odd == 0)
                publisher = r.next();
            // (the real effect sets the header's and its slot's words atomically:
            // InterlockedCompareExchange, and the engine reads them as atomics)
            __atomic_store_n((u32 *)(h + 52), publisher, __ATOMIC_RELEASE);
            __atomic_store_n((u32 *)(h + 64), odd == 1 ? 44100u : 48000u, __ATOMIC_RELEASE);
            u64 to = odd == 2 ? r.next() * 65536ull : (odd == 3 ? wp - 5 : wp + n);
            __atomic_store_n((uint64_t *)(h + 56), to, __ATOMIC_RELEASE);
            if (odd == 2 || odd == 3)   // (back to sense, as a new effect would start)
                __atomic_store_n((uint64_t *)(h + 56), 0ull, __ATOMIC_RELEASE);
            __atomic_store_n((uint64_t *)(h + 72), (uint64_t)GetTickCount64() -
                             (odd == 4 ? 100000ull : 0ull), __ATOMIC_RELEASE);
            // an instance of the effect reading (its slot), now and then gone
            uint8_t *slot = h + 256 + 64 * r.below(16);
            __atomic_store_n((int32_t *)slot, r.below(5) ? 1 : 0, __ATOMIC_RELEASE);
            __atomic_store_n((uint64_t *)(slot + 16), (uint64_t)GetTickCount64(), __ATOMIC_RELEASE);
            __atomic_store_n((uint64_t *)(slot + 24),
                             r.below(20) ? __atomic_load_n((uint64_t *)(h + 16), __ATOMIC_ACQUIRE) -
                                           (u64)r.below(6000) : r.next() * 1000003ull,
                             __ATOMIC_RELEASE);
            if (r.below(8) == 0)
                __atomic_store_n((u32 *)(h + 68), r.below(10) ? 1440u + (u32)r.below(6000) : r.next(),
                                 __ATOMIC_RELEASE);   // the lead
            Sleep(r.below(12) ? (r.below(2) ? 10 : 0) : 30 + r.below(200));   // and stalls
        } else if (op < 75) {   // Python takes a block, hands back its insert (or doesn't)
            i64 info[3] = {0, 0, 0};
            int n = mp_take(blk, r.below(20) ? 480 : r.below(600) - 50, r.below(30) ? info : nullptr);
            if (n < 0 || n > 480)
                fail("the pump handed over a block of a bad size");
            if (n > 0 && info[2] != 0 && info[2] != 1)
                fail("the pump's block was neither clean mic nor its own clock");
            if (n > 0 && r.below(4)) {
                for (int i = 0; i < 2 * n; ++i)
                    x[i] = r.below(100) ? blk[i] * 0.5f : r.hostile();
                if (r.below(5) == 0)
                    Sleep(r.below(40));   // late
                i64 seq = r.below(10) ? info[0] : (i64)r.next() - (i64)r.below(3) * 0x7fffffffll;
                mp_insert(seq, r.below(40) ? x : nullptr, r.below(20) ? n : r.below(2000) - 500);
            }
        } else if (op < 85) {
            if (r.below(6) == 0) {   // Clean mic in the pump, at any strength (including Strong)
                mp_clean(r.below(2), r.below(5) - 1, r.below(5) ? 1.0f : r.hostile(),
                         r.below(3) ? NAN : r.below(10) ? -40.0 + r.below(40) : r.hostile(), r.below(2));
                float cm[3];
                mp_clean_meter(r.below(20) ? cm : nullptr);
                int se = mp_clean_strong_err();
                if (se < 0 || se > 5)
                    fail("mp_clean_strong_err out of range");
                if (r.below(10) == 0)
                    mp_deepfilter(r.below(2) ? (void *)fake_df_desc : nullptr);
            }
            mp_flags(r.below(2), r.below(2), r.below(5) - 2);
            if (r.below(3) == 0) {   // Keep my voice at one volume, hearing yourself
                double tune[9];
                for (double &t : tune)
                    t = r.below(10) ? r.unit() * 40 - 30 : r.hostile();
                mp_level(r.below(2), r.below(20) ? tune : nullptr);
                mp_hear(r.below(2));
                mp_howled();
                mp_gain(r.below(4) ? r.unit() * 2 : (r.below(2) ? -1.0f : r.hostile()));
            }
            if (r.below(20) == 0) {   // the clean mic's resampler on its own
                static float x[2 * 4096], y[2 * 8192];
                for (float &v : x)
                    v = r.below(50) ? (r.unit() - 0.5f) : r.hostile();
                int rates[] = {8000, 11025, 16000, 22050, 44100, 48000, 96000, 192000, 384000};
                int src = r.below(10) ? rates[r.below(9)] : (int)r.next();
                // (the sizes stay inside the buffers: it can't see how long they are)
                mp_resample(src, x, (int)r.below(4097) - (r.below(20) == 0 ? 5 : 0), y,
                            (int)r.below(8193), r.below(3) == 0);
            }
        } else if (op < 92) {
            i64 st[9];
            mp_stats(st);
            if (mp_live() < 0 || mp_live() > 384000)
                fail("the pump's clean-mic rate out of range");
            if (st[7] < 0 || st[7] > 2)
                fail("the pump's state out of range");
            mp_state();
        } else {   // what it wrote stays finite and inside full scale
            // (only what it has published, as the effect reads it: behind the write
            // position, which the pump stores with release once the frames are in)
            const float *d = (const float *)(h + RING_HEADER);
            u64 wp = __atomic_load_n((uint64_t *)(h + 16), __ATOMIC_ACQUIRE);
            u64 back = wp < (u64)RING_CAP / 2 ? wp : (u64)RING_CAP / 2;
            for (int i = 0; back && i < 4096; ++i) {
                float v = d[(wp - 1 - (u64)r.below((int)back)) & (RING_CAP - 1)];
                if (!(v >= -1.0f && v <= 1.0f)) {
                    fail("the pump wrote outside full scale");
                    break;
                }
            }
        }
    }
}

static void audio_side(uint64_t seed) {
    Rng r{seed * 31 + 7};
    while (!done.load() && !failed.load()) {
        int op = r.below(7);
        int lane = r.below(LANES + 1) - (r.below(10) == 0 ? 1 : 0);
        if (op == 0) {
            kill(lane, last_handle.load() - r.below(4));
        } else if (op == 1) {
            active(lane, r.below(2));
        } else if (op == 2) {
            float p = peak(lane);
            if (!(p >= 0.0f && p <= 1.0f))
                fail("peak outside full scale");
            float m[3];
            meter(lane, r.below(30) ? m : nullptr);
            if (!(since(lane) >= -1.0))
                fail("seconds since the last callback below -1");
            u32 hs[8];   // where its sounds are: recent handles, old ones and junk
            float at[8];
            int n = r.below(10) ? r.below(9) : r.below(40) - 20;
            for (int i = 0; i < 8; ++i)
                hs[i] = r.below(4) ? last_handle.load() - (u32)r.below(8) : r.next();
            int got = where(lane, r.below(30) ? hs : nullptr, n, r.below(30) ? at : nullptr);
            for (int i = 0; got > 0 && i < got && i < 8; ++i)
                if (!(at[i] == -1.0f || at[i] == -2.0f || (at[i] >= 0.0f && at[i] <= 1.0f)))
                    fail("a sound's place outside 0..1, ended or queued");
        } else if (op == 3) {
            int v = voices(lane);
            if (v < 0 || v > 64)
                fail("voice count");
        } else if (op == 4) {
            i64 st[3];
            stats(lane, st);
            running(lane);
            epoch(lane);
            i64 c[24];
            if (counters(c, 24) != 8 || c[7] < 0 || c[1] < 0 || c[1] > c[0] || c[0] > LANES)
                fail("engine counters");
            int m = lane_counters(lane, c, 24);
            if (m != 0 && (m != 24 || c[0] < 0 || c[0] > 2 || c[2] > c[1] || c[3] < 0))
                fail("lane counters");
        } else if (op == 5) {
            i64 st[3] = {0, 0, 0};
            ring_stats(lane, r.below(RINGS + 2) - 1, st);
            if (st[2] < 0 || st[2] > (1 << 15))
                fail("a ring's fill out of range");
        } else {
            std::this_thread::yield();
        }
    }
}

// ------------------------------------------------------------------ the voice chain
// obvoice.cpp's tables (ob_vfx_abi says they still match)
constexpr int VFX_ABI = 7, VK_N = 43, VK_OUTPUT = 9, VSLOTS = 49, VMAXL = 8,
              VENTRIES = VSLOTS + VMAXL, VMAXP = 12, VMAXB = 8192;
constexpr int VSLOT_KIND[VSLOTS] = {0,  1,  2,  3,  4,  5,  6,  7,  8,  9,  2,  4,  5,  7,  10,
                                    11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 20, 15, 23,
                                    24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38,
                                    39, 40, 41, 42};
constexpr int VNPARAMS[VK_N] = {5, 4, 5, 4, 4, 4, 4, 8, 9, 2, 3, 4, 4, 3, 2, 3, 2, 2, 2, 3,
                                4, 5, 6, 5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 2, 3, 4, 4, 3, 8, 3, 4,
                                5, 4};

// each setting's slider range (the Python effects' Param lo/hi), kind by kind
struct VRange {
    double lo, hi;
};
constexpr VRange VRANGE[VK_N][VMAXP] = {
    // compressor
    {{-40, 0}, {1, 20}, {0, 24}, {0.5, 50}, {20, 1000}},
    // tone
    {{-12, 12}, {-12, 12}, {-12, 12}, {-12, 12}},
    // radio
    {{150, 1200}, {1500, 7000}, {0, 24}, {0, 0.05}, {0, 1}},
    // distortion
    {{0, 36}, {1000, 12000}, {0.05, 1}, {0, 1}},
    // echo
    {{40, 1000}, {0, 0.9}, {0, 1}, {1000, 12000}},
    // reverb
    {{0, 1}, {1500, 12000}, {0, 1}, {0, 100}},
    // chorus
    {{0.1, 8}, {0.5, 15}, {0, 1}, {2, 8}},
    // pitch
    {{-12, 24}, {0, 1}, {-12, 12}, {0, 1}, {0, 1}, {0, 1}, {0, 1}, {0, 1}},
    // voice_eq
    {{40, 16000}, {-12, 12}, {0.2, 8}, {40, 16000}, {-12, 12}, {0.2, 8},
     {40, 16000}, {-12, 12}, {0.2, 8}},
    // voice_output
    {{0, 1}, {-24, 6}},
    // wobble
    {{0.3, 12}, {0, 40}, {0, 1}},
    // flanger
    {{0.05, 5}, {0.2, 6}, {0, 0.9}, {0, 1}},
    // wah
    {{0.3, 8}, {0, 1}, {1.5, 8}, {0, 1}},
    // helmet
    {{0.5, 8}, {0, 0.9}, {0, 1}},
    // shout
    {{-40, -3}, {0, 30}},
    // bitcrush
    {{2, 16}, {1000, 24000}, {0, 1}},
    // glitch
    {{0, 1}, {20, 250}},
    // ringmod
    {{5, 2000}, {0, 1}},
    // growl
    {{0, 1}, {300, 3000}},
    // polish
    {{0, 1}, {0, 1}, {-12, 0}},
    // robot
    {{40, 400}, {0, 1}, {0, 1}, {0, 1}},
    // monk
    {{-12, 12}, {0, 1}, {0, 1}, {0, 1}, {0, 1}},
    // harmony
    {{2, 4}, {-12, 12}, {-12, 12}, {-12, 12}, {-12, 12}, {0, 1}},
    // cat
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // dog
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // goat
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // sheep
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // cow
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // duck
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // pig
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // farm
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // fart
    {{-12, 12}, {0, 1}, {0, 1}, {0.5, 4}, {0, 1}},
    // chatter
    {{-12, 12}, {0, 1}, {0, 1}},
    // drums
    {{-12, 12}, {0, 1}},
    // whistle
    {{-12, 12}, {0, 1.5}, {0, 1}},
    // kazoo
    {{-12, 12}, {0, 1.5}, {0, 1}, {0, 1}},
    // nasal_hum
    {{-12, 12}, {0, 1}, {0, 1}, {0, 1}},
    // arcade_melody
    {{-12, 12}, {0, 1}, {0, 1}},
    // backdrop
    {{0, 1}, {0, 1}, {0, 1}, {0, 1}, {0, 1}, {0, 1}, {0, 1}, {0, 1}},
    // pitch_wave
    {{-12, 12}, {-12, 24}, {0.5, 20}},
    // pitch_slide
    {{-12, 24}, {-12, 12}, {1, 30}, {0.2, 3}},
    // pitch_hop
    {{-12, 12}, {-12, 24}, {0.5, 6}, {0, 1}, {40, 400}},
    // pitch_loud
    {{-12, 12}, {-12, 24}, {-70, -20}, {-40, 0}},
};

// what a bank points at: never freed, so a chain may play it as long as it likes
constexpr int VBANK_N = 6;
static float *vbank[VBANK_N];
static i64 vbank_len[VBANK_N];

// a value for what must refuse anything out of range: mostly in, sometimes far out
static double vvalue(Rng &r) {
    static const double scale[] = {1.0, 12.0, 100.0, 1000.0, 20000.0};
    switch (r.below(60)) {
    case 0: return 1e9;
    case 1: return -1e9;
    case 2: return 2147483647.0;
    case 3: return 1e300;
    case 4: return -1.0;
    case 5: return 0.0;
    default: return (double)(r.unit() * 1.2f - 0.1f) * scale[r.below(5)];
    }
}

static int vrate(Rng &r) {
    static const int rates[] = {8000, 16000, 22050, 44100, 48000, 96000, 192000,
                                0,    -48000, 7999, 192001, 2147483647};
    return r.below(3) ? 48000 : rates[r.below(12)];
}

// effect `kind`'s settings: each anywhere across its slider (often right at an end), but
// Echo's delay and Helmet's size, which the C++ holds inside its own lines, anywhere at all;
// hostile: one of them not finite (to be refused)
static void vrow(Rng &r, double *row, int kind, bool hostile) {
    int nv = VNPARAMS[kind];
    for (int k = 0; k < VMAXP; ++k) {
        const VRange &g = VRANGE[kind][k];
        int end = r.below(8);
        row[k] = k >= nv ? 0.0 : end == 0 ? g.lo : end == 1 ? g.hi
                                              : g.lo + (g.hi - g.lo) * (double)r.unit();
    }
    if ((kind == 4 || kind == 13) && !r.below(4))
        row[0] = vvalue(r) * (r.below(2) ? 1.0 : 1e6);
    if (hostile && nv)
        row[r.below(nv)] = r.below(2) ? NAN : INFINITY;
}

// a block of voice: full scale at most, as the mic effect hands it over
static void vblock(Rng &r, float *x, int n) {
    for (int i = 0; i < n; ++i)
        x[i] = r.unit() * 2.0f - 1.0f;
    if (n && !r.below(20))
        for (int k = 0; k < 4; ++k)
            x[r.below(n)] = r.below(2) ? 1.0f : -1.0f;
}

static int vlen(Rng &r) {
    switch (r.below(8)) {
    case 0: return 0;
    case 1: return 1 + r.below(16);
    case 2: return r.below(3 * VMAXB);
    default: return 480;
    }
}

// a bank of up to `max` calls, tags anywhere from -3 to 20 (a negative one must be refused)
static int vbank_of(Rng &r, i64 *ptrs, i64 *lens, int *tags, double *levels, bool &bad) {
    int count = r.below(9);
    bad = false;
    for (int i = 0; i < count; ++i) {
        int k = r.below(VBANK_N);
        ptrs[i] = (i64)(uintptr_t)vbank[k];
        lens[i] = 1 + (i64)r.below((int)vbank_len[k]);
        tags[i] = r.below(8) ? r.below(8) : r.below(24) - 3;
        levels[i] = r.unit() * 2.0f;
        bad = bad || tags[i] < 0;
    }
    return count;
}

static void voice_side(uint64_t seed) {
    Rng r{seed * 131 + 17};
    for (int k = 0; k < VBANK_N; ++k) {
        vbank_len[k] = 1 + r.below(48000);
        vbank[k] = (float *)malloc(sizeof(float) * (size_t)vbank_len[k]);
        if (!vbank[k]) {
            fail("malloc");
            return;
        }
        for (i64 i = 0; i < vbank_len[k]; ++i)
            vbank[k][i] = r.unit() * 2.0f - 1.0f;
    }
    float *x = (float *)malloc(sizeof(float) * 3 * VMAXB), *y = (float *)malloc(
        sizeof(float) * 3 * VMAXB), *dry = (float *)malloc(sizeof(float) * 3 * VMAXB);
    if (!x || !y || !dry) {
        fail("malloc");
        return;
    }
    void *chain[2] = {nullptr, nullptr};
    void *fx[4] = {};
    int fx_kind[4] = {};
    static double vals[VENTRIES * VMAXP];
    int slots[VENTRIES];
    i64 ptrs[8], lens[8];
    int tags[8];
    double levels[8];
    bool layered[2][VMAXL] = {};
    while (!done.load() && !failed.load()) {
        int op = r.below(12);
        int c = r.below(2);
        if (op == 0 || !chain[c]) {   // a chain at any rate: only real ones may be made
            if (chain[c])
                vc_free(chain[c]);
            for (bool &l : layered[c])
                l = false;
            int rate = vrate(r);
            chain[c] = vc_new(rate);
            bool real = rate >= 8000 && rate <= 192000;
            if (chain[c] && !real)
                fail("ob_vc_new took a rate it can't run at");
            if (!chain[c] && real)
                fail("ob_vc_new refused a real rate");
            if (!chain[c])
                chain[c] = vc_new(48000);
        } else if (op <= 3) {   // a spec: some effects, maybe layers, maybe a bad value
            int count = r.below(r.below(4) ? 6 : VENTRIES + 2);
            bool seen[VENTRIES] = {}, bad = count > VENTRIES;
            for (int i = 0; i < count && i < VENTRIES; ++i) {
                int k = r.below(r.below(8) ? VSLOTS : VENTRIES);
                if (seen[k] && r.below(4))
                    k = r.below(VSLOTS);
                bad = bad || seen[k];
                seen[k] = true;
                slots[i] = k;
                double *row = vals + (size_t)i * VMAXP;
                if (k < VSLOTS) {
                    bool hostile = !r.below(40);
                    vrow(r, row, VSLOT_KIND[k], hostile);
                    bad = bad || hostile;
                } else {
                    row[0] = r.below(10) ? r.unit() : vvalue(r);
                    bad = bad || !layered[c][k - VSLOTS] || !(row[0] >= 0.0 && row[0] <= 1.0);
                }
            }
            int took = vc_set(chain[c], slots, vals, count > VENTRIES ? VENTRIES + 1 : count,
                              r.below(2));
            if (took && bad)
                fail("ob_vc_set took a spec it should have refused");
        } else if (op == 4) {   // a mixed-in voice's effects
            int index = r.below(VMAXL + 2) - 1;
            int count = r.below(5);
            bool seen[VSLOTS] = {}, bad = index < 0 || index >= VMAXL;
            for (int i = 0; i < count; ++i) {
                int k = r.below(VSLOTS);
                bad = bad || seen[k] || VSLOT_KIND[k] == VK_OUTPUT;
                seen[k] = true;
                slots[i] = k;
                vrow(r, vals + (size_t)i * VMAXP, VSLOT_KIND[k], false);
            }
            int took = vc_layer(chain[c], index, slots, vals, count, r.below(2));
            if (took && bad)
                fail("ob_vc_layer took a spec it should have refused");
            if (took && !bad)
                layered[c][index] = true;
        } else if (op == 5) {   // a bank for any slot, the chain's or a layer's
            bool bad;
            int count = vbank_of(r, ptrs, lens, tags, levels, bad);
            int layer = r.below(VMAXL + 2) - 2;
            if (vc_bank(chain[c], layer, r.below(VSLOTS + 2) - 1, ptrs, lens, tags, levels,
                        count) && bad)
                fail("ob_vc_bank took a negative tag");
        } else if (op == 6) {
            vc_reset_(chain[c]);
        } else if (op <= 8) {
            int n = vlen(r);
            vblock(r, x, n);
            if (vc_run(chain[c], x, n) != 0)
                fail("ob_vc_run refused a block");
        } else {   // one effect on its own
            int j = r.below(4);
            if (!fx[j] || !r.below(30)) {
                if (fx[j])
                    vfx_free(fx[j]);
                int kind = r.below(VK_N + 2) - 1;
                bool real = kind >= 0 && kind < VK_N;
                int nv = real && r.below(10) ? VNPARAMS[kind] : r.below(VMAXP);
                vrow(r, vals, real ? kind : 0, !r.below(30));
                fx[j] = vfx_new(kind, vrate(r), vals, nv);
                fx_kind[j] = kind;
                continue;
            }
            int kind = fx_kind[j], nv = VNPARAMS[kind];
            vrow(r, vals, kind, !r.below(40));
            int n = vlen(r);
            vblock(r, x, n);
            i64 st[2];
            switch (r.below(5)) {
            case 0:
                vfx_latency(fx[j], vals, nv);
                break;
            case 1: {
                bool bad;
                int count = vbank_of(r, ptrs, lens, tags, levels, bad);
                if (vfx_bank(fx[j], ptrs, lens, tags, levels, count) && bad)
                    fail("ob_vfx_bank took a negative tag");
                break;
            }
            case 2:
                vfx_stats(fx[j], st);
                break;
            default:
                if (kind == VK_OUTPUT) {
                    vblock(r, dry, n);
                    vfx_finish(fx[j], vals, nv, dry, x, y, n,
                               r.below(10) ? r.unit() * 0.5 : vvalue(r));
                } else {
                    vfx_run(fx[j], vals, nv, r.below(2), x, r.below(2) ? x : y, n);
                }
            }
        }
    }
    for (void *f : fx)
        if (f)
            vfx_free(f);
    for (void *ch : chain)
        if (ch)
            vc_free(ch);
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
    GET(abi, int0_t, "ob_eng_abi");
    GET(params_size, int0_t, "ob_eng_params_size");
    GET(eopen, open_t, "ob_eng_open");
    GET(eclose, lane_v_t, "ob_eng_close");
    GET(pull, lane_i_t, "ob_eng_pull");
    GET(running, lane_i_t, "ob_eng_running");
    GET(epoch, lane_i_t, "ob_eng_epoch");
    GET(voices, lane_i_t, "ob_eng_voices");
    GET(load, load_t, "ob_eng_load");
    GET(load_paged, load_paged_t, "ob_eng_load_paged");
    GET(page_, page_t, "ob_eng_page");
    GET(mixing, mixing_t, "ob_eng_mixing");
    GET(page_misses, page_misses_t, "ob_eng_page_misses");
    GET(unload, int1_t, "ob_eng_unload");
    GET(state, int1_t, "ob_eng_state");
    GET(users, int1_t, "ob_eng_users");
    GET(forget, int1_t, "ob_eng_forget");
    GET(play, play_t, "ob_eng_play");
    GET(stop, hf_t, "ob_eng_stop");
    GET(pause_, pause_t, "ob_eng_pause");
    GET(seek, hf_t, "ob_eng_seek");
    GET(gain_, hf_t, "ob_eng_gain");
    GET(speed, speed_t, "ob_eng_speed");
    GET(line_, line_t, "ob_eng_line");
    GET(take_, take_t, "ob_eng_take");
    GET(tap_, take_t, "ob_eng_tap");
    GET(kill, kill_t, "ob_eng_kill");
    GET(params, params_t, "ob_eng_params");
    GET(active, active_t, "ob_eng_active");
    GET(write_, write_t, "ob_eng_write");
    GET(ring_end, ring_end_t, "ob_eng_ring_end");
    GET(ring_stats, ring_stats_t, "ob_eng_ring_stats");
    GET(peak, peak_t, "ob_eng_peak");
    GET(meter, meter_t, "ob_eng_meter");
    GET(since, since_t, "ob_eng_since");
    GET(where, where_t, "ob_eng_where");
    GET(mp_clean, mp_clean_t, "ob_mp_clean");
    GET(mp_clean_meter, mp_clean_meter_t, "ob_mp_clean_meter");
    GET(mp_rnnoise, mp_rnnoise_t, "ob_mp_rnnoise");
    GET(mp_deepfilter, mp_deepfilter_t, "ob_mp_deepfilter");
    GET(mp_clean_strong_err, mp_clean_strong_err_t, "ob_mp_clean_strong_err");
    mp_rnnoise((void *)fake_rn_create, (void *)fake_rn_frame, (void *)fake_rn_destroy);
    mp_deepfilter((void *)fake_df_desc);
    GET(stats, stats_t, "ob_eng_stats");
    GET(render, render_t, "ob_eng_render");
    GET(mp_start, mp_start_t, "ob_mp_start");
    GET(mp_stop, mp_stop_t, "ob_mp_stop");
    GET(mp_state, mp_state_t, "ob_mp_state");
    GET(mp_live, mp_live_t, "ob_mp_live");
    GET(mp_flags, mp_flags_t, "ob_mp_flags");
    GET(mp_level, mp_level_t, "ob_mp_level");
    GET(mp_gain, mp_gain_t, "ob_mp_gain");
    GET(vc_new, vc_new_t, "ob_vc_new");
    GET(sound_voice, sound_voice_t, "ob_eng_sound_voice");
    GET(open_fail, open_fail_t, "ob_eng_open_fail");
    GET(open_way, lane_way_t, "ob_eng_open_way");
    for (void *&c : svc)
        c = vc_new(48000);
    svc_foreign = vc_new(44100);
    GET(mp_resample, mp_resample_t, "ob_mp_resample");
    GET(mp_hear, lane_v_t, "ob_mp_hear");
    GET(mp_howled, int0_t, "ob_mp_howled");
    GET(mp_take, mp_take_t, "ob_mp_take");
    GET(mp_insert, mp_insert_t, "ob_mp_insert");
    GET(mp_stats, mp_stats_t, "ob_mp_stats");
    GET(counters, counters_t, "ob_eng_counters");
    GET(lane_counters, lane_counters_t, "ob_eng_lane_counters");
    GET(vfx_abi, int0_t, "ob_vfx_abi");
    GET(vc_free, vc_free_t, "ob_vc_free");
    GET(vc_set, vc_set_t, "ob_vc_set");
    GET(vc_layer, vc_layer_t, "ob_vc_layer");
    GET(vc_bank, vc_bank_t, "ob_vc_bank");
    GET(vc_run, vc_run_t, "ob_vc_run");
    GET(vc_reset_, vc_free_t, "ob_vc_reset");
    GET(vfx_new, vfx_new_t, "ob_vfx_new");
    GET(vfx_free, vc_free_t, "ob_vfx_free");
    GET(vfx_run, vfx_run_t, "ob_vfx_run");
    GET(vfx_finish, vfx_finish_t, "ob_vfx_finish");
    GET(vfx_latency, vfx_latency_t, "ob_vfx_latency");
    GET(vfx_bank, vfx_bank_t, "ob_vfx_bank");
    GET(vfx_stats, vfx_stats_t, "ob_vfx_stats");
    if (vfx_abi() != VFX_ABI) {
        fprintf(stderr, "voice chain ABI %d\n", vfx_abi());
        return 2;
    }
    if (abi() != ABI || params_size() != (int)sizeof(Params)) {
        fprintf(stderr, "ABI %d, settings of %d bytes\n", abi(), params_size());
        return 2;
    }
    double secs = atof(argv[2]);
    uint64_t seed = (uint64_t)strtoull(argv[3], nullptr, 10);
    ring_file = (uint8_t *)VirtualAlloc(nullptr, RING_BYTES, MEM_COMMIT | MEM_RESERVE,
                                        PAGE_READWRITE);
    if (!ring_file)
        return 2;
    *(u32 *)(ring_file + 0) = 0x434D424F;   // magic, version, rate, capacity, mic capacity
    *(u32 *)(ring_file + 4) = 2;
    *(u32 *)(ring_file + 8) = 48000;
    *(u32 *)(ring_file + 12) = RING_CAP;
    *(u32 *)(ring_file + 48) = RING_MIC_CAP;
    *(u32 *)(ring_file + 68) = 1440;
    answer_twice(seed);
    std::thread a(audio_side, seed), b(audio_side, seed + 1), m(mic_side, seed);
    std::thread v(voice_side, seed);
    std::thread w0(writer_side, 0, seed), w1(writer_side, 1, seed), w2(writer_side, 2, seed);
    python_side(secs, seed);
    done.store(1);
    a.join();
    b.join();
    m.join();
    v.join();
    i64 mst[9];
    mp_stats(mst);
    printf("mic pump: sent %lld, inserts %lld, late %lld, on its own clock %lld\n",
           (long long)mst[0], (long long)mst[1], (long long)mst[2], (long long)mst[6]);
    w0.join();
    w1.join();
    w2.join();
    i64 total = 0;
    for (int k = 0; k < LANES; ++k) {
        i64 st[3];
        stats(k, st);
        printf("lane %d: blocks %lld, frames %lld, dropped %lld\n", k, (long long)st[0],
               (long long)st[1], (long long)st[2]);
        total += st[0];
    }
    if (failed.load())
        return 1;
    if (total < 10) {
        fprintf(stderr, "FAIL: the lanes hardly ran (%lld blocks)\n", (long long)total);
        return 1;
    }
    return 0;
}
