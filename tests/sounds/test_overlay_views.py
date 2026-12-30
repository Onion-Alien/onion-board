"""The overlay's views: hiding parts of it, its fixed spot, a hotkey per view, the editor
that sets them up and their rows in Settings → Overlay. Offscreen, with test_overlay's fake host."""
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QWidget
from shiboken6 import isValid as qt_valid

import uicheck
from soundboard.control.hotkeys import winkeys
from soundboard.features.sounds.overlays import overlaypieces
from soundboard.features.sounds.overlays.overlayeditor import OverlayEditor, open_editor
from soundboard.features.sounds.overlays.overlaylayout import (
    EXTRAS, clean_layout, shown, snap_move, snap_resize)
from soundboard.features.sounds.overlays.overlaysettings import (
    CORNERS, MAX_VIEWS, ONLY_TILES, PARTS, Look, OverlaySettings, place, spot_of)
from soundboard.sounds.boards import thumbs
from soundboard.ui.kit.visuals.iconshapes import SHAPES
from soundboard.sounds.library import SoundMeta
from test_mainwindow import window  # noqa: F401

from test_overlay import make  # noqa: F401

VIEW = {"id": "v", "name": "Tiles only", "key": "f6", "hidden": list(ONLY_TILES)}
PRESET = {"id": "a", "name": "Raid", "cols": 3, "rows": 3,
          "slots": ["s0", "s1", None, "s2", None, None, None, None, None]}


# ---------------------------------------------------------------- settings
def test_settings_from_before_views_load_as_they_were():
    old = {"mode": "hold", "keys": "numpad", "position": "custom", "x": 0.25, "y": 0.75,
           "monitor": "primary", "scale": 150, "opacity": 60, "presets": [PRESET], "preset": "a"}
    s = OverlaySettings.from_dict(old)
    out = s.to_dict()
    assert {k: out[k] for k in old if k != "presets"} == {k: v for k, v in old.items()
                                                         if k != "presets"}
    assert not s.hidden and not s.views and s.spot is None
    size, geo = QSize(400, 300), QRect(0, 0, 1920, 1080)
    assert place(geo, size, s, 36) == QPoint(380, 585)   # a quarter / three quarters along


def test_an_older_version_still_finds_what_it_knows():
    """It ignores what it doesn't know, and a pinned spot has the x and y it reads."""
    s = OverlaySettings.from_dict({"position": "custom", "spot": ["top-right", 0.1, 0.1],
                                   "x": 0.9, "y": 0.1, "views": [VIEW], "hidden": ["page"]})
    out = s.to_dict()
    assert (out["position"], out["x"], out["y"]) == ("custom", 0.9, 0.1)
    assert OverlaySettings.from_dict(out).to_dict() == out


@pytest.mark.parametrize("junk", [
    {"views": "x"}, {"views": [None, 3, {}, {"id": "", "name": "a"}, {"id": "a", "name": " "}]},
    {"hidden": "page"}, {"hidden": [None, {}, "nope"]}, {"spot": "x"},
    {"spot": ["middle", 0, 0]}, {"spot": ["top-left", "a", None]}, {"spot": [[], 0, 0]}])
def test_junk_is_dropped(junk):
    s = OverlaySettings.from_dict(junk)
    assert s.to_dict() == OverlaySettings().to_dict()


def test_views_with_the_same_id_or_too_many_are_dropped():
    views = [{**VIEW, "id": f"v{i % 20}"} for i in range(40)]
    assert len(OverlaySettings.from_dict({"views": views}).views) == MAX_VIEWS


# ---------------------------------------------------------------- hiding parts
def _picture(tmp_path) -> str:
    im = QImage(60, 60, QImage.Format.Format_RGB32)
    im.fill(QColor("#ff0000"))
    im.save(path := str(tmp_path / "red.png"))
    return path


def _show(make, qapp, pic="", **settings):  # noqa: F811
    ov = make({"presets": [PRESET], "preset": "a", **settings})
    ov.host.cfg.categories = ["Memes"]
    ov.host.voices = True
    ov.host.cfg.sounds[0].image = pic
    ov.open()
    if pic:
        ov.window.grab()   # (asks for it to be read)
        for __ in range(200):
            if thumbs.ready(pic):
                break
            QTest.qWait(10)
        assert thumbs.ready(pic)
    qapp.processEvents()
    return ov


@pytest.mark.parametrize("part", PARTS)
def test_every_part_can_go_and_its_key_still_works(make, qapp, tmp_path, part):  # noqa: F811
    pic = _picture(tmp_path)
    preset = "" if part in ("page", "flip", "category") else "a"
    whole = _show(make, qapp, pic, preset=preset)
    ov = _show(make, qapp, pic, preset=preset, hidden=[part])
    a, b = whole.window, ov.window
    assert b.size().width() <= a.width() and b.size().height() <= a.height()
    assert b.grab().toImage() != a.grab().toImage()
    assert ov.layer() == whole.layer()   # hidden, not off
    assert part not in b._switcher() | b._buttons()


def test_only_tiles_is_as_big_as_the_tiles_and_no_bigger(make, qapp):  # noqa: F811
    ov = _show(make, qapp, hidden=list(ONLY_TILES))
    w = ov.window
    # three sounds in two rows and two columns: the empty ones round them are gone
    side = 2 * w.TILE + w.GAP + 2 * w.EDGE
    assert w.size() == QSize(side, side)
    im = w.grab().toImage()
    assert im.pixelColor(im.width() - 20, im.height() - 20).alpha() == 0   # the gap: no panel
    assert im.pixelColor(20, 60).alpha() > 200                             # a tile
    r = w._tile_rect(3)   # still where a click finds it
    ov.click(w._hit(r.center()))
    assert ov.host.played == ["s2"]


def test_a_clean_view_never_gets_stuck(make, qapp):  # noqa: F811
    """Everything hidden, and nothing to show either: Esc and its key still close it."""
    ov = make({"hidden": list(PARTS)}, n=0)
    ov.open()
    qapp.processEvents()
    ov.window.grab()
    assert ov.layer()["esc"] == "__ov:close"
    ov.trigger()
    assert not ov.is_open


def test_the_size_stays_from_page_to_page(make, qapp):  # noqa: F811
    ov = make({"hidden": list(ONLY_TILES)}, n=12)   # 9 on page one, 3 on page two
    ov.open()
    was = ov.window.size()
    ov.flip(1)
    assert ov.window.size() == was


# ---------------------------------------------------------------- a fixed spot
@pytest.mark.parametrize("corner", CORNERS)
def test_a_fixed_spot_keeps_its_corner_whatever_the_size(corner):
    geo = QRect(-1920, 100, 1920, 1080)
    right, low = corner.endswith("right"), corner.startswith("bottom")
    rect = QRect(geo.left() + (1400 if right else 50), geo.top() + (700 if low else 40), 400, 300)
    look = Look(position="custom", spot=spot_of(geo, rect))
    assert look.spot[0] == corner
    assert place(geo, rect.size(), look, 36) == rect.topLeft()
    small = QRect(place(geo, QSize(200, 100), look, 36), QSize(200, 100))
    for edge in ("right" if right else "left", "bottom" if low else "top"):
        assert getattr(small, edge)() == getattr(rect, edge)()
    huge = place(geo, QSize(1900, 1000), look, 36)   # pushed in, never off the monitor
    assert geo.contains(QRect(huge, QSize(1900, 1000)))


