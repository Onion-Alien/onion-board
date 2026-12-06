- Starting with a board of sounds added by an older version no longer reads each sound's
  file on the window's thread to tell it apart: it's done while the sounds load, so the
  window doesn't stutter while it comes up.
