"""What's new after an update (whatsnew.py) and the privacy settings surviving an
older version (library.Config: privacy.json). The real MainWindow, offscreen."""
import json

import pytest

from soundboard import __version__
from soundboard.core.upkeep import updates
from soundboard.sounds import library
from soundboard.online.network import net
from soundboard.sounds.library import Config
from soundboard.features.setup.guides import whatsnew
from test_mainwindow import window as main_window  # noqa: F401 - the real window, offscreen


@pytest.fixture
def window(main_window, monkeypatch):  # noqa: F811
    main_window.cfg.setup_done = True
    main_window.show()
    # What's new comes as a toast: these tests press its button at once
    monkeypatch.setattr(main_window, "toast",
                        lambda text, *a, action=None, **k: action and action[1]())
    return main_window


@pytest.fixture
def shown(monkeypatch):
    """Every WhatsNewDialog exec'd: (dialog's heading texts, updated). Answer with the
    page in `shown.press` ("" = Close)."""
    class Shown(list):
        press = ""
    out = Shown()

    def exec_(dlg):
        from PySide6.QtWidgets import QLabel
        out.append([lbl.text() for lbl in dlg.findChildren(QLabel)])
        if out.press:
            dlg.settings_btn.click()
        return 0
    monkeypatch.setattr(whatsnew.WhatsNewDialog, "exec", exec_)
    return out


def test_an_upgraded_config_sees_it_once_and_its_button_opens_the_newest_page(window, shown,
                                                                              monkeypatch):
    opened = []
    monkeypatch.setattr(window.setctl, "show_settings", lambda page="privacy": opened.append(page))
    window.cfg.whats_new_seen = ""   # as loaded from an older version's config
    newest = whatsnew.unseen("")[0]   # (a next release's note waits)
    shown.press = newest.page   # a note without a Settings page has only Close
    window.updctl.after_update()
    assert len(shown) == 1 and newest.headline in shown[0]
    assert all(title in shown[0] for __, title, __ in newest.items)
    assert not any("Privacy & security" in t for t in shown[0])   # years back: left out
    assert opened == ([newest.page] if newest.page else [])
    assert window.cfg.whats_new_seen == __version__
    window.updctl.after_update()   # the next start: nothing new
    assert len(shown) == 1


def test_after_an_update_it_replaces_the_plain_updated_note(window, shown, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    boxes = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: boxes.append(box.windowTitle()))
    window.cfg.whats_new_seen = "1.6.4"
    window.cfg.update_pending = __version__
    window.updctl.after_update()
    assert len(shown) == 1 and any(f"Updated to Onion Board {__version__}" in t
                                   for t in shown[0])
    assert boxes == [] and window.cfg.update_pending == ""


def test_an_update_shows_a_toast_and_no_window_until_its_button(main_window, shown,  # noqa: F811
                                                                monkeypatch):
    main_window.cfg.setup_done = True
    main_window.show()
    toasts = []
    monkeypatch.setattr(main_window, "toast", lambda text, *a, action=None, **k:
                        toasts.append((text, action)))
    main_window.cfg.whats_new_seen = ""
    main_window.updctl.after_update()
    assert shown == [] and len(toasts) == 1 and __version__ in toasts[0][0]
    assert main_window.cfg.whats_new_seen == __version__   # once
    toasts[0][1][1]()   # its What's new button
    assert len(shown) == 1


def test_old_configs_have_seen_nothing_and_first_starts_everything(app_dir):
    raw = Config().to_raw()
    del raw["whats_new_seen"]
    assert Config.from_raw(raw).whats_new_seen == ""
    assert Config().whats_new_seen == __version__
    assert whatsnew.unseen(__version__) == []
    assert whatsnew.unseen("") and whatsnew.unseen("1.6.4")


def test_notes_for_a_version_after_this_one_wait(monkeypatch):
    future = whatsnew.Note("99.0.0", "Later", (("shield", "x", "y"),))
    monkeypatch.setattr(whatsnew, "NOTES", (future,) + whatsnew.NOTES)
    assert future not in whatsnew.unseen("")


def test_the_header_version_shows_this_versions_note_not_the_next_ones(window, shown,
                                                                      monkeypatch):
    """A next release's note that landed before its bump stays out of the header's
    "What's new in <this version>" (it showed 2.7.4's note under 2.7.3)."""
    future = whatsnew.Note("99.0.0", "Later", (("shield", "Not yet", "y"),))
    real = whatsnew.recent
    monkeypatch.setattr(whatsnew, "recent", lambda: (future,) + real())
    this = whatsnew.current()
    assert this.version == __version__
    window.updctl.show_whats_new()
    assert len(shown) == 1 and this.headline in shown[0]
    assert "Later" not in shown[0] and "Not yet" not in shown[0]


def test_this_version_has_its_notes():
    """The header's version and the window after an update show this release, not one
    from months ago: every release, patch releases too, gets its own note. A 2.7.3 that
    reused 2.7.0's note showed Twitch and Stream Deck under "What's new in 2.7.3".
    The next release's note may land before its bump (unseen() keeps it back till then)."""
    assert any(n.version == __version__ for n in whatsnew.notes()), (
        f"no What's new note for {__version__}: see features/setup/guides/whatsnew.py recent()")
    assert not any(updates.newer(n.version) for n in whatsnew.notes()[1:]), (
        "only the newest note may be for a version after this one")
    assert [n.version for n in whatsnew.notes()] == sorted(
        (n.version for n in whatsnew.notes()),
        key=lambda v: tuple(int(x) for x in v.split(".")), reverse=True)


