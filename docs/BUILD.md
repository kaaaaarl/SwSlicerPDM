# SwSlicerPDM bauen und verteilen

SwSlicerPDM wird mit PyInstaller zu einem **Ordner** mit zwei `.exe` gepackt. Auf dem
Zielrechner braucht es **kein Python, keine Installation und keine Administratorrechte**:
Ordner entpacken, `SwSlicerPDM.exe` starten.

## Voraussetzungen (nur auf dem Build-Rechner)

- Windows 10/11, 64 Bit
- [pixi](https://pixi.sh) (`%LOCALAPPDATA%\pixi\bin\pixi.exe`). Die Umgebung (Python 3.11,
  PySide6, pywin32, pythonocc-core, openpyxl, PyInstaller) kommt komplett aus `pixi.toml` /
  `pixi.lock` (conda-forge) und wird beim ersten `pixi run` automatisch angelegt.
- SolidWorks/PDM werden zum **Bauen** nicht gebraucht.
- ca. **1 GB freier Platz** auf dem Laufwerk des Projekts (Ordner ~380 MB + Zip ~140 MB +
  Zwischendateien). Ist das Laufwerk voll, auf ein anderes Laufwerk bauen (siehe unten).

## Bauen

```bat
cd SwSlicerPDM
pixi run build
```

`build` = `pyinstaller packaging/swslicer.spec --noconfirm --clean`, danach
`python packaging/make_zip.py`. Dauer: ca. 1-2 Minuten.

Auf ein anderes Laufwerk bauen (z.B. wenn C: voll ist):

```bat
pixi run pyinstaller packaging/swslicer.spec --noconfirm --clean --distpath D:\SwSlicerPDM_build\dist --workpath D:\SwSlicerPDM_build\build
pixi run python packaging/make_zip.py --dist D:\SwSlicerPDM_build\dist
```

Weitere Befehle:

| Befehl | Zweck |
|---|---|
| `pixi run dist-zip` | nur das Zip neu erzeugen (ohne neu zu bauen) |
| `pixi run python packaging/check_deps.py` | prüft, ob jede DLL im Paket ihre Abhängigkeiten im Paket oder in Windows findet ("sauberer Rechner") |
| `dist\SwSlicerPDM\SwSlicerPDM-Konsole.exe --selftest` | Selbsttest des fertigen Pakets (siehe unten) |

## Ergebnis

```
dist\
  SwSlicerPDM-<version>.zip          zum Verteilen
  SwSlicerPDM\
    SwSlicerPDM.exe                  Programm (Fenster, ohne Konsole)
    SwSlicerPDM-Konsole.exe          dasselbe Programm mit Konsolenfenster: --selftest, Fehlersuche
    config.beispiel.json             Standardeinstellungen als Vorlage (siehe "Portable Konfiguration")
    _internal\                       Python, Qt, OpenCASCADE, pywin32, MSVC-Laufzeit (nicht anfassen)
```

Beide `.exe` benutzen denselben `_internal`-Ordner; sie funktionieren nur zusammen mit ihm.
Größe (Version 0.1.0): Ordner ca. 380 MB (davon ~165 MB Intel MKL, siehe unten), Zip ca. 140 MB.

## Verteilen

