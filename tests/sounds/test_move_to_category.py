"""Moving a sound to another category: from the pad menu, in a batch, and by dragging a pad
onto a category's tab."""
import numpy as np
import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragMoveEvent, QDropEvent

from soundboard.sounds.library import SoundMeta
from soundboard.ui.kit.pad import PAD_MIME
from test_mainwindow import window as main_window  # noqa: F401  (the real MainWindow)


@pytest.fixture
def window(main_window):  # noqa: F811
    w = main_window
    w.cfg.categories = ["test", "lol"]
    for i, tags in enumerate((["test"], ["test"], [])):
        m = SoundMeta(id=f"s{i}", name=f"s{i}", file=f"s{i}.wav", duration=1.0, tags=list(tags))
        w.cfg.sounds.append(m)
        w.audio[m.id] = np.zeros((480, 2), np.float32)
    w._rebuild_pads()
    w.catctl._fill_categories()
    return w


def test_moving_leaves_the_showing_category_and_joins_the_new_one(window):
    window.catctl.set_category("test")
    window.catctl.move_to_category(["s0"], "lol")
    assert window.meta("s0").tags == ["lol"]
    assert window.meta("s1").tags == ["test"]


def test_moving_from_all_only_adds(window):
    window.catctl.set_category("")
    window.catctl.move_to_category(["s0", "s2"], "lol")
    assert window.meta("s0").tags == ["test", "lol"]
    assert window.meta("s2").tags == ["lol"]


def test_menu_move_from_all_leaves_every_other_category_and_undo_puts_it_back(
        window, monkeypatch):
    window.cfg.categories.append("memes")
    window.cfg.subcategories = {"test": ["a"]}
    window.meta("s0").tags = ["test", "test / a", "memes"]
    toasts = []
    monkeypatch.setattr(window, "toast", lambda *a, **kw: toasts.append((a, kw)))
    window.catctl.set_category("")
    window.catctl.move_to_category(["s0"], "lol", undo=True, everywhere=True)
    assert window.meta("s0").tags == ["lol"]
    assert toasts[-1][0][0].startswith("Moved")
    toasts[-1][1]["action"][1]()   # Undo
    assert window.meta("s0").tags == ["test", "test / a", "memes"]


def test_copy_keeps_the_sound_where_it_is(window):
    window.catctl.set_category("test")
    window.catctl.move_to_category(["s0"], "lol", copy=True)
    assert window.meta("s0").tags == ["test", "lol"]


def test_pad_menu_has_move_and_copy(window, monkeypatch):
    from PySide6.QtWidgets import QMenu
    from soundboard.features.sounds.library import padcontrol
    window.catctl.set_category("")
    pick = {}

    class Shown(QMenu):   # Qt's own exec can't be patched on the class
        def exec(self, *a):
            cats = next(a for a in self.actions() if a.text() == "Categories").menu()
            sub = next(a for a in cats.actions() if a.text() == pick["menu"]).menu()
            return next(a for a in sub.actions() if a.text() == "lol")
    monkeypatch.setattr(padcontrol, "QMenu", Shown)
    pick["menu"] = "Copy to category"
    window.padctl.pad_menu("s0", QPoint(0, 0))
    assert window.meta("s0").tags == ["test", "lol"]
    window.meta("s0").tags = ["test"]
    pick["menu"] = "Move to category"
    window.padctl.pad_menu("s0", QPoint(0, 0))
    assert window.meta("s0").tags == ["lol"]


def test_moving_takes_the_subcategories_along_and_ignores_the_same_category(window):
    window.cfg.subcategories = {"test": ["a"]}
    window.meta("s0").tags = ["test", "test / a"]
    window.catctl.set_category("test")
    window.catctl.move_to_category(["s0"], "test")
    assert window.meta("s0").tags == ["test", "test / a"]
    window.catctl.move_to_category(["s0"], "lol")
    assert window.meta("s0").tags == ["lol"]


KEEP = []   # Qt events point at their mime data: it must outlive them


def drag(bar, kind, i, sid="s0"):
    md = QMimeData()
    KEEP.append(md)
    md.setData(PAD_MIME, sid.encode())
    pos = QPointF(bar.tabRect(i).center())
    ev = kind(pos.toPoint(), Qt.MoveAction, md, Qt.LeftButton, Qt.NoModifier) \
        if kind is not QDropEvent else QDropEvent(pos, Qt.MoveAction, md, Qt.LeftButton,
                                                  Qt.NoModifier)
    ev.setAccepted(False)
    bar.event(ev)
    return ev


def test_dropping_a_pad_on_a_tab_moves_it_and_all_takes_nothing(window):
    bar = window.catctl.cat_tabs
    window.catctl.set_category("test")
    assert drag(bar, QDragMoveEvent, 0).isAccepted() is False      # All
    assert drag(bar, QDragMoveEvent, 1).isAccepted() is False      # the tab showing
    assert drag(bar, QDragMoveEvent, 2).isAccepted() is True       # lol
    assert bar._drop_i == 2
    assert drag(bar, QDropEvent, 2).isAccepted() is True
    assert window.meta("s0").tags == ["lol"]
    assert bar._drop_i == -1


def test_batch_menu_lists_the_other_categories_and_moves_them(window, monkeypatch):
    from test_padbatch import menu_shows
    window.catctl.set_category("test")
    seen = []
    menu_shows(monkeypatch, lambda m: seen.append(
        next(a for a in next(a for a in m.actions() if a.text() == "Categories").menu().actions()
             if a.text() == "Move to category").menu()))
    window.selection.picked = {"s0", "s1"}
    window.selection.menu(QPoint(0, 0))
    sub, = seen
    assert [a.text() for a in sub.actions()] == ["lol"]
    sub.actions()[0].trigger()
    assert window.meta("s0").tags == window.meta("s1").tags == ["lol"]


