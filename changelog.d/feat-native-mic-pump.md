- Testing only, still off for everyone: with `ONIONBOARD_NATIVE_ENGINE=1` and the mic
  effect on, what others hear is now mixed and sent by the C++ engine on its own thread,
  so a busy app no longer cuts your sounds out of the call. Your voice effects still run
  as before; a block they're too late for goes out with your plain voice, or silent while
  your voice is changed (your real voice never slips out).
