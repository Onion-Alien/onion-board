"""In a right-to-left app (Arabic) a name somebody typed is still read its own way in lists,
tables and menus ("Boo (loud)!", not "!Boo (loud)"). Only what's painted changes."""
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtWidgets import (QApplication, QHeaderView, QLineEdit, QListWidget, QMenu,
                               QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTreeWidget,
                               QTreeWidgetItem)
from test_label_side import NAMES, real_letters, rtl  # noqa: F401
from test_mainwindow import window  # noqa: F401
from test_rtl_names import _reads_its_own_way, _trim

from soundboard.ui.kit.layout import labelside
from soundboard.ui.kit.plaintext import isolated

MARKS = "\u2068", "\u2069"
CSS = "* { background: white; color: black; border: none } *::item { padding: 0 }"


def _ink(widget, room):
    """The ink in `room`, by column, whatever colour it's on (its corner's)."""
    img = widget.grab(room).toImage()
    back = img.pixelColor(0, img.height() // 2).lightness()
    return _trim([sum(abs(back - img.pixelColor(x, y).lightness()) for y in range(img.height()))
                  for x in range(img.width())])


def _list(name):
    view = QListWidget()
    view.addItems(["x", name])
    return view, view.visualItemRect, view.item(1)


def _table(name):
    view = QTableWidget(2, 1)
    view.setShowGrid(False)
    view.verticalHeader().hide()
    view.horizontalHeader().setStretchLastSection(True)
    view.setItem(1, 0, QTableWidgetItem(name))
    return view, view.visualItemRect, view.item(1, 0)


def _tree(name):
    view = QTreeWidget()
    view.setRootIsDecorated(False)
    view.setIndentation(0)
    view.addTopLevelItems([QTreeWidgetItem(["x"]), QTreeWidgetItem([name])])
    return view, view.visualItemRect, view.topLevelItem(1)


@pytest.mark.fonts
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
@pytest.mark.parametrize("make", [_list, _table, _tree])
def test_a_row(qapp, rtl, real_letters, make, name):  # noqa: F811
    if not rtl and name == NAMES["arabic"]:
        pytest.skip("Qt's own way in an English app")
    view, rect, item = make(name)
    view.setStyleSheet(CSS)
    view.setFont(real_letters)
    view.resize(400, 160)
    view.show()
    qapp.processEvents()
    assert _reads_its_own_way(_ink(view.viewport(), rect(item)), name, view.font())
    view.close()


def test_renaming_a_row_has_no_marks(qapp, rtl):  # noqa: F811
    view, _rect, item = _list(NAMES["latin"])
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
    view.show()
    view.editItem(item)
    box = view.findChild(QLineEdit)
    assert box.text() == NAMES["latin"]
    assert view.findItems(NAMES["latin"], Qt.MatchFlag.MatchExactly) == [item]
    view.close()


def test_whose_rows_are_painted_differently(qapp, rtl):  # noqa: F811
    """A list with a painter of its own keeps it, headings keep theirs, and new themes
    don't pile them up."""
    class Own(QStyledItemDelegate):
        pass
    view = QTableWidget(1, 1)
    mine = QListWidget()
    own = Own(mine)
    mine.setItemDelegate(own)
    for w in (view, mine):
        w.show()
        for _n in range(3):
            QApplication.sendEvent(w, QEvent(QEvent.Type.StyleChange))
            if rtl:
                labelside.keep_names(w)
    assert mine.itemDelegate() is own
    assert (type(view.itemDelegate()) is labelside._RowNames) == rtl
    assert len(view.findChildren(labelside._RowNames)) == rtl
    for head in view.findChildren(QHeaderView):
        assert type(head.itemDelegate()) is not labelside._RowNames
    view.close()
    mine.close()


def test_a_name_and_its_details(qapp):
    rows = labelside._RowNames()
    text = rows.displayText(f"Boo!{labelside.DOT}Fun!", qapp.inputMethod().locale())
    assert text == isolated("Boo!") + labelside.DOT + isolated("Fun!")


def _menu(name, font=None):
    menu = QMenu()
    if font is not None:
        menu.setStyleSheet("QMenu { background: white; color: black }"
                           "QMenu::item { padding: 6px 20px }")
        menu.setFont(font)
    menu.addAction("x")
    menu.addAction(name)
    menu.popup(menu.pos())
    return menu


@pytest.mark.fonts
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)
def test_a_menu(qapp, rtl, real_letters, name):  # noqa: F811
    if not rtl and name == NAMES["arabic"]:
        pytest.skip("Qt's own way in an English app")
    menu = _menu(name, real_letters)
    act = menu.actions()[1]
    row = menu.actionGeometry(act).adjusted(4, 0, -4, 0)
    assert _reads_its_own_way(_ink(menu, row), name, menu.font())
    assert act.text() == name
    menu.close()


