# Bildsortierer

Einen Ordner mit Bildern/Videos laden, groß durchblättern und die Auswahl in einen Zielordner kopieren. Die Metadaten bleiben dabei erhalten: Änderungsdatum, Erstellungsdatum (macOS/Windows) und erweiterte Attribute wie Finder-Tags. Das Aufnahmedatum (EXIF) steckt in der Bilddatei selbst und wird ohnehin immer mitkopiert.

```
python3 bildsortierer.py
```

Die Oberfläche öffnet sich im Browser. Es wird nur die Python-Standardbibliothek gebraucht.

**Tasten:** ← → blättern · Leertaste/Enter auswählen bzw. wieder abwählen (entfernt die Kopie) · G = springe zu Nummer

**Weitermachen:** Die Position wird pro Quellordner in `~/.bildsortierer.json` gemerkt. Lädt man denselben Ordner wieder, fragt das Programm, ob es dort weitergehen soll (Zielordner inklusive).

**Metadaten-Prüfung:** Beim Wählen des Zielordners macht das Programm eine Probekopie und warnt deutlich, wenn der Ordner nicht alle Metadaten speichern kann (typisch: USB-Stick mit FAT32/exFAT, Netzlaufwerk). Zusätzlich wird jede einzelne Kopie mit dem Original verglichen. Fehlt etwas, erscheint ein Warnfenster mit der Wahl „Kopie behalten“ oder „Kopie wieder löschen“. Unter Linux kann das Erstellungsdatum grundsätzlich nicht gesetzt werden.

**Selbsttest:** `python3 bildsortierer.py --selbsttest [ZIELORDNER]` macht eine Probekopie (altes Datum, Finder-Tag auf dem Mac) in den Ordner (Standard: Schreibtisch), vergleicht alles und druckt einen Bericht. Die Probedatei wird danach wieder gelöscht.
