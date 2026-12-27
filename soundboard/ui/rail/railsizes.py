"""The tab rail's sizes (ui/rail/sidebar.py), shared by its parts: the tab buttons
(railtabs.py), the On Air card (onaircard.py) and the update card (updatecard.py)."""
from __future__ import annotations

ICON = 20          # a tab's icon on the rail
SHUT_W = 57        # the rail's width, shut: its 1 px edge, 8, a 40 px button, 8...
OPEN_W = 184       # room for the brand and expanded listening status
FULL_W = (SHUT_W + OPEN_W) // 2   # dragged at least halfway, open (let go there, it
                   # snaps open): the mid layout until everything fits (_full_fit), then
                   # the full one. Short of halfway, the shut one, its icon column centred
SNAP_W = SHUT_W + round(0.6 * (OPEN_W - SHUT_W))   # dragged this wide, it's open all
                   # the way: no squeezed in-between layout
LOGO = 30          # the onion: with its 5 px glow room, a tab button's width (BUTTON_W)
BUTTON_W = 40      # a button on the shut rail; open, its icon stays in this column too
ROW_H = 40         # a row's height, with room...
TIGHT_H = 34       # ...and in a short window
PAD_LESS = 10      # a tab's padding there, over and under: this much less (themesheet.py)
COMPACT_H = 27     # only genuinely short windows use smaller targets
SIDE_SHUT = 8      # the rail's own side margins, shut (a 40 px button)...
SIDE_OPEN = SIDE_SHUT   # ...and open: the same, so the onion and icons don't move
LIVE_BAR_W = 3     # a live tab's bar on the rail's outer edge (Settings > Live tabs: tint)
ICON_PAD = " "   # Qt puts only ~4 px between a button's icon and its words, and with a
                      # style sheet on, no style or QSS rule can change that: an en space
                      # (~6 px) in front of the words does
TEXT_W = OPEN_W - 2 * SIDE_OPEN - ICON - 24   # a name's room on the open rail (icon,
                                              # padding, border, the gap after the icon)
