"""``python -m swslicer [quelle] [--config DATEI] [--demo] [--selftest]`` - starts the UI."""

from __future__ import annotations

from swslicer.ui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
