"""The control API's app side: `dispatch` carries out one request on the window (UI
thread), the sounds, the play queue and the key pictures here, the tabs in `remotetabs`
(`remote` re-exports them)."""
from __future__ import annotations

import base64
from typing import TYPE_CHECKING

from soundboard import i18n
from soundboard.control.api.remoteparams import (BAD_ON, find_category, find_sound, no_sound,
                                                 on_value, set_volume)
from soundboard.control.api.remotetabs import (APP_ACTIONS, LIVE_ACTIONS, RADIO_ACTIONS,
                                               VOICE_ACTIONS, dispatch_apps, dispatch_live,
                                               dispatch_mode, dispatch_radio, dispatch_setups,
                                               dispatch_voice, ai_state, live_state, mode_state,
                                               radio_state,
                                               set_mic_gate)

if TYPE_CHECKING:
    from soundboard.ui.window.mainwindow import MainWindow


# An Onion Watch alarm rings its pad as the voice "<sound id>:ring:<trigger>"
# (soundboard.features.triggers.triggershost.RING): phones and Stream Deck see the pad playing.
RING = ":ring:"


def pad_of(voice: str) -> str:
    """The sound a playing voice is: an alarm's ring is its pad's."""
    return voice.split(RING, 1)[0]


def library_revision(cfg) -> str:
    """Change detector for phones. Only computed on request, never sends dates or paths."""
    return str(hash((tuple(cfg.categories), tuple(
        (m.id, m.name, tuple(m.tags), m.hotkey, m.color, m.volume, m.loop, m.mode,
         m.plays, m.duration, bool(m.fx), m.added) for m in cfg.sounds))))


def queue_revision(mw: MainWindow) -> str:
    return str(hash(tuple(s for s in mw.playctl._queue if mw.meta(s) is not None)))


