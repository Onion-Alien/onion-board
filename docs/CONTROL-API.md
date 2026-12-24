# Control API

Onion Board can be driven by other programs on the same PC: a Stream Deck, Streamer.bot,
Firebot, Touch Portal, Bitfocus Companion, SAMMI, Mix It Up, TikFinity, AutoHotkey or
your own script. Turn it on in **Settings → Remote → Remote control**. The *Streamer
guide* and *Copy AI prompt* buttons there help you set it up.

Two things need no links at all: a Stream Deck with the
[Onion Board plugin](https://github.com/Onion-Alien/onion-board/releases/latest/download/com.onionalien.onionboard.streamDeckPlugin),
and Twitch channel points, alerts and chat commands with **Settings → Remote → Connect
Twitch**.

`/api/help` always lists every endpoint with what it takes, straight from the app.

## The basics

- Address: `http://127.0.0.1:7474` (the port can be changed in Settings). It only
  listens on this PC; never forward it to the internet.
- From another PC: tick *Let my other devices connect too, with Tailscale* there. With the
  free app [Tailscale](https://tailscale.com) on both, signed in to the same account, the
  same links work with the address Settings shows in place of `127.0.0.1` (the number, not
  the PC's name). Five wrong keys in a row lock a device out for a minute, and
  `/api/say?clipboard=1` stays this PC's.
- Every request needs the key shown in Settings, as `?token=KEY`, an `X-Token: KEY`
  header or `Authorization: Bearer KEY`.
- GET or POST, every answer is JSON. A POST can send its values as a JSON object or a
  form instead of in the URL (a value in the URL wins).
- Switches take `on=1`, `on=0` or `on=toggle` (no `on=`: toggle).
- Names (sounds, categories, voices) match exactly, any case. A wrong sound or voice
  name answers 404 with `did_you_mean`.
- Errors: 400 a value it can't use, 401 wrong key, 404 no such thing, 409 not ready (a
  sound still loading or being saved, a tab switched off), 413 a body over 64 KB, 503 the app was busy
  (safe to retry).

## Sounds, voice and everything else

| Endpoint | Does |
|---|---|
| `/api/status` | what's playing (`playing_progress`: how far each is, 0-1) and queued, the category, live / voice / mic / hear, `alerts_on`, `chat_on`, `voices_on` (what's changing your mic: `fx`, `ai`, `lang`), `ai_voice`, `clean_mic`, `hear_sounds`, `repeat`, `setup_ok` (false: others can't hear your sounds yet), `volume`, `mic_volume`, `headphones_volume`, live speed and effects, sound mode, radio, `language` (the one the app shows: `en`, `de`, `zh-CN`, …) |
| `/api/sounds[?q=&category=]` | every sound with its hotkey, categories, colour, volume, loop, press mode, plays, length, effects, look |
| `/api/key_image?id=…[&playing=1&progress=0.5&size=144]` | the sound's pad drawn as on the board (theme, picture, name), as a PNG `data:` URL for a Stream Deck key; `look` in `/api/sounds` changes when it would. `?control=stop`, `random`, `live`, `voice`, `mic`, `hotkeys`, … (a wrong name lists them all) `[&on=1\|0&label=…&sub=…&color=#rrggbb]` draws that key as the same card (`keys` in `/api/status` changes when those would) |
| `/api/play?name=` / `?id=` | play a sound, as pressing its pad does (with *Press a sound again to stop it* on, a second one stops it) |
| `/api/stop[?name=]` | stop one sound, or everything (the radio, programs and voices too) |
| `/api/stop_sounds` | stop every sound and empty *Up next*; the radio, programs and voices carry on |
| `/api/pause`, `/api/random[?category=]`, `/api/last`, `/api/queue` | pause, a random sound, the last one again, the play queue |
| `/api/status?pads=1` | also returns the PC's `pad_sort`, `paused_ids`, and opaque `library_revision` and `queue_revision` values |
| `/api/sounds?orders=1` | returns an object with `sounds` in custom order (including `name_rank` and `newest_rank`), `categories` and `library_revision`. Refresh when the revision changes. For `plays`, sort by descending play count, keeping ties in custom order. |
| `/api/seek?id=…&at=0.5`, `/api/pause?id=…&on=1` | jump to a fraction from 0 to 1 or pause/resume one playing pad |
| `/api/queue?edit=up&index=1&id=…&revision=…` | play now, move or remove one entry (`play`, `up`, `down`, `remove`). Use its zero-based index, sound id and the queue revision from the same status response. A stale edit returns 409. |
| `/api/skip` | the player's next button: the next sound in *Up next* starts now; with nothing waiting, the one playing stops (404: nothing is playing or waiting) |
| `/api/repeat` | the player's *Repeat*: the song playing loops, and so does each one after it |
| `/api/category`, `/api/volume` | the category showing, the sounds' volume |
| `/api/mic_volume`, `/api/headphones_volume` | *My mic* (how loud others hear you) and *My headphones* (how loud you hear everything): `?set=0-1000` or `?step=up` / `down`, as `/api/volume` |
| `/api/hear_sounds` | *Hear it myself*: whether you hear your own sounds (others still do) |
| `/api/live`, `/api/mic`, `/api/hear`, `/api/mic_gate` | the Live / Muted panic switch (Muted: others hear none of your sounds; your plain mic still goes out unless a voice changer is on or *Send my mic* is off), your mic, *Hear what they hear*, *Mute my mic while a sound plays* |
| `/api/voice?name=` / `?random=1` `[&seconds=30]` | the voice changer: a voice, a random one, for a while or for good |
| `/api/clean_mic` | *Clean mic*: takes background noise out of your mic; off while you play an instrument or sing (409: it isn't in this copy) |
| `/api/all_voices` | every voice off at once (the voice changer, an AI voice, a language), and the same ones back on |
| `/api/ai_voice?name=` / `?on=` | an AI voice, if the *AI voices* add-on is in (409 if not); alone: the voices there are and which one is on |
| `/api/voices`, `/api/say?text=` | the voices, a line in the computer voice (several lines are said in turn; a POST can send the words as its body, plain text or JSON). `?clipboard=1` says what's copied on this PC, `?again=1` the last line again, `?stop=1` stops it |
| `/api/setups`, `/api/setup?name=&tab=` | *My voice combos* on the Sounds, Radio or Apps live controls |
| `/api/speed`, `/api/pitch`, `/api/effects`, `/api/reset` | live speed, pitch and effects on every sound |
| `/api/mode` | who's listening (Game, Voice chat, Clean, Advanced) |
| `/api/apps`, `/api/app?name=&send=&volume=` | the Apps tab: send one program's sound |
| `/api/hotkeys` | every global hotkey off (to type) or on |
| `/api/replay` | save the instant replay as a sound |
| `/api/stations`, `/api/radio…` | the Radio tab (`loading: true` with no `stations`: the list is still on its way, ask again in a second) |

## Chat commands: `/api/chat`

Have your bot send **every chat line** here:

```
/api/chat?mod=0&sub=0&vip=0&broadcaster=0&token=KEY&user=NAME&message=MESSAGE
```

(`badges=` as Twitch sends them, or `role=mod`, work too.) Put `message=` **last** and
URL-encode it: a role sent after it isn't used, because a bot that pastes a viewer's text
in as it is would let them type `!stop&broadcaster=1`. Onion Board runs the commands
itself:

| Command | Does | Who by default |
|---|---|---|
| `!sound <name>` | plays it (an exact name, or the one sound whose name starts with or holds it) | everyone |
| `!sounds` | lists the sounds chat may play | everyone |
| `!random [category]` | a random sound | everyone |
| `!say <text>` | says it in the computer voice | off |
| `!voice <name>` | a voice for 30 seconds | mods |
| `!stop` | stops every sound | mods |

The answer says whether it ran (`handled`), why not (`reason`, and `wait` seconds on a
cooldown) and `reply`: a line for your bot to post back in chat (empty: post nothing).

Change the rules with `/api/chat_rules` (alone: what they are now):

- who may use each: `sound=`, `sounds=`, `random=`, `say=`, `voice=`, `stop=` set to
  `everyone`, `subs`, `vips`, `mods`, `broadcaster` or `off`
- `tts=everyone` (or subs…): every chat line that isn't a command is read out, as
  `tts_format=` says (`{user} says {message}`)
- `user_cooldown=30`, `cooldown=5`: seconds between one viewer's commands and between
  anyone's (mods and the broadcaster don't wait)
- `category=Chat`: chat may only play sounds from this category
- `blocked=word,word`: a line with one of these does nothing; links are read as "link"
  unless `links=1`; `max_length=200` characters are spoken at most
- `prefix=!`, `voice_seconds=30`, `reply_list=`, `reply_missing=`, `on=0` (all off),
  `reset=1`

`on=` and `links=` take `toggle` too.

## Alerts and donations: `/api/event`

Send each follow, sub, gift sub, cheer, raid, donation, channel-point redemption or
TikTok gift:

```
/api/event?type=donation&user=NAME&amount=5&currency=USD&message=MESSAGE&id=ID&token=KEY
```

Types: `follow`, `sub`, `resub`, `gift_sub`, `cheer`, `raid`, `donation`, `redeem`,
`gift`, `like`, `share`, `hype_train`, or a name of your own. Other tools' names are
understood too (`tip`, `bits`, `subscriber`, `channel.follow`, `kofi`, `superchat`…). An
`id` that came before is skipped, so an alert sent twice plays once. `test=1` fills in a
test viewer (and is a follow when there's no `type=`).

What each type does is set once with `/api/alerts`:

```
/api/alerts?type=follow&sound=Airhorn
/api/alerts?type=donation&say=Thanks {user} for {amount}: {message}
/api/alerts?type=donation&min=50&category=Big%20moments
/api/alerts?type=redeem&voice=Chipmunk&voice_seconds=60
```

`sound=` plays one, `category=` a random one from it (`*`: any), `say=` speaks a line
(`{user}`, `{amount}`, `{currency}`, `{message}`, `{reward}`, `{months}`, `{count}`,
`{tier}`), `voice=` turns a voice on for `voice_seconds`. With `min=` the rule only
counts from that amount up; the highest one reached is used. `clear=1` removes a rule,
`on=0` switches every alert off, `?type=raid&on=0` (or `toggle`) that one rule. `/api/alerts` alone lists every rule; `?type=raid` alone
lists that type's rules (an empty list when it has none). A request can also say it all itself
(`/api/event?type=raid&sound=Airhorn`), which needs nothing set: put its `sound=`, `category=`,
`say=` or `voice=` before `user=` and `message=`. After them they're not used, as a viewer's
name pasted in unencoded (`Ann&sound=Scream`) could have added them.

Viewer text that's spoken goes through the chat rules' blocked words, links and length.

### Sending the JSON other tools make

A POST to `/api/event` may carry what these send, as it is: **Twitch EventSub**
notifications, **StreamElements** (widget and socket events), **Streamlabs** socket
events and **Ko-fi** webhooks (its `data=` form). Those services send to the internet,
not to your PC, so let Streamer.bot or Firebot receive them and forward them here.
Twitch sends a `channel.subscribe` for everyone who is given a sub, on top of the gift:
those (`is_gift`) do nothing, so a gift is one `gift_sub` alert with its size in
`{count}`.

### Where each tool sends a request

- **Streamer.bot:** a sub-action *Core → Network → Fetch URL*. Chat: a *Twitch → Chat
  Message* trigger calling `/api/chat?mod=%isModerator%&sub=%isSubscriber%&vip=%isVip%&user=%user%&message=%rawInputUrlEncoded%`.
  Alerts: each event's trigger calling `/api/event?type=…` with its variables.
- **Firebot:** the *HTTP Request* effect on events and commands.
- **TikFinity:** *Actions → Call webhook*: `/api/event?type=gift&user={nickname}&reward={giftname}&count={repeatcount}`.
- **Mix It Up, SAMMI:** their web request command.
- **Stream Deck:** the [Onion Board plugin](https://github.com/Onion-Alien/onion-board/releases/latest/download/com.onionalien.onionboard.streamDeckPlugin) (`addons/streamdeck/`,
  on every release) needs no links at all. Without it: *System → Website*, ticking *GET
  request in background*.

URL-encode anything a viewer typed (a space is `%20`).

## The feed: `/api/feed`

What chat commands and alerts did, oldest first, for an overlay or a bot:
`/api/feed?since=LAST_ID` answers `events` (`id`, `time`, `kind`, `user`, the sound's
`name`, what was said…) and `last`, the id to ask from next time. It's kept in memory
only, the last 200.
