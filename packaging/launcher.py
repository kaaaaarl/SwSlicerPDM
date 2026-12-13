"""PyInstaller entry script for ``SwSlicerPDM.exe`` (windowed) and ``SwSlicerPDM-Konsole.exe``.

``--selftest``  check the bundled dependencies (see ``swslicer.selftest``), exit code 0 = ok.
otherwise       start the UI: ``swslicer.ui.app.main()`` (it reads ``sys.argv`` itself).
"""

from __future__ import annotations

import multiprocessing
import os
import sys

EXIT_NO_UI = 2


def _message_box(text: str, title: str = "SwSlicerPDM", error: bool = True) -> None:
    """Native message box (works without Qt, e.g. when the UI cannot be imported)."""
    try:
        import ctypes

        flags = 0x10 if error else 0x40  # MB_ICONERROR / MB_ICONINFORMATION
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:  # noqa: BLE001 - last resort, nothing else to report to
        pass


def _has_console() -> bool:
    return sys.stdout is not None and sys.stderr is not None


def _selftest() -> int:
    from swslicer import selftest

    console = _has_console()
    code = selftest.run()
    if not console:  # windowed exe: no stdout, show the result instead
        lines = getattr(selftest.run, "last_lines", [])
        _message_box("\n".join(lines), "SwSlicerPDM Selbsttest", error=code != 0)
    return code


def _ui(argv: list[str]) -> int:
    try:
        from swslicer.ui.app import main
    except ImportError as exc:
        text = ("Die Benutzeroberfläche konnte nicht geladen werden.\n"
                "The user interface could not be loaded.\n\n"
                f"{type(exc).__name__}: {exc}\n\n"
                "Diagnose: SwSlicerPDM-Konsole.exe --selftest")
        if _has_console():
            print(text, file=sys.stderr)
        else:
            _message_box(text)
        return EXIT_NO_UI
    return int(main(None) or 0)


def run(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--selftest" in argv:
        return _selftest()
    if not _has_console():
        # windowed exe: stdout/stderr are None; keep stray writes (third-party code) from crashing
        devnull = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - lives as long as the app
        sys.stdout = sys.stdout or devnull
        sys.stderr = sys.stderr or devnull
    return _ui(argv)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(run())
