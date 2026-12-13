# SOLIDWORKS PDM – Anbindung (nur lesend)

Code: `src/swslicer/core/pdm.py` (Tresor lesen), `src/swslicer/core/naming.py` (Dateinamen
`<Typ>-<PDM-Nummer>-<NAV-Nummer>`). Tests mit einem nachgebauten Tresor: `tests/test_pdm.py`,
`tests/test_naming.py`.

> **Wichtig:** Die Anbindung wurde **ohne echten PDM-Tresor** entwickelt und nur gegen eine
> Attrappe getestet. Die Variablennamen der Datenkarte sind **Vermutungen**. Rechne damit, dass
> beim ersten Start an der Arbeit Spalten leer bleiben – das wird über die `config.json`
> korrigiert, nicht im Code (siehe [Diagnose](#diagnose)).

## Überblick

Für jede Datei der Baugruppe liest das Tool aus dem Tresor:

| Spalte / Feld (`PdmFileInfo`) | Quelle (PDM-API) |
|---|---|
| `in_vault` | `IEdmVault5.GetFileFromPath(pfad)` liefert eine Datei |
| `checked_out_by` | `IEdmFile5.IsLocked` → `LockedByUser.Name` |
| `state` | `IEdmFile5.CurrentState.Name` (Workflow-Status) |
| `revision` | `IEdmFile5.CurrentRevision` |
| `version_latest` | `IEdmFile5.CurrentVersion` |
| `version_local` | `IEdmFile5.GetLocalVersionNo(ordner-id bzw. ordnerpfad)` |
| `vars[...]` | Datenkarte: `IEdmFile5.GetEnumeratorVariable()` → `IEdmEnumeratorVariable5.GetVar(name, konfiguration)` |
| `drawing` | Zeichnung `<gleicher Name>.SLDDRW` im selben Ordner (oder Variable, siehe unten) |
| `errors` | deutsche Hinweise für die Oberfläche (z. B. „Lokale Kopie veraltet/fehlt …“) |

### Garantie: es wird nichts geschrieben

Das Tool arbeitet **ausschließlich lesend**. Alle PDM-Methodenaufrufe laufen über eine einzige
Funktion (`_call` in `pdm.py`), die gesperrte Methoden ablehnt, **bevor** PDM erreicht wird
(`PermissionError`). Die Tests prüfen zusätzlich, dass keine gesperrte Methode aufgerufen wird
und dass der Quelltext sie nirgends direkt aufruft.

**Verwendete API-Aufrufe (vollständig):**

* `IEdmVault5`: `IsLoggedIn`, `LoginAuto(tresorname, 0)`, `RootFolderPath`,
  `GetFileFromPath(pfad)`, `GetFolderFromPath(pfad)`
* `IEdmVault8.GetVaultViews(False)` – nur um den Tresornamen aus dem Pfad zu erraten
* `IEdmVariableMgr5`: `GetFirstVariablePosition()`, `GetNextVariable(pos)` – Liste aller Variablen
* `IEdmFile5`: `IsLocked`, `LockedByUser`, `CurrentState`, `CurrentRevision`, `CurrentVersion`,
  `GetLocalVersionNo`, `GetEnumeratorVariable`, `GetConfigurations`
* `IEdmEnumeratorVariable5.GetVar(name, konfiguration)`
* `IEdmStrLst5`: `GetHeadPosition()`, `GetNext(pos)`; `IEdmPos5.IsNull`;
  `IEdmUser5.Name`, `IEdmState5.Name`, `IEdmFolder5.ID` / `LocalPath`
* Windows-Registry (nur lesen): `HKCU`/`HKLM\SOFTWARE\SolidWorks\Applications\PDMWorks Enterprise\Databases\<Tresor>` → `Location`

**Gesperrt (`FORBIDDEN_METHODS` in `pdm.py`, plus alles mit diesen Präfixen):**
`LockFile`, `UnlockFile(s)`, `UndoLockFile(s)`, `ChangeState*`, `SetVar*`, `Flush*`,
`GetFileCopy*`, `AddFile*`, `DeleteFile*`, `RenameFile*`, `MoveFile*`, `CopyFile*`,
`CreateUtility` (darüber entstehen alle Batch-Schnittstellen: BatchGet, BatchUpdate,
BatchUnlock, BatchChangeState …), `Batch*`, `Commit*`. `CloseFile` ist nur als
`CloseFile(False)` erlaubt (wird derzeit gar nicht benutzt). Eine Anmeldung mit Passwort
(`Login`) gibt es nicht.

## Voraussetzungen

1. **SOLIDWORKS PDM Client** (Professional) ist installiert – derselbe, mit dem im Explorer
   gearbeitet wird. Er registriert das COM-Objekt `ConisioLib.EdmVault`.
2. **Angemeldet**: Der Windows-Benutzer hat sich mindestens einmal im **Windows Explorer** an der
   Tresoransicht angemeldet (Tresorordner öffnen → PDM-Anmeldung). Das Tool meldet sich mit
   `LoginAuto` an, also mit der bestehenden PDM-/Windows-Sitzung. **Es fragt nie nach einem
   Passwort und speichert keines.**
3. **64-bit**: Python bzw. die gebaute `.exe` muss dieselbe Bitness haben wie der PDM-Client
   (normal: beide 64-bit). Sonst „Klasse nicht registriert“.
4. **Gleicher Windows-Benutzer**: Das Tool nicht „als Administrator“ oder als anderer Benutzer
   starten – die PDM-Sitzung und die lokale Tresoransicht gehören dem angemeldeten Benutzer.
5. Die Dateien liegen **in der lokalen Tresoransicht** (z. B. `C:\PDM\Konstruktion\...`) und
   wurden mit „Neueste Version holen“ in den lokalen Cache geholt. Das Tool holt selbst nie etwas.

## Konfiguration

Die Einstellungen stehen im Block `"pdm"` der `config.json`:

* `%APPDATA%\SwSlicerPDM\config.json` (Normalfall, wird beim ersten Start angelegt), oder
* `config.json` neben der `.exe` (portable Variante – hat Vorrang, wenn vorhanden), oder
* eine mit `--config <datei>` angegebene Datei.

Vollständiger Block mit den Standardwerten (`DEFAULT_PDM_SETTINGS`):

```json
"pdm": {
  "enabled": true,
  "vault_name": "",
  "progid": "ConisioLib.EdmVault",
  "binding": "auto",
  "fields": {
    "beschreibung":  ["Beschreibung", "Benennung", "Description"],
    "beschreibung2": ["Beschreibung 2", "Beschreibung2", "Benennung 2", "Description2"],
    "material":      ["Material", "Werkstoff"],
    "zeichnung":     ["Zeichnungsnummer", "Zeichnung", "DrawingNo"],
    "notes":         ["Bemerkung", "Notiz", "Kommentar", "Notes"],
    "typ":           ["Typ", "Teiletyp"],
    "pdm_nummer":    ["PDM-Nummer", "Nummer", "Number"],
    "nav_nummer":    ["NAV-Nummer", "NAV", "Artikelnummer"]
  },
  "config_fallback": true,
  "drawing_lookup": "sibling",
  "debug": false
}
```

| Schlüssel | Bedeutung |
|---|---|
| `enabled` | `false` schaltet PDM komplett ab (Spalten bleiben leer, keine Fehlermeldungen). |
| `vault_name` | Name des Tresors **wie in der PDM-Administration / im Explorer angezeigt**. Leer = automatisch: aus `IEdmVault8.GetVaultViews` bzw. der Registry wird die Tresoransicht gesucht, in deren Ordner die Datei liegt; gibt es nur eine Ansicht, wird sie genommen. Bei mehreren Tresoren oder wenn das Raten fehlschlägt: **hier eintragen**. |
| `progid` | COM-ProgID des PDM-Clients. Nur ändern, wenn der Support es sagt. |
| `binding` | Art der pywin32-Anbindung: `auto` (erst `gencache.EnsureDispatch`, dann `Dispatch`, dann `dynamic.Dispatch`), oder fest `gencache` / `dispatch` / `dynamic`. Zum Ausprobieren, wenn Werte trotz richtiger Namen leer bleiben. |
| `fields` | Spalte → Liste von **Kandidaten** für den PDM-Variablennamen. |
| `config_fallback` | siehe „Konfiguration vs. `@`“. |
| `drawing_lookup` | `sibling` (Standard): `<gleicher Dateiname>.SLDDRW` im selben Ordner – zuerst im Tresor (`GetFileFromPath`), dann auf der Festplatte. `variable`: Wert der Spalte `zeichnung` (z. B. `4711` → `4711.SLDDRW` im selben Ordner, sonst wird nur der Wert angezeigt). `off`: keine Suche. |
| `debug` | `true` schreibt fehlgeschlagene COM-Aufrufe ausführlich ins Log. |

### Kandidaten / erster Treffer

Beim ersten Zugriff liest das Tool **einmal** die Liste aller Variablen des Tresors
(`IEdmVariableMgr5`). Für jede Spalte wird der **erste Kandidat** genommen, der in dieser Liste
vorkommt – **Groß-/Kleinschreibung egal**. Findet sich keiner, bleibt die Spalte leer und im Log
steht **einmal**:

```
PDM-Variable 'NAV-Nummer' / 'NAV' / 'Artikelnummer' nicht gefunden (Spalte 'nav_nummer') – verfügbare Variablen: Artikel, Beschreibung, ...
```

Ist die Variablenliste nicht lesbar (Meldung „Variablenliste des Tresors nicht lesbar“), werden
die Kandidaten ungeprüft der Reihe nach probiert, der erste mit Wert gewinnt; dann muss die
Schreibweise exakt stimmen.

**Beispiel – Feldnamen anpassen:** Die Diagnose zeigt, dass die Benennung in der Datenkarte
`Bezeichnung` heißt und die ERP-Nummer `Artikel-Nr.`. Dann in der `config.json`:

```json
"pdm": {
  "vault_name": "Konstruktion",
  "fields": {
    "beschreibung": ["Bezeichnung"],
    "nav_nummer":   ["Artikel-Nr."],
    "notes":        []
  }
}
```

Nur die genannten Spalten werden ersetzt, alle anderen behalten ihre Standardkandidaten.
`[]` schaltet eine Spalte ab. Ein einzelner String statt einer Liste ist erlaubt. Zusätzliche
Spalten (z. B. `"oberflaeche": ["Oberfläche"]`) werden ebenfalls gelesen und stehen in
`PdmFileInfo.vars` zur Verfügung. Änderungen wirken nach einem Neustart bzw. „Neu laden“.

### Konfiguration vs. `@`

PDM speichert Datenkartenwerte je **Konfiguration** (Teile/Baugruppen) oder auf Dateiebene,
die in der API `@` heißt (typisch für Zeichnungen und Variablen, die in der Datenkarte nicht
konfigurationsspezifisch sind).

* Das Tool fragt zuerst die Konfiguration ab, die in der Baugruppe verwendet wird
  (`GetVar(name, "Standard")`).
* `config_fallback: true` (Standard): ist dort kein Wert, wird `@` probiert.
* Ist keine Konfiguration bekannt, wird zuerst `@` gelesen und – mit `config_fallback` – danach
  jede Konfiguration der Datei (`GetConfigurations`), der erste Wert gewinnt.
* `config_fallback: false`: nur genau die angefragte Konfiguration (bzw. `@`).
* Enthält ein übergebener Konfigurationsname ein `@` (z. B. `Standard@ME-223456-789012`), wird
  nur der Teil vor dem `@` verwendet (einmal im Log vermerkt). Ein einzelnes `@` bedeutet immer
  „Dateiebene“.

Werte werden als Text angezeigt: Zahlen ohne `.0`, Datum als `TT.MM.JJJJ`, Ja/Nein für
Kontrollkästchen (falls PDM sie als Wahrheitswert liefert; meist kommen `1`/`0`).

## Diagnose

**„PDM-Diagnose“** (Schaltfläche / Menü, Datei in der Tabelle auswählen) ruft
`PdmReader.dump_variables(pfad)` auf und zeigt **alle** Variablen des Tresors, die auf dieser
Datei einen Wert haben – für `@` und jede Konfiguration – als Tabelle *Variable |
Konfiguration | Wert*.

So korrigierst du Feldnamen:

1. Eine Datei wählen, deren Datenkarte im Explorer sicher ausgefüllt ist.
2. „PDM-Diagnose“ ausführen und den Wert suchen, der in der leeren Spalte stehen soll
   (z. B. den Werkstoff).
3. Den Variablennamen links daneben **genau so** in `fields` der `config.json` eintragen
   (an erster Stelle der Liste).
4. Steht der Wert nur in Konfigurationen, nicht bei `@` (oder umgekehrt): `config_fallback`
   auf `true` lassen.
5. Tool neu starten / neu laden.

Ist die Diagnose leer, obwohl die Datenkarte Werte hat: Log lesen (siehe Fehlerbehebung –
Anmeldung, Rechte, „Variablenliste nicht lesbar“, `binding`).

**Log:** Alle PDM-Meldungen beginnen mit `PDM` (Verbindung, Tresorname, nicht gefundene
Variablen mit Liste der verfügbaren, gesperrte Aufrufe). Warnungen kommen je Ursache nur
**einmal**, nicht pro Datei. Mit `"debug": true` stehen zusätzlich die einzelnen fehlgeschlagenen
COM-Aufrufe mit HRESULT im Log – beim Melden eines Problems bitte mitschicken.

## Fehlerbehebung

| Symptom | Ursache | Lösung |
|---|---|---|
| Eine oder mehrere Spalten (Beschreibung, Material …) sind überall leer; im Log „PDM-Variable '…' nicht gefunden – verfügbare Variablen: …“ | Die Variablennamen in `fields` sind (wie erwartet) nur geraten. | Richtigen Namen aus der Liste im Log oder aus der PDM-Diagnose in `fields` eintragen (siehe Beispiel). |
| Spalten leer, Log „Variablenliste des Tresors nicht lesbar“ | `IEdmVariableMgr5` über pywin32 nicht erreichbar (z. B. `dynamic`-Binding ohne Typinformation). | `"binding": "gencache"` versuchen; sonst Namen **exakt** (Groß-/Kleinschreibung) aus der Datenkarte übernehmen. |
| „nicht angemeldet – … im Windows Explorer …“ / `LoginAuto` schlägt fehl | Keine aktive PDM-Sitzung für diesen Windows-Benutzer, oder falscher Tresorname. | Explorer öffnen, Tresorordner anklicken, anmelden; Tool neu verbinden. `vault_name` prüfen. |
| „Tresorname unbekannt – bitte pdm.vault_name … setzen. Gefundene Tresoransichten: …“ | Mehrere Tresoransichten auf dem PC oder keine automatisch gefunden. | `vault_name` auf den Namen aus der Liste setzen (Schreibweise wie in der PDM-Administration). |
| Datei mit falschem Tresor / „Nicht im PDM-Tresor (Datei liegt außerhalb von …)“, obwohl in einem Tresor | Mehrere Tresore; das Tool liest pro Sitzung **einen** Tresor. | `vault_name` auf den Tresor der Baugruppe setzen. |
| „Nicht im PDM-Tresor (Datei liegt außerhalb von …)“ | Die Datei liegt nicht in der lokalen Tresoransicht (z. B. Desktop, Netzlaufwerk, Kopie). | Baugruppe aus der Tresoransicht öffnen. Für Dateien außerhalb sind keine PDM-Daten möglich (normal z. B. bei Fremddateien). |
| „Nicht im PDM-Tresor gefunden (nicht eingecheckt, lokal angelegt oder keine Leserechte)“ | Datei liegt im Tresorordner, ist aber noch nie eingecheckt worden – oder der Benutzer darf sie nicht sehen. | Im Explorer prüfen (graues Symbol = nur lokal). Einchecken bzw. Rechte beim PDM-Admin anfragen. Das Tool checkt **nie** selbst ein. |
| „Lokale Kopie veraltet/fehlt – in PDM 'Neueste Version holen'“ | Lokaler Cache älter als die neueste Version oder gar nicht geholt. | Im Explorer Rechtsklick → **Neueste Version holen**, dann neu laden. Das Tool holt nie selbst. |
| „PDM-Client nicht gefunden: 'Klasse nicht registriert' (0x80040154)“ | PDM-Client nicht installiert **oder** Bitness passt nicht. | PDM-Client installieren; 64-bit-Python/64-bit-Build verwenden (Bitness steht in der Meldung). |
| „ProgID 'ConisioLib.EdmVault' unbekannt (0x800401F3)“ | PDM-Client fehlt oder `progid` falsch. | PDM-Client installieren; `progid` auf Standard zurücksetzen. |
| Tool läuft als 32-bit (oder PDM-Client ist 32-bit) | 32/64-bit-Mismatch: COM-Server wird nicht gefunden. | Gleiche Bitness verwenden; die ausgelieferte `.exe` ist 64-bit. |
| Datei „nicht gefunden“ oder Datenkarte leer nur bei bestimmten Ordnern | Benutzer hat keine Leserechte auf den Ordner/Status. PDM liefert dann keine Datei bzw. keine Werte. | Rechte beim PDM-Admin prüfen lassen; im Explorer mit demselben Benutzer gegenprüfen. |
| Sehr langsam, Zeitüberschreitungen, „PDM-Fehler: 0x…“ bei allen Dateien | Archivserver/Datenbankserver nicht erreichbar (VPN getrennt, Offline-Modus). | Netzwerk/VPN prüfen; im Explorer testen, ob die Datenkarte lädt. Danach Tool neu verbinden. |
| Spalte bei Teilen gefüllt, bei Baugruppen leer (oder umgekehrt) | `.sldprt`- und `.sldasm`-Datenkarten verwenden unterschiedliche Variablen. | Beide Namen als Kandidaten eintragen, z. B. `"beschreibung": ["Benennung", "Benennung BG"]` – der erste vorhandene wird genommen; ist die Variable einer Kartenart leer, bleibt die Spalte dort leer → dann die Diagnose für beide Dateiarten vergleichen. |
| Werte fehlen nur bei manchen Konfigurationen | Wert ist nur bei `@` oder nur bei einer anderen Konfiguration gepflegt. | `config_fallback: true` lassen; in der Diagnose sehen, wo der Wert steht. |
| Konfigurationsname mit `@` im Log | Konfigurationsname kam als `Name@Datei`. | Wird automatisch auf `Name` gekürzt; nur informativ. |
| Erstes Laden dauert lange | Beim ersten Zugriff: COM-Objekt erzeugen, `gencache` erzeugt einmalig Python-Wrapper, Anmeldung, Variablenliste lesen. | Normal. Danach werden Tresor, Variablenliste und Dateiobjekte pro Sitzung zwischengespeichert. Dauert es jedes Mal lange: `"binding": "dispatch"` testen. |
| Exportordner wird abgelehnt („inside the protected folder …“) | Exportziel liegt im Tresor (`RootFolderPath`). Das Tool schreibt **nie** in den Tresor. | Exportordner außerhalb wählen (Standard: `Dokumente\SwSlicerPDM\Export`). |
| Werte leer trotz richtigen Namens, `debug` zeigt Fehler bei `GetVar` | Rückgabe des Out-Parameters von pywin32 anders als erwartet. | `binding` umstellen (`gencache` ↔ `dynamic`), Log mit `debug: true` melden. |

## Was das Tool nie tut

* Dateien **aus- oder einchecken**, Auschecken rückgängig machen
* **Status ändern** (Workflow-Übergänge)
* **Datenkarten schreiben** (`SetVar`, `Flush`)
* Dateien **holen** („Neueste Version holen“, `GetFileCopy`), hinzufügen, löschen, umbenennen,
  verschieben, kopieren – weder im Tresor noch im lokalen Cache
* Batch-Operationen starten
* Nach einem **Passwort** fragen oder eines speichern
* Exporte in den Tresorordner schreiben

## Hinweise für Entwickler / unsichere Stellen

Diese Punkte konnten ohne echten Tresor nicht geprüft werden; Anpassungen bitte in `pdm.py`:

* `GetFileFromPath` hat einen Out-Parameter (Elternordner). Mit `gencache` kommt meist ein
  Tupel `(datei, ordner)`, mit `dynamic` evtl. nur die Datei. Beides wird behandelt; fehlt der
  Ordner, wird `GetFolderFromPath` benutzt.
* `GetVar(name, konfig)` liefert den Wert über einen Out-Parameter; erwartet wird
  `(True/False, wert)` (gencache) oder nur der Wert. Kommt nur ein `bool`, wird mit einem
  By-Ref-`VARIANT` erneut gefragt.
* `IEdmVariableMgr5` und `IEdmVault8` sind über das Vault-Objekt nur per Typinformation
  erreichbar; das Tool probiert den direkten Aufruf und `win32com.client.CastTo`.
* `GetVaultViews` liefert `EdmViewInfo`-Strukturen (`mbsVaultName`, `mbsPath`); ob pywin32 sie
  lesbar macht, ist unklar – deshalb gibt es den Registry-Fallback und `vault_name`.
* `GetLocalVersionNo` liefert bei fehlender lokaler Kopie vermutlich `-1` oder `0`; beides wird
  als „fehlt“ gewertet.
* COM-Objekte gehören zu ihrem Thread. Ein `PdmReader` pro Worker-Thread; er ruft
  `pythoncom.CoInitialize()` selbst auf und verbindet sich neu, wenn er aus einem anderen
  Thread benutzt wird.
