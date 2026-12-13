"""Demo data (``--demo``): a realistic fake assembly + fake PDM, no SolidWorks / PDM / Outlook.

Used for screenshots, for trying the UI without SolidWorks and by the UI tests.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swslicer.core import jobs
from swslicer.core.classify import apply_rules
from swslicer.core.config import Settings
from swslicer.core.model import ASSEMBLY, FOLDER, PART, PRINT, Bom, BomItem, BomNode, ExportOptions, ExportResult
from swslicer.core.pdm import PdmFileInfo
from swslicer.ui.services import Services

VAULT = r"C:\PDM\Konstruktion"
PROJECT = VAULT + r"\Projekte\Greifer"
SOURCE = PROJECT + r"\BG-100200-300400.SLDASM"

#: file stem -> (Beschreibung, Beschreibung 2, Material, state, revision, checked out by, notes)
CARD: dict[str, tuple[str, str, str, str, str, str, str]] = {
    "BG-100200-300400": ("Greifer komplett", "Pneumatik", "", "Freigegeben", "C", "", ""),
    "BG-123456-789012": ("Greiferbacke", "Baugruppe links/rechts", "", "In Bearbeitung", "B", "M. Berger", ""),
    "ME-223456-789012": ("Backe links", "gefräst", "AlMg4,5Mn", "Freigegeben", "B", "", "Kanten gebrochen"),
    "ME-223457-789013": ("Backe rechts", "gefräst", "AlMg4,5Mn", "Freigegeben", "B", "", ""),
    "MK-310011-400022": ("Linearführung MGN9", "Hiwin MGN9H", "Stahl", "Freigegeben", "A", "", "Kaufteil"),
    "ME-223460-789020": ("Grundplatte", "250 x 120 x 10", "AlMg4,5Mn", "In Prüfung", "D", "", ""),
    "MK-310050-400090": ("Schrittmotor NEMA 17", "1,7 A", "", "Freigegeben", "A", "", "Kaufteil"),
    "EK-410203-510233": ("Induktiver Sensor M8", "PNP, 2 mm", "", "Freigegeben", "A", "", ""),
    "ME-223470-789030": ("Distanzhülse", "Ø8 x 12", "1.4301", "Freigegeben", "A", "", ""),
    "Halter_Sensor": ("Sensorhalter", "Druckteil", "PLA", "In Bearbeitung", "", "K. Huber", ""),
    "Kabelhalter": ("Kabelhalter", "Druckteil", "PETG", "Freigegeben", "A", "", "4 Stück je Seite"),
}
STALE = {"ME-223460-789020"}           # local copy outdated
NOT_IN_VAULT = {"Abdeckung_v2"}        # never checked in
DRAWINGS = {"ME-223456-789012", "ME-223457-789013", "ME-223460-789020", "BG-123456-789012"}


def _part(stem: str, folder: str = PROJECT, qty: int = 1, material: str = "", config: str = "Standard",
          **kw: Any) -> BomNode:
    props = {"Material": material} if material else {}
    if stem in CARD:
        props["Beschreibung"] = CARD[stem][0]
    return BomNode(kind=PART, name=stem, path=f"{folder}\\{stem}.SLDPRT", config=config, qty=qty, props=props,
                   instances=[f"{stem}-{i + 1}" for i in range(qty)], **kw)


def demo_bom(config: str = "Standard", settings: Settings | None = None) -> Bom:
    """BOM of the demo assembly (tree + aggregated items, classified)."""
    norm = PROJECT + r"\Normteile"
    tree = BomNode(kind=ASSEMBLY, name="BG-100200-300400", path=SOURCE, config=config)
    sub = BomNode(kind=ASSEMBLY, name="BG-123456-789012", path=PROJECT + r"\BG-123456-789012.SLDASM",
                  config="Standard", instances=["BG-123456-789012-1"], children=[
                      _part("ME-223456-789012", material="AlMg4,5Mn"),
                      _part("ME-223457-789013", material="AlMg4,5Mn"),
                      _part("MK-310011-400022", qty=2, material="Stahl"),
                      _part("Halter_Sensor", material="PLA"),
                  ])
    tree.children = [
        BomNode(kind=FOLDER, name="Normteile", children=[
            _part("ISO 4762 M4x12", folder=norm, qty=12, material="Stahl 8.8 verzinkt"),
            _part("DIN 125 - A 4,3", folder=norm, qty=12, material="Stahl verzinkt"),
        ]),
        BomNode(kind=FOLDER, name="Elektrik", children=[
            _part("EK-410203-510233", qty=2),
            _part("Kabelkanal_Dummy", qty=1),
        ]),
        sub,
        _part("ME-223460-789020", material="AlMg4,5Mn"),
        _part("MK-310050-400090"),
        _part("Kabelhalter", qty=4, material="PETG"),
        _part("Abdeckung_v2"),
        _part("ME-223470-789030", material="1.4301", suppressed=True, notes=["suppressed"]),
    ]
    if config != "Standard":
        tree.children = tree.children[:-3]
    items: dict[str, BomItem] = {}

    def collect(node: BomNode, mult: int) -> None:
        for c in node.children:
            if c.suppressed or c.excluded:
                continue
            if c.kind == PART:
                it = items.setdefault(c.key, BomItem(path=c.path, config=c.config, qty=0, props=c.props,
                                                     notes=list(c.notes)))
                it.qty += c.qty * mult
                it.instances += c.instances
            else:
                collect(c, mult * (c.qty if c.kind == ASSEMBLY else 1))
    collect(tree, 1)
    bom = Bom(source=SOURCE, items=list(items.values()), config=config, active_config="Standard", tree=tree,
              skipped=["suppressed: ME-223470-789030-1 (ME-223470-789030.SLDPRT)"])
    apply_rules(bom.items, settings)
    bom.items.sort(key=lambda i: (i.category != PRINT, i.name.lower()))
    return bom


class DemoPdmReader:
    """Stands in for :class:`pdm.PdmReader` (same methods the window uses)."""

    enabled = True

    def __init__(self, log: Callable[[str], None] | None = None, delay: float = 0.0) -> None:
        self.reason = ""
        self.root: str | None = None
        self.vault_name = ""
        self.connected = False
        self._log = log or (lambda _m: None)
        self.delay = delay

    def connect(self, path_hint: str | None = None) -> bool:
        self.root, self.vault_name, self.connected = VAULT, "Konstruktion", True
        self._log(f"PDM: verbunden mit Tresor 'Konstruktion' ({VAULT}) [Demo]")
        return True

    def reset(self) -> None:
        self.connected = False

    def clear_cache(self) -> None:
        pass

    def close(self) -> None:
        self.connected = False

    def info(self, path: str, config: str | None = None) -> PdmFileInfo:
        if self.delay:
            time.sleep(self.delay)
        stem = Path(path).stem
        if stem in NOT_IN_VAULT:
            return PdmFileInfo(in_vault=False, errors=[
                "Nicht im PDM-Tresor gefunden (nicht eingecheckt, lokal angelegt oder keine Leserechte)"])
        card = CARD.get(stem)
        if card is None:
            return PdmFileInfo(in_vault=True, state="Freigegeben", revision="A",
                               vars={"beschreibung": "", "material": ""})
        b1, b2, mat, state, rev, who, notes = card
        info = PdmFileInfo(in_vault=True, checked_out_by=who, state=state, revision=rev,
                           version_local=3, version_latest=3,
                           drawing=str(Path(path).with_suffix(".SLDDRW")) if stem in DRAWINGS else "",
                           vars={"beschreibung": b1, "beschreibung2": b2, "material": mat, "notes": notes,
                                 "typ": "", "zeichnung": "", "pdm_nummer": "", "nav_nummer": ""})
        if stem in STALE:
            info.version_local = 2
            info.errors.append("Lokale Kopie veraltet/fehlt – in PDM 'Neueste Version holen'")
        return info

    def dump_variables(self, path: str) -> list[tuple[str, str, str]]:
        info = self.info(path, None)
        names = {"beschreibung": "Beschreibung", "beschreibung2": "Beschreibung 2", "material": "Werkstoff",
                 "notes": "Bemerkung"}
        out = [(names[k], cfg, v) for k, v in info.vars.items() if v and k in names for cfg in ("@", "Standard")]
        return sorted(out)


class DemoServices(Services):
    """No COM at all: scan returns :func:`demo_bom`, PDM is :class:`DemoPdmReader`."""

    demo = True

    def __init__(self, settings: Settings, delay: float = 0.15, pdm_delay: float = 0.02) -> None:
        super().__init__(settings)
        self.delay = delay
        self.pdm_delay = pdm_delay

    def backend(self, log, progress, cancel: threading.Event) -> jobs.Backend:
        return jobs.Backend(connect=lambda: None, log=log, progress=progress, cancel=cancel)

    def configurations(self, path: str, backend: jobs.Backend) -> tuple[list[str], str]:
        return ["Standard", "Kurzhub"], "Standard"

    def scan(self, path: str, config: str | None, backend: jobs.Backend) -> Bom:
        time.sleep(self.delay)
        backend.log(f"Demo: lese {Path(path).name} [{config or 'Standard'}]")
        return demo_bom(config or "Standard", self.settings)

    def export(self, bom: Bom, keys: set[str], opts: ExportOptions, backend: jobs.Backend,
               forbidden: list[str]) -> ExportResult:
        raise RuntimeError("Demo-Modus: ohne SolidWorks wird nichts exportiert")

    def pdm_reader(self, log: Callable[[str], None]) -> Any:
        return DemoPdmReader(log, self.pdm_delay)

    def sw_edit(self):
        return None

    def compose_mail(self, attachments: list[str], subject: str, body: str) -> Any:
        raise RuntimeError("Demo-Modus: Outlook wird nicht geöffnet")

    def reveal(self, path: str) -> None:
        pass

    def open_folder(self, path: str) -> None:
        pass

    def similar_candidates(self, path: str) -> list[str]:
        return []


__all__ = ["CARD", "DemoPdmReader", "DemoServices", "SOURCE", "VAULT", "demo_bom"]