def test_a_drag_in_a_game_moves_only_the_view_showing(make, qapp):  # noqa: F811
    ov = make({"views": [VIEW]})
    ov.host.set_option = lambda k, v: None
    ov.open(view="v")
    screen = qapp.primaryScreen()
    at = QRect(screen.geometry().topLeft() + QPoint(70, 90), ov.window.size())
    ov.dropped(at, screen, screen)
    assert ov.s.position == "top" and ov.look("v").position == "custom"
    ov.close()
    ov.open(view="v")
    assert ov.window.geometry() == at


# ---------------------------------------------------------------- a hotkey each
def test_view_keys_open_switch_and_close(make):  # noqa: F811
    ov = make({"views": [VIEW, {**VIEW, "id": "w", "key": "f7"}]})
    ov.handle("__ovview:v")
    assert ov.is_open and ov.view == "v"
    ov.handle("__ovview:w")
    assert ov.is_open and ov.view == "w"
    ov.handle("__overlay__")
    assert ov.is_open and ov.view == ""
    ov.handle("__ovview:v")
    ov.handle("__ovview:v")
    assert not ov.is_open
    assert ov.handle("__ovview:gone") and not ov.is_open   # deleted meanwhile


def test_hold_mode_follows_the_key_pressed_last(make, monkeypatch):  # noqa: F811
    down = {winkeys.parse("`")[1]}
    monkeypatch.setattr(winkeys, "is_down", lambda vk: vk in down)
    ov = make({"mode": "hold", "views": [{**VIEW, "key": "ctrl+f6"}]})
    ov.trigger()
    f6 = winkeys.parse("ctrl+f6")[1]
    down.add(f6)
    ov.trigger("v")
    assert ov.layer()["ctrl+1"] == "__ov:slot:0"   # its Ctrl is still held
    down.discard(winkeys.parse("`")[1])
    ov._poll_hold()
    assert ov.is_open
    down.clear()
    ov._poll_hold()
    assert not ov.is_open


def test_blind_mode_beeps_which_view(make, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: True)
    ov = make({"views": [VIEW]})
    ov.trigger("v")
    assert ov.is_open and ov.blind and ov.layer()["1"]
    ov.trigger()
    assert ov.host.cues[-1] == (1320, 0)
    ov.trigger("v")
    assert ov.host.cues[-1] == (1320, 0, 1320, 0)
    ov.trigger("v")
    assert not ov.is_open


def test_a_view_key_on_the_numpad_still_switches(make):  # noqa: F811
    ov = make({"keys": "numpad", "views": [{**VIEW, "key": "num 0"}]})
    ov.open()
    assert "num 0" not in ov.layer()   # (Stop all's: the view has it)


def test_deleting_the_view_showing_goes_back_to_the_main_one(make):  # noqa: F811
    ov = make({"views": [VIEW]})
    ov.open(view="v")
    ov.apply({})
    assert ov.is_open and ov.view == ""


def test_the_window_claims_view_keys_and_a_clash_moves_them(window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    sent, said = [], []
    monkeypatch.setattr(window.hotkeys, "register", lambda m: sent.append(dict(m)))
    monkeypatch.setattr(window, "toast", lambda text, *a, **k: said.append(text))
    window.overlay.apply({"views": [{**VIEW, "key": ""}]})
    window.hkctl.set_view_hotkey("v", "ctrl+f6")
    assert sent[-1]["ctrl+f6"] == "__ovview:v"
    assert window.cfg.overlay["views"][0]["key"] == "ctrl+f6"
    window.hkctl.on_hotkey("__ovview:v")
    assert window.overlay.is_open and window.overlay.view == "v"
    window.hkctl.on_hotkey("__ovview:v")
    # the main one's key given to the view: it moves, and it says so
    main = window.cfg.overlay_hotkey = "ctrl+f8"
    window.hkctl.set_view_hotkey("v", main)
    assert window.cfg.overlay_hotkey == "" and sent[-1][main] == "__ovview:v" and said
    window.hkctl.set_global_hotkey("mic_hotkey", main)
    assert window.overlay.s.views[0].key == "" and window.cfg.overlay["views"][0]["key"] == ""
    assert "Tiles only" in said[-1]


# ---------------------------------------------------------------- the editor
@pytest.fixture
def card(window, qapp):  # noqa: F811
    window.overlay.apply({"presets": [{**PRESET, "slots": ["s0", "s1"]}], "preset": "a",
                          "views": [VIEW]})
    window.resize(1200, 900)
    window.show()
    QTest.qWait(50)   # (its player bar comes or goes first: the editor is as tall as it leaves)
    page = open_editor(window)
    QTest.qWait(50)
    yield page
    if qt_valid(page) and window._overlay_editor is page:
        page.close_editor()


def _drag(card, start, by, keys=Qt.KeyboardModifier.NoModifier, drop=True):
    """The mouse, on the canvas: press at `start`, move `by` in steps, let go."""
    glass, at = card.canvas.glass, QPointF(start)
    QTest.mousePress(glass, Qt.MouseButton.LeftButton, pos=at.toPoint())
    for i in range(1, 6):
        to = at + QPointF(*by) * (i / 5)
        glass.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, to, glass.mapToGlobal(to),
                                         Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, keys))
    if drop:
        QTest.mouseRelease(glass, Qt.MouseButton.LeftButton, pos=(at + QPointF(*by)).toPoint())


def _at(card, piece):
    return card.canvas._box(card.canvas._rects[piece])


