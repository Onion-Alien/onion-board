- Playing a sound costs less: the player card and its seek bar are only drawn again
  when the bar has moved on screen, not on every tick.
- Adding sound files does less over again: each file is identified once, and the
  import card draws Bun once instead of for every sound that lands.