1. `dist\SwSlicerPDM-<version>.zip` weitergeben.
2. Irgendwo entpacken - lokaler Ordner (z.B. `C:\Tools\SwSlicerPDM`) oder Netzlaufwerk.
   Das Zip enthält bereits den Ordner `SwSlicerPDM\`.
3. `SwSlicerPDM.exe` starten (gerne eine Verknüpfung auf den Desktop legen).

Keine Installation, keine Adminrechte, kein Python nötig. Die MSVC-Laufzeit
(`vcruntime140*.dll`, `msvcp140*.dll`) ist im Paket enthalten.

Was der Zielrechner selbst mitbringen muss (für die jeweiligen Funktionen, nicht zum Starten):

- **SolidWorks** (installiert, lizenziert) - Öffnen/Exportieren der Modelle über COM.
- **SOLIDWORKS PDM-Client** mit eingerichtetem Tresor (Vault-Ansicht) - PDM-Funktionen.
- **Outlook** (Desktop-Version) - "Outlook senden".
- der Slicer (Pfad in der Konfiguration, `slicer_exe`).

Update: neuen Ordner über den alten entpacken (vorher das Programm schließen) oder daneben in
einen neuen Ordner. Einstellungen bleiben erhalten (liegen in `%APPDATA%`, siehe unten).

## Konfiguration

Die Einstellungen sind eine JSON-Datei (`swslicer.core.config.resolve_path`):

1. `--config <datei>` auf der Kommandozeile, wenn angegeben;
2. **portabel:** `config.json` **neben der `SwSlicerPDM.exe`**, wenn diese Datei existiert;
3. sonst `%APPDATA%\SwSlicerPDM\config.json` (wird beim ersten Start mit Standardwerten angelegt).

Portabel machen: `config.beispiel.json` in `config.json` umbenennen und anpassen. Achtung: Bei
einem **gemeinsam genutzten Netzlaufwerk** teilen sich dann alle Benutzer eine Datei (inkl.
zuletzt geöffneter Dateien/Fensterposition) und brauchen Schreibrechte darauf - dort besser
ohne `config.json` arbeiten und nur eine Vorlage verteilen. `config.beispiel.json` selbst wird nie
gelesen.

## Selbsttest

```bat
SwSlicerPDM-Konsole.exe --selftest
```

Prüft im fertigen Paket jede schwere Abhängigkeit und schreibt je Prüfung eine Zeile
(deutsch/englisch), dieselben Zeilen plus Tracebacks nach `%TEMP%\swslicer_selftest.log`.
Exit-Code 0 = alles in Ordnung.

| Prüfung | was genau |
|---|---|
| Qt-Widgets | QApplication mit dem echten `windows`-Plattform-Plugin, natives (unsichtbares) Fenster |
| Qt-Plugins | `platforms\qwindows.dll`, Windows-Stil-Plugin, Bildformate (png/jpg/ico) |
| numpy | kleine Matrix invertieren (lädt die gebündelten MKL-DLLs) |
| OpenCASCADE | Quader -> STEP schreiben -> mit `step_to_stl` lesen und vernetzen -> STL prüfen |
| pywin32 / COM | `Dispatch("Scripting.FileSystemObject")` und `gencache.EnsureDispatch` (schreibt in den gen_py-Cache) |
| openpyxl | kleine .xlsx schreiben und wieder lesen |
| Konfiguration | Pfadauflösung (portabel / `%APPDATA%`) |
| VC-Laufzeit | aus welchem Ordner `vcruntime140.dll`/`msvcp140.dll` geladen wurden (Info) |

`SwSlicerPDM.exe --selftest` (ohne Konsole) zeigt das Ergebnis in einem Meldungsfenster.

Test "wie auf einem sauberen Rechner" (Build-Rechner): Ordner an einen anderen Ort kopieren und
mit minimalem `PATH` starten, damit nichts aus der pixi-Umgebung mitgeladen wird:

```bat
xcopy /e /i dist\SwSlicerPDM %TEMP%\swtest\SwSlicerPDM
cmd /c "set PATH=C:\Windows\System32;C:\Windows&& set CONDA_PREFIX=&& set PYTHONPATH=&& set QT_PLUGIN_PATH=&& %TEMP%\swtest\SwSlicerPDM\SwSlicerPDM-Konsole.exe --selftest"
```

## Typische Probleme

- **Virenscanner / SmartScreen:** Die `.exe` sind nicht signiert. SmartScreen zeigt beim ersten
  Start "Der Computer wurde durch Windows geschützt" -> "Weitere Informationen" -> "Trotzdem
  ausführen". Virenscanner melden PyInstaller-Programme manchmal fälschlich; dann den Ordner bei
  der IT freigeben lassen. Abhilfe auf Dauer: Code-Signatur-Zertifikat (`signtool`). UPX ist
  absichtlich aus (verstärkt Fehlalarme).
- **"VCRUNTIME140.dll / MSVCP140.dll fehlt":** sollte nicht vorkommen (im Paket). Falls doch:
  `_internal` unvollständig kopiert, oder ein Virenscanner hat Dateien entfernt -> neu entpacken.
  Notlösung: "Microsoft Visual C++ Redistributable 2015-2022 (x64)" installieren.
- **gen_py-Cache (pywin32):** `gencache.EnsureDispatch` erzeugt Python-Wrapper für die COM-
  Typbibliotheken (SolidWorks, PDM) in `%LOCALAPPDATA%\SwSlicerPDM\gen_py\3.11` (per Runtime-Hook
  festgelegt, damit es auch von einem schreibgeschützten Netzlaufwerk aus funktioniert). Bei
  seltsamen COM-Fehlern nach einem SolidWorks-/PDM-Update (z.B. `AttributeError` auf eine
  Methode, "Typbibliothek nicht registriert"): Programm schließen, diesen Ordner löschen, neu
  starten - er wird neu erzeugt.
- **Lange Pfade:** Die tiefsten Dateien liegen ca. 90 Zeichen unterhalb des Programmordners.
  Nicht in sehr tief verschachtelte Ordner entpacken (Windows-Grenze 260 Zeichen ohne
  "LongPathsEnabled"). Der Windows-Explorer-"Alle extrahieren" scheitert sonst mit
  "Pfad zu lang".
- **Nur 64 Bit:** Das Paket läuft nur auf 64-Bit-Windows 10/11 (SolidWorks ist ohnehin 64 Bit).
- **Netzlaufwerk:** Starten vom Netzlaufwerk funktioniert, der erste Start ist aber langsamer
  (viele DLLs werden übers Netz geladen). Lokale Kopie ist schneller.
- **Programm startet nicht / kein Fenster:** `SwSlicerPDM-Konsole.exe` starten - Fehlermeldungen
  erscheinen dann im Konsolenfenster. Danach `--selftest` laufen lassen und
  `%TEMP%\swslicer_selftest.log` mitschicken.

## Version erhöhen

Die Version steht **an einer Stelle**: `__version__` in `src/swslicer/__init__.py`
(zusätzlich `version` in `pyproject.toml` gleich halten). Daraus entstehen beim Bauen
(`packaging/version_info.py`) die Windows-Dateiversion beider `.exe` (Eigenschaften -> Details)
und der Zip-Name `SwSlicerPDM-<version>.zip`. Danach `pixi run build`.

## Aufbau des Pakets (für Entwickler)

| Datei | Zweck |
|---|---|
| `packaging/swslicer.spec` | PyInstaller-Spezifikation: ein Ordner, zwei EXE (Fenster + Konsole), Ausschlüsse |
| `packaging/launcher.py` | Einstieg: `--selftest` -> `swslicer.selftest.run()`, sonst `swslicer.ui.app.main()` (Exit 2, wenn die UI nicht ladbar ist) |
| `packaging/rthook_swslicer.py` | Runtime-Hook: gen_py-Cache nach `%LOCALAPPDATA%`, entfernt störende Umgebungsvariablen (`OCCT_ESSENTIALS_ROOT`, `QT_PLUGIN_PATH`) |
| `packaging/version_info.py` | liest `__version__`, erzeugt die Windows-Versionsressource |
| `packaging/make_zip.py` | `dist\SwSlicerPDM` -> `dist\SwSlicerPDM-<version>.zip` |
| `packaging/check_deps.py` | DLL-Abhängigkeitsprüfung des fertigen Ordners |
| `src/swslicer/selftest.py` | der Selbsttest |

Entscheidungen in der Spec:

- **Ein Ordner statt einer einzelnen exe:** startet schneller (kein Entpacken nach `%TEMP%` bei
  jedem Start), weniger Virenscanner-Ärger, funktioniert vom Netzlaufwerk.
- **Abhängigkeiten per Analyse statt "alles einsammeln":** PyInstaller folgt den echten Imports
  und den PE-Importtabellen der `.pyd`/`.dll`. So kommen genau die OpenCASCADE-`TK*.dll` (und
  tbb, freetype, ...) mit, die die benutzten OCC-Module (STEPControl, BRepMesh, StlAPI,
  BRepPrimAPI, ...) brauchen, statt des ganzen `Library\bin` der Umgebung (~1 GB).
- **numpy / Intel MKL:** pythonocc importiert numpy, und numpy macht beim Import einen
  BLAS-Test (`x.dot(x)`). numpy aus conda-forge hängt hier an Intel MKL (komplett ~600 MB: je
  CPU-Generation eine Kernel-DLL plus Thread-Schichten). Der Runtime-Hook setzt
  `MKL_THREADING_LAYER=SEQUENTIAL` und `MKL_CBWR=COMPATIBLE`; damit lädt MKL auf jeder x64-CPU
  genau `mkl_rt`, `mkl_core`, `mkl_sequential`, `mkl_def`, `mkl_vml_cmpt` (~165 MB), nur diese
  sind im Paket. Schnelle lineare Algebra braucht das Programm nicht. Kleiner ginge es mit
  OpenBLAS in der Umgebung (`pixi.toml`: `libblas = { version = "*", build = "*openblas" }`,
  ~40 MB statt ~165 MB); Spec und Hook funktionieren dann unverändert.
- **Nicht benutzte DLLs**, die PyInstallers conda-numpy-Hook aus dem ganzen Abhängigkeitsbaum
  einsammelt (tcl/tk, sqlite, ICU-Duplikate, tbb, OpenMP, libxml2), werden in der Spec
  entfernt (`_UNUSED_DLLS`); `check_deps.py` meldet, falls eine davon doch gebraucht wird.
- **Qt:** nur die importierten PySide6-Module; ungenutzte große Module (QtWebEngine, Qt3D,
  QtQuick/QML, Multimedia, Charts, ...) sind explizit ausgeschlossen, Qt-Übersetzungen nur
  Deutsch/Englisch. Benutzt die Oberfläche später eines der ausgeschlossenen Module, muss es aus
  `QT_EXCLUDES` in der Spec entfernt werden (sonst `ImportError` erst im gebauten Programm).
- **Eigenes Paket:** alle Untermodule von `swslicer` (auch nur in Funktionen importierte) und
  alle Nicht-Python-Dateien darin (Icons usw.) werden mitgenommen.
- Optionales Programmsymbol: `packaging/swslicer.ico` wird verwendet, wenn vorhanden.