def dispatch(mw: MainWindow, action: str, params: dict) -> tuple[int, object]:
    """Carry out one request on the window (UI thread)."""
    from soundboard.control.api import streamapi
    cfg = mw.cfg
    playing = mw.engine.playing()
    sounding = list(dict.fromkeys(pad_of(v) for v in playing))
    if action == "help":
        from soundboard.control.api.remote import ENDPOINTS
        return 200, {"endpoints": {f"/api/{a}": d for a, d in ENDPOINTS.items()},
                     "key": "send it as ?token=…, an X-Token header or Authorization: "
                            "Bearer …"}
    if action == "status":
        from soundboard import __version__
        from soundboard.control.api import keyimage
        return 200, {"version": __version__, "category": cfg.category,
                     "playing": [s for s in sounding if s in mw.pads],
                     "playing_progress": {pad_of(v): round(float(prog), 3)
                                          for v, (prog, _) in playing.items()
                                          if pad_of(v) in mw.pads},
                     "paused": bool(playing) and all(p for _, p in playing.values()),
                     "live": bool(mw.engine.sending),
                     "voice": mw.voice.fx.btn_power.isChecked(),
                     "voice_name": getattr(mw.voice.fx, "preset", ""),
                     "voices_on": mw.voice.on_keys() if mw.tabctl.tab_on("voice") else [],
                     "setup_ok": mw.statusctl.setup_state == "ok",
                     "mic": bool(cfg.mic_enabled),
                     "hear": bool(mw.engine.mic_check),
                     "hotkeys": bool(mw.hkctl.hotkeys_on),
                     "keys": keyimage.controls_look(cfg.theme, cfg.language),
                     "language": i18n.current(),   # the one showing (cfg's needs a restart)
                     "mic_gate": bool(cfg.mic_gate),
                     "clean_mic": mw.clean_mic.is_on(),
                     "hear_sounds": bool(cfg.monitor_sounds),
                     "repeat": mw.playctl.repeat,
                     **ai_state(mw),
                     "alerts_on": streamapi.alerts_on(mw),
                     "chat_on": bool(streamapi.chat_rules(mw).get("on", True)),
                     **queue_state(mw),
                     **({"pad_sort": cfg.pad_sort, "library_revision": library_revision(cfg),
                         "queue_revision": queue_revision(mw),
                         "paused_ids": [sid for sid, (_, paused) in playing.items()
                                        if paused and sid in mw.pads]}
                        if params.get("pads") == "1" else {}),
                     "volume": mw.vol_sound.spin.value(),
                     "mic_volume": mw.vol_mic.spin.value(),
                     "headphones_volume": mw.vol_mon.spin.value(),
                     **live_state(mw), **mode_state(mw, full=False),
                     "radio": radio_state(mw)}
    if action == "sounds":
        from soundboard.control.api import keyimage
        q = (params.get("q") or "").strip().casefold()
        cat = None
        if params.get("category"):
            cat = find_category(cfg, params["category"])
            if cat is None:
                return 404, {"error": f"no category called {params['category']!r}",
                             "categories": list(cfg.categories)}
        rows = [{"id": m.id, "name": m.name, "hotkey": m.hotkey,
                 "categories": list(m.tags), "color": m.color,
                 "playing": m.id in sounding, "volume": round(m.volume * 100),
                 "loop": m.loop, "press": m.mode, "plays": m.plays,
                 "duration": round(m.duration, 2), "effects": bool(m.fx),
                 "look": keyimage.look(m, cfg.theme)}
                for m in cfg.sounds
                if (not q or q in m.name.casefold()) and (cat is None or cat in m.tags)]
        if params.get("orders") == "1":
            from soundboard.sounds.config import sorted_sounds
            for how in ("name", "newest"):
                ranks = {m.id: i for i, m in enumerate(sorted_sounds(cfg.sounds, how))}
                for row in rows:
                    row[how + "_rank"] = ranks[row["id"]]
            return 200, {"sounds": rows, "categories": list(cfg.categories),
                         "library_revision": library_revision(cfg)}
        return 200, rows
    if action == "categories":
        return 200, list(cfg.categories)
    if action == "key_image":
        return key_image(mw, params, sounding)
    if action == "seek" or (action == "pause" and "id" in params):
        sid = params.get("id", "")
        if not sid or sid not in mw.pads or sid not in playing:
            return 409, {"error": "that pad is not playing"}
        if action == "seek":
            try:
                at = float(params.get("at", ""))
            except ValueError:
                at = -1
            if not 0 <= at <= 1:
                return 400, {"error": "at= takes a fraction from 0 to 1"}
            if not mw.engine.seek(sid, at):
                return 409, {"error": "that pad is no longer playing"}
            return 200, {"id": sid, "at": at}
        on = on_value(params, playing[sid][1])
        if on is None:
            return 400, BAD_ON
        mw.engine.set_paused(sid, on)
        return 200, {"id": sid, "paused": on}
    if action == "pause":
        paused = bool(playing) and all(p for _, p in playing.values())
        on = on_value(params, paused)
        if on is None:
            return 400, BAD_ON
        return 200, {"paused": mw.engine.pause_all(on)}
    if action == "random":
        cat = params.get("category")
        if cat:
            cat = find_category(cfg, cat)
            if cat is None:
                return 404, {"error": f"no category called {params['category']!r}",
                             "categories": list(cfg.categories)}
        sid = mw.playctl.play_random(cat)
        if sid is None:
            return 404, {"error": "no sound to play there"}
        m = mw.meta(sid)
        return 200, {"playing": sid, "name": m.name if m is not None else ""}
    if action == "last":
        sid = getattr(mw.playctl, "_last_sid", None)
        m = mw.meta(sid) if sid is not None else None
        if sid is None or m is None:
            return 404, {"error": "nothing has played yet"}
        return streamapi.play_answer(mw, m)
    if action == "category":
        step = (params.get("step") or "").strip().lower()
        if step:
            if step not in ("next", "prev", "previous"):
                return 400, {"error": "step= takes next or prev"}
            mw.hkctl.step_category(1 if step == "next" else -1)
        elif "name" in params:
            name = params["name"].strip()
            match = find_category(cfg, name)
            if name and name.lower() != "all" and match is None:
                return 404, {"error": f"no category called {name!r}",
                             "categories": list(cfg.categories)}
            mw.catctl.set_category(match or "")
        else:
            return 400, {"error": "say which: ?name=… or ?step=next / prev"}
        return 200, {"category": cfg.category}
    if action == "volume":
        err = set_volume(mw.vol_sound.spin, params)   # -> set_option("sound_vol")
        return err or (200, {"volume": mw.vol_sound.spin.value()})
    if action in ("mic_volume", "headphones_volume"):
        spin = (mw.vol_mic if action == "mic_volume" else mw.vol_mon).spin
        return set_volume(spin, params) or (200, {action: spin.value()})
    if action == "queue":
        return dispatch_queue(mw, params)
    if action == "skip":
        if not (mw.playctl._queue or mw.linkbar.up_next() or mw.current in playing):
            return 404, {"error": "nothing is playing or waiting"}
        mw.playctl.skip_next()
        return 200, {"skipped": True, **queue_state(mw)}
    if action == "repeat":
        on = on_value(params, mw.playctl.repeat)
        if on is None:
            return 400, BAD_ON
        mw.playctl.set_repeat(on)
        return 200, {"repeat": mw.playctl.repeat}
    if action in VOICE_ACTIONS:
        return dispatch_voice(mw, action, params)
    if action in LIVE_ACTIONS:
        return dispatch_live(mw, action, params)
    if action == "mode":
        return dispatch_mode(mw, params)
    if action in APP_ACTIONS:
        return dispatch_apps(mw, action, params)
    if action in ("setups", "setup"):
        return dispatch_setups(mw, action, params)
    if action in streamapi.STREAM_ACTIONS:
        return streamapi.dispatch(mw, action, params)
    if action == "hotkeys":
        on = on_value(params, mw.hkctl.hotkeys_on)
        if on is None:
            return 400, BAD_ON
        mw.hkctl.set_hotkeys_on(on, remote=True)
        return 200, {"hotkeys": mw.hkctl.hotkeys_on}
    if action == "mic_gate":
        on = on_value(params, bool(cfg.mic_gate))
        if on is None:
            return 400, BAD_ON
        set_mic_gate(mw, on)
        return 200, {"mic_gate": bool(cfg.mic_gate)}
    if action in RADIO_ACTIONS:
        return dispatch_radio(mw, action, params)
    if action == "live":
        on = on_value(params, bool(mw.engine.sending))
        if on is None:
            return 400, BAD_ON
        mw.set_sending(on)
        return 200, {"live": bool(mw.engine.sending)}
    if action == "mic":
        on = on_value(params, bool(cfg.mic_enabled))
        if on is None:
            return 400, BAD_ON
        mw.chk_mic.setChecked(on)   # -> on_mic_toggle
        return 200, {"mic": bool(cfg.mic_enabled)}
    if action == "hear":
        on = on_value(params, bool(mw.engine.mic_check))
        if on is None:
            return 400, BAD_ON
        mw.btn_check.setChecked(on)   # -> on_mic_check
        return 200, {"hear": bool(mw.engine.mic_check)}
    if action == "hear_sounds":
        on = on_value(params, bool(cfg.monitor_sounds))
        if on is None:
            return 400, BAD_ON
        mw.chk_monitor.setChecked(on)   # -> set_option("monitor_sounds")
        return 200, {"hear_sounds": bool(cfg.monitor_sounds)}
    if action == "clean_mic":
        if not mw.clean_mic.ok:
            return 409, {"error": "Clean mic isn't in this copy of Onion Board"}
        on = on_value(params, mw.clean_mic.is_on())
        if on is None:
            return 400, BAD_ON
        mw.clean_mic.set_on(on)   # (as its hotkey: no question asked)
        return 200, {"clean_mic": mw.clean_mic.is_on()}
    if action == "replay":
        from engine.playback.engine import SR
        if len(mw.replay.clip()) < int(0.2 * SR):
            return 409, {"error": mw.replay.error or "nothing has played on this PC lately"}
        mw.hkctl.save_replay()
        return 200, {"saved": True}
    # play / stop: one sound, by id or name
    if action == "stop_sounds":
        mw.playctl.stop_sounds()
        return 200, {"stopped": "sounds"}
    if action == "stop" and not ("id" in params or "name" in params):
        mw.playctl.stop_all()
        return 200, {"stopped": "all"}
    m = find_sound(mw, params)
    if m is None:
        return no_sound(cfg, params)
    if action == "stop":
        mw.engine.stop(m.id)
        mw.playctl.drop_pending(m.id)   # pressed while it's read in: it doesn't start
        for v in playing:   # and a Watch alarm ringing it (its bar clears by itself)
            if v.startswith(m.id + RING):
                mw.engine.stop(v)
        return 200, {"stopped": m.id}
    return streamapi.play_answer(mw, m, press=True)


