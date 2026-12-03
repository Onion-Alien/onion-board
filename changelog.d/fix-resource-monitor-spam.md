- Opening and closing the Resource monitor quickly no longer keeps a CPU core busy: the
  sounds folder is measured once every 30 seconds instead of at every opening, and the
  last numbers stay up when it's opened again.
- Release RAM counts the songs it lets go of that were being read from disk, so it says
  how much it freed instead of just "Done". Pressing it again straight away does nothing
  more, and the numbers update right after it.
- After Release RAM, Onion Watch's ringing triggers, a trigger card's sound check and the
  headphone preview read the sound back in and play it, instead of doing nothing.
