- With Lite mode on, Onion Board no longer builds Settings, an Edit sound window and a
  few menus ahead at start, so they don't sit in memory unopened: each is made the first
  time you open it.
- Onion Board loads less of its own code before the window shows (about 55 fewer
  modules): backups, sound packs, Tor, Settings, Edit sound and other parts load when
  they're first used.
- Settings built again after you close it with a search typed no longer builds every
  page in the background, only the first one, as at start.
