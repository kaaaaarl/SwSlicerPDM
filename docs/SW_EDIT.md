# Bearbeiten in SolidWorks (`core/sw_edit.py`)

Das Tool ist sonst nur lesend (Export schreibt Kopien). Der Nutzer hat **zwei Bearbeitungs-Aktionen**
freigegeben, die die in SolidWorks **geöffnete** Baugruppe ändern – plus zwei Hilfsaktionen, die
nichts am Modell ändern:

| Funktion | ändert das Modell? |
|---|---|
| `add_configuration(sw, asm_path, name)` | ja – neue Konfiguration |
| `replace_component(sw, asm_path, namen, neue_datei, neue_konfig="")` | ja – nur aktive Konfiguration |
| `open_in_solidworks(sw, pfad, konfig="")` | nein (öffnet / aktiviert) |
| `show_component(sw, asm_path, komponente)` | nein (Auswahl + Zoom) |

Fehler, die **vor** einer Änderung erkannt werden, kommen als `EditError` (deutsche Meldung für den
Nutzer). Probleme **während** des Ersetzens stehen in `ReplaceResult.problems` (eine Zeile je Problem,
`ok=False`).

## Garantien

- **Nie speichern**: kein `Save*`/`SaveAs*`. Der Nutzer prüft das Ergebnis und speichert selbst
  (oder verwirft es mit „Schließen ohne Speichern“).
- **Nie aus-/einchecken**, keine PDM-Aufrufe. Ist die Baugruppe schreibgeschützt geöffnet
  (`IsOpenedReadOnly`), bricht das Tool mit der Bitte ab, sie in PDM auszuchecken und schreibbar zu öffnen.
- **Nie Dokumente schließen** (`CloseDoc`, `QuitDoc`, `CloseAllDocuments`), **nie Komponenten löschen**,
  **nie `ReplaceComponents*`** (ersetzt in allen Konfigurationen).
- **Kein Neuaufbau**: weder `EditRebuild3` noch `ForceRebuild3` (die Verknüpfungen werden von
  `AddMate5` direkt gelöst).
- **Nur die geöffnete Baugruppe**: sie muss in SolidWorks sichtbar geöffnet sein. Ein Dokument, das der
  Export unsichtbar und schreibgeschützt im Hintergrund geöffnet hat, zählt nicht. Sonst:
  „Die Baugruppe ist in SolidWorks nicht geöffnet. Bitte zuerst öffnen (Rechtsklick → Öffnen → In SolidWorks).“
- **Ersetzen wirkt nur in der aktiven Konfiguration** (siehe unten), und es wird **nur geprüft
  und gemeldet, nie stillschweigend** etwas in anderen Konfigurationen verändert.

## Konfiguration hinzufügen

1. Name prüfen: nicht leer, kein `@`, noch nicht vorhanden (Groß-/Kleinschreibung egal).
2. `ConfigurationManager.AddConfiguration2(Name, Kommentar, "", 0, "", Beschreibung, Rebuild=False)`
   (Fallbacks: `AddConfiguration`, `ModelDoc2.AddConfiguration3`). Kommentar:
   „Kopie von '<aktive>' (SwSlicerPDM)“, Beschreibung = die der aktiven Konfiguration.
3. SolidWorks legt die neue Konfiguration **als Kopie des aktuellen Zustands** an (unterdrückte
   Komponenten, referenzierte Konfigurationen der Teile, Verknüpfungszustände) und **aktiviert sie**.
   Das ist für diesen Ablauf gewollt: danach wirkt „Ersetzen“ in der neuen Konfiguration.
   Falls SolidWorks sie doch nicht aktiviert, ruft das Tool `ShowConfiguration2(Name)` auf.
4. Zusätzlich übernommen (soweit die API es erlaubt, Fehler nur im Protokoll):
   `SuppressNewFeatures`, `SuppressNewComponentModels`, `HideNewComponentModels`,
   `ChildComponentDisplayInBOM`, `BOMPartNoSource`.
5. Nicht gespeichert.

## Komponente ersetzen („Details ändern, Geometrie bleibt“)

Ziel (Skizze des Nutzers): das Teil **nicht** komplett ersetzen, sondern das neue Teil einfügen, an
dieselbe Stelle setzen und dieselben Verknüpfungen wie beim alten Teil anlegen. Klappt eine
Verknüpfung nicht, wird der Nutzer gefragt, das Teil selbst zu positionieren oder das Problem zu
ignorieren. **Nur die aktuelle Konfiguration ist betroffen.**

