- Installing the virtual cable without a window (the installer's box, the setup guide) now
  locks the folder VB-Audio's setup sits in before Windows runs it as admin: nothing can be
  added, changed or swapped in it, and only the pack's own files may be there. Before, a
  program running as you could slip a file in beside the genuine setup.
- The installer starts Windows PowerShell by its full path instead of looking it up.
- The release build only installs exact, hash-checked packages and tools: pip packages
  with their SHA-256 hashes, GitHub Actions by commit, and the Inno Setup, MinGW-w64 and
  wingetcreate downloads by SHA-256.
