- Fixed: on a new Windows, Get Onion Pocket, Get AI voices, updates and other downloads could
  fail every time, because Windows didn't have the site's security certificate yet. Onion
  Board now also checks with the public certificates it comes with. If something on the way
  (an antivirus, a school or work network) replaced the certificate, it's still refused, and
  the message now says so.
