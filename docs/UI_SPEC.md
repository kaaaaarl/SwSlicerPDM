# UI-Spezifikation (aus der Skizze des Nutzers, 2026-12-13)

Sprache der Oberfläche: Deutsch. Englische Begriffe bleiben, wo das Deutsche
deutlich länger wäre oder fremd klingt (STEP, STL, Slicer, 3MF, PDM, Outlook).

## Layout (oben → unten)

```
Quelle  [Pfad .SLDASM/.SLDPRT (editierbar, zuletzt verwendet) ▾] [Durchsuchen…] [Teile lesen]
Konfiguration [▾ Konfigurationen der Baugruppe]  [Konfiguration hinzufügen…]
Typ: [Alle][BG][ME][MK][EE][EK][OE][OK][MN][Dummy][Ohne][Druck]        "7 von 18 markiert"
┌──┬──┬──────┬───────────┬─────────────┬───────────────┬───┬──────┬────────┬────────────┬──────────┬────┬──────┬──────────┐
│☰ │  │ Name │ Konfig.   │ Beschreibung│ Beschreibung 2│Typ│Anzahl│Material│ Ausgecheckt│ Zeichnung│Rev.│Status│ Bemerkung│
├──┼──┼──────┼ … (Baum)
Ausgabe [Exportordner] […]   ☑ STEP ☑ STL ☐ Gesamt-STEP
[Exportieren] [Im Slicer öffnen] [Outlook senden]  [Fortschritt]  [Abbrechen] [Ordner öffnen]
▸ Protokoll (einklappbar, Monospace)
```

Entfernt gegenüber der Heim-Version: Drucker-/Preset-Zeile, "Arranged 3MF", Auto-orient.

## Tabelle (Baum)

- QTreeView + Modell. Knoten: Ordner (aus dem SolidWorks-FeatureManager), Baugruppe (BG), Teil.
- Spalte 0: Checkbox (tristate für Ordner/Baugruppen: markiert/teilweise/leer, propagiert auf Kinder).
- Spalte 1: schmale Spalte mit dem Auf-/Zuklapp-Pfeil (Einrückung/Baumlinie), rechts neben der Checkbox.
- Danach: Name, Konfiguration, Beschreibung, Beschreibung 2, Typ, Anzahl, Material, Ausgecheckt,
  Zeichnung, Rev., Status, Bemerkung; zusätzlich (standardmäßig ausgeblendet): PDM-Nr., NAV-Nr., Pfad.
- Kopfzeilen-Ecke ☰ (über Spalte 0): Menü mit Checkboxen "welche Spalten sichtbar sind"; gespeichert.
- Klick auf Spaltenkopf sortiert (alphabetisch / numerisch, natürliche Sortierung), innerhalb jeder Ebene.
- Typ-Filter (Chips, exklusiv): "Alle" zeigt alles, Ordner standardmäßig ZUGEKLAPPT.
  BG/ME/…: zeigt Teile dieses Typs; Ordner/Baugruppen bleiben als Kontext sichtbar (rekursiver Filter)
  und sind standardmäßig AUFGEKLAPPT. "Dummy": Dummy-Teile. "Ohne": Name passt nicht zum Schema
  `<Typ>-<PDM 6-stellig>-<NAV 6-stellig>` und kein Typ auf der Datenkarte.
  "Druck": kein erkannter PDM-Typ und Material ist ein Druckmaterial (PLA, PETG, …) ODER leer.
- Typ-Quelle: Dateiname; wenn der nicht passt → Datenkarten-Feld "typ"; sonst "Ohne".
- Doppelklick (links) auf eine Zelle kopiert den Zellwert in die Zwischenablage (Statusmeldung).
- Zeilen mit Warnungen (PDM-Fehler, unterdrückt, ausgeschlossen) bekommen Tooltip + dezentes Icon/Farbe.

## Rechtsklick-Menü (auf einer Zeile)

- Öffnen ▸ In SolidWorks | Im Explorer anzeigen
- Ersetzen ▸ Durchsuchen… | — Ähnliche Teile — | <Liste ähnlicher Dateien (naming.similar_files)>
  Wirkt NUR auf die aktive Konfiguration der in SolidWorks geöffneten Baugruppe; fügt das neue Teil
  an derselben Position ein, überträgt die Verknüpfungen soweit möglich, unterdrückt das alte Teil
  in dieser Konfiguration; bei Fehlern/Warnungen Dialog (Ignorieren / In SolidWorks positionieren).
  Speichert NIE, checkt NIE aus.
- Kopieren ▸ Zeile | Spalte | Tabelle ▸ Alle | Nur markierte   (flache Tabelle, tab-getrennt, mit Kopfzeile)
- Tabelle exportieren…  → kleiner Dialog: ☐ Nur sichtbare Spalten, ☐ Nur markierte,
  Ordner [Pfad] [Öffnen…] → .xlsx (openpyxl), danach Ordner öffnen anbieten.
- PDM-Diagnose…  → Dialog mit allen Datenkarten-Variablen (Name, Konfiguration, Wert) der Datei +
  Hinweis, welche konfigurierten Feldnamen gefunden wurden; "Kopieren"-Knopf.

## Aktionen unten

- Exportieren: markierte Teile → STEP/STL-Kopien + manifest.csv in den Ausgabeordner (nie im Vault).
- Im Slicer öffnen: exportierte (bzw. vorher exportieren) STL/STEP im Slicer öffnen (neues Fenster).
- Outlook senden: markierte Teile ggf. exportieren, dann neue Outlook-Mail mit den STEP-Dateien als
  Anhang ANZEIGEN (Display), niemals selbst senden.
- Abbrechen, Ordner öffnen, Fortschrittsbalken, einklappbares Protokoll.

## Konfiguration

- Dropdown listet die Konfigurationen; Wechsel liest die Stückliste der gewählten Konfiguration,
  OHNE sie in SolidWorks zu aktivieren.
- "Konfiguration hinzufügen…": Name abfragen, in der in SolidWorks geöffneten Baugruppe anlegen
  (Kopie der aktiven), nicht speichern.

## Regeln

- PDM: nur lesen. SolidWorks: nur Kopie-Export, außer den zwei expliziten Bearbeitungsaktionen
  (Ersetzen, Konfiguration hinzufügen), die die geöffnete Baugruppe ändern, aber NIE speichern.
- Alles, was das Tool schreibt, liegt außerhalb des Vaults.
