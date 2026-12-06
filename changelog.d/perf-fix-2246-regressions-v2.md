- The Textured background is drawn once per window size again and copied on each repaint,
  so clicking pads, opening menus and leaving the window open use less CPU and the audio
  runs smoother meanwhile.
- Switching the theme no longer rebuilds a closed Settings in the background, which made
  menus and clicks stutter for a few seconds after the switch. Settings is built the next
  time you open it.
