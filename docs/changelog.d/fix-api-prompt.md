- Copy AI prompt: a chat bot set up from it now knows your mods and subs. Its chat link had
  the roles after the viewer's message, where they're ignored for safety, so mods counted as
  normal viewers. It also suggests the Stream Deck plugin and Connect Twitch first now, which
  need no links.
- Control API: new `/api/skip`, `/api/repeat`, `/api/mic_volume`, `/api/headphones_volume`,
  `/api/hear_sounds`, `/api/clean_mic`, `/api/all_voices` and `/api/ai_voice`, for the hotkeys
  and controls a button couldn't reach yet. `/api/status` says how each one is set,
  and which `language` the app shows.
