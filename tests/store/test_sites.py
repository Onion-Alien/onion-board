"""Community's other sites (online/services/sites.py) and their lists on the tab. Nothing
here goes online."""
import io
import json
import urllib.error

import pytest
from conftest import process_events
from test_store import FakeStore, _sound

from soundboard.features.store import storetab
from soundboard.features.store.storeinfo import source_of
from soundboard.features.store.storerow import meta_line
from soundboard.online.network import net
from soundboard.online.services import sites, store
from soundboard.sounds.library import Config

GOOD = {"url": sites.CDN + "1/1234_123-hq.mp3", "duration": 812, "title": "Bells",
        "license": "cc0", "creator": "ann"}


@pytest.fixture(autouse=True)
def _no_kept_searches(monkeypatch):
    monkeypatch.setattr(sites, "_found", {})


def _item(n, name="Air Horn", licence="Attribution 3.0", file="mp3/Air Horn-x.mp3", by="Mike"):
    return f"""<div class="audioplayer-tobe  skin-wave" data-source="{file}"
      data-options='{{}}'></div><h4>{licence}</h4> </div>
      <h3><a href='{n}-Air-Horn.html'>{name}</a></h3><p>words</p>
      <div class="trainer-profile"><img src="a.jpg"><span>{by}</span></div>"""


def test_soundbible_takes_only_free_licences_and_its_own_files():
    page = "".join([
        _item(1), _item(2, "Bell &amp; Whistle", "Public Domain", by=""),
        _item(3, licence="Sampling Plus 1.0"), _item(4, licence="Personal Use Only"),
        _item(5, file="https://example.org/mp3/x.mp3"), _item(6, file="mp3/../../x.mp3"),
        "<div class=\"audioplayer-tobe\" data-source=\"mp3/broken.mp3\"></div>", _item(7)])
    found = sites.parse_bible(page)
    assert [(s.id, s.name, s.author, s.licence) for s in found] == [
        ("sb-1", "Air Horn", "Mike", "CC BY 3.0"),
        ("sb-2", "Bell & Whistle", "", "Public Domain"), ("sb-7", "Air Horn", "Mike", "CC BY 3.0")]
    assert found[0].link == "https://soundbible.com/mp3/Air%20Horn-x.mp3"
    assert sites.parse_bible("") == []


def test_soundbible_pages(monkeypatch):
    asked = []

    def read(url, limit):
        asked.append(url.removeprefix(sites.BIBLE))
        return (_item(1) + '<a href="royalty-free-sounds-2.html">').encode()
    monkeypatch.setattr(sites, "_read", read)
    assert sites.browse("soundbible", "", 0, "us")[1]
    assert not sites.browse("soundbible", "", 1, "us")[1]
    assert not sites.browse("soundbible", "air horn", 0, "us")[1]
    assert asked == ["royalty-free-sounds-1.html", "royalty-free-sounds-2.html",
                     "search.php?q=air+horn"]


def test_freesound_keeps_the_good_results_and_each_search(monkeypatch):
    odd = [None, 3, dict(GOOD, url=5), dict(GOOD, title=7), dict(GOOD, duration="x"),
           dict(GOOD, duration=45000), dict(GOOD, license="by"),
           dict(GOOD, url=sites.CDN + "../bad.mp3"), dict(GOOD, url="https://example.org/a.mp3")]
    asked = []

    def read(url, limit):
        asked.append(url)
        return json.dumps({"results": [*odd, GOOD]})
    monkeypatch.setattr(sites, "_read", read)
    for words in ("bells", " Bells "):   # (few searches a day: the same words ask once)
        found, more = sites.browse("freesound", words, 0, "us")
        assert [(s.id, s.name, s.author, s.secs) for s in found] == [
            ("fs-1234", "Bells", "ann", 0.812)] and not more
    assert len(asked) == 1
    assert len(sites.browse("freesound", "", 0, "us")[0]) == len(sites.CLIPS)
    assert len(asked) == 1   # (its first list asks nobody)


def test_freesounds_daily_limit_is_said(monkeypatch):
    def refuse(req, **kw):
        raise urllib.error.HTTPError(req.full_url, 429, "slow", {}, io.BytesIO(b"{}"))
    monkeypatch.setattr(net, "urlopen", refuse)
    with pytest.raises(store.StoreError, match="Freesound searches for today"):
        sites.browse("freesound", "bells", 0, "us")


def test_fetch_takes_only_what_it_should(monkeypatch, app_dir):
    fs = sites._clips()[0]
    bible = sites.parse_bible(_item(1))[0]
    monkeypatch.setattr(sites, "_read", lambda url, limit: b"<html>not a sound</html>")
    bad = [fs, bible,
           store.Sound("fs-1", "x", "mp3", site="freesound",
                       link="https://example.org/1/1_1-hq.mp3"),
           store.Sound("sb-1", "x", "mp3", site="soundbible",
                       link=sites.BIBLE + "mp3/%2e%2e/x.mp3"),
           store.Sound("../../x", "x", "mp3", site="freesound", link=fs.link)]
    for s in bad:
        with pytest.raises(store.StoreError):
            sites.fetch(s)
    assert not fs.path.exists() and not bible.path.exists()
    monkeypatch.setattr(sites, "_read", lambda url, limit: b"ID3" + bytes(20))
    assert sites.fetch(fs).read_bytes().startswith(b"ID3")
    assert sites.fetch(bible).read_bytes().startswith(b"ID3")