**Vorprüfung** (bei Fehler `EditError`, nichts geändert):
- neue Datei existiert und ist ein Teil (`.SLDPRT`);
- Baugruppe sichtbar und schreibbar geöffnet, Dokumenttyp Baugruppe;
- jede Komponente liegt **direkt in der geöffneten Baugruppe** (Name ohne „/“). Komponenten in
  Unterbaugruppen werden abgelehnt: „… liegt in der Unterbaugruppe 'sub-1' … bitte 'sub-1' öffnen und
  dort ersetzen“;
- die alte Komponente ist ein Teil, nicht unterdrückt, keine Hüllkomponente, keine Muster-Instanz und
  nicht schon die neue Datei/Konfiguration.

**Ablauf** (für alle gewählten Komponenten gemeinsam):
1. Aktive Konfiguration und alle anderen Konfigurationen lesen; den Unterdrückungszustand der alten
   Komponenten in den anderen Konfigurationen merken (`GetConfigurationByName(..).GetRootComponent3`,
   ohne Aktivierung).
2. Verknüpfungen lesen: Verknüpfungsordner (`MateGroup`) inkl. Unterordnern; nur die in der aktiven
   Konfiguration **nicht unterdrückten** Verknüpfungen, die eine der alten Komponenten berühren
   (`mates_total`).
3. Je alte Komponente: leichtgewichtig → auflösen; `Transform2` lesen; neues Teil mit
   `AddComponent5(Pfad, CurrentSelectedConfig, "", False, Konfig, x, y, z)` einfügen (Fallback
   `AddComponent4`; falls SolidWorks die Datei erst geladen haben will: unsichtbar mit `OpenDoc6`
   öffnen – schreibbar, bleibt als Komponente geladen, wird nie geschlossen) und `Transform2` = alte
   Transformation setzen (Lage wird geprüft).
4. Neue Komponente **in allen anderen Konfigurationen unterdrücken** (als letzter Schritt, nach den
   Verknüpfungen): jede andere Konfiguration kurz anzeigen (`ShowConfiguration2`), die neue
   Komponente dort mit `SetSuppression2(0)` unterdrücken, mit `GetSuppression2` prüfen, danach die
   ursprüngliche Konfiguration wieder anzeigen. (`CompConfigProperties5` meldete in SolidWorks 2026
   Erfolg, änderte aber nichts – deshalb dieser Weg.) Schlägt es fehl → Problemzeile.
   Die neuen Verknüpfungen hängen an der neuen Komponente und sind deshalb dort automatisch
   unterdrückt.
5. Verknüpfungen übertragen (Typen Deckungsgleich, Konzentrisch, Senkrecht, Parallel,
   Tangential, Abstand, Winkel mit zwei Elementen; Symmetrisch mit drei Elementen – Element 0 ist die
   Symmetrieebene und wird mit Markierung 2 gewählt, die zwei symmetrischen Elemente mit Markierung 1). Die Seite der alten Komponente wird auf das neue
   Teil abgebildet, die Gegenseite bleibt dasselbe Element:
   - **Referenzgeometrie** (Ebenen, Achsen, Punkte) **über den Namen** (`Component2.FeatureByName`),
     z. B. „Ebene vorne“;
   - **Flächen, Kanten, Ecken über die Geometrie**: gleicher Flächentyp (Ebene / Zylinder / Kegel /
     Kugel; Kante Gerade / Kreis; Ecke), Ebene: gleiche Normale (Flächenrichtung berücksichtigt) und
     deckungsgleich; Zylinder: Achse parallel und deckungsgleich, Radius gleich – **bei Konzentrisch
     zählt nur die Achse** (ein geänderter Bohrungsdurchmesser ist also kein Problem).
     Toleranz 0,1 mm / 0,5°. Verglichen wird im Teile-Koordinatensystem beider Komponenten; weil das
     neue Teil mit derselben Transformation sitzt, ist das gleichbedeutend mit dem Vergleich im
     Baugruppenraum.
   - Mehrere gleichwertige Kandidaten (z. B. zwei in einer Ebene liegende Flächen) ergeben dieselbe
     Verknüpfung → der mit der ähnlichsten Fläche wird genommen. Zwei **verschiedene** Kandidaten, die
     etwa gleich gut passen → „nicht eindeutig“.
   - Auswahl mit `Select4` (Flächen/Kanten) bzw. `Select2` (Features), Markierung 1, dann
     `AddMate5(Typ, Ausrichtung, Flipped, Abstand, …, Winkel, …)` mit Typ, Ausrichtung, Umkehrung und
     Wert (Abstand/Winkel aus der Bemaßung der alten Verknüpfung) der alten Verknüpfung (Fallback
     `AddMate3`).
   - Werden zwei alte Komponenten ersetzt, die miteinander verknüpft sind, entsteht die Verknüpfung
     zwischen den beiden neuen.
