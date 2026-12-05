- Sounds, the radio, captured programs and what goes into your mic are now all mixed by a
  new C++ audio engine on its own threads, so a busy app or a slower PC no longer makes
  them stutter or cut out of the call. That's everything: the live speed, pitch and Effects
  knobs, Edit sound's live changes, volume lines, long songs, a voice on your sounds, Mic
  check, Test voice, Also play on, Keep my voice at one volume, hearing yourself (with the
  squeal stopper) and recording from what's playing. It all sounds the same as before.
- Every built-in voice changer voice now runs in the fast audio engine too, so your voice
  keeps going without gaps when your PC is busy. Straight into your mic, a block your voice
  effects are too late for goes out silent while your voice is changed: your real voice
  never slips out.
- "Also play on" can send to up to 8 devices (it was 4).
- When an output device won't open, the audio engine tries again by itself (a bigger
  buffer, DirectSound, WinMM, exclusive mode, then your default device), and when the clean
  mic from Straight into my mic stops or comes back at another rate, it keeps sending your
  sounds on time.
- Anything the audio engine can't run is left out and noted in the log instead (a voice on
  your sounds with an add-on effect plays without it).
- If the audio engine is missing or can't start (a damaged or blocked install), Onion Board
  still opens and a card says so and that reinstalling usually fixes it; no sounds play
  until then.
