// What obengine needs from miniaudio: playback devices only. No decoders, encoders, node
// graph or engine, and only the backends it runs on (plus the null one for tests).
#pragma once
#define MA_NO_DECODING
#define MA_NO_ENCODING
#define MA_NO_GENERATION
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NODE_GRAPH
#define MA_NO_ENGINE
#define MA_ENABLE_ONLY_SPECIFIC_BACKENDS
#if defined(_WIN32)
#define MA_ENABLE_WASAPI
#define MA_ENABLE_DSOUND   // (ob_eng_open's other ways, when WASAPI won't open a device)
#define MA_ENABLE_WINMM
#else
#define MA_ENABLE_PULSEAUDIO
#define MA_ENABLE_ALSA
#endif
#define MA_ENABLE_NULL
