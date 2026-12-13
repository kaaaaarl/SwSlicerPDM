# SolidWorks → Slicer (PDM-Edition)

Eigenständiges Windows-Tool: liest eine SolidWorks-Baugruppe aus der laufenden SolidWorks-Sitzung,
zeigt ihre Teile als Baum mit den Feldern der PDM-Datenkarte, und exportiert die markierten Teile
als STEP/STL-Kopien – zum Slicer, nach Outlook oder als Excel-Stückliste.

- **PDM:** nur lesen. Es wird nie ausgecheckt, eingecheckt oder eine Variable geschrieben.
- **SolidWorks:** Export nur als Kopie; Quelldateien werden nie gespeichert. Ausnahme sind die zwei
  ausdrücklichen Bearbeitungsaktionen *Ersetzen* und *Konfiguration hinzufügen* – sie ändern die
  geöffnete Baugruppe (nur aktive Konfiguration), speichern aber nie.
- **Ausgabe:** immer außerhalb des Tresors (Standard `Dokumente\SwSlicerPDM\Export`).

## Dokumentation

| Datei | Inhalt |
|---|---|
| [docs/UI_SPEC.md](docs/UI_SPEC.md) | Bedienung, Spalten, Filter, Rechtsklick-Menü |
| [docs/PDM_INTEGRATION.md](docs/PDM_INTEGRATION.md) | PDM-Anbindung, Feldnamen, Diagnose, Fehlerbehebung |
| [docs/SW_EDIT.md](docs/SW_EDIT.md) | Ersetzen / Konfiguration hinzufügen – Ablauf und Grenzen |
| [docs/BUILD.md](docs/BUILD.md) | Exe bauen, verteilen, Selbsttest |

## Entwicklung

```powershell
pixi install
pixi run test          # Tests (offscreen, SolidWorks/PDM/Outlook gemockt)
pixi run start         # App starten
pixi run start -- --demo   # mit Beispieldaten, ohne SolidWorks/PDM
pixi run build         # dist\SwSlicerPDM\SwSlicerPDM.exe + Zip (siehe docs/BUILD.md)
```

Einstellungen: `%APPDATA%\SwSlicerPDM\config.json` (oder `config.json` neben der Exe).
