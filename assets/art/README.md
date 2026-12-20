# Artwork

Small pictures the app shows when they're here (`soundboard/ui/art.py`). Every one
is optional: without it a voice tile shows a painted "?" and the Voice tab its
painted icon.

They're square PNGs, 128 px, shown with rounded corners at 16–30 px, so a bold
silhouette on a plain background reads best. `scripts/pictures/prepare_art.py <folder>`
crops, shrinks and names a folder of generated pictures into here.

Only artwork made for this project goes here (no third-party images).

| File | Shown |
|---|---|
| `voice-chipmunk.png` … `voice-podcast-voice.png` | the voice changer's tiles, and the Voice tab while that voice is on. The name is the voice's name in lowercase with dashes: `voice-deep-voice`, `voice-walkie-talkie`, `voice-old-telephone`, `voice-stadium-announcer` |
| `voice-custom.png` | the "My own mix" tile, and your saved voices' tiles |
| `ai-voice-bear.png` … `ai-voice-bean.png` | the AI voices' cards, by the voice's id in `modules/ai-voices/voices.json` (`ai-voice-titan`, `ai-voice-squeak`); without one the card shows the voice's emoji |
| `achievement-first_blood.png` … `achievement-no_life.png` | Settings > Achievements' badges, by the achievement's id in `soundboard/core/community/achievements.py` `ALL`; shown round at 44 px, greyed while locked. Without one (the usual case) the badge is Bun drawn in code (`soundboard/features/settings/badges.py`) |
| `live-nightcore.png` … `live-underwater.png` | the Sounds tab's Live controls preset tiles, by the preset's name in lowercase with dashes (`live-slowed-reverb`, `live-bass-boosted`); 202 × 116 px, centre-cropped to the tile. Without one the tile shows a painted wave |
| `voice-random.png` | the "Random voice" tile (without it, a die painted in code) |
| `onion-watch.png` | the Onion Watch logo on the Triggers tab before the add-on is installed (192 px, drawn by Onion Watch's own `theme.logo_image`; without it the card has no logo) |