def test_a_menu_is_otherwise_what_qt_paints(qapp, rtl, monkeypatch):  # noqa: F811
    """Ticks, keys, a lit row, submenus, lines and greyed rows, and one that scrolls:
    painted over again they're the same picture."""
    from soundboard.ui.kit.visuals import icons

    def pictures():
        out = []
        for many in (0, 90):
            menu = QMenu()
            menu.setStyleSheet("QMenu { menu-scrollable: 1; }")
            a = menu.addAction("Boo\tCtrl+1")
            a.setCheckable(True)
            a.setChecked(True)
            menu.addAction(icons.icon("tag"), "Lit")
            menu.addSeparator()
            menu.addAction("Grey").setEnabled(False)
            menu.addMenu("More").addAction("x")
            for i in range(many):
                menu.addAction(f"Row n{i}")
            menu.popup(menu.pos())
            menu.setActiveAction(menu.actions()[1])
            qapp.processEvents()
            out.append(menu.grab().toImage())
            if many:
                menu.setActiveAction(menu.actions()[60])   # (scrolled: arrows at both ends)
                qapp.processEvents()
                assert menu.actionGeometry(menu.actions()[0]).top() < 0
                out.append(menu.grab().toImage())
                menu.setActiveAction(menu.actions()[-1])
                qapp.processEvents()
                out.append(menu.grab().toImage())
            menu.close()
        return out
    monkeypatch.setattr(labelside, "isolated", lambda text: text)   # (the marks aside)
    ours = pictures()
    monkeypatch.setattr(labelside, "_paint_names", lambda menu: None)
    assert ours == pictures()


def _drawn(monkeypatch, view, module):
    """The names `view` paints itself, as it hands them to `module`'s painted()."""
    from soundboard.ui.kit import plaintext
    got = []
    monkeypatch.setattr(module, "painted",
                        lambda p, text: got.append(plaintext.painted(p, text)) or got[-1])
    view.viewport().grab(QRect(0, 0, view.viewport().width(), view.viewport().height()))
    return got


def test_recently_deleted(qapp, rtl, monkeypatch):  # noqa: F811
    from soundboard.ui.kit import deleted
    name = NAMES["latin"]
    item = SimpleNamespace(id="a", name=name, when=time.time() - 7200)
    source = SimpleNamespace(KEEP_DAYS=30, items=lambda _kind=None: [item])
    dlg = deleted.DeletedDialog("sound", "sounds", lambda _i: True, source=source)
    dlg.show()
    assert (isolated(name) if rtl else name) in _drawn(monkeypatch, dlg.list, deleted)
    assert not any(m in dlg.list.item(0).text() + dlg.list.item(0).toolTip() for m in MARKS)
    dlg.close()


def test_saved_clips(window, rtl, monkeypatch):  # noqa: F811
    from soundboard.features.apps import cliprows
    from soundboard.features.apps.clipshelf import ClipShelf
    from soundboard.sounds.clips.clipshelf import Clip
    name = NAMES["latin"]
    window.cfg.app_clip_group = "app"
    shelf = ClipShelf(window.engine, window.cfg)
    clip = Clip("a", name, "a.flac", src="Game (beta)!", seconds=3.0, made=time.time())
    shelf._clips, shelf._pending = {"a": clip}, [clip]
    shelf._fill_rows()
    shelf.list.expandAll()
    shelf.list.setFixedSize(700, 300)
    shelf.show()
    got = _drawn(monkeypatch, shelf.list, cliprows)
    for text in (name, "Game (beta)!"):
        assert (isolated(text) if rtl else text) in got
    assert shelf._items["a"].text(0) == name
    shelf.close()


def test_radio_stations(window, rtl, monkeypatch):  # noqa: F811
    from soundboard.features.radio import radiolist
    from soundboard.features.radio.radiostation import Station
    name, tab = NAMES["latin"], window.radio
    tab._stations = {"a": Station("a", name, "http://example.com", country="Chile")}
    tab.list.clear()
    tab.list.addItem(name)
    tab.list.item(0).setData(Qt.ItemDataRole.UserRole, "a")
    tab.list.resize(400, 200)
    got = _drawn(monkeypatch, tab.list, radiolist)
    assert (isolated(name) if rtl else name) in got