def test_an_update_over_many_versions_stays_short(window):
    dlg = whatsnew.WhatsNewDialog(window, whatsnew.unseen(""), updated=True)
    from soundboard.ui.kit.dialogs.modalframe import ModalPoint
    rows = dlg.findChildren(ModalPoint)   # a point on the shared frame per note
    assert rows == dlg.points and 0 < len(rows) <= whatsnew.MAX_ITEMS
    dlg.close()


def test_an_update_never_opens_the_setup_guide_again(qapp, app_dir, monkeypatch):
    """Set up on an older version (the guide finished while sending didn't work yet,
    so setup_done stayed off): after the update the app opens on What's new, not on
    the setup guide."""
    from engine.playback import engine
    from soundboard.control.hotkeys import winkeys
    from soundboard.ui.window import mainwindow as main
    for name in ("set_main_device", "set_mon_device", "set_mic_device"):
        monkeypatch.setattr(engine.Engine, name, lambda self, n, _k=name: None)
    monkeypatch.setattr(winkeys.Hotkeys, "register", lambda self, m: None)
    Config(stats_version="2.2.2", setup_done=False, whats_new_seen="2.2.2").save()
    w = main.MainWindow()
    try:
        assert w.cfg.setup_done   # app.py opens the guide only while this is off
    finally:
        w.soundctl._load_thread.join(15)
        w.close()
        from PySide6.QtCore import QEvent
        w.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


def test_a_first_start_still_gets_the_setup_guide(app_dir):
    from soundboard.core.userdata import reset
    assert not reset.is_update(Config(stats_version=""))
    assert not reset.is_update(Config(stats_version=__version__))
    assert reset.is_update(Config(stats_version="2.2.2"))


def test_it_waits_for_the_tray_and_the_setup_guide(window, shown):
    window.cfg.whats_new_seen = ""
    window.cfg.setup_done = False
    window.updctl.after_update()
    assert shown == [] and window.cfg.whats_new_seen == ""
    window.cfg.setup_done = True
    window.hide()
    window.updctl.after_update()
    assert shown == []
    window.updctl.whats_new(window.updctl._whats_new_later)   # what showEvent's timer does
    assert shown == []   # still hidden
    window.show()
    from conftest import process_events
    from PySide6.QtWidgets import QApplication
    assert process_events(QApplication.instance(), lambda: len(shown) == 1, 5)


def _write(raw: dict):
    library.CONFIG_PATH.write_text(json.dumps(raw), encoding="utf-8")


def test_a_small_discord_link_sits_under_the_notes(window):
    from soundboard.core.community import feedback
    dlg = whatsnew.WhatsNewDialog(window, whatsnew.NOTES[:1])
    link = dlg.discord_link
    assert f'href="{feedback.DISCORD_URL}"' in link.text()
    assert "Chat about it on Discord" in link.text() and link.openExternalLinks()
    dlg.close()


def test_privacy_survives_an_older_version_saving_over_it(app_dir):
    cfg = Config(net_mode="tor", net_off=["radio", "sounds_web.youtube"], net_offline=True,
                 netlog_keep=True, tor_bridges="snowflake", net_proxy="socks5h://h:1")
    cfg.save()
    raw = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    for k in library.PRIVACY_KEYS:   # what 1.6.4 writes back: none of them
        raw.pop(k)
    _write(raw)
    back = Config.load()
    assert (back.net_mode, back.net_off, back.net_offline, back.netlog_keep,
            back.tor_bridges, back.net_proxy) == (
        "tor", ["radio", "sounds_web.youtube"], True, True, "snowflake", "socks5h://h:1")


def test_whats_new_seen_survives_an_older_version_saving_over_it(app_dir):
    """Seen on this version, back to 1.6.4 (which drops whats_new_seen with the privacy
    settings), then this version again: What's new doesn't show a second time."""
    Config(whats_new_seen=__version__).save()
    side = json.loads((app_dir / "privacy.json").read_text(encoding="utf-8"))
    assert side["whats_new_seen"] == __version__
    raw = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    for k in library.SIDE_KEYS:   # what 1.6.4 writes back
        raw.pop(k)
    _write(raw)
    back = Config.load()
    assert back.whats_new_seen == __version__ and whatsnew.unseen(back.whats_new_seen) == []
    # a first upgrade from an old version (no side copy yet) still gets What's new
    (app_dir / "privacy.json").unlink()
    _write(raw)
    assert Config.load().whats_new_seen == ""


def test_a_config_with_its_own_privacy_settings_wins(app_dir):
    Config(net_off=["radio"]).save()
    raw = json.loads(library.CONFIG_PATH.read_text(encoding="utf-8"))
    raw["net_off"] = []   # switched back on, in this version
    _write(raw)
    assert Config.load().net_off == []


def test_first_upgrade_from_an_old_version_gets_the_defaults(app_dir):
    raw = Config().to_raw()
    for k in library.PRIVACY_KEYS:
        raw.pop(k)
    _write(raw)
    cfg = Config.load()
    assert (cfg.net_mode, cfg.net_off, cfg.net_offline, cfg.tor_bridges) == (
        "direct", [], False, "")
    net.configure_from(cfg)
    assert all(net.allowed(k) for k in net.FEATURES)


def test_a_damaged_privacy_copy_is_ignored(app_dir):
    raw = Config().to_raw()
    for k in library.PRIVACY_KEYS:
        raw.pop(k)
    _write(raw)
    (app_dir / "privacy.json").write_text('{"net_mode": "warp", "net_off": "radio"',
                                         encoding="utf-8")
    assert Config.load().net_mode == "direct"
    (app_dir / "privacy.json").write_text('{"net_mode": "warp", "net_off": 5}',
                                         encoding="utf-8")
    cfg = Config.load()
    assert cfg.net_mode == "proxy" and cfg.net_off == []   # unknown mode: fails closed