def test_the_list_takes_pieces_off_and_puts_them_back(card, window):  # noqa: F811
    rows, canvas = card.pieces.rows, card.canvas
    assert rows["pause"].isChecked() and "pause" in canvas._rects
    row = rows["pause"]
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))   # picks it
    assert canvas.piece == "pause" and window.overlay.s.hidden == []
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(row.width() - 15, 10))
    assert window.cfg.overlay["hidden"] == ["pause"] and not row.isChecked()
    assert "pause" not in canvas._rects and canvas.piece == ""
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
    assert window.cfg.overlay["hidden"] == [] and canvas.piece == "pause"
    QTest.keyClick(canvas.glass, Qt.Key.Key_Delete)
    assert window.cfg.overlay["hidden"] == ["pause"]
    QTest.keyClick(canvas.glass, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert window.cfg.overlay["hidden"] == []
    card.only.click()
    assert window.cfg.overlay["hidden"] == list(ONLY_TILES)
    card.all.click()
    assert window.cfg.overlay["hidden"] == [] and window.cfg.overlay["layout"] is None
    assert window.cfg.overlay["views"][0]["hidden"] == list(ONLY_TILES)   # not this one's


def test_undo_works_from_the_list_and_its_buttons_too(card, window):  # noqa: F811
    for w in (card.only, card.pieces.rows["pause"]):
        w.setFocus()
        w.click()
        assert window.cfg.overlay["hidden"]
        QTest.keyClick(w, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert window.cfg.overlay["hidden"] == []


def test_the_overlays_bottom_buttons_line_up(card):
    r = card.canvas._rects
    for over, under in (("pause", "live"), ("stop", "mic")):
        assert (r[over].left(), r[over].width()) == (r[under].left(), r[under].width())


def test_every_piece_has_a_name_and_an_icon():
    assert set(overlaypieces.NAMES) == set(overlaypieces.ICONS) == {*PARTS, *EXTRAS}
    assert {p for __, group in overlaypieces.GROUPS for p in group} == {*PARTS, *EXTRAS}
    assert set(overlaypieces.ICONS.values()) <= set(SHAPES)


def test_a_dragged_piece_goes_there_and_nothing_else_moves(card, window):  # noqa: F811
    canvas = card.canvas
    was = {p: r.topLeft() for p, r in canvas._rects.items()}
    _drag(card, _at(card, "pause").center(), (90, -200 * canvas.face.zoom),
          Qt.KeyboardModifier.ControlModifier)
    layout = {d["id"]: d for d in window.cfg.overlay["layout"]}
    assert set(layout) >= {"tiles", "pause", "stop", "live", "mic", "close", "switcher"}
    for part, at in was.items():   # as far from the tiles as before
        off = canvas._rects[part].topLeft() - canvas._rects["tiles"].topLeft()
        if part != "pause":
            assert (off - (at - was["tiles"])).manhattanLength() <= 2, part
    moved = canvas._rects["pause"].topLeft() - canvas._rects["tiles"].topLeft()
    assert (moved - (was["pause"] - was["tiles"])).y() < -150
    # and the overlay itself is laid out the same
    face = window.overlay.window
    at = face._boxes()
    assert abs((at["pause"].x() - at["tiles"].x()) - moved.x()) <= 1
    assert face._hit(at["pause"].center()) == "pause"


def test_a_piece_snaps_onto_the_others_and_shows_the_line(card):
    canvas = card.canvas
    canvas.pick("pause")
    start, z = _at(card, "pause").center(), canvas.face.zoom
    # 2 px off Stop's left edge
    to_x = (canvas._rects["stop"].left() - canvas._rects["pause"].left()) * z + 2
    _drag(card, start, (to_x, 150), drop=False)
    assert canvas._rects["pause"].left() == round(canvas._rects["stop"].left())
    assert any(line.upright for line in canvas._lines)
    canvas.glass.grab()
    canvas.drag(start + QPointF(to_x, 150), Qt.KeyboardModifier.ControlModifier)   # free
    assert canvas._rects["pause"].left() != round(canvas._rects["stop"].left())
    assert not canvas._lines
    canvas.cancel()
    assert canvas.ov.look("").layout is None


def test_buttons_and_tiles_resize_and_what_is_beside_moves_along(card, window):  # noqa: F811
    canvas = card.canvas
    canvas.pick("stop")
    _drag(card, canvas.handles()["rb"],
          (60 * canvas.face.zoom, 70 * canvas.face.zoom), Qt.KeyboardModifier.ControlModifier)
    r = canvas._rects["stop"]
    assert r.width() > 130 and r.height() > 80
    canvas.pick("tiles")
    gap = canvas._rects["live"].top() - canvas._rects["tiles"].bottom()
    _drag(card, canvas.handles()["rb"], (-60, -60), Qt.KeyboardModifier.ControlModifier)
    w, h = canvas.face.tile_size()
    assert w == h < 115   # still square
    assert abs(canvas._rects["live"].top() - canvas._rects["tiles"].bottom() - gap) <= 2
    _drag(card, canvas.handles()["rb"], (-900, -900))   # never too small to use
    assert canvas.face.tile_size() == (56, 56)
    window.overlay.window.grab()


def test_added_buttons_work_and_can_be_dragged_in(card, window, monkeypatch):  # noqa: F811
    did = []
    monkeypatch.setattr(window.hkctl, "on_hotkey", lambda a: did.append(a))
    card.pieces.rows["do:random"].click()
    canvas = card.canvas
    assert canvas.piece == "do:random" and card.pieces.rows["do:random"].isChecked()
    rects = canvas._rects
    assert not any(r.intersects(rects["do:random"]) for p, r in rects.items() if p != "do:random")
    row, glass = card.pieces.rows["do:skip"], canvas.glass
    spot = QPointF(glass.mapToGlobal(QPoint(40, 200)))
    row.pulled.emit("do:skip", spot)
    row.pulled.emit("do:skip", spot + QPointF(0, 10))
    row.let_go.emit(spot + QPointF(0, 10))
    assert "do:skip" in canvas._rects and card.pieces.rows["do:skip"].isChecked()
    ov = window.overlay
    ov.is_open = True
    ov.click("do:skip")
    ov.click("do:random")
    assert did == ["__skip__", "__random__"]
    ov.is_open = False
    card.pieces.rows["do:skip"].click()
    assert "do:skip" not in canvas._rects
    row.pulled.emit("do:skip", spot)
    row.let_go.emit(QPointF(-500, -500))   # let go outside: not added
    assert "do:skip" not in {d["id"] for d in window.cfg.overlay["layout"]}


def test_undo_and_redo(card, window):  # noqa: F811
    assert not card.back_btn.isEnabled()
    card.toggle("do:louder")
    card.toggle("mic")
    card.back_btn.click()
    assert window.cfg.overlay["hidden"] == [] and "do:louder" in card.canvas._rects
    card.back_btn.click()
    assert window.cfg.overlay["layout"] is None and not card.back_btn.isEnabled()
    card.again_btn.click()
    card.again_btn.click()
    assert window.cfg.overlay["hidden"] == ["mic"] and "do:louder" in card.canvas._rects
    card.pick("v")
    assert not card.back_btn.isEnabled()


def test_the_keyboard_moves_and_resizes(card):
    canvas = card.canvas
    canvas.pick("live")
    x, w = canvas._rects["live"].x() - canvas._rects["tiles"].x(), canvas._rects["live"].width()
    QTest.keyClick(canvas.glass, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    assert abs(canvas._rects["live"].x() - canvas._rects["tiles"].x() - x - 8) <= 1
    QTest.keyClick(canvas.glass, Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
    assert canvas._rects["live"].width() == round(w) + 1
    QTest.keyClick(canvas.glass, Qt.Key.Key_Escape)
    assert canvas.piece == ""


def test_dragging_the_picture_pins_the_spot(card, window):  # noqa: F811
    card.tabs.set_view("place")
    card.refresh()
    face = card.stage.face
    middle = QPoint(face.width() // 2, face.height() // 2)
    QTest.mousePress(face, Qt.MouseButton.LeftButton, pos=middle)
    QTest.mouseMove(face, middle + QPoint(-4000, 4000))   # as far as it goes
    face.move(0, card.stage.screen_at.height() - face.height())
    QTest.mouseRelease(face, Qt.MouseButton.LeftButton, pos=middle)
    assert window.overlay.s.position == "custom"
    assert window.overlay.s.spot == ["bottom-left", 0.0, 0.0]
    assert card.position.currentText() == "Always the same spot"
    QTest.keyClick(face, Qt.Key.Key_Right)
    assert window.overlay.s.spot[1] > 0
    card.position.setCurrentIndex(card.position.findData("top"))
    assert window.overlay.s.position == "top"


def test_the_middle_and_the_usual_edge_pull_the_picture_in(card, window):  # noqa: F811
    card.tabs.set_view("place")
    card.refresh()
    stage, room = card.stage, card.stage.screen_at
    x = room.center().x() - stage.face.width() // 2 + 5
    stage.drag_to(QPoint(x, 300))
    assert [line[0] for line in stage._lines] == [True]
    stage.drag_to(QPoint(x, 4000))    # the very bottom: no line there
    stage.drag_to(QPoint(x, room.bottom() - stage.face.height()
                         - round(stage._margin * stage._z) + 3))
    stage.grab()
    stage.dropped()
    assert window.overlay.s.position == "bottom"


def test_picking_the_same_spot_keeps_it_where_it_opens(card, window):  # noqa: F811
    ov, screen = window.overlay, window.screen()
    card.tabs.set_view("place")
    card.refresh()
    was = QRect(card.stage._real)
    card.position.setCurrentIndex(card.position.findData("spot"))
    assert ov.s.position == "custom"
    assert (place(screen.geometry(), was.size(), ov.s, 36) - was.topLeft()).manhattanLength() <= 2


def test_new_rename_delete_and_undo(card, window, monkeypatch):  # noqa: F811
    from soundboard.ui.kit import busy
    from soundboard.ui.kit.dialogs import modalframe
    said, names = [], ["Stream", "Just tiles"]
    monkeypatch.setattr(modalframe, "ask_text", lambda *a, **k: names.pop(0))
    monkeypatch.setattr(busy, "toast", lambda *a, **k: said.append(k["action"][1]))
    card.add()
    views = window.overlay.s.views
    assert [v.name for v in views] == ["Tiles only", "Stream"] and card.view == views[1].id
    assert card.tabs.view() == "layout"   # ready to pick what shows
    card.pick("v")
    card.rename()
    assert window.cfg.overlay["views"][0]["name"] == "Just tiles"
    card.delete()
    assert [v.name for v in window.overlay.s.views] == ["Stream"] and card.view == ""
    said[0]()
    assert [v.name for v in window.overlay.s.views] == ["Just tiles", "Stream"]
    assert window.overlay.view_key("v") == "f6"


def test_size_and_background_are_each_views_own(card, window):  # noqa: F811
    card.tabs.set_view("place")
    card.refresh()
    card.pick("v")
    card.scale.setValue(150)
    assert window.overlay.scale("v") == 150 and window.overlay.scale() == 100
    assert not card.back.isEnabled()   # its background is hidden
    # the first view's are changed in one place: the builder's Appearance, in Settings
    assert not card.own_look[0].isHidden() and card.looks.isHidden()
    card.pick("")
    assert card.own_look[0].isHidden() and not card.looks.isHidden()
    card.looks.click()
    d = window.setctl.open_settings("overlay")
    assert window._overlay_editor is None and d.ov_presets.appearance.isChecked()
    assert not d.ov_presets.looks.isHidden()


@pytest.mark.parametrize("width", [1700, 1000, 700, 460])
def test_the_editor_has_room_and_nothing_is_cut(card, window, width):  # noqa: F811
    window.resize(width, 900)
    QTest.qWait(50)
    whole, rail = _in(window, window.centralWidget()), _in(window, window.rail)
    assert card.x() == rail.right() + 1 and card.geometry().right() == whole.right()
    tops = set()
    for tab in ("layout", "sounds", "place"):
        card.tabs.set_view(tab)
        card.refresh()
        QTest.qWait(20)
        uicheck.assert_breathing_room(card)
        for w in (card.only, card.all, card.real, card.key, card.which, card.stage, card.tabs,
                  card.monitor, card.canvas, card.pieces, card.presets.controls, card.leave):
            if w.isVisible():
                x = w.mapTo(card, QPoint(0, 0)).x()
                assert 0 <= x and x + w.width() <= card.width(), w
        tops.add((card.pages.geometry().top(), card.tabs.mapTo(card, QPoint(0, 0)).toTuple()))
        page = card.page[tab]
        assert page.main.geometry().intersected(page.side.geometry()).isEmpty()
        assert page.rect().contains(page.main.geometry() | page.side.geometry())
    assert len(tops) == 1   # another tab moves nothing
    assert card.canvas.rect().contains(card.canvas.face.geometry())
    assert card.stage.rect().contains(card.stage.face.geometry())


def test_picking_pieces_moves_nothing(card):
    at = card.canvas.geometry()
    for piece in list(card.canvas._rects):
        card.canvas.pick(piece)
        QTest.qWait(1)
        assert card.canvas.geometry() == at, piece
    card.only.click()
    QTest.qWait(20)
    assert card.canvas.geometry() == at


def test_settings_and_the_sounds_tab_open_the_editor(window, qapp):  # noqa: F811
    from PySide6.QtWidgets import QMenu
    from soundboard.features.sounds.overlays import overlaymenu
    window.resize(1200, 900)
    window.show()
    d = window.setctl.open_settings("overlay")
    d.ov_presets.edit.click()
    page = window._overlay_editor
    assert page.isVisible() and not page.geometry().intersects(_in(window, window.rail))
    assert page.tabs.view() == "layout"
    QTest.keyClick(page.canvas.glass, Qt.Key.Key_Escape)
    assert window._overlay_editor is None and not page.isVisible()
    d.ov_move.click()
    page = window._overlay_editor
    assert page.tabs.view() == "place"
    page.position.setCurrentIndex(page.position.findData("top"))
    assert d.ov_place.text().startswith(page.position.currentText())   # Settings follows
    page.leave.click()
    assert page._changed_outside not in window.overlay.listeners
    menu = QMenu()
    overlaymenu.fill(menu, window)
    next(a for a in menu.actions() if a.text() == "Edit overlay").trigger()
    again = window._overlay_editor
    assert again.isVisible() and open_editor(window, "sounds") is again
    assert again.tabs.view() == "sounds"
    again.leave.click()
    assert window._overlay_editor is None


def _in(window, w):  # noqa: F811
    """Where `w` is in the window."""
    return QRect(w.mapTo(window, QPoint(0, 0)), w.size())


@pytest.mark.parametrize("size, shut", [((1181, 640), True), ((1200, 900), False),
                                        ((1700, 950), True)])
def test_opening_the_editor_moves_nothing(window, qapp, size, shut):  # noqa: F811
    """It covered the whole window: the rail, the player and the mixer went, and the arrow
    and heading jumped to the left."""
    window.resize(*size)
    window.show()
    window.rail.set_open(not shut)
    d = window.setctl.open_settings("overlay")
    QTest.qWait(50)
    arrow, title = _in(window, d.back_btn), _in(window, d.page_title)
    around = [w for w in (window.rail, window.mixer) if w.isVisible()]
    assert len(around) == 2
    was = [_in(window, w) for w in around]
    d.ov_presets.edit.click()
    QTest.qWait(50)
    page = window._overlay_editor
    for tab in ("layout", "sounds", "place"):
        page.tabs.set_view(tab)
        page.refresh()
        QTest.qWait(1)
        assert _in(window, page.leave) == arrow, tab
        now = _in(window, page.title)
        assert now.left() == title.left() and abs(now.center().y() - title.center().y()) <= 1
        assert [_in(window, w) for w in around] == was
        assert not any(page.geometry().intersects(r) for r in was)
    page.leave.click()


def test_the_rail_works_while_the_editor_is_open(window, qapp):  # noqa: F811
    window.resize(1200, 900)
    window.show()
    window.setctl.open_settings("overlay")
    open_editor(window)
    window.setctl.open_settings("audio")   # a link to a page of Settings, already under it
    assert window._overlay_editor is None and window.setctl.settings_open()
    page = open_editor(window)
    window.tabs.picked.emit()              # a tab on the rail
    assert window._overlay_editor is None and not page.isVisible()
    assert not window.setctl.settings_open()
    page = open_editor(window)             # over the Sounds tab
    window.setctl.open_settings()
    assert window._overlay_editor is None and not page.isVisible()


def test_a_small_window_gives_the_editor_the_bars_room(window, qapp):  # noqa: F811
    window.resize(1000, 520)
    window.show()
    page = open_editor(window)
    QTest.qWait(50)
    assert page.geometry().bottom() == _in(window, window.centralWidget()).bottom()
    page.close_editor()


def test_settings_has_a_hotkey_row_for_each_view(window, monkeypatch):  # noqa: F811
    from soundboard.features.sounds.overlays import viewkeys
    window.resize(1200, 900)
    window.show()
    d = window.setctl.open_settings("overlay")
    views, main = d.ov_views, d.keys.main_key
    assert not views.keys and main[0].text() == "Overlay hotkey"
    monkeypatch.setattr(OverlayEditor, "_ask", lambda *a: None)   # Cancel
    views.new.click()
    assert window._overlay_editor is None and not window.overlay.s.views
    monkeypatch.setattr(OverlayEditor, "_ask", lambda *a: "Just tiles")
    views.new.click()
    page = window._overlay_editor
    assert page.view and page.which.text().startswith("Just tiles")
    page.leave.click()
    (vid, key), = views.keys.items()
    assert main[0].text() == "Main view" and key.text() == "Click to set"
    assert key.accessibleName() == "Just tiles hotkey"

    class Pick:
        result_combo = "ctrl+f7"

        def __init__(self, *a, **kw):
            pass

        def exec(self):
            return True
    monkeypatch.setattr(viewkeys, "HotkeyDialog", Pick)
    key.click()
    assert window.overlay.view_key(vid) == "ctrl+f7" and views.keys[vid].text() == "Ctrl+F7"
    # its key given to something else: the row says so
    window.hkctl.set_global_hotkey("overlay_hotkey", "ctrl+f7")
    d.keys._refresh_hk()
    assert views.keys[vid].text() == "Click to set"
    window.overlay.apply({**window.overlay.s.to_dict(), "views": []})
    d.keys._ov_changed()
    assert not views.keys and main[0].text() == "Overlay hotkey"


def test_added_buttons_sit_on_the_tiles_columns(card, window):  # noqa: F811
    """A third button beside Pause and Stop all stuck out past the tiles."""
    rects = card.canvas._rects
    tiles, step = rects["tiles"], card.canvas._tile()[0] + 8
    assert tiles.width() < step * 3   # (this preset's grid is smaller than 3 × 3)
    before = {p: r.width() for p, r in rects.items()}
    assert before["pause"] == before["stop"] == 104   # nothing added: as it always was
    for part in ("do:random", "do:skip", "do:louder", "do:quieter"):
        card.pieces.rows[part].click()
    rects = card.canvas._rects
    left = rects["pause"].left()
    for part in ("pause", "stop", "live", "mic", "do:random", "do:skip", "do:louder",
                 "do:quieter"):
        r = rects[part]
        assert abs(r.width() - 120) <= 1, part
        column = (r.left() - left) / 128
        assert abs(column - round(column)) < 0.02 and 0 <= round(column) <= 2, part
    placed = list(rects.items())
    for i, (p, r) in enumerate(placed):
        for q, s in placed[i + 1:]:
            assert not r.adjusted(1, 1, -1, -1).intersects(s), (p, q)


def test_the_title_keeps_room_for_a_longer_one(window):  # noqa: F811
    """With a button added, the title was cut: "Page 1 o…"."""
    window.cfg.sounds[:] = [SoundMeta(id=f"p{i}", name=f"S{i}", file="t.wav")
                            for i in range(12)]
    page = open_editor(window)
    page.pieces.rows["do:random"].click()
    at = page.canvas._rects
    assert abs(at["flip"].left() - at["page"].right() - 8) <= 2
    assert at["page"].width() > 200
    page.close_editor()


def test_a_layout_made_by_hand_keeps_its_buttons(card, window):  # noqa: F811
    _drag(card, _at(card, "pause").center(), (30, 40), Qt.KeyboardModifier.ControlModifier)
    was = {d["id"]: (d["w"], d["h"]) for d in window.cfg.overlay["layout"]}
    card.pieces.rows["do:random"].click()
    now = {d["id"]: (d["w"], d["h"]) for d in window.cfg.overlay["layout"]}
    assert all(now[p] == size for p, size in was.items())


def test_the_keyboard_stays_on_the_editor(card, window):  # noqa: F811
    window.activateWindow()
    card.canvas.glass.setFocus()
    seen = set()
    for __ in range(60):
        card.focusNextPrevChild(True)
        w = card.focusWidget()
        assert card.isAncestorOf(w)
        seen.add(w)
    assert len(seen) > 5
    tab = window.tabs.currentIndex()
    QTest.keyClick(card.canvas.glass, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
    assert window.tabs.currentIndex() == tab


def test_the_views_menu(card, window, monkeypatch):  # noqa: F811
    card._views_menu()
    said = [a.text() for a in card.menu.actions()]
    assert said[:2] == ["Main view\t" + said[0].split("\t")[1], "Tiles only\tF6"]
    assert "New view" in said and "Delete view" not in said   # the first one stays
    card.menu.actions()[1].trigger()
    assert card.view == "v" and card.which.text().startswith("Tiles only")
    card.menu.close()
    card._views_menu()
    said = [a.text() for a in card.menu.actions()]
    assert {"Rename view", "Clear hotkey", "Delete view"} <= set(said)
    card.menu.close()
    card.set_key("")
    assert window.overlay.view_key("v") == "" and card.key.text() == "Set hotkey"


# ---------------------------------------------------------------- a layout of its own
TILE = {"id": "tiles", "x": 0, "y": 30, "w": 120, "h": 120, "cols": 3, "rows": 3}


@pytest.mark.parametrize("junk", [
    "x", [], [None, 3], [{"id": "pause", "x": 0, "y": 0, "w": 100, "h": 22}],
    [{**TILE, "x": None}], [{**TILE, "w": float("nan")}], [{**TILE, "id": []}],
    [{**TILE, "cols": "3"}]])
def test_a_broken_layout_is_as_if_there_was_none(junk):
    assert clean_layout(junk) is None


def test_a_layout_loads_and_wild_numbers_are_reined_in():
    s = OverlaySettings.from_dict({"layout": [
        TILE, {"id": "pause", "x": 9e9, "y": 0, "w": 1, "h": 9999}, {**TILE, "id": "nope"}, TILE]})
    assert [d["id"] for d in s.layout] == ["tiles", "pause"]
    pause = s.layout[1]
    assert pause["x"] == 4000 and pause["w"] == 22 and pause["h"] == 320
    assert OverlaySettings.from_dict(s.to_dict()).to_dict() == s.to_dict()


def test_another_grid_moves_what_is_round_the_tiles():
    layout = [TILE, {"id": "pause", "x": 0, "y": 414, "w": 100, "h": 22},
              {"id": "stop", "x": 384, "y": 30, "w": 100, "h": 22},
              {"id": "switcher", "x": 0, "y": 0, "w": 206, "h": 22}]
    at = shown(layout, 5, 2)
    assert at["pause"].topLeft() == QPointF(0, 414 - 128)
    assert at["stop"].topLeft() == QPointF(384 + 256, 30)
    # one tile less: what's under them comes up only as far as what's beside them lets it
    low = [*layout, {"id": "live", "x": 380, "y": 380, "w": 100, "h": 22},
           {"id": "mic", "x": 280, "y": 414, "w": 100, "h": 22}]
    at = shown(low, 2, 2)
    assert at["live"].topLeft() == QPointF(380 - 128, 380)
    assert at["mic"].top() == at["pause"].top() == 410
    pieces = list(at.values())
    assert not any(a.intersects(b) for i, a in enumerate(pieces) for b in pieces[:i])
    assert at["switcher"].topLeft() == QPointF(0, 0)
    assert shown(layout, 3, 3)["pause"].top() == 414


def test_even_gaps_and_sizes_snap():
    a, b = QRectF(0, 0, 100, 22), QRectF(120, 0, 100, 22)   # 20 apart
    s = snap_move(QRectF(243, 3, 100, 22), [a, b], 6)
    assert s.rect.topLeft() == QPointF(240, 0)      # level with them, and 20 after
    assert {round(x.b - x.a) for x in s.spaces} == {20} and s.lines
    assert snap_move(QRectF(260, 60, 100, 22), [a, b], 6).rect.topLeft() == QPointF(260, 60)
    same = snap_resize(QRectF(0, 40, 96, 22), "r", [a, b], 6)
    assert same.rect.width() == 100


def test_a_layout_shows_the_same_whatever_is_hidden_and_any_size(make, qapp):  # noqa: F811
    layout = [TILE, {"id": "do:random", "x": 0, "y": 420, "w": 80, "h": 80},
              {"id": "do:nextpage", "x": 90, "y": 420, "w": 24, "h": 24},
              {"id": "stop", "x": 130, "y": 420, "w": 240, "h": 44}]
    ov = _show(make, qapp, preset="", layout=layout)
    w = ov.window
    assert not w.grab().isNull() and w._layout()
    assert {"do:random", "do:nextpage", "stop", "tiles", "pause"} <= set(w._boxes())
    n = ov.pages()
    ov.click("do:nextpage")
    assert n > 1 and ov.page == 1
    ov.click("do:random")
    assert ov.host.actions == ["__random__"]
    ov.click("do:saybox")
    assert not ov.is_open and ov.host.actions[-1] == "__saybox__"
    ov = _show(make, qapp, layout=layout, hidden=["tiles", "background"])
    assert "tiles" not in ov.window._boxes() and ov.layer()["1"]   # its keys still play
    ov.window.grab()
    ov.window.set_playing({"s0": (0.5, False)})
    ov.window.set_playing({"s0": (0.9, False)})


def test_the_position_tabs_scene_is_drawn_once_while_the_overlay_is_dragged(card, window):  # noqa: F811
    card.tabs.set_view("place")
    card.refresh()
    QTest.qWait(200)
    stage = card.stage
    stage.grab()
    kept = stage._scene[1]
    for x in range(0, 200, 20):
        stage.drag_to(QPoint(x, 40))
        stage.grab()
    assert stage._scene[1] is kept
    window.themectl.apply_theme("Ocean")   # (the mascots' outfits are the theme's)
    QTest.qWait(400)
    stage.grab()
    assert stage._scene[1] is not kept


def test_the_scene_is_stretched_while_the_window_is_resized_then_sharp(card, window):  # noqa: F811
    card.tabs.set_view("place")
    card.refresh()
    QTest.qWait(200)
    stage = card.stage
    stage.grab()
    kept, was = stage._scene[1], stage.screen_at.size()
    window.resize(window.width() - 60, window.height() - 60)
    stage.grab()
    assert stage.screen_at.size() != was and stage._scene[1] is kept
    QTest.qWait(200)
    stage.grab()
    assert stage._scene[0][0] == stage.screen_at.size() and stage._scene[1] is not kept


@pytest.mark.parametrize("hidden", [[], ["background"]])
def test_the_preview_is_less_see_through_under_the_mouse(card, window, hidden):  # noqa: F811
    window.overlay.apply({"opacity": 40, "hidden": hidden})
    card.tabs.set_view("place")
    card.refresh()
    QTest.qWait(50)
    face = card.stage.face

    def picture():
        im = QImage(face.size(), QImage.Format.Format_ARGB32_Premultiplied)
        im.fill(Qt.GlobalColor.transparent)
        face.render(im, QPoint(), QRegion(), QWidget.RenderFlag(0))
        return im

    def see():   # the background between the tiles and the edge
        return picture().pixelColor(4, face.height() // 2).alpha()
    before, plain = picture(), see()
    face._fade_to(1.0)
    assert (see() > plain + 80) != bool(hidden)
    face._fade_to(0.0)
    assert see() == plain and picture() == before
    assert window.overlay.opacity("") == 40   # only the picture: nothing is changed


@pytest.mark.parametrize("key,view", [("f9", ""), ("ctrl+alt+o", ""), ("f6", "v")])
def test_holding_a_hotkey_shows_the_overlay_until_its_let_go(window, monkeypatch, key, view):  # noqa: F811
    """Through the app's own way in for a key press, with the keys held a pretend set."""
    down, played, ov = set(), [], window.overlay
    monkeypatch.setattr(winkeys, "is_down", lambda vk: vk in down)
    monkeypatch.setattr(winkeys, "exclusive_fullscreen", lambda: False)
    monkeypatch.setattr(window.playctl, "press", played.append)
    window.cfg.sounds[:] = [SoundMeta(id="a", name="A", file="a.wav")]
    ov.apply({"mode": "hold", "preset": "", "views": [{**VIEW, "key": "f6"}]})
    window.cfg.overlay_hotkey = "f9" if view else key
    mods, vk = winkeys.parse(key)
    claimed = []
    monkeypatch.setattr(window.hotkeys, "register", lambda m: claimed.append(dict(m)))
    window.hkctl.register_hotkeys()

    def press(combo):   # what Windows says is pressed goes to what the app claimed it for
        window.hotkeys.fired.emit(claimed[-1][combo])
    down.add(vk)
    press(key)
    assert ov.is_open and ov.view == view
    QTest.qWait(150)
    press(winkeys.combo_name(mods, ord("1")) if mods else "1")
    QTest.qWait(500)
    assert played == ["a"] and ov.is_open       # it stays for the next one
    window.hide()                               # another window in front: still held
    QTest.qWait(100)
    assert ov.is_open
    down.clear()
    QTest.qWait(150)
    assert not ov.is_open and "1" not in claimed[-1]   # the keys are the game's again
    press(key)                                  # a tap, over before it was up
    QTest.qWait(150)
    assert not ov.is_open


@pytest.mark.parametrize("never,seconds", [("Nie", "Sekunden"), ("Ποτέ", "δευτερόλεπτα")])
def test_auto_hide_shows_its_whole_choice(window, monkeypatch, never, seconds):  # noqa: F811
    """Settings > Overlay > Auto-hide after: "4 Sekund…" at every window width, as the
    dropdown stayed six letters wide."""
    from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox
    from soundboard import i18n
    from soundboard.features.settings import keys
    from soundboard.features.sounds.overlays import overlay as ovl
    if never != "Nie":   # long words before it want the room too
        monkeypatch.setattr(keys, "_", lambda s, **kw: "Αυτόματη απόκρυψη μετά από"
                            if s == "Auto-hide after" else i18n._(s, **kw))
    monkeypatch.setattr(ovl, "AUTOHIDE", [(0, never)] + [(s, f"{s} {seconds}")
                                                         for s in (3, 4, 6, 10)])
    window.resize(1180, 800)
    window.show()
    d = window.setctl.open_settings("overlay")
    box = d.ov_toggle_only[1]
    for width in (1180, 440):
        window.resize(width, 800)
        for __ in range(8):
            QApplication.processEvents()
        opt = QStyleOptionComboBox()
        box.initStyleOption(opt)
        room = box.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                          QStyle.SubControl.SC_ComboBoxEditField, box).width()
        for i in range(box.count()):
            assert box.fontMetrics().horizontalAdvance(box.itemText(i)) <= room, (width, i)
        rows = box.parentWidget()   # and it doesn't push past the card's padding
        assert box.geometry().right() < rows.width()


@pytest.mark.parametrize("label,follow", [("Nakładka pokazuje", "Jak w Dźwiękach"),
                                          ("Оверлей показывает", "Как в «Звуках»")])
def test_overlay_shows_fits_the_window_it_has_now(window, monkeypatch, label, follow):  # noqa: F811
    """Settings > Overlay > Overlay shows: "Jak w Dźwięka…", as it stayed as wide as the
    window it was first opened in let it be."""
    from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox
    from soundboard.features.sounds.overlays import presetedit
    said = {"Overlay shows": label, "Follow Sounds": follow}
    real = presetedit._
    monkeypatch.setattr(presetedit, "_", lambda text, **kw: said.get(text) or real(text, **kw))
    window.resize(440, 800)
    window.show()
    card = window.setctl.open_settings("overlay").ov_presets
    pick, seen = card.pick, {}
    assert pick.itemText(0) == follow
    for width in (440, 560, 1180, 560, 440):
        window.resize(width, 800)
        for __ in range(8):
            QApplication.processEvents()
        opt = QStyleOptionComboBox()
        pick.initStyleOption(opt)
        room = pick.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                           QStyle.SubControl.SC_ComboBoxEditField, pick).width()
        assert pick.width() == pick.room, width
        assert pick.fontMetrics().horizontalAdvance(follow) <= room, width
        assert pick.mapTo(card, pick.rect().topRight()).x() < card.width(), width
        # whatever came before: the same room, the same box (by the page's width: with
        # Windows' own letters the side bar isn't always as wide at the same window size),
        # and worked out afresh it stays as it is
        page, now = card.controls.width(), pick.width()
        assert seen.setdefault(page, now) == now, (width, page)
        card._fit_pick()
        assert pick.room == now, width
        if width == 1180:
            assert now == pick.WIDE
    assert len(seen) < 5   # (one came back)


def test_the_overlay_page_is_never_wider_than_its_view(window, monkeypatch):  # noqa: F811
    """Settings > Overlay: in Greek, "Auto-hide after" and its choice side by side were
    wider than a 560 px window's page, whose right edge was cut off."""
    from PySide6.QtWidgets import QApplication, QScrollArea
    from soundboard import i18n
    from soundboard.features.settings import keys
    from soundboard.features.sounds.overlays import overlay as ovl
    # (offscreen Qt's stand-in letters are twice as wide as real ones: the two other long
    # lines on the page are short here, or they'd be what is too wide)
    said = {"Auto-hide after": "Αυτόματη απόκρυψη μετά από",
            "Hide after picking a sound": "Hide", "Change position": "Move"}
    monkeypatch.setattr(keys, "_", lambda s, **kw: said.get(s) or i18n._(s, **kw))
    monkeypatch.setattr(ovl, "AUTOHIDE", [(0, "Ποτέ")] + [(s, f"{s} δευτερόλεπτα")
                                                          for s in (3, 4, 6, 10)])
    window.resize(1180, 800)
    window.show()
    d = window.setctl.open_settings("overlay")
    auto = d.ov_toggle_only[1]
    rows = auto.parentWidget()
    area = rows.parentWidget()
    while not isinstance(area, QScrollArea):
        area = area.parentWidget()
    seen = {}
    for width in (1180, 700, 600, 580, 560, 540, 440, 540, 560, 580, 600, 700, 1180):
        window.resize(width, 800)
        for __ in range(8):
            QApplication.processEvents()
        assert area.widget().width() <= area.viewport().width(), width
        assert auto.width() >= auto.sizeHint().width(), width   # and nothing is cut for it
        assert auto.geometry().right() < rows.width(), width
        assert seen.setdefault(width, rows.under) == rows.under   # whatever came before
    assert seen[1180] == (False, False) and (True, True) in seen.values(), seen


# ---------------------------------------------------------------- the overlay's own size
def _window(window):  # noqa: F811
    return next((d for d in window.cfg.overlay["layout"] or () if d["id"] == "window"), None)


def test_a_side_makes_the_window_bigger_and_nothing_in_it(card, window):  # noqa: F811
    canvas, face = card.canvas, window.overlay.window
    canvas.pick("pause")        # (whatever is picked)
    was, size = {p: QRectF(r) for p, r in canvas._rects.items()}, face.sizeHint()
    box = canvas.window_box()
    _drag(card, QPointF(box.right(), box.center().y() + 30), (90, 40))
    assert canvas.piece == "" and _window(window)
    wide = round(90 / canvas.face.zoom)
    assert abs(face.sizeHint().width() - size.width() - wide) <= 2
    assert abs(face.sizeHint().height() - size.height()) <= 4
    for part, r in was.items():
        now = canvas._rects[part]
        assert abs(now.width() - r.width()) <= 1 and abs(now.height() - r.height()) <= 1, part
    assert "window" not in face._buttons() and "window" not in face.pieces()
    # another start of the app, and a share code, keep it
    assert _window(window) in OverlaySettings.from_dict(window.cfg.overlay).layout
    # pushed in further than its pieces: it fits itself to them again
    box = canvas.window_box()
    _drag(card, QPointF(box.right(), box.center().y()), (-600, 0))
    assert _window(window) is None and abs(face.sizeHint().width() - size.width()) <= 2
    card.back_btn.click()
    assert _window(window)


def test_the_left_side_keeps_the_pieces_where_they_are(card):
    canvas = card.canvas
    at, box = _at(card, "tiles").topLeft(), canvas.window_box()
    _drag(card, QPointF(box.left(), box.center().y()), (-40, 0))
    assert (_at(card, "tiles").topLeft() - at).manhattanLength() <= 3
    assert canvas.window_box().left() < box.left() - 35


def test_a_corner_scales_all_of_it_and_undo_brings_it_back(card, window):  # noqa: F811
    canvas, ov = card.canvas, window.overlay
    box = canvas.window_box()
    _drag(card, box.bottomRight(), (-box.width() * 0.2, -box.height() * 0.2))
    assert abs(ov.scale() - 80) <= 1 and ov.s.layout is None
    assert ov.scale("v") == 100    # each view has its own
    card.back_btn.click()
    assert ov.scale() == 100
    card.again_btn.click()
    assert abs(ov.scale() - 80) <= 1
    _drag(card, canvas.window_box().bottomRight(), (-2000, -2000))
    assert ov.scale() == 60
    _drag(card, canvas.window_box().bottomRight(), (60, 60), drop=False)
    canvas.cancel()
    assert ov.scale() == 60 and canvas.percent() == 60


def test_a_presets_own_size_is_the_one_that_changes(card, window):  # noqa: F811
    d = window.overlay.s.to_dict()
    d["presets"][0]["scale"] = 120
    card.save(d)
    card.refresh()
    card.numbers.box["scale"].setValue(90)
    assert window.cfg.overlay["presets"][0]["scale"] == 90 and window.overlay.s.scale == 100
    card.back_btn.click()
    assert window.overlay.scale() == 120


def test_the_numbers_follow_what_is_picked_and_can_be_typed(card, window):  # noqa: F811
    canvas, box = card.canvas, card.numbers.box
    assert not box["scale"].isHidden() and card.numbers.field["x"].isHidden()
    assert box["w"].value() == round(canvas.face._natural().width())
    canvas.pick("stop")
    assert card.numbers.field["scale"].isHidden() and not card.numbers.field["x"].isHidden()
    for key, n in (("x", 60), ("y", 200), ("w", 150), ("h", 40)):
        box[key].setValue(n)
        assert box[key].value() == n == canvas.numbers()[key]
    assert canvas.piece == "stop"
    _drag(card, _at(card, "stop").center(), (30, 0), Qt.KeyboardModifier.ControlModifier,
          drop=False)
    assert box["x"].value() == canvas.numbers()["x"] > 60    # live, while it's dragged
    canvas.cancel()
    assert box["x"].value() == 60
    canvas.pick("tiles")       # one tile's: a step is always a step
    under = canvas._rects["live"].top() - canvas._rects["tiles"].bottom()
    box["h"].setValue(121)
    assert canvas.face.tile_size() == (120, 121) and box["h"].value() == 121
    assert abs(canvas._rects["live"].top() - canvas._rects["tiles"].bottom() - under) <= 2
    canvas.pick("")
    box["w"].setValue(600)
    assert canvas.numbers()["w"] == 600 and _window(window)


def test_a_piece_alone_at_the_left_stays_where_its_typed(card, window):  # noqa: F811
    window.overlay.apply({"hidden": [p for p in PARTS if p not in ("tiles", "background")]})
    card.refresh()
    card.canvas.pick("tiles")
    card.numbers.box["x"].setValue(25)
    assert card.numbers.box["x"].value() == 25 == card.canvas.numbers()["x"]


def test_no_background_no_window_to_resize(card):
    card.pick("v")
    canvas = card.canvas
    assert set(canvas.handles()) == {"lt", "rt", "lb", "rb"}
    assert not card.numbers.field["w"].isEnabled() and card.numbers.field["scale"].isEnabled()


def test_another_grid_takes_the_windows_room_along():
    layout = clean_layout([{"id": "tiles", "x": 0, "y": 0, "w": 100, "h": 100, "cols": 3,
                            "rows": 3},
                           {"id": "window", "x": -10, "y": -10, "w": 400, "h": 420}])
    assert shown(layout, 3, 3)["window"] == QRectF(-10, -10, 400, 420)
    assert shown(layout, 4, 2)["window"] == QRectF(-10, -10, 508, 312)
    wild = clean_layout([*layout[:1], {"id": "window", "x": 0, "y": 0, "w": 9e9, "h": -4}])
    assert wild[1]["w"] == 1000 and wild[1]["h"] == 8


def test_the_numbers_names_fit_in_every_language(card):
    import json
    from pathlib import Path
    label = card.numbers.field["w"].findChild(QLabel)
    room = label.width()
    for f in sorted((Path(__file__).parents[2] / "assets" / "lang").glob("*.json")):
        words = json.loads(f.read_text(encoding="utf-8"))
        fm = label.fontMetrics()
        long = [words[w] for w in ("Width", "Height")   # (Size has a row to itself)
                # (letters a test PC has no font for come out as wide boxes)
                if all(map(fm.inFont, words[w])) and fm.horizontalAdvance(words[w]) > room]
        assert not long, (f.stem, long, room)


def test_the_card_size_slider(card, window):  # noqa: F811
    canvas, slider = card.canvas, card.numbers.slider
    assert card.numbers.cards.isHidden()
    canvas.pick("pause")
    assert card.numbers.cards.isHidden()
    canvas.pick("tiles")
    assert not card.numbers.cards.isHidden() and slider.value() == 100
    under = canvas._rects["pause"].top() - canvas._rects["tiles"].bottom()
    # held: shown at once, all of it in sight, kept once it's let go
    slider.setSliderDown(True)
    for n in (150, 220, 300):
        slider.setValue(n)
        assert canvas.face.tile_size() == (n * 1.2, n * 1.2)
        assert card.numbers.box["w"].value() == n * 1.2 and card.numbers.percent.text() == f"{n}%"
        assert canvas.rect().contains(canvas.face.geometry())
        assert window.overlay.s.layout is None
    slider.setSliderDown(False)
    assert window.overlay.window.tile_size() == (360, 360) and canvas.piece == "tiles"
    assert abs(canvas._rects["pause"].top() - canvas._rects["tiles"].bottom() - under) <= 2
    assert canvas.rect().contains(canvas.face.geometry())
    card.back_btn.click()   # one slide, one step
    assert window.overlay.s.layout is None and slider.value() == 100
    # slid and put back where it was: nothing to undo
    slider.setSliderDown(True)
    slider.setValue(130)
    slider.setValue(100)
    slider.setSliderDown(False)
    assert window.overlay.s.layout is None and not card.back_btn.isEnabled()
    assert canvas._drag is None and canvas.rect().contains(canvas.face.geometry())


def test_card_size_keeps_the_cards_shape(card):
    canvas, slider = card.canvas, card.numbers.slider
    canvas.pick("tiles")
    card.numbers.box["h"].setValue(60)
    assert slider.value() == 100 and slider.minimum() == 94   # no side under the smallest
    for n in (*range(101, 141), *range(139, 99, -1)):   # a key at a time
        slider.setValue(n)
        assert slider.value() == n
    assert canvas.face.tile_size() == (120, 60)


def test_what_ends_with_the_tiles_still_does(card):
    """"Esc close" stayed where it was: an empty strip beside smaller cards."""
    canvas, slider = card.canvas, card.numbers.slider
    canvas.pick("tiles")
    off = canvas._rects["tiles"].right() - canvas._rects["close"].right()
    for n in (90, 200):
        slider.setValue(n)
        r = canvas._rects
        assert abs(r["tiles"].right() - r["close"].right() - off) <= 1
        assert abs(canvas._inner().right() - r["tiles"].right()) <= 1
    slider.setValue(slider.minimum())   # never over the buttons
    r = canvas._rects
    assert r["close"].left() >= r["stop"].right() + 7


def test_the_categorys_name_and_the_page_keys_follow_the_tiles():
    layout = clean_layout([{"id": "tiles", "x": 0, "y": 30, "w": 120, "h": 120, "cols": 3,
                            "rows": 3},
                           {"id": "page", "x": 0, "y": 0, "w": 280, "h": 24},
                           {"id": "flip", "x": 288, "y": 0, "w": 86, "h": 24}])
    at = shown(layout, 5, 3)
    assert at["flip"].right() == 630 and at["page"] == QRectF(0, 0, 536, 24)
    at = shown(layout, 1, 3)
    assert at["page"].right() + 8 <= at["flip"].left() and at["page"].left() == 0


def test_escape_puts_a_held_card_size_back(card, window):  # noqa: F811
    canvas, slider = card.canvas, card.numbers.slider
    canvas.pick("tiles")
    was = canvas.face.geometry()
    slider.setSliderDown(True)
    slider.setValue(250)
    canvas.cancel()
    assert canvas.face.geometry() == was and window.overlay.s.layout is None
    assert canvas.face.tile_size() == (120, 120)


@pytest.mark.parametrize("size", [(1200, 760), (1700, 900), (460, 900)])
def test_what_is_picked_shows_in_the_list(card, window, size):  # noqa: F811
    window.resize(*size)
    QTest.qWait(50)
    rows, view = card.pieces.rows, card.pieces.area.viewport()

    def seen(part):
        at = rows[part].mapTo(view, QPoint(0, 0)).y()
        return at >= 0 and at + rows[part].height() <= view.height()
    card.canvas.pick("pause")
    assert seen("pause")
    card.canvas.pick("tiles")
    for part in ("tiles", "names") if size[0] == 460 else ("tiles", "names", "empty"):
        assert seen(part), part
    card.canvas.pick("switcher")
    assert seen("switcher")
    card.canvas.pick("pause")
    assert seen("pause")
