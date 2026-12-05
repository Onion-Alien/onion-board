- When an output device won't open, the new playback engine now tries again by itself (a bigger
  buffer, DirectSound, WinMM, exclusive mode, then your default device) instead of handing your
  sounds back to the old, slower Python mixer.