# --------------------------------------------------------------------------- the queue

def queue_state(mw: MainWindow) -> dict:
    return {"queue": [{"id": s, "name": m.name} for s in mw.playctl._queue
                      if (m := mw.meta(s)) is not None]}


def dispatch_queue(mw: MainWindow, params: dict) -> tuple[int, object]:
    """The play queue (the pad menu's Play next, a category's Play all)."""
    if "index" in params or "edit" in params:
        shown = tuple(mw.playctl._queue)
        # A sound deleted on the PC can still be waiting, but queue_state skips it.
        visible = [i for i, sid in enumerate(shown) if mw.meta(sid) is not None]
        if params.get("revision") != queue_revision(mw):
            return 409, {"error": "Up next changed. Try again."}
        try:
            i = int(params.get("index", ""))
        except ValueError:
            i = -1
        if not 0 <= i < len(visible) or shown[visible[i]] != params.get("id"):
            return 409, {"error": "That queue entry has changed."}
        edit = params.get("edit")
        if edit == "play":
            mw.playctl._play_queued_now(visible[i], shown)
        elif edit == "remove":
            mw.playctl._queue.pop(visible[i])
            mw.playctl._say_queue()
            mw.playctl._update_chips(mw.engine.playing())
        elif edit in ("up", "down"):
            to = i + (1 if edit == "down" else -1)
            if not 0 <= to < len(visible):
                return 400, {"error": "cannot move past the end of the queue"}
            mw.playctl._move_queued(visible[i], visible[to], shown)
        else:
            return 400, {"error": "edit= takes play, remove, up or down"}
        return 200, queue_state(mw)
    if (params.get("clear") or "").strip() not in ("", "0"):
        mw.playctl._queue.clear()
        mw.playctl._say_queue()
        return 200, queue_state(mw)
    if "category" in params:
        cat = find_category(mw.cfg, params["category"])
        if cat is None:
            return 404, {"error": f"no category called {params['category']!r}",
                         "categories": list(mw.cfg.categories)}
        if not any(mw.cachectl.playable(m.id) for m in mw.cfg.sounds if cat in m.tags):
            return 404, {"error": "no sound to play there"}
        shuffled = (params.get("shuffle") or "").strip().lower() in ("1", "true", "on", "yes")
        mw.playctl.queue_category(cat, shuffled)
        return 200, {"category": cat, **queue_state(mw)}
    if not ("id" in params or "name" in params):
        return 200, queue_state(mw)
    m = find_sound(mw, params)
    if m is None:
        return no_sound(mw.cfg, params)
    if not mw.cachectl.playable(m.id):   # (a long one asleep is read in when its turn comes)
        return 409, {"error": "that sound hasn't loaded (yet)"}
    now = mw.playctl.queue_sound(m.id)   # nothing playing: it plays at once, not after anything
    return 200, {"playing" if now else "queued": m.id, "name": m.name, **queue_state(mw)}