def tab_menu_shows(window, monkeypatch, name, pick=None):
    """Open category `name`'s tab menu; return its "Move all sounds to" submenu (or None)
    and, with `pick`, choose that target in it."""
    from PySide6.QtWidgets import QMenu
    from soundboard.features.sounds.library import categorycontrol
    seen = []

    class Shown(QMenu):   # Qt's own exec can't be patched on the class
        def exec(self, *a):
            mv = next((a.menu() for a in self.actions() if a.text() == "Move all sounds to"),
                      None)
            seen.append(mv and [a.text() for a in mv.actions()])
            if not (mv and pick):
                return None
            return next((a for a in mv.actions() if a.text() == pick), None)
    monkeypatch.setattr(categorycontrol, "QMenu", Shown)
    bar = window.catctl.cat_tabs
    i = next(i for i in range(bar.count()) if bar.tabData(i) == name)
    window.catctl._category_menu(bar.tabRect(i).center())
    return seen[0]


def test_tab_menu_moves_every_sound_with_its_subcategories_and_undo_puts_them_back(
        window, monkeypatch):
    window.cfg.categories.append("memes")
    window.cfg.subcategories = {"test": ["a"]}
    window.meta("s1").tags = ["test", "test / a", "memes"]
    window.meta("s2").tags = ["test / a"]
    window.meta("s0").hotkey = "F5"
    window.catctl._fill_categories()
    toasts = []
    monkeypatch.setattr(window, "toast", lambda *a, **kw: toasts.append(kw))
    assert tab_menu_shows(window, monkeypatch, "test", pick="lol") == ["lol", "memes"]
    assert window.meta("s0").tags == ["lol"]
    assert window.meta("s1").tags == ["memes", "lol"]
    assert window.meta("s2").tags == ["lol"]
    assert window.meta("s0").hotkey == "F5"   # its settings go with it
    assert "test" in window.cfg.categories    # the category stays, empty
    toasts[-1]["action"][1]()                 # Undo
    assert window.meta("s0").tags == ["test"]
    assert window.meta("s1").tags == ["test", "test / a", "memes"]
    assert window.meta("s2").tags == ["test / a"]


def test_tab_menu_leaves_move_all_out_when_empty_or_nowhere_to_go(window, monkeypatch):
    assert tab_menu_shows(window, monkeypatch, "lol") is None   # no sounds in it
    window.cfg.categories = ["test"]
    window.catctl._fill_categories()
    assert tab_menu_shows(window, monkeypatch, "test") is None  # no other category


def drop_on_chip(chip, kind, sid="s0"):
    md = QMimeData()
    KEEP.append(md)
    md.setData(PAD_MIME, sid.encode())
    pos = QPointF(chip.rect().center())
    ev = kind(pos.toPoint(), Qt.MoveAction, md, Qt.LeftButton, Qt.NoModifier) \
        if kind is not QDropEvent else QDropEvent(pos, Qt.MoveAction, md, Qt.LeftButton,
                                                  Qt.NoModifier)
    ev.setAccepted(False)
    chip.event(ev)
    return ev


def sub_chips(window):
    flow = window.catctl._sub_flow
    chips = [flow.itemAt(i).widget() for i in range(flow.count())]
    return {c.text().rsplit(" ", 1)[0]: c for c in chips if c.objectName() == "subchip"}


def test_dropping_a_pad_on_a_subcategory_chip_files_it_there(window):
    window.cfg.subcategories = {"test": ["a", "b"]}
    window.catctl.set_category("test")
    chips = sub_chips(window)
    assert drop_on_chip(chips["All"], QDragMoveEvent).isAccepted() is False
    assert drop_on_chip(chips["a"], QDragMoveEvent).isAccepted() is True
    assert drop_on_chip(chips["a"], QDropEvent).isAccepted() is True
    assert window.meta("s0").tags == ["test", "test / a"]
    # from inside "a", a drop on "b" is a move; "a" itself (showing) takes nothing
    window.catctl.set_subcategory("a")
    chips = sub_chips(window)
    assert drop_on_chip(chips["a"], QDragMoveEvent).isAccepted() is False
    drop_on_chip(chips["b"], QDropEvent)
    assert window.meta("s0").tags == ["test", "test / b"]
    assert sub_chips(window)["b"].text() == "b 1"


def test_the_picked_subcategory_reads_in_every_theme():
    """Its soft fill shows on the window, and the words on it keep 4.5:1."""
    from soundboard.ui.kit.appearance import theme
    for name in theme.THEMES:
        tk = theme.tokens(name)
        colour, alpha = theme._tint_on(tk["bg"], tk, 30)
        fill = theme._mix(tk["bg"], colour, alpha)
        assert theme._contrast(fill, tk["bg"]) >= 1.25, name
        assert theme._contrast(tk["text_hi"], fill) >= 4.5, name


def test_a_subcategory_chip_shows_its_name_and_count_apart(window):
    window.cfg.subcategories = {"test": ["Vine & TikTok 2"]}
    window.catctl.set_category("test")
    chip = sub_chips(window)["Vine && TikTok 2"]
    assert (chip.name, chip.count) == ("Vine & TikTok 2", "0")
    name, count = chip._widths()
    assert chip.sizeHint().width() == name + count + 2 * chip.PAD + chip.GAP
