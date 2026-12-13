"""core/outlook.py (fake Outlook COM - never sends) and core/table_export.py (xlsx via openpyxl)."""

from __future__ import annotations

import pytest
from openpyxl import load_workbook

from swslicer.core import outlook, table_export
from swslicer.core.paths import ForbiddenOutputError


class FakeAttachments:
    def __init__(self) -> None:
        self.added: list[str] = []

    def Add(self, path):  # noqa: N802
        self.added.append(path)


class FakeMail:
    def __init__(self) -> None:
        self.Subject = ""
        self.Body = ""
        self.Attachments = FakeAttachments()
        self.displayed = 0
        self.sent = 0

    def Display(self):  # noqa: N802
        self.displayed += 1

    def Send(self):  # noqa: N802 - must never be called
        self.sent += 1
        raise AssertionError("Send must never be called")


class FakeOutlook:
    def __init__(self) -> None:
        self.items: list[FakeMail] = []
        self.progids: list[str] = []

    def __call__(self, progid):
        self.progids.append(progid)
        return self

    def CreateItem(self, kind):  # noqa: N802
        assert kind == outlook.OL_MAIL_ITEM
        m = FakeMail()
        self.items.append(m)
        return m


def test_compose_mail_displays_and_never_sends(tmp_path):
    files = [tmp_path / "a.step", tmp_path / "b.step"]
    for f in files:
        f.write_text("x", encoding="utf-8")
    fake = FakeOutlook()
    mail = outlook.compose_mail([str(f) for f in files], "STEP-Dateien: BG-1", "Hallo", dispatch=fake)
    assert fake.progids == ["Outlook.Application"] and mail is fake.items[0]
    assert mail.Subject == "STEP-Dateien: BG-1" and mail.Body == "Hallo"
    assert mail.Attachments.added == [str(f) for f in files]
    assert mail.displayed == 1 and mail.sent == 0


def test_compose_mail_errors_are_german(tmp_path):
    def missing(_progid):
        raise OSError("Ungültige Klassenzeichenfolge")
    f = tmp_path / "a.step"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(outlook.OutlookError, match="Outlook ist nicht installiert"):
        outlook.compose_mail([str(f)], "s", dispatch=missing)
    with pytest.raises(outlook.OutlookError, match="Anhang nicht gefunden"):
        outlook.compose_mail([str(tmp_path / "fehlt.step")], "s", dispatch=FakeOutlook())


def test_export_xlsx(tmp_path):
    headers = ["Name", "Anzahl", "PDM-Nr.", "NAV-Nr."]
    rows = [["ME-223456-789012", "2", "223456", "012345"], ["Sehr langer Name " * 8, "12", "", ""]]
    path = table_export.export_xlsx(rows, headers, tmp_path / "out" / table_export.file_name(r"C:\x\BG-1.SLDASM"))
    assert path.endswith("BG-1_Stückliste.xlsx")
    ws = load_workbook(path).active
    assert [c.value for c in ws[1]] == headers and all(c.font.bold for c in ws[1])
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref == "A1:D3"
    assert ws["B2"].value == 2 and ws["D2"].value == "012345"        # numbers numeric, leading 0 kept
    assert ws.column_dimensions["A"].width == table_export.MAX_WIDTH
    assert 6 <= ws.column_dimensions["B"].width < 12


def test_export_xlsx_refuses_vault(tmp_path):
    vault = tmp_path / "PDM"
    with pytest.raises(ForbiddenOutputError):
        table_export.export_xlsx([["a"]], ["Name"], vault / "sub" / "x.xlsx", [str(vault)])
    assert not (vault / "sub").exists()
