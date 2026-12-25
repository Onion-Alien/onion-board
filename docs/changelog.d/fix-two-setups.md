- Fixed: two Onion Board installers running at once (opened twice, or the app opened while its
  update installed) could leave the app with missing files, so it wouldn't open. Now the second
  one stops before it touches anything.
- Fixed: an update that was cut off could make every later one say a file was in use.
