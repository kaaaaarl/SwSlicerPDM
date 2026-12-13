"""Open a new Outlook e-mail with attachments - shown to the user, NEVER sent by the tool.

Uses the Outlook COM object (``Outlook.Application``): ``CreateItem(0)`` (olMailItem),
``Attachments.Add(path)`` per file, ``.Display()``. The user checks the mail and presses "Senden"
in Outlook. ``Send`` is never called.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from typing import Any

OL_MAIL_ITEM = 0
PROG_ID = "Outlook.Application"


class OutlookError(RuntimeError):
    """Outlook is missing or refused the mail; the message is German and meant for the user."""


def _default_dispatch(progid: str) -> Any:
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - pywin32 is a dependency
        raise OutlookError("Outlook-Anbindung nicht möglich: pywin32 fehlt") from exc
    return win32com.client.Dispatch(progid)


def compose_mail(attachments: Iterable[str], subject: str, body: str = "",
                 dispatch: Callable[[str], Any] | None = None) -> Any:
    """Create a new mail with ``attachments`` and show it (``Display``); returns the mail item.

    Raises :class:`OutlookError` (German) when Outlook is not installed / not startable or an
    attachment is missing. The mail is never sent by this function."""
    files = [str(a) for a in attachments if a]
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        raise OutlookError(f"Anhang nicht gefunden: {missing[0]}")
    pythoncom = None
    try:
        import pythoncom  # type: ignore[import-not-found, no-redef]
        pythoncom.CoInitialize()
    except Exception:
        pythoncom = None
    try:
        try:
            app = (dispatch or _default_dispatch)(PROG_ID)
        except OutlookError:
            raise
        except Exception as exc:
            raise OutlookError(
                "Outlook ist nicht installiert oder lässt sich nicht starten – die STEP-Dateien "
                f"liegen im Ausgabeordner und können von Hand angehängt werden. ({exc})") from exc
        try:
            mail = app.CreateItem(OL_MAIL_ITEM)
            mail.Subject = subject
            if body:
                mail.Body = body
            for f in files:
                mail.Attachments.Add(os.path.abspath(f))
            mail.Display()          # shown to the user - NEVER .Send()
        except Exception as exc:
            raise OutlookError(f"Outlook konnte die E-Mail nicht anlegen: {exc}") from exc
        return mail
    finally:
        if pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


__all__ = ["OL_MAIL_ITEM", "OutlookError", "PROG_ID", "compose_mail"]
