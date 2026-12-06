- Straight into my mic: when nothing in the app needs your voice (no recording, voice test,
  speech or AI voice, or voice effect the C++ engine can't run), the mic thread no longer wakes
  up 100 times a second to look at every 10 ms of it. Less CPU, the same sound.
