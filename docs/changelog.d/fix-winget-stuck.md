- When Windows' winget gets stuck while Onion Board fetches FFmpeg, the app now moves on to its
  own download after 2 minutes. Before, you could wait 15 minutes or more. A slow download that
  still moves is left to finish, and *Stop* now ends winget at once.
- Turning off *Use less data* now gets a missing FFmpeg right away, like turning off Offline
  mode does.