def test_a_card_says_its_site_maker_and_licence():
    s = sites.parse_bible(_item(1))[0]
    assert source_of(s) == ("volume", "SoundBible  ·  Mike  ·  CC BY")
    assert meta_line(s) == "From SoundBible · by Mike · CC BY 3.0"


@pytest.fixture
def tab(qapp, app_dir, monkeypatch):
    monkeypatch.setattr(store, "_request", FakeStore([_sound(i) for i in range(3)]))
    asked = []

    def browse(site, query, page, region):
        asked.append((site, query, page, region))
        return [store.Sound(f"{site}-{page}-{i}", f"{query or 'Top'} {i}", "mp3", site=site,
                            licence="CC0") for i in range(4)], page < 2
    monkeypatch.setattr(sites, "browse", browse)
    t = storetab.StoreTab(Config(), lambda p: None, lambda d, g: True, lambda: None)
    t.asked = asked
    t.resize(1300, 800)
    t.show()
    assert process_events(qapp, lambda: len(t._rows) == 3)
    yield t
    net.configure_features()
    t.shutdown()
    t.close()


def _names(t):
    return [r.sound.id for r in t._rows]


def test_a_sites_list_pages_and_way_back(qapp, tab):
    t = tab
    votes = t._rows[0]
    assert not votes.btn_up.isHidden() and not votes.btn_report.isHidden()
    t.sources["soundbible"].click()
    assert process_events(qapp, lambda: len(t._rows) == 4)
    row = t._rows[0]
    assert row.btn_up.isHidden() and row.btn_down.isHidden() and row.btn_report.isHidden()
    assert not row.btn_add.isHidden() and not row.btn_queue.isHidden()
    assert t.cat_pick.isHidden() == bool(t._one_row) and not t.cat_pick.isEnabled()
    assert t.sort_pick.isHidden() and t.country_pick.isHidden()
    t.btn_more.click()
    assert process_events(qapp, lambda: len(t._rows) == 8)
    t.sources[""].click()
    assert process_events(qapp, lambda: len(t._rows) == 3)
    assert t.cat_pick.isEnabled() and not t.sort_pick.isHidden()
    t.sources["soundbible"].click()   # (as it was left, and Show more goes on from there)
    assert process_events(qapp, lambda: len(t._rows) == 8)
    t.btn_more.click()
    assert process_events(qapp, lambda: len(t._rows) == 12)
    assert [a[2] for a in t.asked] == [0, 1, 2] and len(set(_names(t))) == 12
    assert t.btn_more.isHidden()


def test_a_site_is_searched_on_enter_only(qapp, tab):
    t = tab
    t.sources["freesound"].click()
    assert process_events(qapp, lambda: len(t.asked) == 1 and len(t._rows) == 4)
    assert "Freesound" in t.search.placeholderText()
    t.search.setText("quack")
    process_events(qapp, lambda: False, 0.7)
    assert len(t.asked) == 1
    t.search.returnPressed.emit()
    assert process_events(qapp, lambda: t._rows and t._rows[0].sound.name == "quack 0")
    t.sources["soundbible"].click()   # (the words go along to the next site)
    assert process_events(qapp, lambda: t.asked[-1][:2] == ("soundbible", "quack"))
    t.search.clear()
    assert process_events(qapp, lambda: t._rows and t._rows[0].sound.name == "Top 0")


def test_myinstants_countries(qapp, tab):
    t = tab
    t.sources["myinstants"].click()
    assert process_events(qapp, lambda: len(t._rows) == 4)
    assert not t.country_pick.isHidden() and t.sort_pick.isHidden()
    t.country_pick.setCurrentIndex(t.country_pick.findData("jp"))
    t.country_pick.activated.emit(t.country_pick.currentIndex())
    assert process_events(qapp, lambda: t.asked[-1][3] == "jp" and len(t._rows) == 4)
    assert all(t.country_pick.itemText(i) for i in range(t.country_pick.count()))


def test_a_site_switched_off_or_down_says_so(qapp, tab, monkeypatch):
    t = tab
    net.configure_features([sites.FEATURE])
    t.sources["freesound"].click()
    assert process_events(qapp, lambda: t.msg_title.text() == "Freesound is off")
    assert not t._rows and not t.asked
    t.sources[""].click()   # (the store has a switch of its own)
    assert process_events(qapp, lambda: len(t._rows) == 3)
    net.configure_features()

    def down(*a):
        raise store.StoreError("No answer")
    monkeypatch.setattr(sites, "browse", down)
    t.sources["freesound"].click()
    assert process_events(qapp, lambda: t.failed)

    def used_up(*a):
        raise sites.Limit("Enough for today")
    monkeypatch.setattr(sites, "browse", used_up)
    t.search.setText("quack")
    t.search.returnPressed.emit()
    assert process_events(qapp, lambda: t.msg_text.text() == "Enough for today")
    assert not t.failed and t.message.isVisible()   # (nothing's broken: no red card)


def test_the_list_fits_a_window_made_narrow_at_once(qapp, tab):
    """The members' strip kept its cards' width, so the list was cut off on the right."""
    t = tab
    t.highlights.fill([store.Sound(str(i), f"Fresh {i}", "wav") for i in range(3)])
    t.highlights.show()
    t.resize(1500, 800)
    assert process_events(qapp, lambda: t.highlights.width() > 1000)
    t.resize(600, 800)
    body = t.list_area.widget()
    assert process_events(qapp, lambda: body.width() <= t.list_area.viewport().width())
