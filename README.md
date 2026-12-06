# Bildsortierer

A small local tool for going through large photo folders, one picture at a time, and copying the ones you want to keep into another folder, with all metadata intact.

It was built to sort a folder of 13,000 family photos on a Mac, so it has to handle large folders, survive breaks of several days, and never lose capture dates.

> **Language:** the user interface and messages are in German. The code is commented in German too.

## Features

- **Fast full-screen browsing** in your web browser. Pick an image with the space bar; press it again to deselect, which deletes the copy.
- **Metadata stays intact.**
  - Every copy is compared byte for byte with the original, so EXIF data (capture date, camera, aperture, GPS, …) is guaranteed to be there.
  - File dates (modified *and* created) and extended attributes (e.g. macOS Finder tags) are carried over, on macOS even onto exFAT drives.
  - A big warning appears only if a copy is actually damaged. A destination that can't store file dates gets a small hint instead.
- **Resume where you left off.** The position is saved per source folder; "jump to number" and a clickable progress bar make it easy to get around.
- **Overview grid** with thumbnails of all files, filterable by selected / not selected. It stays smooth with 10,000+ files.
- **Already in destination:** files that already exist in the destination folder (same name and size), e.g. from an earlier session, are detected and marked.
- **Capture info** (date, camera, aperture, shutter speed, ISO, focal length) from JPEG EXIF data.
- **Zoom** with double-click or the mouse wheel; drag to pan.
- **Subfolders** can optionally be included. Everything is copied flat into the destination folder, and name clashes become `IMG_1 (1).jpg`.
- Supports common image and video formats: JPEG, PNG, HEIC, WebP, TIFF, MP4, MOV, … Whether a format can be *displayed* depends on the browser; Safari, for example, shows HEIC.

## Requirements

- Python 3.8 or newer. Only the standard library is used; there is nothing to install.
- Any modern browser.
- macOS, Windows or Linux. File creation dates can't be set on Linux; everything else works there.

On macOS, `python3` comes with the Xcode Command Line Tools. The first time you run `python3`, macOS offers to install them.

## Usage

```sh
python3 bildsortierer.py
```

A browser tab opens:

1. **Quellordner laden**: choose the folder with your photos.
2. **Zielordner wählen**: choose where the selected photos should go.
3. Browse and select. Close the terminal window (or press Ctrl+C) to quit; your position is remembered.

### Keyboard

| Key | Action |
|---|---|
| ← → | previous / next |
| Space / Enter | select (copy) or deselect (remove copy) |
| G | jump to number |
| Ü or U | overview grid (Esc closes it) |
| double-click, mouse wheel, + / − | zoom |
| 0 | reset zoom |

### Command-line options

| Command | What it does |
|---|---|
| `--starter` | Creates a double-click launcher on the desktop (`Bildsortierer.command` on macOS, `.bat` on Windows). |
| `--selbsttest [DEST]` | Makes a test copy into `DEST` and prints a report of which metadata survived. |
| `--reparieren SRC DEST` | Carries file dates and Finder tags over to photos that were copied earlier without them. Only files that are byte-identical to the original are touched. |
| `--help` | Shows all options. |

English aliases: `--launcher`, `--selftest`, `--repair`.

`Bildsortierer.command` in this repository is a ready-made macOS launcher that only has to sit next to `bildsortierer.py`. If you downloaded it, macOS may block it the first time: right-click it and choose **Open**.

## How it works

`bildsortierer.py` starts a small HTTP server on `127.0.0.1` with a random port and a random access token, then opens the user interface in your browser. All file operations happen in Python, so the browser never touches your files directly and nothing leaves your machine.

- **Copying.** On macOS the tool uses `copyfile(COPYFILE_ALL)` plus `setattrlist` for the creation date; elsewhere it uses `shutil.copy2` plus the platform API for creation dates. Each copy is then checked against the original.
- **Progress.** Positions are stored in `~/.bildsortierer.json`.
- **Thumbnails.** The overview uses the preview image embedded in camera/phone JPEGs, falls back to `sips` on macOS, and otherwise uses the original file.

## License

[GNU General Public License v3.0 or later](LICENSE)
