"""A pasted link that can never work (copy-protected, gone) shows the reason alone: no
Try again, no "close the app" advice, no Report. One that may work next time keeps them."""
from conftest import process_events

from soundboard.online.youtube import ytdl
from soundboard.features.sounds.youtube.ytsearch import SearchResults

URL = "https://soundcloud.com/someone/a-track"


def pasted(qapp, monkeypatch, raw: str) -> SearchResults:
    def lookup_all(url, direct=False):
        raise ytdl._readable(ytdl.DownloadError(raw))
    monkeypatch.setattr(ytdl, "lookup_all", lookup_all)
    panel = SearchResults()
    panel.show_link(URL)
    assert process_events(qapp, lambda: panel.failed)
    return panel


def test_a_copy_protected_link_offers_nothing_to_press(qapp, monkeypatch):
    panel = pasted(qapp, monkeypatch, "ERROR: [soundcloud] 1: This video is DRM protected")
    card = panel.oops
    assert "copy-protected" in card.line.text()
    assert card.btn_retry.isHidden() and card.btn_report.isHidden() and card.what.isHidden()


def test_a_link_that_is_gone_offers_nothing_to_press(qapp, monkeypatch):
    panel = pasted(qapp, monkeypatch, "ERROR: [youtube] abc: Video unavailable")
    card = panel.oops
    assert card.btn_retry.isHidden() and card.btn_report.isHidden() and card.what.isHidden()


def test_a_quiet_lookup_helper_identifies_a_pasted_link(qapp, monkeypatch):
    from soundboard.core.reports import usage
    from soundboard.online.youtube import ytfetch, ytworker
    sent = []

    def quiet(*args):
        raise TimeoutError("no answer")

    monkeypatch.setattr(ytworker, "enabled", True)
    monkeypatch.setattr(ytworker, "run", quiet)
    monkeypatch.setattr(ytdl, "lookup_all", lambda url, **kw: ytfetch._extract_once(url, {}))
    monkeypatch.setattr(usage, "failed", lambda *args: sent.append(args))
    panel = SearchResults()
    panel.show_link(URL)
    assert process_events(qapp, lambda: panel.failed)
    assert sent == [("search-timeout", "helper", "link", "site-soundcloud")]
    panel.deleteLater()


def test_a_link_that_timed_out_can_still_be_tried_again(qapp, monkeypatch):
    panel = pasted(qapp, monkeypatch, "ERROR: unable to download: The read operation timed out")
    card = panel.oops
    assert not card.btn_retry.isHidden() and not card.what.isHidden()