def switches(mw: MainWindow) -> dict[str, bool]:
    """Whether each on/off control key (keyimage.CONTROLS) is on right now."""
    from soundboard.control.api import streamapi
    r = radio_state(mw)
    playing = mw.engine.playing()
    return {"live": bool(mw.engine.sending), "voice": mw.voice.fx.btn_power.isChecked(),
            "mic": bool(mw.cfg.mic_enabled), "hotkeys": bool(mw.hkctl.hotkeys_on),
            "hear": bool(mw.engine.mic_check), "mic_gate": bool(mw.cfg.mic_gate),
            "pause": bool(playing) and all(p for _, p in playing.values()),
            "radio": bool(r.get("on")), "radio_live": bool(r.get("live")),
            "radio_hear": bool(r.get("hear")), "alerts": streamapi.alerts_on(mw),
            "chat": bool(streamapi.chat_rules(mw).get("on", True))}


def key_image(mw: MainWindow, params: dict, sounding: list[str]) -> tuple[int, object]:
    from soundboard.control.api import keyimage

    try:
        size = int(params.get("size") or keyimage.SIZE)
    except ValueError:
        return 400, {"error": "size= takes a number of pixels"}
    size = max(keyimage.MIN_SIZE, min(keyimage.MAX_SIZE, size))
    kind = (params.get("control") or "").strip().lower()
    if kind:
        if kind not in keyimage.CONTROLS:
            return 404, {"error": "no such control", "controls": list(keyimage.CONTROLS)}
        now = switches(mw)
        on = on_value(params, now.get(kind, False)) if params.get("on") else now.get(kind, False)
        if on is None:
            return 400, BAD_ON
        label = params.get("label") or ""
        sub = params["sub"] if "sub" in params else None
        color = (params.get("color") or "").strip()
        data = base64.b64encode(
            keyimage.control_png(kind, on, size, label=label, sub=sub, color=color)
        ).decode("ascii")
        return 200, {"control": kind, "on": on,
                     "look": keyimage.controls_look(mw.cfg.theme, mw.cfg.language),
                     "image": f"data:image/png;base64,{data}"}
    m = find_sound(mw, params)
    if m is None:
        return no_sound(mw.cfg, params)
    flag = (params.get("playing") or "").strip().lower()
    playing = m.id in sounding if flag == "" else flag in ("1", "true", "on", "yes")
    try:
        progress = float(params.get("progress") or 0.0)
    except ValueError:
        progress = 0.0
    data = base64.b64encode(keyimage.png(m, playing, size, progress=progress)).decode("ascii")
    return 200, {"id": m.id, "look": keyimage.look(m, mw.cfg.theme),
                 "image": f"data:image/png;base64,{data}"}
