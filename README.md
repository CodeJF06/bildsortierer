# Bildsortierer

Einen Ordner mit Bildern/Videos laden, groß durchblättern und die Auswahl in einen Zielordner kopieren. Die Metadaten bleiben dabei erhalten: Änderungsdatum, Erstellungsdatum (macOS/Windows) und erweiterte Attribute wie Finder-Tags. Das Aufnahmedatum (EXIF) steckt in der Bilddatei selbst und wird ohnehin immer mitkopiert.

```
python3 bildsortierer.py
```

Die Oberfläche öffnet sich im Browser. Es wird nur die Python-Standardbibliothek gebraucht.

**Tasten:** ← → blättern · Leertaste/Enter auswählen bzw. wieder abwählen (entfernt die Kopie) · G = springe zu Nummer · Ü (oder U) = Übersicht

**Weitermachen:** Die Position wird pro Quellordner in `~/.bildsortierer.json` gemerkt. Lädt man denselben Ordner wieder, fragt das Programm, ob es dort weitergehen soll (Zielordner inklusive).

**Metadaten-Prüfung:** Beim Wählen des Zielordners macht das Programm eine Probekopie und warnt deutlich, wenn der Ordner nicht alle Metadaten speichern kann (typisch: USB-Stick mit FAT32/exFAT, Netzlaufwerk). Zusätzlich wird jede einzelne Kopie mit dem Original verglichen. Fehlt etwas, erscheint ein Warnfenster mit der Wahl „Kopie behalten“ oder „Kopie wieder löschen“. Unter Linux kann das Erstellungsdatum grundsätzlich nicht gesetzt werden.

**Selbsttest:** `python3 bildsortierer.py --selbsttest [ZIELORDNER]` macht eine Probekopie (altes Datum, Finder-Tag auf dem Mac) in den Ordner (Standard: Schreibtisch), vergleicht alles und druckt einen Bericht. Die Probedatei wird danach wieder gelöscht.

**Übersicht:** Raster mit Vorschaubildern aller Dateien. Ausgewählte sind markiert, Klick öffnet das Bild, Filter „Nur ausgewählte“ / „Nur nicht ausgewählte“. Als Vorschau dient das in Kamera-/Handy-JPEGs eingebettete EXIF-Vorschaubild, auf dem Mac sonst `sips`, notfalls das Original. Es werden nur die sichtbaren Kacheln gezeichnet, deshalb läuft das auch bei über 10 000 Bildern flüssig.

**Schon im Ziel:** Dateien, die mit gleichem Namen und gleicher Größe bereits im Zielordner liegen (z. B. von einem früheren Durchgang), werden erkannt, blau markiert und nicht noch einmal kopiert.
