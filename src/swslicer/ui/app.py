"""Entry point: ``python -m swslicer [quelle.SLDASM] [--config DATEI] [--demo] [--selftest]
[--screenshot BILD.png --quit-after MS]``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from swslicer import __version__
from swslicer.core import config


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="swslicer", description="SolidWorks → Slicer (SwSlicerPDM)")
    p.add_argument("source", nargs="?", help="Baugruppe (.SLDASM) oder Teil (.SLDPRT) – wird sofort gelesen")
    p.add_argument("--config", help="Einstellungsdatei (Standard: %%APPDATA%%\\SwSlicerPDM\\config.json)")
    p.add_argument("--selftest", action="store_true", help="Selbsttest ausführen und beenden")
    p.add_argument("--demo", action="store_true", help="Mit Beispieldaten starten (ohne SolidWorks/PDM)")
    p.add_argument("--screenshot", metavar="PNG", help="Fenster nach --quit-after ms als PNG speichern und beenden")
    p.add_argument("--quit-after", type=int, default=0, metavar="MS", help="nach MS Millisekunden beenden")
    p.add_argument("--version", action="version", version=f"SwSlicerPDM {__version__}")
    return p.parse_args(argv)


def _selftest() -> int:
    try:
        from swslicer.selftest import run  # type: ignore[import-not-found]
    except ImportError:
        print("Selbsttest ist in dieser Version nicht enthalten (swslicer.selftest fehlt).")
        return 2
    return int(run() or 0)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    if args.selftest:
        return _selftest()
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("swslicer").setLevel(logging.INFO)
    settings = config.load(args.config)

    from swslicer.ui import theme
    from swslicer.ui.main_window import MainWindow

    existing = QApplication.instance()
    app = existing or QApplication([sys.argv[0] if sys.argv else "swslicer"])
    app.setApplicationName("SwSlicerPDM")
    app.setOrganizationName("SwSlicerPDM")
    theme.apply(app, settings.theme)       # type: ignore[arg-type]

    if args.demo:
        from swslicer.ui.demo import SOURCE, DemoServices
        if not args.config:
            # Demo data must not end up in the user's real settings (recent files, last source).
            import tempfile
            settings.path = Path(tempfile.gettempdir()) / "swslicer_demo_config.json"
        win = MainWindow(settings, DemoServices(settings))
        source = args.source or SOURCE
    else:
        win = MainWindow(settings)
        source = args.source
    # An application object that already exists (tests, embedding) is not quit - quitting it
    # would stop cross-thread signals for its later users; a local event loop runs instead.
    loop = QEventLoop() if existing is not None else None
    if loop is not None:
        win.closed.connect(loop.quit)
    win.show()
    if source:
        win.set_source(source, read=True)

    if args.screenshot:
        target = Path(args.screenshot)

        def shoot() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not win.grab().save(str(target)):
                print(f"Screenshot konnte nicht gespeichert werden: {target}", file=sys.stderr)
            win.close()

        QTimer.singleShot(max(0, args.quit_after or 500), shoot)
    elif args.quit_after:
        QTimer.singleShot(args.quit_after, win.close)
    rc = loop.exec() if loop is not None else app.exec()
    if not win._closed:          # app quit without closing the window (e.g. session end)
        win.close()
    return int(rc)


__all__ = ["main", "parse_args"]
