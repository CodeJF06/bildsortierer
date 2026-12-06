#!/usr/bin/env python3
"""Bildsortierer – Ordner laden, groß durchblättern, Auswahl in Zielordner kopieren.

Start:  python3 bildsortierer.py
Die Oberfläche öffnet sich im Browser (Chrome, Firefox, Safari ...).
Kopiert wird durch dieses Skript, dadurch bleiben Datums- und Datei-Metadaten
(Änderungsdatum, auf dem Mac auch Erstellungsdatum und erweiterte Attribute) erhalten.
Nur Python-Standardbibliothek, keine Installation nötig.
"""
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

EXT = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp', '.svg', '.heic', '.heif',
       '.tif', '.tiff', '.mp4', '.mov', '.m4v', '.webm', '.mkv', '.ogv'}
VIDEO = {'.mp4', '.mov', '.m4v', '.webm', '.mkv', '.ogv'}

TOKEN = ''
STATE_FILE = os.path.expanduser('~/.bildsortierer.json')
_state_lock = threading.Lock()


class State:
    src = None
    files = []
    copied = {}      # index -> Zielpfad (nur was dieses Programm selbst kopiert hat)


S = State()


# ---------------------------------------------------------------- Dateien

def natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', name)]


def list_media(folder):
    names = [n for n in os.listdir(folder)
             if os.path.isfile(os.path.join(folder, n))
             and not n.startswith('.')
             and os.path.splitext(n)[1].lower() in EXT]
    return sorted(names, key=natural_key)


def unique_name(folder, name):
    base, ext = os.path.splitext(name)
    n, i = name, 1
    while os.path.exists(os.path.join(folder, n)):
        n = f'{base} ({i}){ext}'
        i += 1
    return n


def copy_preserve(src, dst):
    """Kopiert Datei samt Metadaten. Gibt True zurück, wenn auch das Erstellungsdatum stimmt."""
    shutil.copy2(src, dst)            # Inhalt, Änderungsdatum, Rechte, xattrs (macOS)
    st = os.stat(src)
    birth = getattr(st, 'st_birthtime', None)
    if birth is None:                 # z. B. Linux: kein Erstellungsdatum lesbar
        return True
    try:
        # macOS zieht das Erstellungsdatum zurück, wenn die mtime früher liegt als es.
        os.utime(dst, (birth, birth))
        os.utime(dst, (st.st_atime, st.st_mtime))
        if abs(os.stat(dst).st_birthtime - birth) > 1:
            setfile = shutil.which('SetFile')      # Teil der Xcode Command Line Tools
            if setfile:
                subprocess.run([setfile, '-d',
                                time.strftime('%m/%d/%Y %H:%M:%S', time.localtime(birth)), dst],
                               check=False, capture_output=True)
        return abs(os.stat(dst).st_birthtime - birth) <= 1
    except OSError:
        return False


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
        else:
            self.send_error(404)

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
                S.src, S.files, S.copied = folder, list_media(folder), {}
                return self._json({
                    'files': [{'name': f, 'video': os.path.splitext(f)[1].lower() in VIDEO}
                              for f in S.files],
                    'resume': resume_info(folder, S.files)})
            if route == '/api/pos':
                i = int(data['i'])
                if S.src and 0 <= i < len(S.files):
                    dst = data.get('dst')
                    save_progress(S.src, i, S.files[i], str(dst) if dst else None)
                return self._json({'ok': True})
            if route == '/api/copy':
                i = int(data['i'])
                dst_dir = os.path.abspath(os.path.expanduser(str(data.get('dst', ''))))
                if not os.path.isdir(dst_dir):
                    return self._json({'error': 'Zielordner nicht gefunden'})
                src = os.path.join(S.src, S.files[i])
                if os.path.dirname(os.path.abspath(src)) == dst_dir:
                    return self._json({'error': 'Quelle und Ziel sind derselbe Ordner'})
                name = unique_name(dst_dir, S.files[i])
                target = os.path.join(dst_dir, name)
                dates_ok = copy_preserve(src, target)
                S.copied[i] = target
                return self._json({'name': name, 'dates_ok': dates_ok})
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
#name { position: absolute; left: 12px; bottom: 10px; font-size: 13px; color: #bbb; background: rgba(0,0,0,.55); padding: 3px 8px; border-radius: 6px; max-width: 70%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nav { position: absolute; top: 0; bottom: 0; width: 18%; background: none; border: 0; color: #fff; font-size: 40px; opacity: 0; cursor: pointer; border-radius: 0; }
.nav:hover { opacity: .6; background: linear-gradient(90deg, rgba(0,0,0,.4), transparent); }
#prev { left: 0; }
#next { right: 0; }
#next:hover { background: linear-gradient(270deg, rgba(0,0,0,.4), transparent); }
#prog { display: none; align-items: center; gap: 8px; font-size: 13px; color: #aaa; }
#bar { width: 220px; height: 10px; background: #2a2a2a; border-radius: 999px; overflow: hidden; cursor: pointer; }
#fill { height: 100%; width: 0; background: linear-gradient(90deg, #2f7d4f, #4fc27f); border-radius: 999px; transition: width .2s; }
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
    <span id="msg"></span>
    <div id="right">
      <div id="prog" title="Klicken, um an diese Stelle zu springen"><div id="bar"><div id="fill"></div></div><span id="pct"></span></div>
      <div id="info"></div>
    </div>
  </header>
  <div id="stage">
    <div id="empty">Lade einen Ordner, um loszulegen.<br>
      <span class="hint">Pfeiltasten ← → blättern · Leertaste / Enter wählt aus (nochmal drücken = wieder abwählen) · G springt zu Nummer<br>
      Die Position wird automatisch gemerkt – beim nächsten Laden desselben Ordners geht es dort weiter.</span></div>
    <button class="nav" id="prev" title="Zurück">‹</button>
    <button class="nav" id="next" title="Weiter">›</button>
    <div id="badge">✓ kopiert</div>
    <div id="name"></div>
  </div>
  <footer>
    <button id="btnPrev">← Zurück</button>
    <button id="btnSel" class="primary" disabled>✓ Auswählen</button>
    <button id="btnNext">Weiter →</button>
  </footer>
