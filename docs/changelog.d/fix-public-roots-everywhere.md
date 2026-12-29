- Fixed: on a new Windows that doesn't have a site's security certificate yet, the clip voices,
  voice import, voice trainer and AI voices downloads could fail every time, and so could
  Twitch and Community's Myinstants, Freesound and SoundBible. They now also check with the
  public certificates Onion Board comes with. A wrong certificate is still refused.