6. War die alte Komponente fixiert, wird die neue fixiert (`FixComponent`).
7. Alte Komponente **nur in der aktiven Konfiguration unterdrücken** (`Component2.SetSuppression2(0)`
   wirkt auf die aktive Konfiguration). Danach wird geprüft, dass sich ihr Zustand in den anderen
   Konfigurationen nicht geändert hat. Die alte Komponente wird **nie gelöscht** – so bleibt sie in den
   anderen Konfigurationen erhalten.
8. Ergebnis: `inserted`, `mates_total`, `mates_transferred`, `problems`. Nichts gespeichert.

**Wenn etwas nicht klappt** (`ok=False`): Das neue Teil bleibt an der Stelle des alten (frei
beweglich, **nicht** fixiert – ein Fixieren würde mit den übertragenen Verknüpfungen zu
Überbestimmung führen), die alte Komponente ist in der aktiven Konfiguration trotzdem unterdrückt.
SolidWorks wird in den Vordergrund geholt und die neuen Komponenten sind ausgewählt. Beispiele:

- „Verknüpfung 'Konzentrisch3' (Konzentrisch): passende Fläche am neuen Teil nicht gefunden.“
- „Verknüpfung 'Deckungsgleich1' (Deckungsgleich): passende Fläche am neuen Teil nicht eindeutig (mehrere Kandidaten).“
- „Verknüpfung 'Deckungsgleich2': Referenz 'Ebene vorne' fehlt am neuen Teil.“
- „Verknüpfung 'Sperren1' (Typ 16): dieser Typ wird nicht übertragen - bitte von Hand setzen.“
- „Verknüpfung 'Abstand1' (Abstand): Verknüpfung erzeugt, aber mit Fehler (Baugruppe überbestimmt) - bitte prüfen.“

**Was der Nutzer im Dialog tun kann:**
- **In SolidWorks positionieren**: SolidWorks ist vorne, das neue Teil ausgewählt; fehlende
  Verknüpfungen von Hand setzen (die Gegenstücke stehen in der Meldung), danach selbst speichern.
- **Ignorieren**: das Teil bleibt frei an der alten Stelle (für Zeichnung/Stückliste oft genug).
- **Verwerfen**: in SolidWorks „Schließen ohne Speichern“ bzw. Rückgängig – das Tool speichert nie.

Bricht das Ersetzen unerwartet ab (COM-Fehler), steht in `problems` „Abbruch: …“ und der Stand:
„eingefügt: …; unterdrückt (aktive Konfiguration): … Nichts gespeichert.“

## Öffnen in SolidWorks / Komponente zeigen

- `open_in_solidworks`: bereits geöffnet → `ActivateDoc3` (ohne Neuaufbau); sonst
  `OpenDoc6(Pfad, Typ, swOpenDocOptions_Silent, Konfig, …)` – **normal, schreibbar, sichtbar** – und
  aktivieren. Eine bereits geöffnete Datei behält ihre Konfiguration. Ist die Datei gerade vom Export
  unsichtbar geöffnet, kommt die Bitte, nach dem Export erneut zu versuchen. SolidWorks wird sichtbar
  gemacht (`Visible`, minimiert → maximiert über `FrameState`, Fenster per `SetForegroundWindow` nach
  vorn – Windows kann das verweigern, dann blinkt nur die Taskleiste).
- `show_component`: SolidWorks nach vorn, Baugruppe aktivieren, Auswahl löschen,
  `SelectByID2("<Komponente>@<Baugruppe>", "COMPONENT", …)` (verschachtelt:
  `"sub-1@Baugruppe/teil-1@sub"`), `ViewZoomToSelection`.

