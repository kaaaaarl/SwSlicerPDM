# SolidWorks → Slicer (PDM-Edition)

Eigenständiges Windows-Tool: liest eine SolidWorks-Baugruppe aus der **laufenden** SolidWorks-Sitzung,
zeigt ihre Teile als Baum mit den Feldern der PDM-Datenkarte und exportiert die markierten Teile als
STEP/STL-Kopien – zum Slicer, nach Outlook oder als Excel-Stückliste.

*Standalone Windows tool (German UI): reads an assembly from the running SolidWorks, shows its parts
with SolidWorks PDM data-card fields, and copy-exports the ticked parts as STEP/STL to a slicer,
an Outlook mail or an Excel BOM. Setup and run instructions below.*

![Hauptfenster](docs/screenshot_main.png)

## Was das Tool darf – und was nie

- **PDM: nur lesen.** Es wird nie ausgecheckt, eingecheckt, ein Status geändert oder eine Variable
  geschrieben, und nie „Neueste Version holen“ ausgeführt.
- **SolidWorks: Export nur als Kopie** (`SaveAs` mit *Kopie*). Quelldateien werden nie gespeichert;
  eine Prüfung vergleicht Zeitstempel und Größe vor und nach jedem Export.
- **Ausnahme – zwei ausdrückliche Bearbeitungsaktionen:** *Ersetzen* und *Konfiguration hinzufügen*
  ändern die in SolidWorks geöffnete Baugruppe (nur die aktive Konfiguration), **speichern aber nie**.
  Speichern und Einchecken bleibt Ihnen überlassen. Vorher erscheint immer eine Rückfrage.
- **Alles, was das Tool schreibt, liegt außerhalb des Tresors** (Standard
  `Dokumente\SwSlicerPDM\Export`). Ein Ordner im Tresor wird abgelehnt.

---

## 1. Benutzen (fertige Exe)

### Voraussetzungen auf dem PC

| Für … | wird benötigt |
|---|---|
| das Tool selbst | Windows 10/11 64-bit. **Kein** Python, **keine** Admin-Rechte. |
| Teile lesen / exportieren / ersetzen | SolidWorks (läuft bereits, Baugruppe geöffnet oder erreichbar) |
| PDM-Spalten (Beschreibung, Status, Rev., …) | SOLIDWORKS PDM Client, im Explorer am Tresor angemeldet |
| „Im Slicer öffnen“ | Anycubic Slicer Next (oder anderer Slicer, Pfad einstellbar) |
| „Outlook senden“ | Microsoft Outlook (Desktop) |

Ohne PDM läuft das Tool trotzdem: die Spalten werden dann aus den SolidWorks-Dateieigenschaften
gefüllt (Statuszeile „PDM: nicht verfügbar“).

### Installation

1. `SwSlicerPDM-<version>.zip` irgendwohin entpacken, z.B. `C:\Tools\SwSlicerPDM` oder ein
   Netzlaufwerk. Nicht in den PDM-Tresor.
2. `SwSlicerPDM.exe` starten. (Beim ersten Start kann Windows SmartScreen warnen, weil die Exe nicht
   signiert ist → „Weitere Informationen“ → „Trotzdem ausführen“.)
3. Optional prüfen, ob alles funktioniert: `SwSlicerPDM-Konsole.exe --selftest` → muss mit
   „alles ok“ enden.

### Erste Einrichtung (einmalig)

Beim ersten Start wird `%APPDATA%\SwSlicerPDM\config.json` mit Standardwerten angelegt. Wichtig für
die Arbeit:

1. **PDM-Feldnamen prüfen.** Die Namen der Datenkarten-Variablen sind geraten. Eine Baugruppe lesen,
   Rechtsklick auf ein Teil → **PDM-Diagnose…** zeigt alle Variablen mit Namen und Werten. Die
   richtigen Namen in `config.json` unter `pdm.fields` eintragen, z.B.

   ```json
   "pdm": {
     "vault_name": "Konstruktion",
     "fields": {
       "beschreibung":  ["Beschreibung", "Benennung"],
       "beschreibung2": ["Beschreibung 2"],
       "material":      ["Werkstoff"],
       "notes":         ["Bemerkung"]
     }
   }
   ```

   Pro Spalte ist eine Liste möglich; der erste vorhandene Name gewinnt. Gibt es mehrere
   Tresoransichten auf dem PC, `vault_name` setzen. Details und Fehlerbehebung:
   [docs/PDM_INTEGRATION.md](docs/PDM_INTEGRATION.md).
2. **Typ-Kürzel / Druckmaterialien** bei Bedarf anpassen: `type_codes`
   (`BG, ME, MK, EE, EK, OE, OK, MN`), `print_materials` (`PLA, PETG, …`), `name_pattern`
   (Schema `<Typ>-<PDM-Nummer 6-stellig>-<NAV-Nummer 6-stellig>`).
3. **Slicer-Pfad**, falls nicht Anycubic Slicer Next: `slicer_exe`.
4. Tool neu starten, damit die Änderungen gelten.

**Portabler Modus:** Liegt eine `config.json` *neben der Exe*, wird diese statt der in `%APPDATA%`
verwendet (Vorlage: `config.beispiel.json` im Programmordner). Auf einem gemeinsamen Netzlaufwerk
teilen sich dann alle Benutzer diese Datei – meist besser die persönliche in `%APPDATA%` lassen.

### Bedienung in Kürze

