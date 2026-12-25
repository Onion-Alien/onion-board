- Fixed: a yt-dlp update that failed because the connection dropped wasn't tried again until the
  next day. It's now tried again after a minute, after ten, and the next time you open the app.
- Installing or updating an add-on, a downloaded voice or yt-dlp waits a few seconds when Windows
  says a file is in use (an antivirus scan, a program that's just closing) instead of failing.
