#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bildsortierer – Fotos und Videos groß durchblättern und eine Auswahl in einen Zielordner kopieren.

Start:  python3 bildsortierer.py          (Hilfe: python3 bildsortierer.py --help)

Die Oberfläche öffnet sich im Browser, alles läuft lokal. Jede Kopie wird Byte für Byte
mit dem Original verglichen (EXIF-Daten wie Aufnahmedatum stecken in der Datei); Datei-Datum,
Erstellungsdatum und erweiterte Attribute (z. B. Finder-Tags) werden mit übernommen.
Nur Python-Standardbibliothek, keine Installation nötig.

Copyright (C) 2026 CodeJF06
This program is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either version 3
of the License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY.
See the LICENSE file or <https://www.gnu.org/licenses/>.
"""
import json
import mimetypes
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

EXT = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp', '.svg', '.heic', '.heif',
       '.tif', '.tiff', '.mp4', '.mov', '.m4v', '.webm', '.mkv', '.ogv'}
VIDEO = {'.mp4', '.mov', '.m4v', '.webm', '.mkv', '.ogv'}

TOKEN = ''
IS_MAC = sys.platform == 'darwin'
IS_WIN = os.name == 'nt'
STATE_FILE = os.path.expanduser('~/.bildsortierer.json')
_state_lock = threading.Lock()


class State:
    src = None
    sub = False      # Unterordner einbezogen?
    files = []       # relative Pfade mit '/' (z. B. 'Urlaub/IMG_1.jpg')
    copied = {}      # index -> Zielpfad (nur was dieses Programm selbst kopiert hat)
    gen = 0          # wird bei jedem neuen Ordner hochgezählt (für Vorschau-URLs im Browser-Cache)


S = State()


# ---------------------------------------------------------------- Dateien

def natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', name)]


def _is_media(name):
    return not name.startswith('.') and os.path.splitext(name)[1].lower() in EXT


# Mac-Pakete, die zwar Ordner sind, aber nicht durchsucht werden sollen (Fotos-Mediathek enthält Duplikate)
SKIP_DIR_EXT = {'.photoslibrary', '.photolibrary', '.aplibrary', '.migratedphotolibrary', '.app'}


def list_media(folder, sub=False, exclude=()):
    """Bilder/Videos im Ordner, mit sub=True auch in allen Unterordnern (als relative Pfade mit '/')."""
    if not sub:
        names = [n for n in os.listdir(folder)
                 if _is_media(n) and os.path.isfile(os.path.join(folder, n))]
        return sorted(names, key=natural_key)
    skip = {os.path.realpath(e) for e in exclude if e}
    out = []
    for dirpath, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.')
                   and os.path.splitext(d)[1].lower() not in SKIP_DIR_EXT
                   and os.path.realpath(os.path.join(dirpath, d)) not in skip]
        rel = os.path.relpath(dirpath, folder)
        rel = '' if rel == '.' else rel.replace(os.sep, '/') + '/'
        out += [rel + n for n in files if _is_media(n)]
    # erst nach Ordner, dann nach Datei; Dateien direkt im Ordner zuerst
    return sorted(out, key=lambda r: ([natural_key(p) for p in r.split('/')[:-1]], natural_key(r.split('/')[-1])))


def count_sub_media(folder, exclude=()):
    """Wie viele Bilder/Videos liegen in Unterordnern? (für die Nachfrage beim Laden)"""
    try:
        return len(list_media(folder, True, exclude)) - len(list_media(folder))
    except OSError:
        return 0


def progress_key(src, sub):
    return src + ('  [mit Unterordnern]' if sub else '')


def inside(child, parent):
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c != p and c.startswith(p.rstrip(os.sep) + os.sep)


def unique_name(folder, name):
    base, ext = os.path.splitext(name)
    n, i = name, 1
    while os.path.exists(os.path.join(folder, n)):
        n = f'{base} ({i}){ext}'
        i += 1
    return n


# Metadaten-Probleme, die eine Kopie haben kann (Texte dazu stehen in der Oberfläche).
#   size      Kopie unvollständig                      } Inhalt beschädigt: EXIF (Aufnahmedatum,
#   content   Inhalt weicht vom Original ab             } Kamera, Blende ...) wäre betroffen -> große Warnung
#   -- alles Folgende ist nur Dateisystem-Information (Finder), die Bilddaten sind unberührt:
#   mtime     Änderungsdatum nicht übernommen
#   birth     Erstellungsdatum nicht übernommen
#   xattr     erweiterte Attribute (Finder-Tags, Herkunft ...) nicht übernommen
#   birth_os  Betriebssystem kann das Erstellungsdatum grundsätzlich nicht setzen (Linux)
TIME_TOLERANCE = 2.0          # FAT32 speichert Zeiten nur auf 2 Sekunden genau

# Interne Attribute, die das System beim Kopieren absichtlich weglässt
XATTR_IGNORE = ('com.apple.rootless', 'com.apple.decmpfs', 'com.apple.system.',
                'security.', 'system.', 'trusted.')

_libc = None


def _mac_lib():
    global _libc
    if _libc is None:
        import ctypes
        lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
        lib.copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
        lib.copyfile.restype = ctypes.c_int
        lib.listxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
        lib.listxattr.restype = ctypes.c_ssize_t
        lib.setxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                                 ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
        lib.setxattr.restype = ctypes.c_int
        _libc = lib
    return _libc


def birth_time(st):
    b = getattr(st, 'st_birthtime', None)
    if b is None and IS_WIN:          # Windows vor Python 3.12: st_ctime ist das Erstellungsdatum
        b = st.st_ctime
    return b


def list_xattrs(path):
    """Namen der erweiterten Attribute, oder None, wenn das System sie nicht auslesen kann."""
    try:
        if hasattr(os, 'listxattr'):                      # Linux
            names = os.listxattr(path, follow_symlinks=False)
        elif IS_MAC:
            import ctypes
            lib, p = _mac_lib(), os.fsencode(path)
            size = lib.listxattr(p, None, 0, 1)
            if size < 0:
                return None
            buf = ctypes.create_string_buffer(size or 1)
            size = lib.listxattr(p, buf, size, 1)
            if size < 0:
                return None
            names = [n.decode('utf-8', 'replace') for n in buf.raw[:size].split(b'\0') if n]
        else:
            return None
    except (OSError, AttributeError):
        return None
    return {n for n in names if not n.startswith(XATTR_IGNORE)}


def set_test_xattr(path):
    """Für die Probekopie: ein Attribut setzen. True, wenn das geklappt hat."""
    try:
        if hasattr(os, 'setxattr'):
            os.setxattr(path, 'user.bildsortierer.test', b'1')
            return True
        if IS_MAC:
            v = b'1'
            return _mac_lib().setxattr(os.fsencode(path), b'de.bildsortierer.test', v, len(v), 0, 0) == 0
    except (OSError, AttributeError):
        pass
    return False


def _raw_copy(src, dst):
    if IS_MAC:
        try:
            lib = _mac_lib()
        except OSError:
            lib = None
        if lib is not None:
            import ctypes
            COPYFILE_ALL = 0xF        # ACL | STAT | XATTR | DATA
            if lib.copyfile(os.fsencode(src), os.fsencode(dst), None, COPYFILE_ALL) != 0:
                err = ctypes.get_errno()
                raise OSError(err, os.strerror(err), src)
            return
    shutil.copy2(src, dst)            # Inhalt, Änderungsdatum, Rechte, unter Linux auch xattrs


def _win_set_birth(path, t):
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k.CreateFileW(path, 0x100, 0x7, None, 3, 0x02000000, None)  # WRITE_ATTRIBUTES, OPEN_EXISTING
    if not h or h == wintypes.HANDLE(-1).value:
        return
    try:
        v = int((t + 11644473600) * 10_000_000)
        ft = wintypes.FILETIME(v & 0xFFFFFFFF, v >> 32)
        k.SetFileTime(wintypes.HANDLE(h), ctypes.byref(ft), None, None)
    finally:
        k.CloseHandle(wintypes.HANDLE(h))


def _mac_set_crtime(path, t):
    """Erstellungsdatum per setattrlist(2) setzen (macOS)."""
    import ctypes

    class AttrList(ctypes.Structure):
        _fields_ = [('bitmapcount', ctypes.c_ushort), ('reserved', ctypes.c_uint16),
                    ('commonattr', ctypes.c_uint32), ('volattr', ctypes.c_uint32),
                    ('dirattr', ctypes.c_uint32), ('fileattr', ctypes.c_uint32),
                    ('forkattr', ctypes.c_uint32)]

    class Timespec(ctypes.Structure):
        _fields_ = [('tv_sec', ctypes.c_long), ('tv_nsec', ctypes.c_long)]

    lib = _mac_lib()
    lib.setattrlist.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_size_t, ctypes.c_ulong]
    lib.setattrlist.restype = ctypes.c_int
    al = AttrList(bitmapcount=5, commonattr=0x00000200)      # ATTR_BIT_MAP_COUNT, ATTR_CMN_CRTIME
    ts = Timespec(int(t), int((t - int(t)) * 1e9))
    if lib.setattrlist(os.fsencode(path), ctypes.byref(al), ctypes.byref(ts),
                       ctypes.sizeof(ts), 0x00000001) != 0:   # FSOPT_NOFOLLOW
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _set_birth(dst, birth, st):
    try:
        if IS_WIN:
            _win_set_birth(dst, birth)
        elif IS_MAC:
            ok = lambda: abs(os.stat(dst).st_birthtime - birth) <= TIME_TOLERANCE
            # 1. setattrlist(ATTR_CMN_CRTIME): direkt, klappt auch auf exFAT-Platten.
            try:
                _mac_set_crtime(dst, birth)
            except Exception:
                pass
            if not ok():
                # 2. APFS/HFS+ ziehen das Erstellungsdatum zurück, wenn die mtime früher liegt.
                os.utime(dst, (birth, birth))
                os.utime(dst, (st.st_atime, st.st_mtime))
            if not ok():
                setfile = shutil.which('SetFile')      # Teil der Xcode Command Line Tools
                if setfile:
                    subprocess.run([setfile, '-d',
                                    time.strftime('%m/%d/%Y %H:%M:%S', time.localtime(birth)), dst],
                                   check=False, capture_output=True)
    except OSError:
        pass                          # check_copy meldet, was fehlt


def same_bytes(a, b):
    """Inhalt Byte für Byte vergleichen (bewusst ohne den Cache von filecmp, der auf Datum/Größe vertraut)."""
    with open(a, 'rb') as fa, open(b, 'rb') as fb:
        while True:
            x, y = fa.read(1 << 20), fb.read(1 << 20)
            if x != y:
                return False
            if not x:
                return True


def check_copy(src, dst):
    """Vergleicht Kopie und Original. Gibt die Liste der Problem-Codes zurück (leer = alles da)."""
    s, d = os.stat(src), os.stat(dst)
    problems = []
    if s.st_size != d.st_size:
        problems.append('size')
    elif not same_bytes(src, dst):                      # Byte für Byte – hier stecken EXIF-Daten
        problems.append('content')
    if abs(s.st_mtime - d.st_mtime) > TIME_TOLERANCE:
        problems.append('mtime')
    bs, bd = birth_time(s), birth_time(d)
    if bs is not None and (bd is None or abs(bs - bd) > TIME_TOLERANCE):
        problems.append('birth')
    xs = list_xattrs(src)
    if xs:
        missing = xs - (list_xattrs(dst) or set())
        if missing:
            problems.append('xattr')
    return problems


def copy_preserve(src, dst):
    """Kopiert Datei samt Metadaten und prüft das Ergebnis. Gibt die Problem-Codes zurück."""
    _raw_copy(src, dst)
    st = os.stat(src)
    birth = birth_time(st)
    if birth is not None:
        _set_birth(dst, birth, st)
    return check_copy(src, dst)


def check_destination(dst_dir):
    """Probekopie in den Zielordner: kann er alle Metadaten speichern?"""
    with tempfile.TemporaryDirectory() as tmp:
        probe = os.path.join(tmp, 'probe.jpg')
        with open(probe, 'wb') as f:
            f.write(b'\xff\xd8\xff\xd9')
        old = time.mktime((2005, 6, 15, 12, 0, 0, 0, 0, -1))
        os.utime(probe, (old, old))                # macOS: setzt auch das Erstellungsdatum zurück
        if IS_WIN:
            _win_set_birth(probe, old)
        os.utime(probe, (old, old + 3600))         # Änderungsdatum bewusst anders als Erstellung
        set_test_xattr(probe)
        target = os.path.join(dst_dir, unique_name(dst_dir, '.bildsortierer-probe.jpg'))
        try:
            problems = copy_preserve(probe, target)
        finally:
            if os.path.exists(target):
                os.remove(target)
        if birth_time(os.stat(probe)) is None:
            problems.append('birth_os')
        return problems


def pick_folder(title):
    """Ordnerdialog des Systems. Rückgabe: Pfad, None (abgebrochen) oder wirft RuntimeError."""
    if sys.platform == 'darwin':
        script = ('tell application "System Events"\n activate\n'
                  f' set f to choose folder with prompt "{title}"\n'
                  ' return POSIX path of f\nend tell')
        try:
            r = subprocess.run(['osascript', '-e', script], capture_output=True, text=True)
        except FileNotFoundError:
            raise RuntimeError('kein Dialog')
        return r.stdout.strip().rstrip('/') or None if r.returncode == 0 else None
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        p = filedialog.askdirectory(title=title)
        root.destroy()
        return p or None
    except Exception:
        raise RuntimeError('kein Dialog')


# ---------------------------------------------------------------- Vorschaubilder

THUMB_DIR = None
_sips_slots = threading.Semaphore(3)   # nicht zu viele sips-Prozesse gleichzeitig


def _thumb_from_tiff(t):
    """Eingebettetes Vorschaubild (IFD1) aus einem EXIF-TIFF-Block holen, samt Ausrichtung."""
    e = {b'II': 'little', b'MM': 'big'}.get(t[:2])
    if not e or len(t) < 8:
        return None

    def u16(o):
        if o + 2 > len(t):
            raise ValueError
        return int.from_bytes(t[o:o + 2], e)

    def u32(o):
        if o + 4 > len(t):
            raise ValueError
        return int.from_bytes(t[o:o + 4], e)

    def entries(off):
        for k in range(u16(off)):
            b = off + 2 + 12 * k
            yield u16(b), b + 8

    ifd0 = u32(4)
    orientation = 1
    for tag, vo in entries(ifd0):
        if tag == 0x0112:
            orientation = u16(vo)
    ifd1 = u32(ifd0 + 2 + 12 * u16(ifd0))
    if not ifd1:
        return None
    off = ln = None
    for tag, vo in entries(ifd1):
        if tag == 0x0201:
            off = u32(vo)
        elif tag == 0x0202:
            ln = u32(vo)
    if off and ln and off + ln <= len(t) and t[off:off + 2] == b'\xff\xd8':
        return t[off:off + ln], orientation
    return None


def _jpeg_exif_block(path):
    """Der TIFF-Teil des EXIF-Segments eines JPEGs (oder None)."""
    with open(path, 'rb') as f:
        head = f.read(256 * 1024)
    if head[:2] != b'\xff\xd8':
        return None
    pos = 2
    while pos + 4 <= len(head) and head[pos] == 0xFF:
        marker = head[pos + 1]
        if marker in (0xD9, 0xDA):
            return None
        seglen = int.from_bytes(head[pos + 2:pos + 4], 'big')
        if marker == 0xE1 and head[pos + 4:pos + 10] == b'Exif\0\0':
            return head[pos + 10:pos + 2 + seglen]
        pos += 2 + seglen
    return None


_TIFF_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8, 13: 4}


def _read_ifd(t, e, off):
    """Ein IFD als {tag: wert}; Texte, Zahlen und Brüche werden ausgepackt."""
    def u(o, n):
        if o + n > len(t):
            raise ValueError
        return int.from_bytes(t[o:o + n], e)
    out = {}
    for k in range(u(off, 2)):
        b = off + 2 + 12 * k
        tag, typ, cnt = u(b, 2), u(b + 2, 2), u(b + 4, 4)
        size = _TIFF_SIZES.get(typ, 0) * cnt
        if not size or size > 4096:
            continue
        vo = b + 8 if size <= 4 else u(b + 8, 4)
        if vo + size > len(t):
            continue
        if typ == 2:
            out[tag] = t[vo:vo + size].split(b'\0')[0].decode('utf-8', 'replace').strip()
        elif typ == 3:
            out[tag] = u(vo, 2)
        elif typ in (4, 9, 13):
            out[tag] = u(vo, 4)
        elif typ in (5, 10):
            num, den = u(vo, 4), u(vo + 4, 4)
            out[tag] = (num, den)
    return out


def exif_info(path):
    """Aufnahmedatum und Kameradaten eines JPEGs als lesbare Texte (leere Liste, wenn keine da)."""
    try:
        t = _jpeg_exif_block(path)
        e = {b'II': 'little', b'MM': 'big'}.get(t[:2]) if t else None
        if not e:
            return []
        ifd0 = _read_ifd(t, e, int.from_bytes(t[4:8], e))
        ex = _read_ifd(t, e, ifd0[0x8769]) if isinstance(ifd0.get(0x8769), int) else {}
    except (OSError, ValueError):
        return []

    def frac(v):
        return v[0] / v[1] if isinstance(v, tuple) and v[1] else None

    parts = []
    d = ex.get(0x9003) or ifd0.get(0x0132)            # Aufnahmedatum, sonst Datum der Datei
    m = re.match(r'(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d)', d or '')
    if m:
        parts.append(f'{m[3]}.{m[2]}.{m[1]} {m[4]}:{m[5]}')
    make, model = ifd0.get(0x010F, ''), ifd0.get(0x0110, '')
    cam = model if model.lower().startswith(make.lower().split(' ')[0]) else f'{make} {model}'.strip()
    if cam:
        parts.append(cam)
    f = frac(ex.get(0x829D))
    if f:
        fs = f'{f:.1f}'
        parts.append('f/' + (fs[:-2] if fs.endswith('.0') else fs).replace('.', ','))
    x = frac(ex.get(0x829A))
    if x:
        parts.append(f'1/{round(1 / x)} s' if x < 1 else f'{x:g} s')
    if ex.get(0x8827):
        parts.append(f'ISO {ex[0x8827]}')
    fl = frac(ex.get(0x920A))
    if fl:
        parts.append((f'{fl:.0f}' if fl >= 10 else f'{fl:.1f}'.replace('.', ',')) + ' mm')
    if 0x8825 in ifd0:
        parts.append('📍 GPS')
    return parts


def exif_thumb(path):
    """Das kleine Vorschaubild, das Kameras und Handys in JPEGs mitspeichern (oder None)."""
    try:
        with open(path, 'rb') as f:
            head = f.read(256 * 1024)
        if head[:2] != b'\xff\xd8':
            return None
        pos = 2
        while pos + 4 <= len(head) and head[pos] == 0xFF:
            marker = head[pos + 1]
            if marker in (0xD9, 0xDA):          # Bildende / Bilddaten beginnen
                return None
            seglen = int.from_bytes(head[pos + 2:pos + 4], 'big')
            if marker == 0xE1 and head[pos + 4:pos + 10] == b'Exif\0\0':
                found = _thumb_from_tiff(head[pos + 10:pos + 2 + seglen])
                if not found:
                    return None
                data, orientation = found
                if orientation != 1:              # Ausrichtung mitgeben, sonst steht das Vorschaubild quer
                    tiff = (b'II*\x00' + struct.pack('<I', 8) + struct.pack('<H', 1)
                            + struct.pack('<HHIHH', 0x0112, 3, 1, orientation, 0) + struct.pack('<I', 0))
                    app1 = b'\xff\xe1' + struct.pack('>H', 2 + 6 + len(tiff)) + b'Exif\0\0' + tiff
                    data = data[:2] + app1 + data[2:]
                return data
            pos += 2 + seglen
    except (OSError, ValueError):
        pass
    return None


def sips_thumb(path, idx):
    """macOS: Vorschaubild mit dem eingebauten sips erzeugen (kann auch HEIC)."""
    global THUMB_DIR
    if not IS_MAC or not shutil.which('sips'):
        return None
    if THUMB_DIR is None:
        THUMB_DIR = tempfile.mkdtemp(prefix='bildsortierer-')
    out = os.path.join(THUMB_DIR, f'{S.gen}-{idx}.jpg')
    if not os.path.exists(out):
        with _sips_slots:
            subprocess.run(['sips', '-Z', '320', '-s', 'format', 'jpeg', path, '--out', out],
                           capture_output=True, check=False)
    try:
        with open(out, 'rb') as f:
            return f.read()
    except OSError:
        return None


def already_in_dst(dst_dir):
    """Indizes der Dateien, die mit gleichem Namen und gleicher Größe schon im Ziel liegen."""
    try:
        there = set(os.listdir(dst_dir))
    except OSError:
        return []
    found = []
    for i, name in enumerate(S.files):
        base = os.path.basename(name)
        if base in there:
            try:
                if os.path.getsize(os.path.join(dst_dir, base)) == os.path.getsize(os.path.join(S.src, name)):
                    found.append(i)
            except OSError:
                pass
    return found


# ---------------------------------------------------------------- Fortschritt merken

def load_progress():
    try:
        with open(STATE_FILE, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_progress(src, idx, name, dst):
    """Merkt sich pro Quellordner die Position (Index + Dateiname) und den Zielordner."""
    with _state_lock:
        data = load_progress()
        folders = data.setdefault('folders', {})
        folders[src] = {'idx': idx, 'name': name, 'dst': dst, 'time': int(time.time())}
        tmp = STATE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)


def resume_info(src, files):
    entry = load_progress().get('folders', {}).get(src)
    if not isinstance(entry, dict):
        return None
    idx = entry.get('idx', 0)
    name = entry.get('name')
    if name in files:                      # bevorzugt per Dateiname, falls Dateien dazukamen
        idx = files.index(name)
    if not isinstance(idx, int) or not 0 <= idx < len(files):
        return None
    dst = entry.get('dst')
    return {'idx': idx, 'dst': dst if dst and os.path.isdir(dst) else None}


# ---------------------------------------------------------------- Server

class Handler(BaseHTTPRequestHandler):
    server_version = 'Bildsortierer'

    def log_message(self, *a):
        pass

    def _authorized(self):
        host = self.headers.get('Host', '').split(':')[0]
        if host not in ('127.0.0.1', 'localhost'):
            return False
        t = parse_qs(urlparse(self.path).query).get('t', [''])[0]
        return secrets.compare_digest(t, TOKEN)

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._authorized():
            return self.send_error(403)
        path = urlparse(self.path).path
        if path == '/':
            body = PAGE.replace('__TOKEN__', TOKEN).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        elif path.startswith('/media/'):
            self._media(path[7:])
        elif path.startswith('/thumb/'):
            self._thumb(path[7:])
        else:
            self.send_error(404)

    def _thumb(self, rest):
        try:
            gen, idx = (int(x) for x in rest.split('/'))
            if gen != S.gen:
                raise ValueError
            full = os.path.join(S.src, S.files[idx])
        except (ValueError, IndexError, TypeError):
            return self.send_error(404)
        data = exif_thumb(full) or sips_thumb(full, idx)
        if data is None:
            return self._media(str(idx))          # kein Vorschaubild: Original, der Browser verkleinert
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, max-age=86400')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _media(self, idx):
        try:
            full = os.path.join(S.src, S.files[int(idx)])
            size = os.path.getsize(full)
        except (ValueError, IndexError, TypeError, OSError):
            return self.send_error(404)
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        start, end, code = 0, size - 1, 200
        m = re.match(r'bytes=(\d*)-(\d*)$', self.headers.get('Range', ''))
        if m and size:
            a, b = m.groups()
            if a == '' and b != '':
                start = max(size - int(b), 0)
            elif a != '':
                start = int(a)
                if b != '':
                    end = min(int(b), size - 1)
            code = 206
            if start > end or start >= size:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.end_headers()
                return
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(max(end - start + 1, 0)))
        if code == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            with open(full, 'rb') as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        if not self._authorized():
            return self.send_error(403)
        try:
            n = int(self.headers.get('Content-Length', 0))
            data = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            return self._json({'error': 'Ungültige Anfrage'}, 400)
        route = urlparse(self.path).path
        try:
            if route == '/api/pick':
                title = 'Quellordner wählen' if data.get('kind') == 'src' else 'Zielordner wählen'
                try:
                    return self._json({'path': pick_folder(title)})
                except RuntimeError:
                    return self._json({'error': 'nopicker'})
            if route == '/api/load':
                folder = os.path.abspath(os.path.expanduser(str(data.get('path', ''))))
                if not os.path.isdir(folder):
                    return self._json({'error': 'Ordner nicht gefunden: ' + folder})
                sub = bool(data.get('sub'))
                key = progress_key(folder, sub)
                saved = [load_progress().get('folders', {}).get(k) for k in (key, progress_key(folder, True))]
                exclude = [data.get('dst')] + [e.get('dst') for e in saved if isinstance(e, dict)]
                files = list_media(folder, sub, exclude)
                # Gleicher Ordner neu geladen: eigene Kopien (fürs Abwählen) über den Namen mitnehmen
                old = {S.files[i]: t for i, t in S.copied.items()} if folder == S.src else {}
                pos = {f: i for i, f in enumerate(files)}
                S.src, S.sub, S.files = folder, sub, files
                S.copied = {pos[f]: t for f, t in old.items() if f in pos}
                S.gen += 1
                return self._json({
                    'gen': S.gen,
                    'files': [{'name': f, 'video': os.path.splitext(f)[1].lower() in VIDEO}
                              for f in S.files],
                    'subcount': 0 if sub else count_sub_media(folder, exclude),
                    'resume': resume_info(key, S.files)})
            if route == '/api/pos':
                i = int(data['i'])
                if S.src and 0 <= i < len(S.files):
                    dst = data.get('dst')
                    save_progress(progress_key(S.src, S.sub), i, S.files[i], str(dst) if dst else None)
                return self._json({'ok': True})
            if route == '/api/copy':
                i = int(data['i'])
                dst_dir = os.path.abspath(os.path.expanduser(str(data.get('dst', ''))))
                if not os.path.isdir(dst_dir):
                    return self._json({'error': 'Zielordner nicht gefunden'})
                src = os.path.join(S.src, S.files[i])
                if os.path.dirname(os.path.abspath(src)) == dst_dir:
                    return self._json({'error': 'Quelle und Ziel sind derselbe Ordner'})
                base = os.path.basename(S.files[i])          # alles landet direkt im Zielordner
                same = os.path.join(dst_dir, base)
                if os.path.isfile(same) and os.path.getsize(same) == os.path.getsize(src):
                    return self._json({'name': base, 'problems': [], 'existing': True})
                name = unique_name(dst_dir, base)
                target = os.path.join(dst_dir, name)
                problems = copy_preserve(src, target)
                S.copied[i] = target
                return self._json({'name': name, 'problems': problems})
            if route == '/api/check_dst':
                dst_dir = os.path.abspath(os.path.expanduser(str(data.get('dst', ''))))
                if not os.path.isdir(dst_dir):
                    return self._json({'error': 'Zielordner nicht gefunden: ' + dst_dir})
                return self._json({'problems': check_destination(dst_dir),
                                   'inside': bool(S.src and S.sub and inside(dst_dir, S.src))})
            if route == '/api/info':
                i = int(data['i'])
                return self._json({'i': i, 'exif': exif_info(os.path.join(S.src, S.files[i]))})
            if route == '/api/earlier':
                dst_dir = os.path.abspath(os.path.expanduser(str(data.get('dst', ''))))
                return self._json({'indices': already_in_dst(dst_dir) if S.src else []})
            if route == '/api/undo':
                i = int(data['i'])
                target = S.copied.pop(i, None)
                if target and os.path.exists(target):
                    os.remove(target)
                return self._json({'ok': True})
        except (KeyError, ValueError, IndexError, OSError) as e:
            return self._json({'error': str(e)})
        self.send_error(404)


# ---------------------------------------------------------------- Oberfläche

PAGE = r'''<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bildsortierer</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; }
html, body { height: 100%; margin: 0; background: #111; color: #eee; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
#app { display: flex; flex-direction: column; height: 100%; }
header, footer { display: flex; gap: 8px; align-items: center; padding: 8px 12px; background: #1b1b1b; flex-wrap: wrap; }
header { border-bottom: 1px solid #2a2a2a; }
footer { border-top: 1px solid #2a2a2a; justify-content: center; padding: 12px; }
button { background: #2d2d2d; color: #eee; border: 1px solid #444; border-radius: 8px; padding: 8px 14px; font-size: 15px; cursor: pointer; }
button:hover:not(:disabled) { background: #3a3a3a; }
button:disabled { opacity: .4; cursor: default; }
button.primary { background: #2f7d4f; border-color: #3b9b63; font-weight: 600; padding: 12px 36px; font-size: 17px; }
button.primary:hover:not(:disabled) { background: #379259; }
button.primary.on { background: #8a3b3b; border-color: #b04d4d; }
#right { margin-left: auto; display: flex; align-items: center; gap: 12px; white-space: nowrap; }
#info { font-size: 14px; color: #aaa; text-align: right; }
#stage { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; position: relative; background: #0b0b0b; }
#stage img, #stage video { max-width: 100%; max-height: 100%; object-fit: contain; }
#empty { color: #777; text-align: center; padding: 20px; line-height: 1.6; }
#badge { position: absolute; top: 12px; right: 12px; background: #2f7d4f; padding: 4px 12px; border-radius: 999px; font-size: 14px; display: none; }
#stage { overflow: hidden; }
#name { position: absolute; left: 12px; bottom: 10px; font-size: 13px; color: #bbb; background: rgba(0,0,0,.6); padding: 4px 9px; border-radius: 6px; max-width: 75%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; z-index: 2; line-height: 1.45; }
#name:empty { display: none; }
#exif { color: #e6e6e6; font-size: 14px; }
#stage img.zoomable { cursor: zoom-in; transform-origin: 0 0; will-change: transform; }
#stage img.zoomed { cursor: grab; }
#stage img.zoomed.drag { cursor: grabbing; }
#stage.zoom .nav { display: none; }
#zoomInfo { position: absolute; right: 12px; bottom: 10px; font-size: 13px; background: rgba(0,0,0,.6); padding: 3px 9px; border-radius: 6px; display: none; z-index: 2; }
#badge { z-index: 2; }
.nav { position: absolute; top: 0; bottom: 0; width: 18%; background: none; border: 0; color: #fff; font-size: 40px; opacity: 0; cursor: pointer; border-radius: 0; }
.nav:hover { opacity: .6; background: linear-gradient(90deg, rgba(0,0,0,.4), transparent); }
#prev { left: 0; }
#next { right: 0; }
#next:hover { background: linear-gradient(270deg, rgba(0,0,0,.4), transparent); }
#prog { display: none; align-items: center; gap: 8px; font-size: 13px; color: #aaa; }
#bar { width: 220px; height: 10px; background: #2a2a2a; border-radius: 999px; overflow: hidden; cursor: pointer; }
#fill { height: 100%; width: 0; background: linear-gradient(90deg, #2f7d4f, #4fc27f); border-radius: 999px; transition: width .2s; }
#badge.prev { background: #2d5f8a; }
#grid { position: fixed; inset: 0; background: #111; z-index: 5; display: none; flex-direction: column; }
#gridHead { display: flex; gap: 10px; align-items: center; padding: 8px 12px; background: #1b1b1b; border-bottom: 1px solid #2a2a2a; flex-wrap: wrap; }
#gridHead .title { font-weight: 600; font-size: 16px; }
#gridHead .count { color: #aaa; font-size: 14px; }
#gridHead .sp { flex: 1; }
#gridHead button.act { background: #2f7d4f; border-color: #3b9b63; }
#gridScroll { flex: 1; overflow-y: auto; position: relative; }
#gridInner { position: relative; }
.cell { position: absolute; border-radius: 8px; overflow: hidden; background: #1e1e1e; cursor: pointer; border: 3px solid transparent; }
.cell img { width: 100%; height: 100%; object-fit: cover; display: block; }
.cell .vid { width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; font-size: 34px; color: #888; }
.cell .num { position: absolute; left: 4px; bottom: 4px; font-size: 12px; background: rgba(0,0,0,.65); padding: 1px 6px; border-radius: 5px; }
.cell .chk { position: absolute; right: 4px; top: 4px; font-size: 13px; background: #2f7d4f; padding: 1px 7px; border-radius: 999px; }
.cell.prev .chk { background: #2d5f8a; }
.cell.sel, .cell.prev { border-color: #3b9b63; }
.cell.prev { border-color: #3d7fb5; }
.cell.cur { outline: 3px solid #e8b84a; outline-offset: 1px; }
.cell:hover { filter: brightness(1.15); }
#metaWarn { display: none; background: #3a3320; color: #e8c872; border: 1px solid #6b5a2a; font-size: 13px; padding: 5px 10px; }
#metaWarn:hover { background: #4a4128; }
#overlay.info .box { background: #1f1f1f; border-color: #6b5a2a; }
#overlay.info h2 { color: #e8c872; }
#overlay { position: fixed; inset: 0; background: rgba(0,0,0,.75); display: none; align-items: center; justify-content: center; z-index: 10; padding: 20px; }
#overlay .box { background: #2a1414; border: 3px solid #e5484d; border-radius: 16px; max-width: 640px; width: 100%; padding: 28px 32px; box-shadow: 0 20px 60px rgba(0,0,0,.6); }
#overlay h2 { margin: 0 0 16px; font-size: 26px; color: #ff8a80; line-height: 1.25; }
#overlay ul { margin: 0 0 16px; padding-left: 22px; font-size: 17px; line-height: 1.5; }
#overlay li { margin-bottom: 8px; }
#overlay .note { font-size: 14px; color: #ccc; line-height: 1.5; margin: 0 0 8px; }
#overlay .btns { display: flex; gap: 12px; justify-content: flex-end; margin-top: 22px; flex-wrap: wrap; }
#overlay .btns button { font-size: 16px; padding: 12px 20px; }
#overlay .btns button.main { background: #2f7d4f; border-color: #3b9b63; font-weight: 600; }
#msg { font-size: 13px; color: #e8b84a; flex: 1 1 0; min-width: 120px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hint { font-size: 12px; color: #777; }
</style>
</head>
<body>
<div id="app">
  <header>
    <button id="btnSrc">📂 Quellordner laden</button>
    <button id="btnDst">🎯 Zielordner wählen</button>
    <button id="btnJump" disabled>#️⃣ Springe zu …</button>
    <button id="btnGrid" disabled>▦ Übersicht</button>
    <button id="metaWarn" title="Klicken für Details">ℹ️ Datei-Datum nicht übernommen</button>
    <span id="msg"></span>
    <div id="right">
      <div id="prog" title="Klicken, um an diese Stelle zu springen"><div id="bar"><div id="fill"></div></div><span id="pct"></span></div>
      <div id="info"></div>
    </div>
  </header>
  <div id="stage">
    <div id="empty">Lade einen Ordner, um loszulegen.<br>
      <span class="hint">Pfeiltasten ← → blättern · Leertaste / Enter wählt aus (nochmal drücken = wieder abwählen) · G springt zu Nummer · Ü öffnet die Übersicht<br>
      Zoom: Doppelklick oder Mausrad, gezoomt mit der Maus verschieben · 0 = zurück auf ganze Ansicht<br>
      Die Position wird automatisch gemerkt – beim nächsten Laden desselben Ordners geht es dort weiter.</span></div>
    <button class="nav" id="prev" title="Zurück">‹</button>
    <button class="nav" id="next" title="Weiter">›</button>
    <div id="badge">✓ kopiert</div>
    <div id="name"></div>
    <div id="zoomInfo"></div>
  </div>
  <footer>
    <button id="btnPrev">← Zurück</button>
    <button id="btnSel" class="primary" disabled>✓ Auswählen</button>
    <button id="btnNext">Weiter →</button>
  </footer>
</div>

<div id="grid">
  <div id="gridHead">
    <span class="title">▦ Übersicht</span>
    <span class="count" id="gridCount"></span>
    <span class="sp"></span>
    <button id="fAll" class="act">Alle</button>
    <button id="fSel">Nur ausgewählte</button>
    <button id="fOpen">Nur nicht ausgewählte</button>
    <button id="gridClose">✕ Schließen (Esc)</button>
  </div>
  <div id="gridScroll"><div id="gridInner"></div></div>
</div>

<div id="overlay" role="alertdialog" aria-modal="true">
  <div class="box">
    <h2 id="ovTitle"></h2>
    <ul id="ovList"></ul>
    <p class="note" id="ovHint"></p>
    <p class="note" id="ovExif">Gut zu wissen: <b>Aufnahmedatum, Kamera, Blende, Belichtung, GPS</b> (EXIF) stecken in der Bilddatei selbst.
      Jede Kopie wird Byte für Byte mit dem Original verglichen – diese Angaben sind also vollständig erhalten.</p>
    <div class="btns" id="ovBtns"></div>
  </div>
</div>

<script>
(() => {
  const T = '__TOKEN__';
  const $ = id => document.getElementById(id);
  const say = t => { $('msg').textContent = t || ''; $('msg').title = t || ''; };
  const api = (p, b) => fetch(p + '?t=' + T, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {})
  }).then(r => r.json());

  let items = [], idx = 0, srcPath = null, srcSub = false, dstPath = null, gen = 0;
  const isSel = it => it.sel || it.prev;   // in dieser Sitzung kopiert oder schon von früher im Ziel

  // Nach einem Dialog (confirm/prompt) kurz alle Tasten ignorieren: sonst landet das
  // Enter, mit dem der Dialog bestätigt wurde, auf der Seite und kopiert das Bild.
  let keysBlockedUntil = 0;
  const afterDialog = v => { keysBlockedUntil = Date.now() + 400; return v; };
  const ask = (msg, def) => afterDialog(prompt(msg, def));
  const sure = msg => afterDialog(confirm(msg));

  // ---- Metadaten-Warnungen
  const PROBLEM_TEXT = {
    size: 'Die Kopie ist <b>unvollständig</b> – die Dateigröße stimmt nicht mit dem Original überein. Ist der Zielordner voll oder wurde das Laufwerk getrennt?',
    content: 'Die Kopie ist <b>beschädigt</b> – ihr Inhalt weicht vom Original ab. Ist der Zielordner voll oder wurde das Laufwerk getrennt?',
    mtime: 'Das <b>Änderungsdatum</b> wurde nicht übernommen. Programme, die nach Datei-Datum sortieren, zeigen das Bild dann mit dem heutigen Datum.',
    birth: 'Das <b>Erstellungsdatum</b> wurde nicht übernommen. Im Finder bzw. Explorer steht bei „Erstellt“ dann das heutige Datum.',
    xattr: '<b>Zusätzliche Datei-Infos</b> (z.&nbsp;B. Finder-Tags, Farbmarkierungen, Herkunft) wurden nicht übernommen.',
    birth_os: 'Dieses Betriebssystem kann das <b>Erstellungsdatum</b> grundsätzlich nicht setzen (Linux). Änderungsdatum und Aufnahmedatum bleiben erhalten.',
  };
  const DST_HINT = 'Häufige Ursache: ein USB-Stick oder eine externe Festplatte im Format FAT32/exFAT oder ein Netzlaufwerk. ' +
                   'Ein Ordner auf der eingebauten Festplatte speichert normalerweise alles.';
  // Nur ein beschädigter Inhalt ist ein echtes Problem (dann wären auch die EXIF-Daten betroffen).
  // Datei-Datum und Finder-Tags sind reine Dateisystem-Infos: dafür nur ein dezenter Hinweis oben.
  const HARD = new Set(['size', 'content']);
  let soft = new Set();            // für diesen Zielordner bekannte Dateisystem-Lücken
  let overlayOpen = false;

  function warn(title, codes, hint, buttons, info) {
    $('overlay').classList.toggle('info', !!info);
    $('ovExif').style.display = codes.some(c => HARD.has(c)) ? 'none' : '';
    $('ovTitle').textContent = title;
    $('ovList').innerHTML = codes.map(c => '<li>' + (PROBLEM_TEXT[c] || c) + '</li>').join('');
    $('ovHint').textContent = hint || '';
    $('ovHint').style.display = hint ? '' : 'none';
    const box = $('ovBtns');
    box.innerHTML = '';
    overlayOpen = true;
    $('overlay').style.display = 'flex';
    return new Promise(resolve => {
      buttons.forEach(([key, label, main]) => {
        const b = document.createElement('button');
        b.textContent = label;
        if (main) b.className = 'main';
        b.onclick = () => {
          $('overlay').style.display = 'none';
          overlayOpen = false;
          afterDialog();
          resolve(key);
        };
        box.appendChild(b);
      });
    });
  }

  function noteSoft(codes) {
    codes.filter(c => !HARD.has(c) && c !== 'birth_os').forEach(c => soft.add(c));
    $('metaWarn').style.display = soft.size ? 'inline-block' : 'none';
  }
  $('metaWarn').onclick = () => warn('ℹ️ Nur zur Info: Datei-Infos des Finders werden hier nicht übernommen',
                                     [...soft], DST_HINT, [['ok', 'OK', true]], true);

  // Zielordner setzen: vorher mit einer Probekopie prüfen, ob er alle Metadaten speichern kann
  async function setDst(p) {
    say('Prüfe Zielordner …');
    const c = await api('/api/check_dst', { dst: p });
    if (c.error) { say(c.error); return false; }
    soft = new Set();
    noteSoft([]);
    const hard = c.problems.filter(x => HARD.has(x));
    if (hard.length) {
      const choice = await warn('⚠️ In diesen Zielordner lässt sich nicht sauber kopieren', hard,
                                'Die Probekopie war fehlerhaft. Bitte einen anderen Ordner wählen.',
                                [['other', 'Anderen Zielordner wählen', true], ['keep', 'Trotzdem verwenden']]);
      if (choice === 'other') { say(''); return false; }
    }
    noteSoft(c.problems);
    dstPath = p;
    if (c.inside) {
      // Zielordner liegt im Quellordner: neu laden, damit die Kopien nicht selbst in der Liste auftauchen
      const keep = items[idx] && items[idx].name;
      const sel = new Set(items.filter(it => it.sel).map(it => it.name));
      const r = await api('/api/load', { path: srcPath, sub: true, dst: p });
      if (!r.error) {
        applyLoad(r);
        items.forEach(it => { if (sel.has(it.name)) it.sel = true; });
        const k = items.findIndex(it => it.name === keep);
        if (k >= 0) idx = k;
        show();
      }
    }
    const n = await markEarlier();
    say('Ziel: ' + p +
        (n ? ` · ${n} ${n === 1 ? 'Bild liegt' : 'Bilder liegen'} schon dort` : ''));
    savePos();
    refresh();
    return true;
  }

  // Bilder, die (z. B. von einer früheren Sitzung) schon im Ziel liegen, als ausgewählt markieren
  async function markEarlier() {
    if (!items.length || !dstPath) return 0;
    const r = await api('/api/earlier', { dst: dstPath });
    items.forEach(it => { it.prev = false; });
    (r.indices || []).forEach(i => { if (items[i] && !items[i].sel) items[i].prev = true; });
    refresh();
    return (r.indices || []).length;
  }

  async function pickPath(kind) {
    const r = await api('/api/pick', { kind });
    if (r.error === 'nopicker') {
      return ask((kind === 'src' ? 'Quellordner' : 'Zielordner') + ' (voller Pfad):') || null;
    }
    return r.path;
  }

  $('btnSrc').onclick = async () => {
    const p = await pickPath('src');
    if (!p) return;
    let r = await api('/api/load', { path: p, dst: dstPath });
    if (r.error) { say(r.error); return; }
    srcSub = false;
    if (r.subcount > 0 && sure(`In Unterordnern liegen noch ${r.subcount} weitere Bilder/Videos` +
                               (r.files.length ? ` (direkt im Ordner: ${r.files.length}).` : '.') +
                               '\n\nUnterordner mit einbeziehen?')) {
      r = await api('/api/load', { path: p, sub: true, dst: dstPath });
      if (r.error) { say(r.error); return; }
      srcSub = true;
    }
    srcPath = p;
    applyLoad(r);
    const res = r.resume;
    if (res && res.idx > 0 && sure(`Beim letzten Mal warst du bei Bild ${res.idx + 1} von ${items.length}.\nDort weitermachen?`)) {
      idx = res.idx;
      show();
      if (res.dst && !dstPath) await setDst(res.dst);
      return;
    }
    show();
  };

  function applyLoad(r) {
    items = r.files.map(f => ({ ...f, sel: false, prev: false }));
    gen = r.gen;
    idx = 0;
    if (dstPath) markEarlier();
    say(items.length ? (srcSub ? 'Mit Unterordnern geladen.' : '')
                     : 'Keine Bilder oder Videos im Ordner gefunden.');
  }

  $('btnDst').onclick = async () => {
    for (;;) {                     // so lange fragen, bis ein Ordner passt oder abgebrochen wird
      const p = await pickPath('dst');
      if (!p || await setDst(p)) return;
    }
  };

  function show() {
    const stage = $('stage');
    stage.querySelectorAll('img,video').forEach(n => n.remove());
    $('empty').style.display = items.length ? 'none' : '';
    $('btnSel').disabled = $('btnJump').disabled = $('btnGrid').disabled = !items.length;
    if (!items.length) { $('badge').style.display = 'none'; $('name').textContent = ''; refresh(); return; }
    const it = items[idx];
    const el = document.createElement(it.video ? 'video' : 'img');
    el.src = '/media/' + idx + '?t=' + T;
    if (it.video) { el.controls = true; el.autoplay = true; el.loop = true; el.muted = true; }
    el.onerror = () => say('Dieses Format kann der Browser nicht anzeigen: ' + it.name);
    stage.insertBefore(el, $('empty'));
    $('name').textContent = it.name;
    if (!it.video) el.classList.add('zoomable');
    resetZoom();
    if (!it.video) {
      el.onload = () => { if (el.naturalWidth <= el.clientWidth) el.classList.remove('zoomable'); };
      api('/api/info', { i: idx }).then(r => {
        if (r.i !== idx || !r.exif || !r.exif.length) return;
        $('name').innerHTML = '';
        const ex = document.createElement('div');
        ex.id = 'exif';
        ex.textContent = r.exif.join(' · ');
        $('name').append(ex, it.name);
      });
    }
    savePos();
    refresh();
  }

  // ---- Zoom: Mausrad / Doppelklick, gezoomt mit der Maus verschieben
  let zs = 1, ztx = 0, zty = 0, drag = null;
  const zImg = () => $('stage').querySelector('img.zoomable');
  function applyZoom(el) {
    el = el || zImg();
    if (!el) return;
    const on = zs > 1.001;
    if (!on) { zs = 1; ztx = 0; zty = 0; }
    el.style.transform = on ? `translate(${ztx}px, ${zty}px) scale(${zs})` : '';
    el.classList.toggle('zoomed', on);
    $('stage').classList.toggle('zoom', on);
    $('zoomInfo').style.display = on ? 'block' : 'none';
    if (on && el.naturalWidth) $('zoomInfo').textContent = Math.round(zs * el.clientWidth / el.naturalWidth * 100) + ' %  · 0 = zurück';
  }
  function resetZoom() {           // Zustand immer zurücksetzen, auch wenn (noch) kein zoombares Bild da ist
    zs = 1; ztx = 0; zty = 0; drag = null;
    $('stage').classList.remove('zoom');
    $('zoomInfo').style.display = 'none';
    applyZoom();
  }
  function zoomAt(el, cx, cy, ns) {
    ns = Math.min(Math.max(ns, 1), 12);
    const r = el.getBoundingClientRect();
    const ox = r.left - ztx, oy = r.top - zty;          // Lage ohne Verschiebung
    const ux = (cx - ox - ztx) / zs, uy = (cy - oy - zty) / zs;
    ztx = cx - ox - ux * ns;
    zty = cy - oy - uy * ns;
    zs = ns;
    applyZoom(el);
  }
  $('stage').addEventListener('wheel', e => {
    const el = zImg();
    if (!el) return;
    e.preventDefault();
    zoomAt(el, e.clientX, e.clientY, zs * (e.deltaY < 0 ? 1.25 : 0.8));
  }, { passive: false });
  $('stage').addEventListener('dblclick', e => {
    const el = zImg();
    if (!el || e.target !== el) return;
    if (zs > 1.001) resetZoom();
    else zoomAt(el, e.clientX, e.clientY, Math.max(2, el.naturalWidth / el.clientWidth));  // 100 %
  });
  $('stage').addEventListener('mousedown', e => {
    const el = zImg();
    if (!el || zs <= 1.001 || e.target !== el) return;
    e.preventDefault();
    drag = { x: e.clientX - ztx, y: e.clientY - zty, el };
    el.classList.add('drag');
  });
  addEventListener('mousemove', e => {
    if (!drag) return;
    ztx = e.clientX - drag.x;
    zty = e.clientY - drag.y;
    applyZoom(drag.el);
  });
  addEventListener('mouseup', () => { if (drag) { drag.el.classList.remove('drag'); drag = null; } });

  let posTimer = null;
  function savePos() {             // kurz verzögert, damit schnelles Blättern nicht dauernd schreibt
    if (!items.length) return;
    clearTimeout(posTimer);
    posTimer = setTimeout(() => api('/api/pos', { i: idx, dst: dstPath }), 300);
  }

  function jump() {
    if (!items.length) return;
    const v = ask(`Zu welchem Bild springen? (1 – ${items.length})`, idx + 1);
    if (v === null) return;
    const n = parseInt(v, 10);
    if (!(n >= 1 && n <= items.length)) { say('Ungültige Nummer: ' + v); return; }
    idx = n - 1;
    say('');
    show();
  }
  $('btnJump').onclick = jump;
  $('bar').onclick = e => {        // Klick auf den Balken springt an die Stelle
    if (!items.length) return;
    const r = e.currentTarget.getBoundingClientRect();
    idx = Math.min(items.length - 1, Math.max(0, Math.floor((e.clientX - r.left) / r.width * items.length)));
    show();
  };

  function refresh() {
    const n = items.filter(isSel).length;
    $('info').textContent = items.length
      ? `${idx + 1} / ${items.length} · ${n} kopiert` + (dstPath ? ' → ' + dstPath.split('/').pop() : '')
      : '';
    $('prog').style.display = items.length ? 'flex' : 'none';
    if (items.length) {
      const pct = (idx + 1) / items.length * 100;
      $('fill').style.width = pct + '%';
      $('pct').textContent = (pct < 10 ? pct.toFixed(1) : Math.floor(pct)) + ' %';
    }
    const it = items[idx], on = !!(it && it.sel), prev = !!(it && it.prev && !it.sel);
    $('badge').style.display = on || prev ? 'block' : 'none';
    $('badge').textContent = prev ? '✓ schon im Ziel' : '✓ kopiert';
    $('badge').classList.toggle('prev', prev);
    $('btnSel').textContent = on ? '✗ Abwählen' : prev ? '✓ Schon im Ziel' : '✓ Auswählen';
    $('btnSel').classList.toggle('on', on);
  }

  const go = d => { if (!items.length) return; idx = (idx + d + items.length) % items.length; show(); };
  $('btnPrev').onclick = $('prev').onclick = () => go(-1);
  $('btnNext').onclick = $('next').onclick = () => go(1);

  let busy = false;
  async function toggle() {
    if (!items.length || busy) return;
    busy = true;
    try { await toggleNow(); } finally { busy = false; }
  }

  async function toggleNow() {
    const i = idx, it = items[i];
    if (it.prev && !it.sel) {
      say('Dieses Bild liegt schon im Zielordner (von einem früheren Durchgang). Zum Entfernen bitte dort im Finder löschen.');
      return;
    }
    if (!it.sel) {
      if (!dstPath) { say('Bitte zuerst einen Zielordner wählen.'); return; }
      const r = await api('/api/copy', { i, dst: dstPath });
      if (r.error) { say('Fehler: ' + r.error); return; }
      if (r.existing) {
        it.prev = true;
        say('Liegt schon im Zielordner: ' + r.name + ' – nicht noch einmal kopiert.');
        refresh();
        return;
      }
      it.sel = true;
      refresh();
      noteSoft(r.problems);
      const hard = r.problems.filter(c => HARD.has(c));
      if (hard.length) {
        const choice = await warn('⚠️ Achtung: Die Kopie dieses Bildes ist fehlerhaft', hard,
                                  'Datei: ' + r.name + ' · Am besten löschen und noch einmal kopieren.',
                                  [['undo', 'Kopie wieder löschen', true], ['keep', 'Kopie trotzdem behalten']]);
        if (choice === 'undo') {
          await api('/api/undo', { i });
          it.sel = false;
          say('Kopie wieder entfernt.');
          refresh();
          return;
        }
      }
      say('Kopiert: ' + r.name + (hard.length ? ' ⚠️ fehlerhaft' : ''));
    } else {
      await api('/api/undo', { i });
      it.sel = false;
      say('Kopie wieder entfernt.');
    }
    refresh();
  }
  $('btnSel').onclick = toggle;

  // ---- Übersicht (zeichnet nur die sichtbaren Zeilen, damit auch 13 000 Bilder flüssig laufen)
  const CELL = 168, GAP = 8;
  let gridOpen = false, filter = 'all', view = [];
  const scroller = $('gridScroll'), inner = $('gridInner');

  function gridLayout() {
    const w = scroller.clientWidth - GAP;
    const cols = Math.max(1, Math.floor(w / (CELL + GAP)));
    const size = Math.floor(w / cols) - GAP;
    return { cols, size, row: size + GAP };
  }

  function openGrid() {
    if (!items.length) return;
    gridOpen = true;
    $('grid').style.display = 'flex';
    setFilter(filter, true);
  }

  function closeGrid() {
    gridOpen = false;
    $('grid').style.display = 'none';
    inner.innerHTML = '';
  }

  function setFilter(f, scrollToCurrent) {
    filter = f;
    view = items.map((it, i) => i).filter(i =>
      f === 'all' || (f === 'sel' ? isSel(items[i]) : !isSel(items[i])));
    ['fAll', 'fSel', 'fOpen'].forEach(id => $(id).classList.toggle('act', id === { all: 'fAll', sel: 'fSel', open: 'fOpen' }[f]));
    const n = items.filter(isSel).length;
    $('gridCount').textContent = `${items.length} Bilder · ${n} ausgewählt` + (f === 'all' ? '' : ` · ${view.length} angezeigt`);
    const L = gridLayout();
    inner.style.height = Math.ceil(view.length / L.cols) * L.row + GAP + 'px';
    if (scrollToCurrent) {
      let pos = view.indexOf(idx);
      if (pos < 0) pos = view.findIndex(i => i > idx);
      scroller.scrollTop = pos < 0 ? 0 : Math.max(0, Math.floor(pos / L.cols) * L.row - scroller.clientHeight / 2 + L.row / 2);
    } else {
      scroller.scrollTop = 0;
    }
    inner.innerHTML = '';
    drawGrid();
  }

  function drawGrid() {
    if (!gridOpen) return;
    const L = gridLayout();
    inner.style.height = Math.ceil(view.length / L.cols) * L.row + GAP + 'px';
    const first = Math.max(0, Math.floor(scroller.scrollTop / L.row) - 2);
    const last = Math.min(Math.ceil(view.length / L.cols), Math.ceil((scroller.scrollTop + scroller.clientHeight) / L.row) + 2);
    const keep = new Set();
    for (let r = first; r < last; r++) {
      for (let c = 0; c < L.cols; c++) {
        const p = r * L.cols + c;
        if (p >= view.length) break;
        const i = view[p], it = items[i], key = 'c' + i;
        keep.add(key);
        let el = inner.querySelector('[data-k="' + key + '"]');
        if (!el) {
          el = document.createElement('div');
          el.className = 'cell';
          el.dataset.k = key;
          el.innerHTML = (it.video ? '<div class="vid">🎬</div>'
                                   : `<img loading="lazy" decoding="async" src="/thumb/${gen}/${i}?t=${T}" alt="">`) +
                         `<span class="num">${i + 1}</span><span class="chk">✓</span>`;
          el.title = it.name;
          el.onclick = () => { idx = i; closeGrid(); show(); };
          inner.appendChild(el);
        }
        el.style.cssText = `left:${GAP + c * L.row}px;top:${GAP + r * L.row}px;width:${L.size}px;height:${L.size}px`;
        el.classList.toggle('sel', !!it.sel);
        el.classList.toggle('prev', !!(it.prev && !it.sel));
        el.classList.toggle('cur', i === idx);
        el.querySelector('.chk').style.display = isSel(it) ? '' : 'none';
      }
    }
    inner.querySelectorAll('.cell').forEach(el => { if (!keep.has(el.dataset.k)) el.remove(); });
  }

  let drawPending = false;
  const scheduleDraw = () => {
    if (drawPending) return;
    drawPending = true;
    requestAnimationFrame(() => { drawPending = false; drawGrid(); });
  };
  scroller.addEventListener('scroll', scheduleDraw);
  addEventListener('resize', () => { if (gridOpen) { inner.innerHTML = ''; drawGrid(); } });
  $('btnGrid').onclick = openGrid;
  $('gridClose').onclick = closeGrid;
  $('fAll').onclick = () => setFilter('all');
  $('fSel').onclick = () => setFilter('sel');
  $('fOpen').onclick = () => setFilter('open');

  addEventListener('keydown', e => {
    if (overlayOpen || Date.now() < keysBlockedUntil) { e.preventDefault(); return; }
    if (gridOpen) {
      if (e.key === 'Escape' || e.key === 'ü' || e.key === 'Ü' || e.key === 'u' || e.key === 'U') { closeGrid(); e.preventDefault(); }
      return;
    }
    if (e.key === 'ü' || e.key === 'Ü' || e.key === 'u' || e.key === 'U') { openGrid(); e.preventDefault(); return; }
    if (e.key === 'ArrowLeft') { go(-1); e.preventDefault(); }
    else if (e.key === 'ArrowRight') { go(1); e.preventDefault(); }
    else if (e.key === ' ' || e.key === 'Enter') { if (!e.repeat) toggle(); e.preventDefault(); }  // gedrückt halten = nur einmal
    else if (e.key === 'g' || e.key === 'G') { jump(); e.preventDefault(); }
    else if (e.key === '0') { resetZoom(); e.preventDefault(); }
    else if (e.key === '+' || e.key === '-') {
      const el = zImg();
      if (el) {
        const r = $('stage').getBoundingClientRect();
        zoomAt(el, r.left + r.width / 2, r.top + r.height / 2, zs * (e.key === '+' ? 1.25 : 0.8));
      }
      e.preventDefault();
    }
  });
})();
</script>
</body>
</html>
'''


# ---------------------------------------------------------------- Selbsttest

def _fs_type(path):
    try:
        if IS_MAC:
            out = subprocess.run(['mount'], capture_output=True, text=True).stdout
            best = ('', '?')
            for line in out.splitlines():      # "/dev/disk3s1 on /System/Volumes/Data (apfs, local, ...)"
                m = re.match(r'.+? on (.+) \(([^,)]+)', line)
                if m and (path + '/').startswith(m.group(1).rstrip('/') + '/') and len(m.group(1)) > len(best[0]):
                    best = (m.group(1), m.group(2))
            return f'{best[1]} (eingehängt unter {best[0]})'
        if sys.platform.startswith('linux'):
            return subprocess.run(['findmnt', '-no', 'FSTYPE', '-T', path],
                                  capture_output=True, text=True).stdout.strip() or '?'
    except OSError:
        pass
    return '?'


def _fmt_time(t):
    return '–' if t is None else time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(t))


def selftest(dst_dir):
    """Probekopie mit altem Datum, Finder-Tag und Zusatzattribut; druckt einen Bericht zum Weitergeben."""
    import platform
    import plistlib
    dst_dir = os.path.abspath(os.path.expanduser(dst_dir))
    print('=== Bildsortierer Selbsttest ===')
    print('System :', platform.platform(), '| Python', platform.python_version())
    print('Ziel   :', dst_dir)
    if not os.path.isdir(dst_dir):
        print('FEHLER : Ordner gibt es nicht.')
        return 1
    print('Format :', _fs_type(dst_dir))
    method = 'shutil.copy2'
    if IS_MAC:
        try:
            _mac_lib()
            method = 'macOS copyfile (COPYFILE_ALL)'
        except OSError as e:
            method = f'shutil.copy2 – copyfile nicht ladbar: {e}'
    print('Kopie  :', method)

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, 'selbsttest.jpg')
        with open(src, 'wb') as f:
            f.write(b'\xff\xd8\xff\xd9' * 1000)
        old = time.mktime((2005, 6, 15, 12, 0, 0, 0, 0, -1))
        os.utime(src, (old, old))
        if IS_WIN:
            _win_set_birth(src, old)
        os.utime(src, (old, old + 3600))
        attrs = []
        if set_test_xattr(src):
            attrs.append('Testattribut')
        if IS_MAC:                                 # roter Finder-Tag
            v = plistlib.dumps(['Rot\n6'], fmt=plistlib.FMT_BINARY)
            if _mac_lib().setxattr(os.fsencode(src), b'com.apple.metadata:_kMDItemUserTags', v, len(v), 0, 0) == 0:
                attrs.append('Finder-Tag „Rot“')
        print('Quelle :', ', '.join(attrs) or 'keine Zusatzattribute setzbar')

        target = os.path.join(dst_dir, unique_name(dst_dir, '.bildsortierer-selbsttest.jpg'))
        try:
            problems = copy_preserve(src, target)
            s, d = os.stat(src), os.stat(target)
            print()
            print(f'{"":16}{"Original":22}Kopie')
            print(f'{"Größe":16}{s.st_size:<22}{d.st_size}')
            print(f'{"Geändert":16}{_fmt_time(s.st_mtime):22}{_fmt_time(d.st_mtime)}')
            print(f'{"Erstellt":16}{_fmt_time(birth_time(s)):22}{_fmt_time(birth_time(d))}')
            print(f'{"Attribute":16}{", ".join(sorted(list_xattrs(src) or [])) or "–"}')
            print(f'{"":16}→ {", ".join(sorted(list_xattrs(target) or [])) or "–"}')
        except OSError as e:
            print('FEHLER beim Kopieren:', e)
            return 1
        finally:
            if os.path.exists(target):
                os.remove(target)
    if birth_time(os.stat(dst_dir)) is None:
        problems.append('birth_os')
    print()
    if problems:
        print('ERGEBNIS: ✗ Nicht vollständig:', ', '.join(problems))
    else:
        print('ERGEBNIS: ✓ Alle Metadaten werden übernommen.')
    return 1 if problems else 0


def _copy_xattrs(src, dst):
    """Nur die erweiterten Attribute (Finder-Tags usw.) übertragen, Inhalt bleibt unberührt."""
    if IS_MAC:
        import ctypes
        lib = _mac_lib()
        if lib.copyfile(os.fsencode(src), os.fsencode(dst), None, 0x4) != 0:   # COPYFILE_XATTR
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), dst)
    elif hasattr(os, 'listxattr'):
        for n in os.listxattr(src):
            os.setxattr(dst, n, os.getxattr(src, n))


def repair(src_dir, dst_dir):
    """Metadaten früher kopierter Bilder nachträglich vom Original übernehmen.
    Angefasst werden nur Dateien, die im Ziel mit gleichem Namen liegen und Byte für Byte gleich sind."""
    for d in (src_dir, dst_dir):
        if not os.path.isdir(d):
            print('Ordner nicht gefunden:', d)
            return 1
    if os.path.realpath(src_dir) == os.path.realpath(dst_dir):
        print('Quelle und Ziel sind derselbe Ordner.')
        return 1
    there = set(os.listdir(dst_dir))
    names = [n for n in list_media(src_dir) if n in there]
    print(f'=== Metadaten nachziehen ===\nQuelle: {src_dir}\nZiel  : {dst_dir}')
    print(f'{len(names)} Dateien liegen mit gleichem Namen in beiden Ordnern. Prüfe ...\n')
    ok = fixed = 0
    different, still, failed = [], {}, []
    for i, name in enumerate(names, 1):
        a, b = os.path.join(src_dir, name), os.path.join(dst_dir, name)
        try:
            probs = check_copy(a, b)
            if 'size' in probs or 'content' in probs:
                different.append(name)              # anderes Bild mit gleichem Namen: nicht anfassen
            elif not probs:
                ok += 1
            else:
                st = os.stat(a)
                if 'xattr' in probs:
                    try:
                        _copy_xattrs(a, b)
                    except OSError:
                        pass
                os.utime(b, (st.st_atime, st.st_mtime))
                if birth_time(st) is not None:
                    _set_birth(b, birth_time(st), st)
                rest = [p for p in check_copy(a, b) if p != 'birth_os']
                if rest:
                    for p in rest:
                        still[p] = still.get(p, 0) + 1
                else:
                    fixed += 1
        except OSError as e:
            failed.append(f'{name}: {e.strerror or e}')
        if i % 100 == 0 or i == len(names):
            print(f'\r  {i}/{len(names)}', end='', flush=True)
    print('\n')
    print(f'✓ schon in Ordnung : {ok}')
    print(f'✓ repariert        : {fixed}')
    labels = {'mtime': 'Änderungsdatum', 'birth': 'Erstellungsdatum', 'xattr': 'Finder-Tags/Attribute'}
    for p, n in still.items():
        print(f'✗ {labels.get(p, p)} ließ sich nicht setzen: {n}')
    if different:
        print(f'! {len(different)} Dateien heißen gleich, sind aber andere Bilder (nicht angefasst), z. B.:')
        for n in different[:5]:
            print('    ', n)
    if failed:
        print(f'✗ {len(failed)} Fehler, z. B.:')
        for f in failed[:5]:
            print('    ', f)
    return 0 if not still and not failed else 1


def make_starter():
    """Legt auf dem Schreibtisch eine Datei an, die das Programm per Doppelklick startet."""
    script = os.path.abspath(__file__)
    py = sys.executable or 'python3'
    desk = os.path.expanduser('~/Desktop')
    if not os.path.isdir(desk):
        desk = os.path.expanduser('~')
    if IS_WIN:
        path = os.path.join(desk, 'Bildsortierer.bat')
        body = (f'@echo off\r\n"{py}" "{script}"\r\n'
                'if errorlevel 1 pause\r\n')
    else:
        path = os.path.join(desk, 'Bildsortierer.command' if IS_MAC else 'bildsortierer.sh')
        q = lambda x: "'" + x.replace("'", "'\\''") + "'"
        body = ('#!/bin/bash\n'
                f'S={q(script)}\n'
                'if [ ! -f "$S" ]; then\n'
                '  echo "bildsortierer.py nicht gefunden: $S"\n'
                '  echo "Wurde die Datei verschoben? Dann dort einmal --starter ausfuehren."\n'
                '  read -r -p "Enter zum Schliessen"; exit 1\n'
                'fi\n'
                f'exec {q(py)} "$S"\n')
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(body)
    if not IS_WIN:
        os.chmod(path, 0o755)
    print('Starter angelegt:', path)
    print('Ab jetzt reicht ein Doppelklick darauf.')
    print('Wichtig: bildsortierer.py nicht verschieben (sonst --starter nochmal ausführen).')
    return 0


HELP = """Bildsortierer – Fotos durchblättern und eine Auswahl mit Metadaten kopieren.

  python3 bildsortierer.py                              Programm starten (öffnet den Browser)
  python3 bildsortierer.py --starter                    Doppelklick-Starter auf dem Schreibtisch anlegen
  python3 bildsortierer.py --selbsttest [ZIELORDNER]    prüfen, ob der Zielordner alle Metadaten speichert
  python3 bildsortierer.py --reparieren QUELLE ZIEL     Metadaten früher kopierter Bilder nachziehen
  python3 bildsortierer.py --help                       diese Hilfe