## Bekannte Grenzen

- **Geänderte Geometrie an Verknüpfungsflächen**: wurde genau die verknüpfte Fläche verändert
  (verschoben > 0,1 mm, gedreht, anderer Flächentyp), wird sie nicht gefunden → Problemzeile.
  Bei Konzentrisch darf sich der Radius ändern, bei Tangential/Deckungsgleich nicht.
- **Nur Komponenten direkt in der geöffneten Baugruppe**; tiefere werden abgelehnt (Unterbaugruppe
  öffnen und dort ersetzen). Nur Teile, keine Baugruppen als alte oder neue Komponente.
- **Muster- und Spiegelkomponenten**: Muster-Instanzen werden abgelehnt; Spiegelkomponenten
  und Muster, die die alte Komponente als Quelle haben, werden nicht umgestellt.
- **Flexible Unterbaugruppen**: Verknüpfungen zu Teilen in flexiblen Unterbaugruppen werden wie
  andere übertragen, die Lösung kann aber abweichen – bitte prüfen.
- **Hüllkomponenten (Envelope)** werden nicht ersetzt.
- **Verknüpfungstypen**: die sieben Standardtypen und Symmetrisch; Grenzwert-, Breite-,
  Getriebe-, Sperr- und mechanische Verknüpfungen → Problemzeile „von Hand setzen“.
  Verknüpfungen auf den Ursprung / Skizzenpunkte werden nicht abgebildet.
- **Verknüpfungen in Unterbaugruppen**, die die Komponente referenzieren, werden nicht gelesen
  (nur der Verknüpfungsordner der geöffneten Baugruppe; Abweichung zu `GetMates` steht im Protokoll).
- **Reihenfolge im FeatureManager**: das neue Teil steht am Ende des Baums, nicht im Ordner des
  alten.
- **Abgeleitete Konfigurationen** werden wie normale behandelt (neues Teil dort unterdrückt).
- Die neue Komponente nutzt die Konfiguration `neue_konfig` (leer = aktive Konfiguration der Datei).

## Verwendete API-Aufrufe

Sicher bzw. bereits im Export erprobt: `GetOpenDocumentByName`, `GetDocuments`, `OpenDoc6`,
`DocumentVisible`, `GetActiveConfiguration`, `GetConfigurationNames`, `GetConfigurationByName`,
`GetRootComponent3`, `GetChildren`, `IsSuppressed`, `GetSuppression2`, `GetPathName`, `Name2`,
`ReferencedConfiguration`, `FirstFeature`/`GetNextFeature`, `GetTypeName2`, `GetSpecificFeature2`,
`GetBodies3`, `ClearSelection2`, `Extension.SelectByID2`, `ViewZoomToSelection`.

**An der Arbeit prüfen** (aus der API-Doku/Erinnerung, mit dem echten SolidWorks noch nicht getestet):

