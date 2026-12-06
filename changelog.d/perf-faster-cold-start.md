- Starting with a board of sounds added by an older version no longer reads each sound's
  file on the window's thread to tell it apart: it's done while the sounds load, so the
  window doesn't stutter while it comes up.
- The window comes up sooner: the voice changer's ~130 pictures are no longer all read
  while it's built, only the ones on screen, as they're drawn.