Englische Aliase: --launcher, --selftest, --repair"""


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('-h', '--help', '--hilfe'):
        print(HELP)
        return
    if len(sys.argv) > 1 and sys.argv[1] in ('--selbsttest', '--selftest'):
        default = os.path.expanduser('~/Desktop')
        sys.exit(selftest(sys.argv[2] if len(sys.argv) > 2 else
                          default if os.path.isdir(default) else os.path.expanduser('~')))
    if len(sys.argv) > 1 and sys.argv[1] in ('--reparieren', '--repair'):
        if len(sys.argv) != 4:
            print('Aufruf: python3 bildsortierer.py --reparieren QUELLORDNER ZIELORDNER')
            sys.exit(2)
        sys.exit(repair(sys.argv[2], sys.argv[3]))
    if len(sys.argv) > 1 and sys.argv[1] in ('--starter', '--launcher'):
        sys.exit(make_starter())
    if len(sys.argv) > 1:
        print('Unbekannte Option:', sys.argv[1], '\n')
        print(HELP)
        sys.exit(2)
    global TOKEN
    TOKEN = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    url = f'http://127.0.0.1:{server.server_address[1]}/?t={TOKEN}'
    print('Bildsortierer läuft:', url)
    print('Beenden: dieses Fenster schließen (oder Strg+C).')
    print('Die Position wird automatisch gemerkt.')
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nBeendet.')
    finally:
        if THUMB_DIR:
            shutil.rmtree(THUMB_DIR, ignore_errors=True)


if __name__ == '__main__':
    main()
