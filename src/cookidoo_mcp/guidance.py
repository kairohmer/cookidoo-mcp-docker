"""German end-user guidance for authoring Thermomix TM7 recipes.

RECIPE_GUIDE is the full markdown authoring guide, delivered as MCP prompt
and resource. SERVER_INSTRUCTIONS is a compact summary delivered to every
client on connect via the FastMCP instructions field.
"""

RECIPE_GUIDE = """\
# Anleitung: Thermomix-Rezepte fuer den TM7 erstellen

Diese Anleitung beschreibt, wie du mit dem Tool `upload_recipe` ein
Custom-Rezept nach Cookidoo hochlaedst. Halte dich genau an diese Regeln,
damit das Rezept auf dem Thermomix wie ein offizielles Rezept aussieht.

## 1. Strukturierte Schritt-Felder

Jeder Schritt ist ein Objekt mit folgenden Feldern:

| Feld | Bedeutung | Erlaubte Werte |
| --- | --- | --- |
| `text` | Anweisungstext des Schritts | Freitext (siehe Schreibregeln) |
| `time_seconds` | Laufzeit des Geraets in Sekunden | positive ganze Zahl, optional |
| `temperature` | Temperatur | 37 bis 120 (Grad Celsius) oder `"varoma"`, optional |
| `speed` | Ruehrgeschwindigkeit | 0.5 bis 10 in halben Stufen, `"turbo"` oder `"ruehrstufe"`, optional |
| `reverse` | Linkslauf (Ruehren ohne Schneiden) | `true`/`false`, optional |

Wichtig: Der Server erzeugt die Einstellungs-Notation (z. B.
"3 Min. / 120 Grad / Linkslauf / Stufe 1") und die strukturierten
Cookidoo-Annotationen selbst. Schreibe die Einstellungen NIEMALS in den
Schritt-Text. Der Text enthaelt nur die Handlungsanweisung, die Werte
gehoeren ausschliesslich in die Felder `time_seconds`, `temperature`,
`speed` und `reverse`.

Falsch: "Zwiebeln 3 Min. / 120 Grad / Linkslauf / Stufe 1 anduensten."
Richtig: text = "Die Zwiebeln anduensten.", time_seconds = 180,
temperature = 120, speed = 1, reverse = true.

## 2. Schreibregeln

- Schritte im Imperativ formulieren; jeder Schritt beginnt mit einem Verb,
  niemals mit einer Zahl.
- Ein Schritt = eine Aktion. Mehrere Aktionen auf mehrere Schritte verteilen.
- Das Gefaess heisst immer "Mixtopf", niemals "Thermomix"
  (z. B. "in den Mixtopf geben", nicht "in den Thermomix geben").
- Zutatenmengen NIEMALS im Schritt-Text wiederholen. Verwende Artikel:
  "das Mehl zugeben", nicht "200 g Mehl zugeben". Die Mengen stehen
  ausschliesslich in der Zutatenliste.
- Zubehoer explizit benennen, wenn es gebraucht wird: Spatel, Gareinsatz,
  Ruehraufsatz (Schmetterling), Varoma, Messbecher.
- Zutaten: pro Zutat genau ein Eintrag mit getrennten Feldern fuer Menge
  (`quantity`), Einheit (`unit`) und Name (`name`). Keine Mengen oder
  Einheiten in den Namen schreiben.
- Der Server verknuepft Zutaten mit den Schritten (abhakbare Zutaten mit
  Menge am Schritt), indem er den Zutatennamen im Schritt-Text sucht.
  Deshalb im Schritt-Text denselben Namen wie in der Zutatenliste
  verwenden ("die Cashewkerne zugeben" zu Name "Cashewkerne").
  Qualifizierer in Klammern oder nach Komma ("Cashewkerne (natur)",
  "Zwiebeln, gewuerfelt"), Alternativen ("Margarine oder Butter") und
  zusammengesetzte Woerter ("Puddingpulver" im Text fuer
  "Vanillepuddingpulver" in der Liste) versteht der Server dabei; jede
  Zutat wird nur einmal pro Rezept verknuepft.

## 3. Richtwerte (offizielle Vorwerk-Referenz)

| Vorgang | Zeit | Temperatur | Stufe |
| --- | --- | --- | --- |
| Zerkleinern | 5 Sek. | - | Stufe 5 |
| Mixen/Puerieren | 30 Sek. | - | Stufe 8 |
| Kneten | 2 Min. | - | Stufe 6 (Teigstufe-artig) |
| Anbraten/Duensten | 3 Min. | 120 Grad | Linkslauf, Stufe 1 |
| Koecheln | nach Rezept | 90 Grad | Linkslauf, Stufe 1 |
| Schmelzen | nach Rezept | 50 Grad | Stufe 1 |
| Dampfgaren | nach Rezept | Varoma | Stufe 1 |

- Temperaturbereich: 37 bis 120 Grad, darueber nur "Varoma".
- Geschwindigkeiten: Stufe 0.5 bis 10, halbe Stufen erlaubt.
- Turbo nur fuer Eis und sehr harte Zutaten verwenden.

## 4. Zeitangaben

- `prep_time_minutes`: aktive Arbeitszeit (schneiden, wiegen, einfuellen).
- `total_time_minutes`: Gesamtzeit inklusive Koch-, Gar- und Ruhezeiten.

## 5. Rezeptfoto (optional)

- Für Fotos nur `image_base64` verwenden. Externe URLs sind deaktiviert.
  Bei vorhandenen Rezepten `set_recipe_image(recipe_id, ...)` nutzen.
- `image_base64`: JPEG oder PNG, mit oder ohne data-URI-Praefix, maximal
  10 MB. Das Bild vor der Einbettung auf ca. 800px verkleinern
  (JPEG, Qualitaet ca. 70).
- Mindestgroesse 80x80 Pixel - kleinere Bilder lehnt Cookidoo ab; beim
  Verkleinern nicht unter diese Grenze gehen.
- Ein Bildfehler bricht den Rezept-Upload nicht ab; das Ergebnis enthaelt
  dann eine `image_warning`.

## 6. Workflow

1. Rezept nach diesen Regeln vollstaendig aufbauen (Zutaten, Schritte,
   Portionen, Zeiten, Hinweise).
2. Das fertige Rezept dem Benutzer vollstaendig anzeigen und ausdruecklich
   um Freigabe bitten.
3. Erst nach der ausdruecklichen Freigabe des Benutzers `upload_recipe`
   aufrufen. Niemals ohne Freigabe hochladen.
4. Zum Bearbeiten zuerst `get_custom_recipe` abrufen, Angaben übernehmen,
   Änderungen anzeigen und freigeben lassen. Für Änderungen nur an Tipps
   `update_recipe_hints` verwenden, für Änderungen nur an Schritten
   `update_recipe_steps`. Beim Bearbeiten der Schritte die vorhandenen
   Zutaten zur Verknüpfung und alle gewünschten Schritte übergeben.
   Für vollständige Änderungen `update_recipe` verwenden. Lies das Rezept
   nach dem Speichern erneut und vergleiche es mit der freigegebenen Fassung.
"""

