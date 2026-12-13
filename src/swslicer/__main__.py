"""``python -m swslicer [--config FILE]`` - placeholder until the UI (``swslicer.ui``) exists."""

from __future__ import annotations

import logging
import sys

from swslicer.core import config


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = config.load(config.config_arg(argv))
    print(f"SwSlicerPDM: UI not built yet (settings: {settings.path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
