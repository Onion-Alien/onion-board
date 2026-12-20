// miniaudio's implementation, in its own file: it's built without our warning flags
// (scripts/buildtools/build_engine.py), so a new compiler's warnings in vendored code don't
// fail the build.
#include "miniaudio_config.h"
#define MINIAUDIO_IMPLEMENTATION
#include "miniaudio.h"
