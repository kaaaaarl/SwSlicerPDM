"""Shared test setup: Qt runs offscreen; SolidWorks / the slicer are always faked (never COM)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
