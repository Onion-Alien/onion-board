- Chat commands: a viewer can no longer make themselves a mod by typing `&broadcaster=1`
  into a bot that pastes chat into the link as it is. A role sent after `message=` isn't
  used, and the docs' Streamer.bot link now puts the URL-encoded message last.
- Alerts: a viewer's name or message pasted in unencoded can't add a sound, voice or
  spoken line any more; only what the link itself says before them is used.
- Chat replies like "!sound <name>" and "voices: …" count for the cooldown, so one viewer
  can't flood chat with them.
- The phone remote only answers home networks (and not test, reserved or carrier ranges).
- Twitch reward names show as plain text in Settings.