| Aufruf / Wert | Annahme |
|---|---|
| `ActivateDoc3(Name, False, 1, Fehler)` | Name = voller Pfad (Fallback Titel); 1 = `swDontRebuildActiveDoc` |
| `IsOpenedReadOnly()` | Methode von `ModelDoc2` |
| `ISldWorks.FrameState` | `swWindowMinimized = 1`, `swWindowMaximized = 2` |
| `Frame().GetHWndx64()` / `GetHWnd()` | Fensterhandle für `SetForegroundWindow` |
| `ConfigurationManager.AddConfiguration2(…, Rebuild)` | 7 Parameter (ab SW 2018); neue Konfiguration wird aktiv |
| `AddComponent5(Pfad, 0, "", False, Konfig, x, y, z)` | `ExistingConfigName` = zu verwendende Teilekonfiguration; Datei muss evtl. vorher geladen sein |
| `Component2.Transform2` setzen | verschiebt die freie Komponente (Fallback `SetTransformAndSolve2`) |
| `ShowConfiguration2(Name)` + `SetSuppression2(0)` | neue Komponente in den anderen Konfigurationen unterdrücken (**geprüft**, SW 2026) |
| `Component2.SetSuppression2(0)` | wirkt nur auf die aktive Konfiguration (**geprüft**, SW 2026) |
| `IConfiguration.GetRootComponent3(True)` + `GetSuppression2` | Zustand in einer *nicht aktiven* Konfiguration lesen (**geprüft**, SW 2026) |
| `FixComponent()` | fixiert die Auswahl (Konfigurationsumfang unklar; neue Komponente ist in den anderen Konfigurationen ohnehin unterdrückt) |
| `Mate2.Type / Alignment / Flipped / MateEntity(i) / GetMateEntityCount()` | `MateEntity2.ReferenceComponent` / `.Reference` liefern Komponente und Fläche/Kante/Feature |
| `Feature.IsSuppressed()` | Zustand der Verknüpfung in der aktiven Konfiguration |
| `GetFirstDisplayDimension().GetDimension2(0).SystemValue` | Abstand (m) / Winkel (rad) der Verknüpfung (Fallback `Mate2.DisplayDimension2(0)`) |
| `Mate2.MinimumVariation / MaximumVariation` | ≠ 0 ⇒ Grenzwert-Verknüpfung |
| `Surface.PlaneParams` | [Normale(3), Punkt(3)]; `CylinderParams` [Punkt(3), Achse(3), Radius]; `ConeParams` [Punkt, Achse, Radius, halber Winkel]; `SphereParams` [Mitte, Radius]; `Curve.LineParams` [Punkt, Richtung]; `CircleParams` [Mitte, Achse, Radius] – da alte und neue Seite gleich gelesen werden, stört eine vertauschte Reihenfolge den Vergleich kaum |
| Flächengeometrie von Komponenten-Flächen | im Teile-Koordinatensystem (gilt für beide Seiten gleich) |
| `Entity.Select4(Append, SelectData)`, `Feature.Select2(Append, Mark)`, Markierung 1 | Auswahl für `AddMate5` |
| `AddMate5(Typ, Ausr., Flip, d, d, d, 1, 1, w, w, w, False, False, 0, Fehler)` | Grenzen = Wert; Fehler: `swAddMateError_NoError = 1`, 5 = überbestimmt |
| `swMateType_e` | 0 Deckungsgleich, 1 Konzentrisch, 2 Senkrecht, 3 Parallel, 4 Tangential, 5 Abstand, 6 Winkel (16 = Sperren) |
| `swMateAlign_e` | 0 ausgerichtet, 1 entgegengesetzt, 2 nächstgelegen |
| `swInConfigurationOpts_e` | 1 diese, 2 alle, 3 angegebene Konfigurationen |
| `swComponentSuppressionState_e` | 0 unterdrückt, 1 leichtgewichtig, 2 aufgelöst, 4 vollst. leichtgewichtig |
| `IsPatternInstance()`, `IsEnvelope()`, `IsFixed()`, `FeatureByName()`, `GetMates()` | Methoden von `Component2` |
| `OpenDoc6`-Fehlerbits | 1 allgemein, 2 nicht gefunden, 1024 Dateityp, 8192 neuere Version, 65536 gleicher Name offen |
| Auswahlname verschachtelt | `"sub-1@Baugruppe/teil-1@sub"` |


## Praxistest (14.12.2026, SolidWorks 2026 / 34.4.1)

Getestet an einer **ungespeicherten Kopie** von `Rev_actuator.SLDASM` (in einem Scratch-Ordner),
`planet-1` ersetzt durch eine Kopie `planet_v2.SLDPRT`:

- *Konfiguration hinzufügen*: `AddConfiguration2` legt „Test-Konfig“ an und aktiviert sie. ✔
- *Ersetzen*: neues Teil an gleicher Lage eingefügt, **2/2 Verknüpfungen übertragen**
  (Konzentrisch über Geometrie, Symmetrisch mit Symmetrieebene der Layout-Skizze). ✔
- Konfigurationsumfang: `planet-1` nur in „Test-Konfig“ unterdrückt, `planet_v2-1` nur in
  „Standard“ unterdrückt – durch Umschalten der Konfigurationen direkt nachgelesen. ✔
- Danach Kopie ohne Speichern geschlossen: alle Originaldateien (Zeitstempel/Größe), die geöffneten
  Dokumente, deren Änderungsmarkierungen und das aktive Dokument unverändert. ✔
- `SetForegroundWindow` wird von Windows verweigert, wenn das Tool nicht selbst im Vordergrund ist
  (nur Protokollzeile, keine Auswirkung).

Bei Baugruppen mit vielen Konfigurationen dauert Schritt 4 länger (jede Konfiguration wird einmal
angezeigt).