1. **Quelle** wählen (Durchsuchen…, Liste der letzten Dateien oder Datei ins Fenster ziehen) →
   **Teile lesen**. SolidWorks muss laufen; nicht geöffnete Dateien öffnet das Tool unsichtbar und
   schreibgeschützt und schließt sie danach wieder.
2. **Konfiguration** wählen – gelesen wird sie, ohne sie in SolidWorks umzuschalten.
3. Mit den **Typ-Filtern** (Alle, BG, ME, …, Dummy, Ohne, Druck) eingrenzen, Teile **markieren**.
   „Druck“ = kein PDM-Typ und Druckmaterial (PLA …) oder kein Material; diese sind vorausgewählt.
4. **Exportieren** (STEP/STL + `manifest.csv` in den Ausgabeordner), **Im Slicer öffnen** oder
   **Outlook senden** (öffnet eine neue Mail mit den STEP-Dateien – gesendet wird nie automatisch).

Weitere Funktionen:
- Spaltenköpfe anklicken = sortieren.
- **☰** oben links = sichtbare Spalten wählen.
- **Doppelklick** auf eine Zelle = Wert kopieren.
- **Rechtsklick** auf eine Zeile:
  - Öffnen (SolidWorks / Explorer)
  - Ersetzen (durch ähnliches Teil, nur aktive Konfiguration)
  - Kopieren (Zeile / Spalte / Tabelle)
  - Tabelle exportieren (.xlsx)
  - PDM-Diagnose

Ausführlich: [docs/UI_SPEC.md](docs/UI_SPEC.md), Ersetzen:
[docs/SW_EDIT.md](docs/SW_EDIT.md).

### Kommandozeile

```powershell
SwSlicerPDM.exe "C:\PDM\…\BG-123456-789012.SLDASM"   # Baugruppe sofort lesen
SwSlicerPDM.exe --demo                                # Beispieldaten, ohne SolidWorks/PDM
SwSlicerPDM.exe --config D:\meine_config.json         # andere Einstellungsdatei
SwSlicerPDM-Konsole.exe --selftest                    # Selbsttest der Programmdateien
SwSlicerPDM.exe --version
```

Bei Problemen hilft das **Protokoll** unten im Fenster (aufklappen) und für PDM die Tabelle in
[docs/PDM_INTEGRATION.md](docs/PDM_INTEGRATION.md#fehlerbehebung).

---

## 2. Entwickeln / selbst bauen

### Einrichtung

Benötigt nur [pixi](https://pixi.sh) (installiert Python 3.11, PySide6, pywin32, pythonocc-core,
openpyxl, pytest und PyInstaller aus conda-forge in `.pixi\`):

```powershell
winget install prefix-dev.pixi     # oder: iwr -useb https://pixi.sh/install.ps1 | iex
git clone https://github.com/kaaaaarl/SwSlicerPDM.git
cd SwSlicerPDM
pixi install                       # einmalig, ein paar Minuten
```

Immer über `pixi run …` starten, nie die `python.exe` der Umgebung direkt.

### Ausführen und testen

```powershell
pixi run start                     # App starten
pixi run start -- --demo           # mit Beispieldaten
pixi run start -- "D:\…\Baugruppe.SLDASM"
pixi run test                      # alle Tests (offscreen; SolidWorks, PDM, Outlook, Slicer gemockt)
```

Die Tests brauchen weder SolidWorks noch PDM noch einen Bildschirm.

### Exe bauen

```powershell
pixi run build                     # -> dist\SwSlicerPDM\SwSlicerPDM.exe + dist\SwSlicerPDM-<version>.zip
```

Braucht ca. 1 GB freien Platz. Ist das Laufwerk voll, auf ein anderes bauen:

```powershell
pixi run pyinstaller packaging/swslicer.spec --noconfirm --clean --distpath D:\SwSlicerPDM_build\dist --workpath D:\SwSlicerPDM_build\build
pixi run python packaging/make_zip.py --dist D:\SwSlicerPDM_build\dist
```

Version erhöhen: `__version__` in `src/swslicer/__init__.py`. Verteilen = das Zip weitergeben.
Details (Größe, Virenscanner, Netzlaufwerk, Selbsttest): [docs/BUILD.md](docs/BUILD.md).

### Projektstruktur

```
src/swslicer/
  core/            ohne Qt: SolidWorks-Lesen/Export (solidworks.py, jobs.py), PDM (pdm.py),
                   Bearbeiten (sw_edit.py), Dateinamen (naming.py), Spalten (rows.py),
                   Einstellungen (config.py), STEP->STL (mesh.py), Outlook, Excel, Slicer
  ui/              PySide6-Oberfläche (main_window.py, tree_model.py, dialogs.py, theme.py, app.py)
  selftest.py      Selbsttest der gebauten Exe
packaging/         PyInstaller-Spec, Launcher, Runtime-Hook, Zip
tests/             pytest / pytest-qt
docs/              UI_SPEC, PDM_INTEGRATION, SW_EDIT, BUILD
```

## Dokumentation

| Datei | Inhalt |
|---|---|
| [docs/UI_SPEC.md](docs/UI_SPEC.md) | Bedienung, Spalten, Filter, Rechtsklick-Menü |
| [docs/PDM_INTEGRATION.md](docs/PDM_INTEGRATION.md) | PDM-Anbindung, Feldnamen, Diagnose, Fehlerbehebung |
| [docs/SW_EDIT.md](docs/SW_EDIT.md) | Ersetzen / Konfiguration hinzufügen – Ablauf, Grenzen, Praxistest |
| [docs/BUILD.md](docs/BUILD.md) | Exe bauen, verteilen, Selbsttest, typische Probleme |
