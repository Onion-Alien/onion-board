"""Throwaway (CI bisect): print app-wide state, to compare after other tests."""
import hashlib


def test_dump(qapp):
    from PySide6.QtWidgets import QApplication
    from soundboard import i18n
    from soundboard.ui.kit import icons
    import importlib; theme = importlib.import_module('soundboard.style.palettes')
    f = qapp.font()
    out = {
        "font": (f.family(), f.pointSizeF(), f.pixelSize()),
        "btnfont": QApplication.font("QPushButton").toString(),
        "editfont": QApplication.font("QLineEdit").toString(),
        "sheet": hashlib.md5(qapp.styleSheet().encode()).hexdigest()[:8],
        "sheetlen": len(qapp.styleSheet()),
        "lang": i18n._lang,
        "dir": int(qapp.layoutDirection().value),
        "theme": getattr(theme, "NAME", None) or getattr(theme, "current", None),
        "icons": {k: len(v) for k, v in vars(icons).items() if isinstance(v, (dict, list)) and k.startswith("_")},
        "tops": sorted(type(w).__name__ for w in QApplication.topLevelWidgets()),
        "style": qapp.style().objectName(),
        "props": {bytes(n).decode(): str(qapp.property(bytes(n).decode())) for n in qapp.dynamicPropertyNames()},
    }
    for k, v in out.items():
        print(f"\nDUMP {k}: {v}", flush=True)


def test_sheet(qapp):
    for line in qapp.styleSheet().splitlines():
        print("SHEET " + line, flush=True)


def test_only_language(qapp):
    from soundboard import i18n
    i18n.set_language("de")
    i18n.set_language("en")


def test_only_buttons(qapp):
    from soundboard import i18n
    i18n.set_language("de")
    i18n.translate_qt_buttons(qapp)
    i18n.set_language("en")