</div>

<script>
(() => {
  const T = '__TOKEN__';
  const $ = id => document.getElementById(id);
  const say = t => { $('msg').textContent = t || ''; $('msg').title = t || ''; };
  const api = (p, b) => fetch(p + '?t=' + T, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {})
  }).then(r => r.json());

  let items = [], idx = 0, srcPath = null, dstPath = null;

  // Nach einem Dialog (confirm/prompt) kurz alle Tasten ignorieren: sonst landet das
  // Enter, mit dem der Dialog bestätigt wurde, auf der Seite und kopiert das Bild.
  let keysBlockedUntil = 0;
  const afterDialog = v => { keysBlockedUntil = Date.now() + 400; return v; };
  const ask = (msg, def) => afterDialog(prompt(msg, def));
  const sure = msg => afterDialog(confirm(msg));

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
    const r = await api('/api/load', { path: p });
    if (r.error) { say(r.error); return; }
    srcPath = p;
    items = r.files.map(f => ({ ...f, sel: false }));
    idx = 0;
    say(items.length ? '' : 'Keine Bilder oder Videos im Ordner gefunden.');
    const res = r.resume;
    if (res && res.idx > 0 && sure(`Beim letzten Mal warst du bei Bild ${res.idx + 1} von ${items.length}.\nDort weitermachen?`)) {
      idx = res.idx;
      if (res.dst && !dstPath) { dstPath = res.dst; }
      say('Weiter bei Bild ' + (idx + 1) + (res.dst ? ' · Ziel: ' + res.dst : ''));
    }
    show();
  };

  $('btnDst').onclick = async () => {
    const p = await pickPath('dst');
    if (!p) return;
    dstPath = p;
    say('Ziel: ' + p);
    savePos();
    refresh();
  };

  function show() {
    const stage = $('stage');
    stage.querySelectorAll('img,video').forEach(n => n.remove());
    $('empty').style.display = items.length ? 'none' : '';
    $('btnSel').disabled = $('btnJump').disabled = !items.length;
    if (!items.length) { $('badge').style.display = 'none'; $('name').textContent = ''; refresh(); return; }
    const it = items[idx];
    const el = document.createElement(it.video ? 'video' : 'img');
    el.src = '/media/' + idx + '?t=' + T;
    if (it.video) { el.controls = true; el.autoplay = true; el.loop = true; el.muted = true; }
    el.onerror = () => say('Dieses Format kann der Browser nicht anzeigen: ' + it.name);
    stage.insertBefore(el, $('empty'));
    $('name').textContent = it.name;
    savePos();
    refresh();
  }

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
    const n = items.filter(i => i.sel).length;
    $('info').textContent = items.length
      ? `${idx + 1} / ${items.length} · ${n} kopiert` + (dstPath ? ' → ' + dstPath.split('/').pop() : '')
      : '';
    $('prog').style.display = items.length ? 'flex' : 'none';
    if (items.length) {
      const pct = (idx + 1) / items.length * 100;
      $('fill').style.width = pct + '%';
      $('pct').textContent = (pct < 10 ? pct.toFixed(1) : Math.floor(pct)) + ' %';
    }
    const on = !!(items[idx] && items[idx].sel);
    $('badge').style.display = on ? 'block' : 'none';
    $('btnSel').textContent = on ? '✗ Abwählen' : '✓ Auswählen';
    $('btnSel').classList.toggle('on', on);
  }

  const go = d => { if (!items.length) return; idx = (idx + d + items.length) % items.length; show(); };
  $('btnPrev').onclick = $('prev').onclick = () => go(-1);
  $('btnNext').onclick = $('next').onclick = () => go(1);

  async function toggle() {
    if (!items.length) return;
    const it = items[idx];
    if (!it.sel) {
      if (!dstPath) { say('Bitte zuerst einen Zielordner wählen.'); return; }
      const r = await api('/api/copy', { i: idx, dst: dstPath });
      if (r.error) { say('Fehler: ' + r.error); return; }
      it.sel = true;
      say('Kopiert: ' + r.name + (r.dates_ok ? '' : ' (Erstellungsdatum konnte nicht übernommen werden)'));
    } else {
      await api('/api/undo', { i: idx });
      it.sel = false;
      say('Kopie wieder entfernt.');
    }
    refresh();
  }
  $('btnSel').onclick = toggle;

  addEventListener('keydown', e => {
    if (Date.now() < keysBlockedUntil) { e.preventDefault(); return; }
    if (e.key === 'ArrowLeft') { go(-1); e.preventDefault(); }
    else if (e.key === 'ArrowRight') { go(1); e.preventDefault(); }
    else if (e.key === ' ' || e.key === 'Enter') { if (!e.repeat) toggle(); e.preventDefault(); }  // gedrückt halten = nur einmal
    else if (e.key === 'g' || e.key === 'G') { jump(); e.preventDefault(); }
  });
})();
</script>
</body>
</html>
'''


def main():
    global TOKEN
    TOKEN = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    url = f'http://127.0.0.1:{server.server_address[1]}/?t={TOKEN}'
    print('Bildsortierer läuft:', url)
    print('Beenden mit Strg+C. Die Position wird automatisch gemerkt.')
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nBeendet.')


if __name__ == '__main__':
    main()
