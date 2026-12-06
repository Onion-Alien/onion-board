"""Python's block mixers, kept as the reference the native engine is tested against.

The app never imports this package (tests/test_reference_mix.py checks): every output
plays on the native engine (obengine.cpp, enginenative.py). These are the mixers it
replaced, unchanged: EngineBus's _main, _mon and _obs with the buses they fill, and
EngineRender's voices read into a block with the sounds bus's pitch, live effects, EQ
and the destination's processing. tests/conftest.py plugs them into Engine (install), so
a test can make any output both ways and compare them block for block.
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import numpy as np

from soundboard.mic import directmic
from soundboard.audio import nativedsp, volumeline
from soundboard.audio.dsp import hermite
from soundboard.audio.sendfx import Limiter, SafetyLimiter, SmartMono
from soundboard.audio.reference import mixlegacy
from soundboard.audio.reference.mixlegacy import EQ, Ducker
from soundboard.audio.engineparts import (
    SR,
    CH,
    I16_SCALE,
    loud_boost,
    finite,
    peak,
    soft_limit,
    is_xrun,
    _add,
    _aa_taps,
    loop_xf,
    loop_wrap,
    frames_of,
    span,
    AuxSource,
    LivePitch,
)


FADE_S = 0.010  # fade when a sound is stopped early (no clicks)
# a sound's own live stage rings on past its end while louder than this, at most
# TAIL_S (as the bake keeps its echo / reverb tail: soundfx)
RING_FLOOR = 1e-3
TAIL_S = 3.0


class ReferenceMix:
    """The mixers, as methods Engine takes on (install)."""

    if TYPE_CHECKING:   # everything else is the Engine's own (install plugs these into it)
        sound_fx: dict

        def __getattr__(self, name: str) -> Any: ...

    def _sound_voice_fx(self, out: str, x: np.ndarray) -> np.ndarray:
        """The Live controls setup's voice changer on `out`'s sounds."""
        spec, gen = self.sound_voice, self._sound_voice_gen
        got = self._svoice.get(out)
        if got is None or got[1] != gen:
            chain = got[0] if got is not None else None
            if chain is None:
                from soundboard import voicefx
                chain = voicefx.VoiceChain()
            chain.configure(spec)
            self._svoice[out] = got = (chain, gen)
        return got[0].process(x, self.rates[out])

    def _can_play(self) -> bool:
        return True   # (the mixers below play every sound)

    def copy_plays(self, rate: int) -> bool:
        return True   # (each output's mix reads its own rate's copy)

    def _direct_voice_delay(self) -> float:
        """Frames (at the send rate) the newest frame of the send mix is behind the newest
        clean mic, in your voice: what the resampler holds back, what waits in the fifo,
        the limiter's lookahead. (The mic effect fills in for a late block with the mic
        from the same moment; a voice changer's own delay doesn't count: the effect
        doesn't fill in with your real voice then, see _direct_mic_gain.)"""
        d = self._rs_main.held() + self.fifo_direct.count
        if self.limiter_on:
            d += self._stage("main", Limiter).la
        return d

    def _stage[T](self, out: str, kind: type[T]) -> T:
        """This output's Limiter / SmartMono / Ducker, made for its current rate."""
        key = (out, kind.__name__)
        f = self._send.get(key)
        if f is None or f.rate != self.rates[out]:
            f = self._send[key] = kind(self.rates[out])   # pyright: ignore[reportCallIssue]  # a stage takes its rate
        return f

    def _main(self, outdata, frames):
        mix, idle, play = self._bus("main", frames, self.sound_vol)
        self.level_play = max(play, self.level_play * 0.85)
        # off with only your voice going out (mic_only): the sounds, radio and programs
        # fade out here, before the mic goes in; the send stage below stays open
        voice = self.mic_only()
        if idle:
            self._glides[("main", "bus")] = 0.0 if voice else 1.0
        else:
            finite(mix)
            mix = self._vol("main", "bus", mix, 0.0 if voice else 1.0)
        if self.main_direct:
            m = self.fifo_direct.read(frames)
            add = self.direct_mode == directmic.MODE_REPLACE
            mix = self._send_bus("main", mix, m, add_mic=add, silent=idle,
                                 sounds_vol=self.sound_vol)
            self._direct_mic_gain()
        else:
            m, add = self.ring_main.read(frames), True
            mix = self._send_bus("main", mix, m, silent=idle, sounds_vol=self.sound_vol)
        # still silence unless the mic went in: every stage below would only pass zeros
        silent = idle and not (add and m is not None and self.mic_enabled
                               and not self.mic_muted and not self.voice_test)
        # muted: others get silence (faded, not cut), nothing else changes
        send = 1.0 if self.sending or voice else 0.0
        if silent:
            self._glides[("main", "send")] = send
        else:
            mix = self._vol("main", "send", mix, send)
        if self.limiter_on:
            lim = self._stage("main", Limiter)
            if not silent:
                mix = lim.process(mix)
            else:
                y = lim.silence(frames)   # None: at rest, zeros out
                if y is not None:
                    mix, silent = y, False
        if silent:
            outdata.fill(0)
            self.level_main *= 0.85
        else:
            pk = limit_peak(mix)   # (soft_limit, and the peak it leaves)
            outdata[:] = mix
            self.level_main = max(pk, self.level_main * 0.85)
        if self._sent_want:   # the headphones hear what's sent (_mon_sent)
            self._feed_sent(None if silent else mix, frames)
        self._nat_tap_py = True   # (a lane taking over starts from here: enginenative)
        for c in self.copies:   # Also play on
            c.write(mix)
        tap = self.main_tap
        if tap is not None:
            tap.append(mix.copy())
        rec = self._rec_buf   # read once: cancel_test_record may clear it meanwhile
        if rec is not None:
            rec.append(mix.copy())
            self._rec_frames_left -= frames
            if self._rec_frames_left <= 0 and self._rec_buf is rec:   # not cancelled
                self._rec_buf = None
                # joined by whoever reads rec_done: seconds of audio is too much
                # to copy in an audio callback
                self._rec_done = (rec, self.rates["main"])

    def _mon(self, outdata, frames):
        # muted only changes what others hear: your sounds keep playing for you as
        # usual. With only your voice going out (mic_only) you still hear your mic, and
        # your sounds as with mic check off (they were cut here once: muting went silent)
        voice = self.mic_check and self.mic_only()
        check = self.mic_check and self.sending or voice
        # hearing what's sent while the send device plays: that mix itself, from main
        sent = check and not voice and not self.mon_voice_only and self._sent_ok()
        path = (check, voice, check and self.mon_voice_only, sent)
        if self.voice_test:   # Test voice: your changed voice alone, whatever else is set
            path = (True, False, True, False)
        to_sent = path[3]
        # On its way to main's mix, but none of it has got here yet: what played goes on
        # until the cushion is full. Faded out at once, the headphones were silent until
        # it filled: 20-70 ms with the mic effect's blocks coming in bunches.
        if to_sent and not self._mon_path[3] and not self._sent_filled(frames):
            path = self._mon_path
            check, voice, _, sent = path
        # Switching what the headphones hear (Hear what they hear on or off): this block
        # still plays the old way, faded out, and the new way fades in from silence
        # next block. Jumping straight from one to the other (stereo to the mono send,
        # in and out of the limiter's delay) clicked, and clicking the button over and
        # over while a sound played made a buzz.
        fade = path != self._mon_path
        if fade:
            check, voice, _, sent = self._mon_path
            if path[0] and not path[3] and (not check or sent):
                # the limiter's delay still holds the end of the last time it ran:
                # start it empty, and what goes in from silence (below)
                self._send.pop(("mon", "Limiter"), None)
                self._mon_ramp = True
            path, self._mon_path = self._mon_path, path
        out_vol = 0.0 if fade else self.mon_vol
        if path[3]:
            self._mon_sent(outdata, frames, out_vol)
            return
        if self._sent_want and not to_sent:   # not any more: main stops filling it
            self._sent_want = False
            self.ring_sent.clear()
            if self._sent_on:   # (not if it never got as far as playing it)
                self._sent_on = False
                self._mon_fresh()
        if path[2]:
            self._mon_voice(outdata, frames, out_vol)
            return
        # in mic check you hear the real output mix: sounds at their outgoing
        # level plus your mic, so you can judge the balance while a song plays
        hear = check and not voice
        # Who's listening shapes only what's sent: your own playback stays as mixed,
        # unless you hear what they hear
        mix, idle, play = self._bus("mon", frames, self.sound_vol if hear else 1.0, hear=hear,
                                    can_idle=not check,
                                    previews_only=not (hear or self.monitor_sounds),
                                    makeup=hear)
        m = self.ring_mon.read(frames)
        # the main output sees the rest; this one counts with no send device too
        self.level_play = max(play, self.level_play)   # _main decays it; no main: the UI does
        if idle:   # silence all the way: only the volume's glide and the limiter to keep
            self._bus_quiet("mon", mix, silent=True)
            self._glides[("mon", "out")] = float(out_vol)
            y = self._stage("mon", SafetyLimiter).silence(frames)
            if y is None:
                outdata.fill(0)
                self.level_mon *= 0.85
                return
            mix = y
        else:
            finite(mix)
            if check:   # you hear what others get: the same send stage, your mic in it
                mix = self._send_bus("mon", mix, m, sounds_vol=self.sound_vol if hear else 1.0,
                                     shape=hear)
                if self._mon_ramp:   # an empty limiter starts with its delay of silence
                    self._mon_ramp = False
                    mix = mix * np.linspace(0.0, 1.0, len(mix), dtype=np.float32)[:, None]
                if self.limiter_on:
                    mix = self._stage("mon", Limiter).process(mix)
            elif not self._bus_quiet("mon", mix):
                mix = self._eq("mon", "sounds", mix)
            mix = self._vol("mon", "out", mix, out_vol)
            mix = self._stage("mon", SafetyLimiter).process(loud_boost(mix, out_vol))
        outdata[:] = mix
        self.level_mon = max(peak(mix), self.level_mon * 0.85)

    def _mon_voice(self, outdata, frames, out_vol: float | None = None):
        """Hear my voice: your changed voice alone in your headphones (previews still
        play), to tune a voice without your sounds over it."""
        mix = self._sounds("mon", frames, previews_only=True, makeup=False)   # no _dest here
        self.ring_rmon.skip(frames)        # keep the others' rings drained meanwhile
        for a in self.aux:
            a.ring_mon.skip(frames)
        m = self.ring_mon.read(frames)
        if m is not None:
            on = self.voice_test or (self.mic_enabled and not self.mic_muted)
            mix += self._vol("mon", "mic", m, self.mic_vol if on else 0.0)
        v = self.mon_vol if out_vol is None else out_vol
        mix = self._vol("mon", "out", finite(mix), v)
        mix = self._stage("mon", SafetyLimiter).process(loud_boost(mix, v))
        outdata[:] = mix
        self.level_mon = max(peak(mix), self.level_mon * 0.85)

    def _sent_filled(self, frames: int) -> bool:
        """main fills ring_sent (asked for on the first call), and there's a cushion in it
        for the headphones to go over to it without a hole."""
        if not self._sent_want:   # (anything in it is from an earlier time)
            self.ring_sent.clear()
            self._sent_since = time.monotonic()
            self._sent_want = True
        ring = self.ring_sent
        return (ring.count >= ring.prefill + frames
                or time.monotonic() - self._sent_since > self.SENT_FILL_S)

    def _mon_sent(self, outdata, frames, out_vol: float):
        """Hear what they hear, while the send device plays: the headphones get the send
        mix itself (ring_sent, the cushion behind main), not a second one made the same
        way. On top, as they are, only what isn't sent: previews, sounds playing on the
        headphones alone, the radio and programs you listen to that aren't live, and
        your mic when the mic effect adds it in Windows (main has no mic then)."""
        if not self._sent_on:   # (filled, and its cushion full: _sent_filled)
            self._sent_on = True
            self._mon_fresh()
            # (what came in while the old way faded out would only be heard later)
            self.ring_sent.keep(self.ring_sent.prefill + frames)
        self._mon_follow()
        sent = self.ring_sent.read(frames)
        mix, idle, play = self._bus("mon", frames, self.sound_vol, extras=True, makeup=False)
        self._bus_quiet("mon", mix, silent=idle)   # (so the extras' bus can idle)
        self.level_play = max(play, self.level_play)
        # (fed for mic check: drained here either way, only read when it's heard)
        if (self.main_direct and self.direct_mode != directmic.MODE_REPLACE
                and self.mic_enabled and not self.mic_muted):
            m = self.ring_mon.read(frames)
        else:
            m = None
            self.ring_mon.skip(frames)
        if m is not None:
            mix += self._eq("mon", "voice", self._vol("mon", "mic", self._gated("mon", m),
                                                      self.mic_vol))
            idle = False
        if sent is not None:
            mix += sent
            idle = False
        if idle:   # silence all the way: only the volume's glide and the limiter to keep
            self._glides[("mon", "out")] = float(out_vol)
            y = self._stage("mon", SafetyLimiter).silence(frames)
            if y is None:
                outdata.fill(0)
                self.level_mon *= 0.85
                return
            mix = y
        else:
            mix = self._vol("mon", "out", finite(mix), out_vol)
            mix = self._stage("mon", SafetyLimiter).process(loud_boost(mix, out_vol))
        outdata[:] = mix
        self.level_mon = max(peak(mix), self.level_mon * 0.85)

    def _mon_fresh(self):
        """Switching between hearing main's mix and making the headphones' own: what
        the headphones' sounds bus filters remember is from before (an echo's tail of
        the song from minutes ago), so they start again from silence."""
        self._sfx.pop("mon", None)
        self._spitch.pop("mon", None)
        self._dests.pop("mon", None)
        for key in [k for k in list(self._eqs) if k[0] == "mon"]:
            self._eqs.pop(key, None)
        for key in [k for k in list(self._send) if k[0] == "mon"]:
            self._send.pop(key, None)
        self._quiet["mon"] = 0
        self._idle_n.pop("mon", None)
        for v in self.voices:
            if "main" in v.data:
                v.stage.pop("mon", None)

    def _mon_follow(self):
        """While the headphones hear main's mix, a sound playing on both keeps its place
        on the headphones from main's: where it is (the progress bar, a seek, Hear what
        they hear switched off mid-song goes on from there) and when it's over."""
        for v in self.voices:
            if "mon" not in v.data or "main" not in v.data or "mon" in v.done:
                continue
            if "main" in v.done:
                if "main" not in v.cut:   # (cut: the send device went, this stops soon)
                    v.done.add("mon")
                continue
            if "main" in v.seek_to:   # main hasn't taken it yet
                continue
            v.seek_to.pop("mon", None)
            p, dm, dn = v.pos["main"], len(v.data["main"]), len(v.data["mon"])
            v.pos["mon"] = p if dm == dn else (int(p * dn / dm) if dm else 0)
            v.gate["mon"] = v.gate["main"]
            if "main" not in v.fading:
                v.fading.discard("mon")

    def _obs(self, outdata, frames):
        """The stream output: what others get (sounds, the live radio and programs,
        your mic if obs_voice), clean: no voice chat shaping, no mono, its own volume."""
        # clean: no _dest, so no makeup
        mix, idle, _ = self._bus("obs", frames, self.sound_vol, makeup=False)
        if not idle:
            finite(mix)
        if not self._bus_quiet("obs", mix, silent=idle):   # else its EQ has rung out
            mix = self._eq("obs", "sounds", mix)
        m = self.ring_obs.read(frames)
        if m is None:
            self._glides[("obs", "mic")] = 0.0   # nothing coming: it fades in when it does
        else:
            on = (self.obs_voice and self.mic_enabled and not self.mic_muted
                  and not self.voice_test)
            if on or self._glides.get(("obs", "mic"), 0.0):   # on, or still fading out
                m = self._vol("obs", "mic", self._gated("obs", m), self.mic_vol if on else 0.0)
                mix += self._eq("obs", "voice", m)
                idle = False
        # muted: the stream gets silence too (faded, not cut)
        out_vol = self.obs_vol if self.sending else 0.0
        if idle:   # silence all the way: only the volume's glide and the limiters to keep
            self._glides[("obs", "out")] = float(out_vol)
            y = self._stage("obs", Limiter).silence(frames) if self.limiter_on else None
            safety = self._stage("obs", SafetyLimiter)
            y = safety.silence(frames) if y is None else safety.process(y)
            if y is None:
                outdata.fill(0)
                self.level_obs *= 0.85
                return
            mix = y
        else:
            mix = self._vol("obs", "out", mix, out_vol)
            if self.limiter_on:
                mix = self._stage("obs", Limiter).process(mix)
            mix = self._stage("obs", SafetyLimiter).process(mix)
        outdata[:] = mix
        self.level_obs = max(peak(mix), self.level_obs * 0.85)

    def _bus(self, out: str, frames: int, sounds_vol: float, hear: bool = False,
             can_idle: bool = True, previews_only: bool = False,
             makeup: bool = True, extras: bool = False) -> tuple[np.ndarray, bool, float]:
        """How _main, _mon and _obs all start: the block of `out`'s sounds bus, with
        the sounds at `sounds_vol` and the live radio and captured programs at the
        volumes `out` gives them (_radio_on, _aux_gain). With nothing to mix
        (_bus_idle, when `can_idle`) the mixer is skipped and the bus is zeros.
        Returns the bus, whether it is that silence, and the loudest of what's playing
        (level_play). `hear`: the headphones hear what others get (mic check). The
        play take is recorded here too, on the output it's taken from. `extras`: only
        what the send mix doesn't have, for headphones that hear it (_mon_sent)."""
        idle = can_idle and self._bus_idle(out, frames, own=extras)
        if idle:
            mix = np.zeros((frames, CH), np.float32)
            self._glides[(out, "sounds")] = float(sounds_vol)
            play = 0.0
        else:
            self._wake_bus(out)
            mix = self._vol(out, "sounds",
                            self._sounds(out, frames, previews_only, makeup=makeup,
                                         own=extras), sounds_vol)
            if sounds_vol > 1.0 and out == "obs":
                # over 100 %: louder by rounding the peaks to where the limiter after
                # it holds them (Limiter at CEILING_DB, or the SafetyLimiter / end clip).
                # main and mon round theirs in _send_bus, after the voice chat shaping:
                # its filters built the rounded peaks back up, and the limiter turned
                # 1000 % down to 300 % again
                mix = loud_boost(mix, sounds_vol, self._loud_ceiling())
            play = peak(mix)
        take = self._play_take   # read once: the UI may end it meanwhile
        took = mix.copy() if take is not None and self.play_take_out == out else None
        ring = (self.ring_rmain if out == "main" else
                self.ring_rmon if out == "mon" else self.ring_robs)
        r = ring.read(frames)
        if r is not None:
            r = self._live(out, "radio", r)
            idle = False
            play = max(play, peak(r) * self.radio_vol)
            on = ((self.radio_monitor and not self.radio_live) if extras
                  else self._radio_on(out, hear))
            mix += self._vol(out, "radio", r, self.radio_vol if on else 0.0)
            if took is not None:   # the radio as you hear it, sent out or not
                took += r * np.float32(self.radio_vol)
        if took is not None and take is not None:
            take.append(took)
            self._nat_take_py = True   # (a lane taking over starts from here: enginenative)
        # the low cut's make-up goes only where the mode's shaping does: what's sent,
        # and the headphones while they hear it (the stream output is clean)
        lowcut = self._lowcut() if makeup else 0
        apps = None
        for a in self.aux:
            ring = a.ring_main if out == "main" else a.ring_mon if out == "mon" else a.ring_obs
            x = ring.read(frames)
            if x is not None:
                idle = False
                play = max(play, peak(x) * a.vol)
                g = ((a.gain(out, lowcut) if a.monitor and not a.live else 0.0) if extras
                     else self._aux_gain(out, a, lowcut, hear))
                apps = _add(apps, self._vol(out, ("aux", a.key), x, g))
        if apps is not None:
            mix += self._live(out, "apps", apps)
        return mix, idle, play

    def _radio_on(self, out: str, hear: bool) -> bool:
        """The radio is heard on `out`: others and the stream output get it while it's
        live; the headphones when you listen to it, or hear what's sent while it's live."""
        if out == "mon":
            return self.radio_monitor or (hear and self.radio_live)
        return self.radio_live

    @staticmethod
    def _aux_gain(out: str, a: AuxSource, lowcut: int, hear: bool) -> float:
        """A captured program's volume on `out` (0: not on it), with the make-up for
        the mode's low cut when `lowcut` (AuxSource.gain: what's sent, and the
        headphones while they hear it); the stream output gets it clean."""
        if out == "obs":
            return a.vol if a.stream else 0.0
        on = a.live if out == "main" else (a.monitor or (hear and a.live))
        return a.gain(out, lowcut) if on else 0.0

    def _send_bus(self, out: str, mix: np.ndarray, m: np.ndarray | None,
                  add_mic: bool = True, silent: bool = False,
                  sounds_vol: float = 1.0, shape: bool = True) -> np.ndarray:
        """The sounds bus shaped for voice chat (EQ, destination mode, ducking under
        your voice, phase-aware mono), with the mic block `m` added on top (unless not
        `add_mic`: the mic effect's add mode, where Windows keeps the mic itself).
        `silent`: the bus is known to be zeros (_bus_idle), so there's nothing to shape.
        `sounds_vol` over 100 %: the shaped bus has its peaks rounded (loud_boost).
        Not `shape`: the sounds aren't sent (only your voice goes out), so they keep
        the EQ alone, as your own playback does."""
        mic_on = (m is not None and self.mic_enabled and not self.mic_muted
                  and not self.voice_test)
        quiet = self._bus_quiet(out, mix, silent)
        if not quiet:
            mix = self._eq(out, "sounds", mix)
            if shape:
                mix = self._dest(out, mix)
        if shape and (self.duck_db < 0 or (out, "Ducker") in self._send):
            g = self._stage(out, Ducker).process(m if mic_on else None, len(mix), self.duck_db,
                                                 ramp=not silent)
            if not isinstance(g, float) and not silent:
                mix = mix * g
        # a mode that already made the bus mono (every built-in one) needs no second pass
        if shape and self.send_mono and not quiet and not (self.dest is not None
                                                           and self.dest.mono):
            mix = self._stage(out, SmartMono).process(mix)
        if sounds_vol > 1.0 and not quiet:   # last, so nothing after it rebuilds the peaks
            mix = loud_boost(mix, sounds_vol, self._loud_ceiling())
        if mic_on and add_mic and m is not None:   # (mic_on: m is not None)
            m = self._gated(out, m)
            mix += self._eq(out, "voice", self._vol(out, "mic", m, self.mic_vol))
        elif mic_on and m is not None:
            self._gated(out, m)   # (keeps the gate's level current for _direct_mic_gain)
        return mix

    def _vol(self, out: str, what, x: np.ndarray, v: float) -> np.ndarray:
        """x times the volume v, gliding over the block from where the last block of
        (out, what) ended. A slider moved, a mute or a switch thrown would otherwise
        step the level in one sample: a crackle while dragging, a click on mute."""
        key = (out, what)
        v = float(v)
        g0 = self._glides.get(key, v)
        self._glides[key] = v
        if g0 == v:
            return x if v == 1.0 else x * np.float32(v)
        env = np.linspace(g0, v, len(x) + 1, dtype=np.float32)[1:]
        return x * (env[:, None] if x.ndim == 2 else env)

    QUIET_S = 0.5   # this long with nothing on a sounds bus: its filters have rung out

    def _bus_quiet(self, out: str, mix: np.ndarray, silent: bool = False) -> bool:
        """True once the sounds bus of `out` has carried only zeros for QUIET_S. Its EQ,
        mode shaping and mono downmix would only be filtering silence then (~1 ms of
        every 10 ms block in a voice chat mode, with nothing playing), so they're
        skipped; their state has long decayed, and the next sound picks them up.
        `silent`: mix is known to be zeros, so there's no need to look."""
        if not silent and mix.any():
            self._quiet[out] = 0
            return False
        n = self._quiet.get(out, 0) + len(mix)
        self._quiet[out] = n
        return n > self.QUIET_S * self.rates[out]

    IDLE_FAST = True   # _bus_idle may skip the mixer (False: every block mixes, as before)

    def _bus_idle(self, out: str, frames: int, own: bool = False) -> bool:
        """True when this block of out's sounds bus is sure to be silence that changes
        nothing: no sound live on it, no live effect or pitch at work, and its filters
        long rung out (_bus_quiet). The callback then skips the mixer, which with
        nothing playing was most of the engine's CPU. _wake_bus catches up after.
        Live effects left on count once they rest (livefx.LiveFx.resting); a flush or a
        moved knob has to reach them first, so the next sound starts as it would have."""
        if not self.IDLE_FAST or self._quiet.get(out, 0) <= self.QUIET_S * self.rates[out]:
            return False
        # (own, the headphones' extras over the send mix: a pitch shifter that has had
        # only silence for QUIET_S starts the next preview from silence either way)
        if abs(self._sound_st()) >= 0.01 and not own:
            return False
        fx = self._sfx.get(out)
        if fx is None:
            if self.sound_fx:   # made on the next block
                return False
        elif (fx.rate != self.rates[out] or fx.gen != self._fx_gen.get("sounds", 0)
              or not fx.resting(self.sound_fx)):
            return False
        f = self._spitch.get(out)
        if f is not None and f.shift.running and not own:   # still fading out
            return False
        for v in self.voices:   # (own: the send mix plays those on main too)
            if out in v.data and out not in v.done and not (own and "main" in v.data):
                return False
        self._idle_n[out] = self._idle_n.get(out, 0) + frames
        return True

    def _wake_bus(self, out: str):
        """Before the mixer runs again after idle blocks: the live pitch gets the
        silence it would have kept meanwhile, so switching it on starts as before."""
        n = self._idle_n.pop(out, 0)
        if n:
            f = self._spitch.get(out)
            if f is not None:   # (what n frames of silence at 0 st would have kept)
                h = f.shift.hist
                f.shift._remember(np.zeros((min(n, len(h)), CH), np.float32))

    GATE_S = 0.04    # how fast the mic fades out / back in around a sound

    def _gated(self, out: str, m: np.ndarray) -> np.ndarray:
        """The mic block, faded out while a sound is going out on `out` (mic_gate)."""
        g0 = self._gate.get(out, 1.0)
        if not self.mic_gate and g0 >= 1.0:
            return m
        # done on `out` is enough: a sound still held on another output (headphones
        # that stalled, a stream being reopened) kept the mic shut after it ended here
        playing = self.mic_gate and any(
            out in v.data and out not in v.done and not v.preview and not v.paused
            for v in self.voices)
        target = 0.0 if playing else 1.0
        step = len(m) / (self.GATE_S * max(self.rates.get(out, SR), 1))
        g1 = max(g0 - step, target) if target < g0 else min(g0 + step, target)
        self._gate[out] = g1
        if g0 >= 1.0 and g1 >= 1.0:
            return m
        if g0 == g1 == 0.0:   # shut all block: what m * 0 gives, without the ramp
            return np.zeros_like(m)
        return m * np.linspace(g0, g1, len(m), dtype=np.float32)[:, None]

    # ----------------------------------------------------------------- callbacks
    def _render(self, out: str, frames: int, previews_only=False,
                fixed=False, makeup=True, own=False) -> np.ndarray:
        """Mix the voices playing on `out`: the sounds (at the live speed) or, with
        `fixed`, the app's own playback (always at speed 1). `makeup`: this mix goes
        through _dest, so give back what its low cut takes (paths that skip _dest
        must not get the boost without the cut). `own`: only the voices the send mix
        doesn't play (the headphones hearing that mix: EngineBus._mon_sent)."""
        buf = np.zeros((frames, CH), np.float32)
        silent = None   # scratch for voices that must advance but not be heard
        fade = int(FADE_S * self.rates[out])
        speed = 1.0 if fixed else float(self.sound_speed)
        # no lock: `self.voices` is an immutable tuple swapped atomically by the UI side
        voices = [v for v in self.voices
                  if v.fixed == fixed and out in v.data and out not in v.done
                  and not (own and "main" in v.data)]
        for v in voices:
            w = v.warm
            if w is not None and not w.done:   # still being read in from disk: hold
                if v.stopping:
                    v.done.add(out)
                continue
            if v.seek_to:
                v._apply_seek(out)
            if not len(v.data[out]):   # nothing to play (even looped): it's over
                v.done.add(out)
                continue
            if previews_only and not v.preview:
                if silent is None:
                    silent = np.zeros((frames, CH), np.float32)
                dst = silent
            else:
                dst = buf
            data = v.data[out]
            n = len(data)
            p = v.pos[out]
            stage = v.live   # (read once: the UI swaps it whole)
            # int16 library audio is scaled here (one multiply that already happens
            # for the gain); float32 is used by cues, previews of test recordings…
            scale = I16_SCALE if data.dtype == np.int16 else np.float32(1)
            g = np.float32(v.gain) * scale
            dest = self.dest
            if makeup and dest is not None and dest.lowcut:
                g = g * np.float32(v.makeup(dest.lowcut))
            g0 = v.gate[out]
            rate = self.rates[out]
            st = v.step.get(out, 1.0)
            vspeed = speed * st   # source frames per output frame
            if stage is not None:
                vspeed *= stage[0]
            if v.stopping:  # fade out (10 ms, or the sound's own fade-out), then done
                if g0 <= 0.0 or v.paused or not n:
                    v.done.add(out)
                    continue
                target, ramp = 0.0, max(fade, int(v.fade_out * rate))
            else:
                target = 0.0 if v.paused else 1.0
                if g0 == 0.0 and target == 0.0:
                    continue  # paused: hold position, output nothing
                # the start's fade-in; pause, resume and seek take 10 ms
                ramp = int(v.fade_in * rate) if out in v.fading and target else fade
            # a one-shot's fade-out before its natural end
            line = v.line   # (its level line does the fade out instead)
            tail = (int(v.fade_out * rate * st) if v.fade_out > 0 and not v.loop
                    and line is None else 0)
            p_start = float(p)
            near_end = tail and n - p_start < tail + frames * max(vspeed, 1.0) + 1
            per_s = rate * st
            # a gain change (its slider, or the mode's make-up) glides over the block
            # instead of stepping, which crackles on held notes and bass
            g_was = v.gnow.get(out, g)
            v.gnow[out] = g
            glide = g_was != g
            if glide:
                g_top = np.float32(max(abs(g_was), abs(g)))
                if not g_top:
                    glide = False
                else:
                    g_env = np.linspace(g_was / g_top, g / g_top, frames + 1,
                                        dtype=np.float32)[1:]
                    g = g_top
            # its own live stage runs on the sound as it is (as the bake would), so it's
            # read at unity and given its gain after
            shaped = (g0 != target or near_end or glide or stage is not None
                      or line is not None)
            gr = scale if stage is not None else g
            if shaped:
                dst_final = dst
                dst = np.zeros((frames, CH), np.float32)
            xf = loop_xf(n, rate) if v.loop else 0
            if abs(vspeed - 1.0) < 1e-4:
                p = int(p)
                if v.loop:
                    dst += span(data, p, p + frames, True, xf) * gr
                    p = loop_wrap(p + frames, n, xf)
                elif p < n:
                    take = min(frames, n - p)
                    dst[:take] += frames_of(data, p, p + take) * gr
                    p += take
            else:
                p = self._render_speed(dst, data, float(p), vspeed, gr, v.loop, xf)
            v.pos[out] = p
            rings = False
            if stage is not None:
                dst = self._voice_stage(v, out, dst, stage, p_start == 0)
                if p >= n and not v.loop:   # past its end: its echo / reverb dies away
                    v.ring[out] = v.ring.get(out, 0) + frames
                    rings = (v.ring[out] < TAIL_S * rate
                             and float(np.abs(dst).max()) >= RING_FLOOR)
                dst *= g / scale
            if shaped:
                if g0 != target:   # a straight line from g0 towards target, `ramp` long
                    step = np.float32(1.0 / max(ramp, 1)) * (1 if target > g0 else -1)
                    env = g0 + step * np.arange(1, frames + 1, dtype=np.float32)
                    env = np.clip(env, min(g0, target), max(g0, target))
                    v.gate[out] = float(env[-1])
                    if v.gate[out] == target:
                        v.fading.discard(out)
                else:
                    env = np.full(frames, target, np.float32)
                if glide:
                    env = env * g_env
                if near_end:
                    at = p_start + vspeed * np.arange(frames, dtype=np.float32)
                    env = env * np.clip((n - at) / tail, 0.0, 1.0)
                if line is not None:
                    at = p_start + vspeed * np.arange(frames, dtype=np.float32)
                    env = env * volumeline.gain(line, at / per_s, n / per_s)
                dst_final += dst * env[:, None]
                if v.stopping and v.gate[out] <= 0.0:
                    v.done.add(out)
            if p >= n and not v.loop and not rings:
                v.done.add(out)
        return buf

    def _voice_stage(self, v, out: str, x: np.ndarray, stage: tuple,
                     start: bool) -> np.ndarray:
        """A sound's own live stage on `out` (Voice.live), made at the output's rate
        (`start`: as the sound starts, else it came on mid-way)."""
        f = v.stage.get(out)
        if f is None or f.rate != self.rates[out]:
            f = v.stage[out] = mixlegacy.SoundStage(self.rates[out], fresh=start)
        return f.process(x, stage)

    @staticmethod
    def _render_speed(dst, data, p: float, speed: float, g, loop: bool, xf: int = 0):
        """Add `data` read from position p at `speed` (cubic interpolation, lowpassed
        first when faster than 1: _aa_taps) into dst; returns the new position
        (len(data) once a one-shot has ended). A loop wraps through its crossfade
        (`xf` frames: span)."""
        n = len(data)
        if n < 2:
            return n
        m = len(dst)
        pos = None
        if not loop:
            pos = p + speed * np.arange(m, dtype=np.float64)   # along the sound as played
            m = int(np.searchsorted(pos, n - 1))   # frames before the end
        if m:
            first = int(p)
            last = int(pos[m - 1]) if pos is not None else int(p + speed * (m - 1))
            h = _aa_taps(speed) if speed > 1.0 + 1e-4 else None
            pad = 1 + (len(h) // 2 if h is not None else 0)
            lo = first - pad
            # only the few frames this block uses are converted and filtered (four
            # gathers straight from a song's int16 cost ~70 us per sound and output)
            w = span(data, lo, last + 2 + pad, loop, xf)
            if h is not None and nativedsp.LIB is not None:
                w = nativedsp.fir(np.ascontiguousarray(w), h)
            elif h is not None:
                for c in range(w.shape[1]):
                    w[:, c] = np.convolve(w[:, c], h, "same")
            # a one-shot's first and last frames continue the line past its ends (below)
            edge = not loop and (first == 0 or last + 2 > n - 1)
            if nativedsp.LIB is not None and not edge:
                nativedsp.cubic(w, p, speed, -lo, m, dst, g)
                return ReferenceMix._advance(p, speed, len(dst), n, loop, xf)
            if pos is None:
                pos = p + speed * np.arange(m, dtype=np.float64)
            pos = pos[:m]
            i = pos.astype(np.int64)
            f = (pos - i).astype(np.float32)[:, None]
            i0 = i - lo
            p0, p1, p2, p3 = w[i0 - 1], w[i0], w[i0 + 1], w[i0 + 2]
            if not loop:   # past either end: continue the line (a ramp stays a ramp)
                first, last = i == 0, i + 2 > n - 1
                p0[first] = 2 * p1[first] - p2[first]
                p3[last] = 2 * p2[last] - p1[last]
            dst[:len(pos)] += hermite(p0, p1, p2, p3, f) * g
        return ReferenceMix._advance(p, speed, len(dst), n, loop, xf)

    @staticmethod
    def _advance(p: float, speed: float, frames: int, n: int, loop: bool, xf: int):
        """_render_speed's new position after `frames` output frames."""
        p += speed * frames
        if loop:
            return loop_wrap(p, n, xf)
        return p if p < n - 1 else n

    def _sounds(self, out: str, frames: int, previews_only=False,
                makeup=True, own=False) -> np.ndarray:
        """The sounds bus: sounds at the live speed through the live pitch, plus the
        app's own playback (fixed voices) as it is. makeup=False where the bus skips
        _dest (the stream output, hear-my-voice). `own`: see _render."""
        mix = self._fx(out, self._pitch(out, self._render(out, frames, previews_only,
                                                          makeup=makeup, own=own)))
        if self.sound_voice:
            mix = self._sound_voice_fx(out, mix)
        if any(v.fixed for v in self.voices):
            mix += self._render(out, frames, previews_only, fixed=True, makeup=makeup,
                                own=own)
        return mix

    def _pitch(self, out: str, x: np.ndarray) -> np.ndarray:
        """Live pitch on the sounds bus: the user's shift, plus the correction that
        undoes the speed's pitch change when keep-pitch is on."""
        st = self._sound_st()
        f = self._spitch.get(out)
        if f is None or f.rate != self.rates[out]:   # made at 0 st too: it needs the history
            f = self._spitch[out] = LivePitch(self.rates[out])
        return f.process(x, st)   # at 0 st it only keeps its history fresh

    def _fx(self, out: str, x: np.ndarray, fx: dict | None = None, key=None) -> np.ndarray:
        """Live effects on the sounds bus (livefx), or on another bus with its own
        `fx` and `key`. Made when a knob comes off 0 and dropped once they're all back
        at 0 and the last change has faded out."""
        if fx is None:
            fx = self.sound_fx
        key = out if key is None else key
        f = self._sfx.get(key)
        gen = self._fx_gen.get("sounds" if key == out else key[1], 0)
        if f is None or f.rate != self.rates[out]:
            if not fx:
                return x
            f = self._sfx[key] = mixlegacy.LiveFx(self.rates[out])
            f.gen = gen
        if f.gen != gen:
            f.gen = gen
            f.flush()
        y = f.process(x, fx)
        if not fx and f.idle:
            self._sfx.pop(key, None)
        return y

    def _live(self, out: str, bus: str, x: np.ndarray) -> np.ndarray:
        """The radio's ('radio') or the programs' ('apps') live pitch and effects.
        The pitch shifter is made the first time it's off 0 and kept from then on
        (at 0 st it only keeps its history fresh), so going back to 0 doesn't click."""
        st, fx = ((self.radio_pitch, self.radio_fx) if bus == "radio"
                  else (self.apps_pitch, self.apps_fx))
        key = (out, bus)
        f = self._lpitch.get(key)
        if f is None or f.rate != self.rates[out]:
            if not st:
                f = None
            else:
                f = self._lpitch[key] = LivePitch(self.rates[out])
        if f is not None:
            x = f.process(x, float(st))
        return self._fx(out, x, fx, key)

    def _eq(self, out: str, part: str, x: np.ndarray) -> np.ndarray:
        """Run x through the EQ if it's on and aimed at `part` ('sounds' / 'voice')."""
        g = self.eq_gains
        key = (out, part)
        f = self._eqs.get(key)
        if g is None or self.eq_target not in (part, "all"):
            # off here: fade back to the dry sound (switching straight to it clicked),
            # then drop the filter, so its old memory can't click when it's back on
            if f is None:
                return x
            y = f.process(x, None) if f.rate == self.rates[out] else x
            if f.idle or y is x:
                self._eqs.pop(key, None)
            return y
        if f is None or f.rate != self.rates[out]:
            # switched on mid-stream: fade in from the dry sound, as it fades out
            f = self._eqs[key] = EQ(self.rates[out], fade_in=f is None)
        return f.process(x, g)

    def _lowcut(self) -> int:
        """The destination mode's low cut (Hz), 0 with none: captured programs get
        the make-up for it (AuxSource.gain), as sounds do (Voice.makeup)."""
        d = self.dest
        return d.lowcut if d is not None else 0

    def _dest(self, out: str, x: np.ndarray) -> np.ndarray:
        """Shape the sounds bus for whoever is listening (soundboard.mic.destination)."""
        d = self.dest
        if d is None:
            self._dests.pop(out, None)   # start fresh when it's turned back on
            return x
        f = self._dests.get(out)
        if f is None or f.rate != self.rates[out]:
            f = self._dests[out] = mixlegacy.Processor(self.rates[out])
        return f.process(x, d)


def _cb_out(self, key, outdata, frames, status):
    """The output callback as it was: with no native engine Python mixes the block
    (the app's own leaves it silent), else the app's lane control and tracking."""
    if self.native is not None:
        APP_CB_OUT(self, key, outdata, frames, status)
        skip = getattr(self, "_legacy_skip", None)
        if skip is not None:
            skip(key, frames)
        return None
    self._cb_seen(key)
    if is_xrun(status):
        self.xruns[key] += 1
    try:
        {"main": self._main, "mon": self._mon, "obs": self._obs}[key](outdata, frames)
    except Exception as e:  # noqa: BLE001
        outdata.fill(0)
        self._guard(key, e)


APP_CB_OUT: Any = None


def limit_peak(x: np.ndarray, knee: float = 0.89) -> float:
    """soft_limit(x), then peak(x): one pass over |x| for both while nothing is over
    the knee (always, after a Limiter)."""
    if not len(x):
        return 0.0
    pk = float(np.abs(x).max())
    if pk > knee:
        soft_limit(x, knee)
        pk = peak(x)
    return pk


def fields(e):
    """The state only these mixers keep, on a new Engine (the fixture calls it)."""
    e._dests = {}
    e._eqs = {}
    e._glides = {}   # (out, what) -> the volume its last block ended at (_vol)
    e._idle_n = {}  # out -> frames its sounds bus skipped (_bus_idle)
    e._lpitch = {}
    e._mon_path = (False, False, False, False)   # what _mon played last block (see there)
    e._mon_ramp = False       # _mon's send stage starts from silence next block
    e._sent_on = False        # _mon plays from it
    e._spitch = {}
    e._sfx = {}          # out or (out, bus) -> livefx.LiveFx
    e._svoice = {}   # out -> (VoiceChain, gen it was set up for)


def _new_direct(self, callback, **kw):
    """The straight-into-the-mic stream as it was: Python's pump writes the ring."""
    from soundboard.audio.reference.micpump import ReferencePump
    return ReferencePump(callback, voice_delay=self._direct_voice_delay, **kw)
