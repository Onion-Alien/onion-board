- Every sound now plays in the new playback engine, always: the old Python mixer it could fall
  back to is gone, so a busy PC can no longer make your sounds stutter by switching to it.
  Anything the engine can't run is left out and noted in the log instead (a voice on your
  sounds with an add-on effect plays without it).
- If the playback engine is missing from an install, Onion Board still opens and says so,
  but plays no sounds until it's reinstalled.
