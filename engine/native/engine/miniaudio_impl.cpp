// miniaudio's implementation, in its own file: it's built without our warning flags
// (tools/buildtools/build_engine.py), so a new compiler's warnings in vendored code don't
// fail the build.
#include "miniaudio_config.h"
#define MINIAUDIO_IMPLEMENTATION
#include "miniaudio.h"

// Windows' own number (HRESULT) for this thread's last miniaudio call that failed, 0 when it
// had none; forgotten once read.
int ob_ma_hresult() {
#if defined(MA_WIN32)
    const int hr = (int)g_ob_hresult;
    g_ob_hresult = 0;
    return hr;
#else
    return 0;
#endif
}
