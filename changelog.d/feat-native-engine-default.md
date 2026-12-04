- Sounds, the radio, captured programs and what's sent into your mic are now mixed by a
  new C++ audio engine on its own threads, so a busy app or a slower PC no longer makes
  them stutter or cut out of the call. Live speed, pitch and effects, voice changers and
  the other live tricks still play through the older mixer for now, switching over
  smoothly. Straight into your mic, a block your voice effects are too late for goes out
  with your plain voice, or silent while your voice is changed (your real voice never
  slips out). If the engine can't start, sounds still play the older way and a card
  says so.