SERVER_INSTRUCTIONS = """\
Dieser Server laedt Custom-Rezepte fuer den Thermomix TM7 nach Cookidoo hoch.
Lies vor dem ersten Rezept die Resource cookidoo://rezept-anleitung oder den
Guide-Prompt: dort stehen die vollstaendigen Schreibregeln.
Die wichtigsten Regeln:
- Geraete-Einstellungen (Zeit, Temperatur, Stufe, Linkslauf) NIEMALS in den
  Schritt-Text schreiben; nutze die Felder time_seconds, temperature
  (37-120 oder "varoma"), speed (0.5-10, "turbo", "ruehrstufe") und reverse.
  Der Server erzeugt die Notation und Annotationen selbst.
- Zutatenmengen niemals im Schritt-Text wiederholen; Artikel verwenden
  ("das Mehl", nicht "200 g Mehl"). Mengen nur in der Zutatenliste.
- Schritte im Imperativ, mit Verb beginnend, eine Aktion pro Schritt;
  das Gefaess heisst "Mixtopf", nie "Thermomix".
- Rezeptfoto optional: upload_recipe akzeptiert nur
  image_base64 (JPEG/PNG, max. 10 MB, genau eine Quelle; vorher auf ca.
  800px verkleinern, JPEG Qualitaet ca. 70, mindestens 80x80 Pixel).
  Fuer bestehende Rezepte set_recipe_image nutzen. Ein Bildfehler bricht
  den Upload nicht ab (image_warning im Ergebnis).
- Das fertige Rezept dem Benutzer zeigen und erst nach dessen
  ausdruecklicher Freigabe upload_recipe aufrufen.
- Bestehende Rezepte zuerst lesen und Änderungen freigeben lassen.
  Für einzelne Änderungen update_recipe_hints oder update_recipe_steps
  verwenden, für vollständige Änderungen update_recipe. Danach erneut lesen.
"""
