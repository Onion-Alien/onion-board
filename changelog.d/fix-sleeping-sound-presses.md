- Letting go of a hold-to-play key, pressing ■, a second press of a toggle pad, a
  trigger stopping or a stop from the control API now stops a sound that was still
  being read in after Release RAM: before, it started anyway once it was in and kept
  playing (a looping one until Stop all).
- A long sound pressed while the board was still loading (Save space or Off storage)
  now plays once it's read in, instead of the press being lost.
- Edit sound reads a sound in that Release RAM put to sleep, so its first Preview plays.
- ▶ after dragging the seek bar of a sound Release RAM put to sleep now starts where
  you dragged to, not from the beginning.
- Most played and the play-count achievements no longer count a press that played
  nothing (a toggle pad being stopped, or no audio device open).
