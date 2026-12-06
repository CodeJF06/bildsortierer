# Bildsortierer

Einen Ordner mit Bildern/Videos laden, groß durchblättern und die Auswahl in einen Zielordner kopieren. Die Metadaten bleiben dabei erhalten: Änderungsdatum, Erstellungsdatum (macOS/Windows) und erweiterte Attribute wie Finder-Tags. Das Aufnahmedatum (EXIF) steckt in der Bilddatei selbst und wird ohnehin immer mitkopiert.

```
python3 bildsortierer.py
```

Die Oberfläche öffnet sich im Browser. Es wird nur die Python-Standardbibliothek gebraucht.

**Per Doppelklick starten:** Einmal `python3 bildsortierer.py --starter` ausführen. Das legt auf dem Schreibtisch `Bildsortierer.command` an (Windows: `Bildsortierer.bat`), danach reicht ein Doppelklick. Zum Beenden das Terminal-Fenster schließen. Wer das Repo klont, kann auch das mitgelieferte `Bildsortierer.command` neben der `.py` doppelklicken. Heruntergeladene `.command`-Dateien blockiert macOS beim ersten Mal; dann Rechtsklick → Öffnen.

**Tasten:** ← → blättern · Leertaste/Enter auswählen bzw. wieder abwählen (entfernt die Kopie) · G = springe zu Nummer · Ü (oder U) = Übersicht · Doppelklick / Mausrad = Zoom, 0 = zurück

**Unterordner:** Liegen im gewählten Ordner auch Unterordner mit Bildern, fragt das Programm, ob sie mit einbezogen werden sollen. Unten links steht dann der Ordner vor dem Dateinamen. Kopiert wird alles direkt in den Zielordner; gleiche Namen aus verschiedenen Ordnern werden zu „IMG_1 (1).jpg“. Versteckte Ordner, die Fotos-Mediathek und ein Zielordner innerhalb der Quelle werden übersprungen. Die Position wird für „mit“ und „ohne Unterordner“ getrennt gemerkt.

**Weitermachen:** Die Position wird pro Quellordner in `~/.bildsortierer.json` gemerkt. Lädt man denselben Ordner wieder, fragt das Programm, ob es dort weitergehen soll (Zielordner inklusive).

**Metadaten-Prüfung:** Aufnahmedatum, Kamera, Blende, GPS usw. (EXIF) stecken in der Bilddatei selbst. Jede Kopie wird Byte für Byte mit dem Original verglichen – nur wenn sie beschädigt ist, erscheint ein großes Warnfenster. Datei-Datum und Finder-Tags werden ebenfalls mitkopiert; speichert ein Zielordner sie nicht (z. B. FAT32/exFAT-Stick), gibt es oben nur einen dezenten Hinweis. Unter Linux kann das Erstellungsdatum grundsätzlich nicht gesetzt werden.

**Selbsttest:** `python3 bildsortierer.py --selbsttest [ZIELORDNER]` macht eine Probekopie (altes Datum, Finder-Tag auf dem Mac) in den Ordner (Standard: Schreibtisch), vergleicht alles und druckt einen Bericht. Die Probedatei wird danach wieder gelöscht.

**Metadaten nachziehen:** `python3 bildsortierer.py --reparieren QUELLORDNER ZIELORDNER` überträgt Datei-Datum, Erstellungsdatum und Finder-Tags nachträglich auf schon kopierte Bilder (z. B. aus einer älteren Programmversion). Angefasst werden nur Dateien, die im Ziel gleich heißen und Byte für Byte identisch sind; der Bildinhalt selbst wird nie verändert.

**Übersicht:** Raster mit Vorschaubildern aller Dateien. Ausgewählte sind markiert, Klick öffnet das Bild, Filter „Nur ausgewählte“ / „Nur nicht ausgewählte“. Als Vorschau dient das in Kamera-/Handy-JPEGs eingebettete EXIF-Vorschaubild, auf dem Mac sonst `sips`, notfalls das Original. Es werden nur die sichtbaren Kacheln gezeichnet, deshalb läuft das auch bei über 10 000 Bildern flüssig.

**Schon im Ziel:** Dateien, die mit gleichem Namen und gleicher Größe bereits im Zielordner liegen (z. B. von einem früheren Durchgang), werden erkannt, blau markiert und nicht noch einmal kopiert.

**Bildinfos:** Unten links stehen Aufnahmedatum, Kamera, Blende, Belichtungszeit, ISO und Brennweite (aus den EXIF-Daten von JPEGs).
