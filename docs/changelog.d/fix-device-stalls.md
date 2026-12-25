- A sound device that stops without saying so (a headset pulled out while it played through
  DirectSound) is noticed and opened again, instead of staying silent and keeping one CPU core
  busy.
- After the PC wakes from sleep or stood still for a moment, sound devices that still work
  aren't closed and opened again, which only made a gap. A mic that takes a few seconds to
  start (some wireless headsets) isn't cut off while it does.
