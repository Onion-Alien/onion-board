- Fixed: on a Windows that doesn't have a site's security certificate and can't fetch it, the
  radio's station list didn't load and Twitch's live events never connected. Both now also check
  with the public certificates Onion Board comes with. A wrong certificate is still refused.
- Fixed: Onion Board could close by itself when connected to Twitch and something (a missing
  certificate, an antivirus, a school or work network) broke Twitch's secure connection.
