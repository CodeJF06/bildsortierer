# Bildsortierer

Einen Ordner mit Bildern/Videos laden, groß durchblättern und die Auswahl in einen Zielordner kopieren. Die Metadaten bleiben dabei erhalten (Änderungsdatum, auf dem Mac auch Erstellungsdatum und xattrs).

```
python3 bildsortierer.py
```

Die Oberfläche öffnet sich im Browser. Es wird nur die Python-Standardbibliothek gebraucht.

**Tasten:** ← → blättern · Leertaste/Enter auswählen bzw. wieder abwählen (entfernt die Kopie) · G = springe zu Nummer

**Weitermachen:** Die Position wird pro Quellordner in `~/.bildsortierer.json` gemerkt. Lädt man denselben Ordner wieder, fragt das Programm, ob es dort weitergehen soll (Zielordner inklusive).
