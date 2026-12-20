"""
Clip-Editor des Replay-Recorders (nur in der Plus-Variante enthalten).

- Läuft als eigener Prozess (Replay-Recorder.exe --editor [Clip]), damit die Aufnahme
  davon nie beeinträchtigt wird, auch nicht bei einem Absturz.
- Die Oberfläche (Ordner editor_ui) ist eine lokale Webseite, die in einem Edge-App-Fenster
  ohne Browserleiste angezeigt wird. Edge ist auf jedem Windows 10/11 vorhanden.
- Der Server lauscht nur auf 127.0.0.1 und verlangt ein zufälliges Token. Schreibende
  Anfragen brauchen einen eigenen Header, den fremde Webseiten nicht setzen können.
- YouTube: ohne API. Der Clip wird (falls geschnitten) gespeichert, die Upload-Seite von
  YouTube geöffnet, die Datei im Explorer markiert und der Titel in die Zwischenablage gelegt.
"""

import ctypes
import ctypes.wintypes as wt
import glob
import hashlib
import http.server
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import winreg
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

UI_DIR = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
                      "editor_ui")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
WINDOW_PREFIX = "Replay-Recorder – "  # Fenstertitel (siehe app.js), zum Nach-vorne-Holen
BELOW_NORMAL = 0x00004000  # Export mit niedriger Priorität: Spiel und Aufnahme gehen vor
NO_WINDOW = subprocess.CREATE_NO_WINDOW
YOUTUBE_UPLOAD_URL = "https://www.youtube.com/upload"
UPLOAD_FOLDER = "Für YouTube"  # Unterordner im Replays-Ordner
STRIP_FRAMES = 24  # Bilder in der Zeitleiste
# Wiederherstellbare Edge-Komponenten im Browser-Profil des Editors (Übersetzung, Einkaufs-
# hilfe, KI-Modelle ...), die er nicht braucht. Wuchsen auf über 400 MB an.
BROWSER_JUNK = ("component_crx_cache", "extensions_crx_cache", "ProvenanceData",
                "Edge Entity Extraction", "Edge Wallet", "Edge Shopping", "Subresource Filter",
                "EdgeLanguageDetectionModel", "Speech Recognition", "hyphen-data",
                "ZxcvbnData", "BrowserMetrics")

# In Dateinamen verbotene Zeichen -> ähnlich aussehende erlaubte Zeichen. Bindestriche und
# Unterstriche macht YouTube beim Übernehmen des Dateinamens zu Leerzeichen, daher auch
# diese ersetzen (geschützter Bindestrich U+2011, Vollbreiten-Unterstrich).
_FILENAME_MAP = str.maketrans({
    ":": "∶", "/": "∕", "\\": "∖", "?": "？", "*": "∗",
    '"': "”", "<": "‹", ">": "›", "|": "ǀ",
    "-": "‑", "_": "＿",
})


def title_to_filename(title: str) -> str:
    name = "".join(ch for ch in str(title) if ord(ch) >= 32).translate(_FILENAME_MAP)
    return name.strip(" .")[:100]


# ---------------------------------------------------------------- Windows-Helfer

def set_clipboard(text: str):
    u32 = ctypes.WinDLL("user32")
    k32 = ctypes.WinDLL("kernel32")
    u32.OpenClipboard.argtypes = [wt.HWND]
    u32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    u32.SetClipboardData.restype = wt.HANDLE
    k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wt.HGLOBAL
    k32.GlobalLock.argtypes = [wt.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    for _ in range(20):  # die Zwischenablage kann kurz von einem anderen Programm belegt sein
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("Die Zwischenablage ist gerade belegt.")
    try:
        u32.EmptyClipboard()
        mem = k32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
        ptr = k32.GlobalLock(mem)
        ctypes.memmove(ptr, data, size)
        k32.GlobalUnlock(mem)
        if not u32.SetClipboardData(13, mem):  # CF_UNICODETEXT
            raise RuntimeError("Der Titel konnte nicht in die Zwischenablage kopiert werden.")
    finally:
        u32.CloseClipboard()


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", ctypes.c_void_p),
                ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wt.LPCWSTR)]


def send_to_recycle_bin(path: str):
    buf = (ctypes.c_wchar * (len(path) + 2))()  # doppelt nullterminiert
    for i, ch in enumerate(path):
        buf[i] = ch
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3  # FO_DELETE
    op.pFrom = ctypes.addressof(buf)
    op.fFlags = 0x40 | 0x10 | 0x4 | 0x400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    shell32 = ctypes.WinDLL("shell32")
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    result = shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted or os.path.exists(path):
        raise RuntimeError(f"Der Clip konnte nicht gelöscht werden (Code {result}). "
                           "Ist er noch in einem anderen Programm geöffnet?")


def reveal_in_explorer(path: str):
    subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')


def focus_editor_window():
    """Das Editor-Fenster nach vorne holen (wenn es schon offen ist)."""
    u32 = ctypes.WinDLL("user32")
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _):
        length = u32.GetWindowTextLengthW(hwnd)
        if length and u32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(length + 1)
            u32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.startswith(WINDOW_PREFIX):
                found.append(hwnd)
                return False
        return True

    u32.EnumWindows(callback, 0)
    for hwnd in found:
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.SetForegroundWindow(hwnd)


def find_edge():
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Microsoft\Windows\CurrentVersion\App Paths"
                                      r"\msedge.exe") as key:
                path = winreg.QueryValue(key, None)
                if path and os.path.exists(path):
                    return path
        except OSError:
            pass
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.environ.get("LOCALAPPDATA")):
        path = os.path.join(base or "", "Microsoft", "Edge", "Application", "msedge.exe")
        if base and os.path.exists(path):
            return path
    return None


# ---------------------------------------------------------------- Editor

class Editor:
    def __init__(self, rr):
        self.rr = rr  # Hauptmodul replay_recorder (Einstellungen, ffmpeg, Encoder)
        self.ffmpeg = rr.find_ffmpeg()
        self.token = secrets.token_urlsafe(24)
        self.port = None
        self.cache = os.path.join(rr.DATA_DIR, "editor_cache")
        os.makedirs(self.cache, exist_ok=True)
        self.info_file = os.path.join(self.cache, "info.json")
        try:
            with open(self.info_file, encoding="utf-8") as f:
                self._info = json.load(f)
        except (OSError, ValueError):
            self._info = {}
        self._info_changed = False
        self._lock = threading.Lock()
        self._gen_locks = {}
        self._proxy_jobs = {}  # Vorschau-Datei -> laufender Auftrag
        self.jobs = {}
        self.pending = None
        self.last_ping = time.time()
        self.encoders = {}  # Format -> (Backend, Format) für das Neu-Kodieren

    # ---------- Clips
    def clip_path(self, name) -> str:
        name = os.path.basename(str(name or ""))
        low = name.lower()
        if not low.endswith(".mp4") or low.endswith(".tmp.mp4"):
            raise ValueError("Ungültiger Clip-Name.")
        path = os.path.join(self.rr.OUTPUT_DIR, name)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Der Clip „{name}“ wurde nicht gefunden.")
        return path

    def _key(self, path):
        st = os.stat(path)
        return f"{os.path.basename(path)}|{st.st_size}|{int(st.st_mtime)}"

    def _digest(self, path):
        return hashlib.sha1(self._key(path).encode("utf-8")).hexdigest()[:16]

    def probe(self, path):
        """Dauer, Auflösung, fps, Codec (zwischengespeichert)."""
        key = self._key(path)
        with self._lock:
            if key in self._info:
                return self._info[key]
        err = self.rr.run_ffmpeg([self.ffmpeg, "-hide_banner", "-i", path]).stderr
        dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
        vid = re.search(r"Video: (\w+).*?, (\d{2,5})x(\d{2,5})", err)
        if not dur or not vid:
            return None  # z.B. wird gerade noch geschrieben
        fps = re.search(r"([\d.]+) fps", err)
        info = {"duration": int(dur[1]) * 3600 + int(dur[2]) * 60 + float(dur[3]),
                "codec": vid[1], "width": int(vid[2]), "height": int(vid[3]),
                "fps": float(fps[1]) if fps else 60.0}
        with self._lock:
            self._info[key] = info
            self._info_changed = True
        return info

    def save_info_cache(self):
        with self._lock:
            if not self._info_changed:
                return
            data, self._info_changed = dict(self._info), False
        try:
            self.rr.write_json(self.info_file, data)
        except OSError:
            pass

    def clean_cache(self):
        """Zwischengespeichertes zu Clips löschen, die es nicht mehr gibt. Vor allem die
        Vorschau-Videos wären sonst für immer liegen geblieben. Nur beim Start aufrufen."""
        digests, infos = set(), {}
        for path in self.rr.clip_files():
            try:
                key = self._key(path)
                digests.add(self._digest(path))
            except OSError:
                continue
            if key in self._info:
                infos[key] = self._info[key]
        if not digests:  # Ordner leer oder gerade nicht erreichbar (z.B. USB-Laufwerk)
            return
        self._info_changed = self._info_changed or len(infos) != len(self._info)
        self._info = infos
        self.save_info_cache()
        for path in glob.glob(os.path.join(self.cache, "*_*.*")):
            m = re.match(r"(?:thumb|strip|proxy)_([0-9a-f]{16})\.(tmp\.)?", os.path.basename(path))
            if m and (m[1] not in digests or m[2]):
                try:
                    os.remove(path)
                except OSError:
                    pass

    @staticmethod
    def clip_time(name, mtime):
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})", name)
        try:
            if m:
                return datetime(*map(int, m.groups()))
        except ValueError:
            pass
        return datetime.fromtimestamp(mtime)

    def describe(self, path, meta=None):
        try:
            info = self.probe(path)
            st = os.stat(path)
        except FileNotFoundError:  # wurde gerade gelöscht
            return None
        if not info:
            return None
        name = os.path.basename(path)
        meta = (self.rr.read_clip_meta() if meta is None else meta).get(name, {})
        game = meta.get("game", "")
        when = self.clip_time(name, st.st_mtime)
        title = f"{game or 'Replay'} – {when:%d.%m.%Y %H:%M}"
        return {"name": name, "size": st.st_size, "mtime": st.st_mtime, "game": game,
                "when": f"{when:%d.%m.%Y, %H:%M} Uhr", "title": title,
                "edited": "_geschnitten" in name, "version": self._digest(path), **info}

    def list_clips(self):
        meta = self.rr.read_clip_meta()
        with ThreadPoolExecutor(6) as pool:
            clips = list(pool.map(lambda f: self.describe(f, meta), self.rr.clip_files()))
        self.save_info_cache()
        return [c for c in clips if c]

    def folder_stamp(self):
        """Ändert sich, sobald im Replays-Ordner eine Datei dazukommt oder verschwindet."""
        try:
            return str(os.stat(self.rr.OUTPUT_DIR).st_mtime_ns)
        except OSError:
            return ""

    # ---------- Vorschaubilder
    def _cached(self, kind, path, ext, make):
        out = os.path.join(self.cache, f"{kind}_{self._digest(path)}.{ext}")
        with self._lock:
            lock = self._gen_locks.setdefault(out, threading.Lock())
        with lock:
            if not os.path.exists(out):
                tmp = out[:-len(ext) - 1] + ".tmp." + ext
                make(path, tmp)
                os.replace(tmp, out)
        return out

    def _ffmpeg(self, args):
        r = self.rr.run_ffmpeg([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
                               flags=BELOW_NORMAL)
        if r.returncode != 0 or not os.path.exists(args[-1]):
            lines = r.stderr.strip().splitlines() or ["ffmpeg-Fehler"]
            raise RuntimeError(lines[-1][:300])

    def thumb(self, name):
        def make(path, out):
            dur = (self.probe(path) or {}).get("duration", 10)
            # direkt das Schlüsselbild davor: ein Zehntel der Rechenzeit
            self._ffmpeg(["-noaccurate_seek", "-skip_frame", "nokey",
                          "-ss", f"{dur * 0.3:.2f}", "-i", path, "-frames:v", "1",
                          # sonst verwirft ffmpeg das Bild, wenn danach keins mehr kommt
                          "-fps_mode", "passthrough", "-vf", "scale=480:-2", "-q:v", "4", out])
        return self._cached("thumb", self.clip_path(name), "jpg", make)

    def strip(self, name):
        """Bildleiste für die Zeitleiste: mehrere Bilder nebeneinander."""
        def make(path, out):
            dur = max(1.0, (self.probe(path) or {}).get("duration", 10))
            try:
                self._strip_by_seeking(path, dur, out)
            except RuntimeError:  # z.B. Clip ohne passendes Schlüsselbild
                self._strip_by_reading(path, dur, out)
        return self._cached("strip", self.clip_path(name), "jpg", make)

    def _strip_by_seeking(self, path, dur, out):
        """Zu jedem Bild springen. Dauert bei 15 Minuten so kurz wie bei 3."""
        n = STRIP_FRAMES
        inputs = []
        for i in range(n):
            inputs += ["-noaccurate_seek", "-skip_frame", "nokey", "-threads", "1", "-an",
                       "-ss", f"{(i + 0.5) * dur / n:.3f}", "-i", path]
        graph = "".join(f"[{i}:v]trim=end_frame=1,setpts=0,scale=160:-2[v{i}];" for i in range(n))
        graph += "".join(f"[v{i}]" for i in range(n)) + f"hstack=inputs={n}[out]"
        self._ffmpeg([*inputs, "-filter_complex", graph, "-map", "[out]", "-frames:v", "1",
                      "-q:v", "5", out])

    def _strip_by_reading(self, path, dur, out):
        """Den ganzen Clip lesen, aber nur Schlüsselbilder dekodieren."""
        n = STRIP_FRAMES
        # tpad: letztes Bild verlängern, damit die Leiste bis zum Ende gefüllt ist
        self._ffmpeg(["-skip_frame", "nokey", "-i", path, "-an", "-vf",
                      f"tpad=stop_mode=clone:stop_duration={dur / n * 2 + 2:.2f},"
                      f"fps={n}/{dur:.3f},scale=160:-2,tile={n}x1", "-frames:v", "1",
                      "-q:v", "5", out])

    def proxy_path(self, path):
        return os.path.join(self.cache, f"proxy_{self._digest(path)}.mp4")

    def media(self, name, proxy=False):
        path = self.clip_path(name)
        if proxy:
            path = self.proxy_path(path)
            if not os.path.exists(path):
                raise FileNotFoundError("Die Vorschau ist noch nicht fertig.")
        return path

    # ---------- Kodieren
    def _video_args(self, backend, fmt, cq, fps=60):
        """Encoder-Optionen wie bei der Aufnahme, aber für Bilder aus einer Datei
        (liegen im Arbeitsspeicher statt im Grafikspeicher)."""
        _, args = self.rr.video_args(backend, fmt, cq)
        args = [*args, "-g", str(max(1, round(fps * 2)))]  # alle 2 s ein Schlüsselbild
        vf = "format=nv12" if backend == "intel" else "format=yuv420p"
        return vf, args

    def encoder(self, fmt):
        """Ersten funktionierenden Encoder für Dateien finden (Grafikkarte vor CPU)."""
        if fmt not in self.encoders:
            for backend in ("nvidia", "amd", "intel", "cpu"):
                f = "h264" if backend == "cpu" else fmt
                vf, args = self._video_args(backend, f, 23)
                try:
                    r = self.rr.run_ffmpeg(
                        [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                         "-i", "color=c=black:s=640x360:r=30", "-frames:v", "5", "-vf", vf,
                         *args, "-f", "null", "-"], timeout=20)
                except subprocess.TimeoutExpired:
                    continue
                if r.returncode == 0:
                    self.encoders[fmt] = (backend, f)
                    print(f"Editor: Encoder für {fmt.upper()}: {self.rr.ENCODERS[backend][0]}")
                    break
            else:
                raise RuntimeError("Es wurde kein funktionierender Video-Encoder gefunden.")
        return self.encoders[fmt]

    def _free_name(self, stem):
        out = os.path.join(self.rr.OUTPUT_DIR, f"{stem}.mp4")
        n = 2
        while os.path.exists(out):
            out = os.path.join(self.rr.OUTPUT_DIR, f"{stem}_{n}.mp4")
            n += 1
        return out

    def export(self, clip, start, end, mode):
        src = self.clip_path(clip)
        info = self.probe(src)
        if not info:
            raise RuntimeError("Der Clip kann nicht gelesen werden.")
        total = info["duration"]
        start = max(0.0, min(float(start), total))
        end = max(start, min(float(end), total))
        if end - start < 0.3:
            raise ValueError("Die Auswahl ist zu kurz.")
        name = os.path.basename(src)
        if start < 0.05 and end > total - 0.05:
            return {"result": name, "unchanged": True}  # nichts abgeschnitten
        stem = os.path.splitext(name)[0]
        stem = re.sub(r"_geschnitten(_\d+)?$", "", stem) + "_geschnitten"
        out = self._free_name(stem)
        tmp = out[:-4] + ".tmp.mp4"
        length = end - start
        src_fmt = info["codec"] if info["codec"] in ("h264", "hevc") else "h264"
        # Beim Neukodieren dekodiert die Grafikkarte, wenn sie kann (sonst die CPU): gemessen
        # 3,5 statt 16 s CPU-Zeit für 20 s Video
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               *([] if mode == "fast" else ["-hwaccel", "auto"]),
               "-ss", f"{start:.3f}", "-i", src, "-t", f"{length:.3f}"]
        if mode == "fast":
            # verlustfrei: beginnt am Schlüsselbild vor dem Anfang (alle 2 s eins)
            cmd += ["-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero"]
            fmt = src_fmt
        else:
            backend, fmt = self.encoder(src_fmt)
            vf, venc = self._video_args(backend, fmt, max(14, self.rr.QUALITY_CQ - 2),
                                        info.get("fps") or 60)
            cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-vf", vf, *venc,
                    "-c:a", "aac", "-b:a", "192k"]
        if fmt == "hevc":
            cmd += ["-tag:v", "hvc1"]
        cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", tmp]
        game = self.rr.read_clip_meta().get(name, {}).get("game")

        def finish():
            os.replace(tmp, out)
            if game:
                self.rr.update_clip_meta(os.path.basename(out), game=game)
            print(f"Editor: gespeichert {os.path.basename(out)} "
                  f"({start:.2f}-{end:.2f} s, {'schnell' if mode == 'fast' else 'genau'})")
            return os.path.basename(out)

        return {"job": self.start_job(cmd, length, tmp, finish)}

    def make_proxy(self, clip):
        """Abspielbare H.264-Vorschau (720p), falls das Fenster den Clip nicht abspielen
        kann (z.B. HEVC ohne passende Erweiterung)."""
        src = self.clip_path(clip)
        out = self.proxy_path(src)
        if os.path.exists(out):
            return {"ready": True}
        running = self._proxy_jobs.get(out)
        if running and self.jobs[running]["status"] == "running":
            return {"job": running}  # Clip verlassen und wieder geöffnet: gleicher Auftrag
        info = self.probe(src) or {"duration": 60}
        backend, fmt = self.encoder("h264")
        vf, venc = self._video_args(backend, fmt, 28, info.get("fps") or 60)
        tmp = out[:-4] + ".tmp.mp4"
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-hwaccel", "auto",
               "-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=-2:720," + vf, *venc,
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
               "-progress", "pipe:1", "-nostats", tmp]

        def finish():
            os.replace(tmp, out)
            return os.path.basename(out)

        self._proxy_jobs[out] = self.start_job(cmd, info["duration"], tmp, finish)
        return {"job": self._proxy_jobs[out]}

    def start_job(self, cmd, length, tmp, finish):
        job_id = uuid.uuid4().hex[:12]
        job = {"status": "running", "progress": 0.0}
        self.jobs[job_id] = job

        def run():
            errors = []
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, creationflags=NO_WINDOW | BELOW_NORMAL)
                job["_proc"] = proc
                if job.get("cancelled"):  # Abbruch kam, bevor ffmpeg lief
                    proc.kill()
                reader = threading.Thread(target=lambda: errors.extend(proc.stderr), daemon=True)
                reader.start()
                for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith(("out_time_us=", "out_time_ms=")):
                        try:  # beide Werte sind in ffmpeg Mikrosekunden
                            job["progress"] = min(0.99, int(line.split("=", 1)[1]) / 1e6 / length)
                        except (ValueError, ZeroDivisionError):
                            pass
                proc.wait()
                reader.join(2)
                if job.get("cancelled"):
                    raise RuntimeError("Abgebrochen.")
                if proc.returncode != 0:
                    last = [e.decode("utf-8", "replace").strip() for e in errors if e.strip()]
                    raise RuntimeError(last[-1][:300] if last else "ffmpeg-Fehler")
                job["result"] = finish()
                job["progress"] = 1.0
                job["status"] = "done"
            except Exception as e:
                job["status"] = "error"
                job["error"] = str(e)
                print(f"Editor: Auftrag fehlgeschlagen: {e}")
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        threading.Thread(target=run, daemon=True).start()
        return job_id

    def job_state(self, job_id):
        job = self.jobs.get(job_id)
        if not job:
            raise FileNotFoundError("Unbekannter Auftrag.")
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def cancel(self, job_id):
        job = self.jobs.get(job_id)
        if job and job["status"] == "running":
            job["cancelled"] = True
            proc = job.get("_proc")
            if proc and proc.poll() is None:
                proc.kill()
        return {"ok": True}

    def cancel_all(self):
        for job_id in list(self.jobs):
            self.cancel(job_id)

    def busy(self):
        return any(j["status"] == "running" for j in self.jobs.values())

    # ---------- Aktionen
    def upload_copy(self, path, title):
        """YouTube nimmt den Dateinamen als Titel. Deshalb eine Datei mit dem Titel als
        Namen anlegen, als Hardlink (kein zusätzlicher Speicherplatz, Original bleibt)."""
        folder = os.path.join(self.rr.OUTPUT_DIR, UPLOAD_FOLDER)
        os.makedirs(folder, exist_ok=True)
        for old in glob.glob(os.path.join(folder, "*.mp4")):  # alte Upload-Dateien aufräumen
            try:
                if time.time() - os.path.getmtime(old) > 24 * 3600:
                    os.remove(old)  # entfernt nur den Link, nicht den Clip
            except OSError:
                pass
        base = title_to_filename(title) or os.path.splitext(os.path.basename(path))[0]
        target = os.path.join(folder, base + ".mp4")
        n = 2
        while os.path.exists(target) and not os.path.samefile(target, path):
            target = os.path.join(folder, f"{base} ({n}).mp4")
            n += 1
        if not os.path.exists(target):
            try:
                os.link(path, target)
            except OSError:  # z.B. Laufwerk ohne Hardlinks (FAT32/exFAT) -> kopieren
                shutil.copyfile(path, target)
        return target

    def youtube(self, clip, title):
        path = self.clip_path(clip)
        title = (str(title or "").strip() or os.path.splitext(clip)[0])[:100]
        upload = self.upload_copy(path, title)
        set_clipboard(title)  # falls YouTube den Namen doch anders übernimmt
        os.startfile(YOUTUBE_UPLOAD_URL)  # Standardbrowser, dort ist man bei YouTube angemeldet
        time.sleep(0.8)  # Explorer danach öffnen, damit er vor dem Browser liegt
        reveal_in_explorer(upload)
        print(f"Editor: YouTube-Upload vorbereitet für {clip} als „{os.path.basename(upload)}“")
        return {"ok": True, "file": os.path.basename(upload)}

    def trash(self, clip):
        path = self.clip_path(clip)
        links = [f for f in glob.glob(os.path.join(self.rr.OUTPUT_DIR, UPLOAD_FOLDER, "*.mp4"))
                 if os.path.samefile(f, path)]
        send_to_recycle_bin(path)
        for link in links:  # sonst belegt die Upload-Datei den Platz des Clips weiter
            try:
                os.remove(link)
            except OSError:
                pass
        print(f"Editor: in den Papierkorb verschoben: {clip}")
        return {"ok": True}

    def take_pending(self):
        self.last_ping = time.time()
        pending, self.pending = self.pending, None
        return {"stamp": self.folder_stamp(), **(pending or {})}


# ---------------------------------------------------------------- HTTP-Server

class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return  # Fenster hat eine Anfrage abgebrochen (z.B. beim Spulen im Video)
        super().handle_error(request, client_address)


def make_handler(ed: Editor):
    favicon = io.BytesIO()
    ed.rr.ICON_REC.save(favicon, "PNG")
    favicon = favicon.getvalue()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        # ---- Antworten
        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _error(self, code, message):
            self._json({"error": message}, code)

        def _file(self, path, ctype, cache="no-store"):
            """Datei senden, mit Range-Unterstützung (zum Spulen im Video)."""
            size = os.path.getsize(path)
            start, end, code = 0, size - 1, 200
            match = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            if match and (match[1] or match[2]):
                if match[1]:
                    start = int(match[1])
                    end = min(int(match[2]), size - 1) if match[2] else size - 1
                else:
                    start = max(0, size - int(match[2]))
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", cache)
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        # ---- Prüfungen
        def _host_ok(self):
            return self.headers.get("Host") in (f"127.0.0.1:{ed.port}", f"localhost:{ed.port}")

        def _token_ok(self, query):
            token = self.headers.get("X-Token") or (query.get("t") or [""])[0]
            return secrets.compare_digest(token.encode(), ed.token.encode())

        # ---- GET
        def do_GET(self):
            if not self._host_ok():
                return self._error(403, "Verboten")
            url = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(url.query)
            path = urllib.parse.unquote(url.path)
            if path in STATIC:
                name, ctype = STATIC[path]
                with open(os.path.join(UI_DIR, name), "rb") as f:
                    return self._send(200, f.read(), ctype)
            if path == "/favicon.png":
                return self._send(200, favicon, "image/png")
            if not self._token_ok(query):
                return self._error(403, "Verboten")
            arg = lambda key: (query.get(key) or [""])[0]
            try:
                if path == "/api/clips":
                    stamp = ed.folder_stamp()  # vor dem Lesen, damit nichts durchrutscht
                    return self._json({"clips": ed.list_clips(), "stamp": stamp})
                if path == "/api/info":
                    info = ed.describe(ed.clip_path(arg("clip")))
                    if not info:
                        raise RuntimeError("Der Clip kann nicht gelesen werden.")
                    return self._json(info)
                if path == "/api/job":
                    return self._json(ed.job_state(arg("id")))
                if path == "/api/pending":
                    return self._json(ed.take_pending())
                if path.startswith(("/thumb/", "/strip/")):
                    make = ed.thumb if path.startswith("/thumb/") else ed.strip
                    # mit Versions-Angabe (v=...) darf das Fenster das Bild behalten
                    return self._file(make(path[7:]), "image/jpeg",
                                      "private, max-age=31536000" if arg("v") else "no-store")
                if path.startswith("/media/"):
                    return self._file(ed.media(path[7:], arg("proxy") == "1"), "video/mp4")
                return self._error(404, "Nicht gefunden")
            except FileNotFoundError as e:
                return self._error(404, str(e))
            except (ValueError, RuntimeError, OSError) as e:
                return self._error(400, str(e))

        # ---- POST (nur mit X-Token-Header -> fremde Webseiten können das nicht auslösen)
        def do_POST(self):
            if not self._host_ok() or not secrets.compare_digest(
                    self.headers.get("X-Token", "").encode(), ed.token.encode()):
                return self._error(403, "Verboten")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._error(400, "Ungültige Anfrage")
            if not 0 <= length <= 100_000:
                return self._error(413, "Anfrage zu groß")
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                return self._error(400, "Ungültige Anfrage")
            get = data.get
            actions = {
                "/api/export": lambda: ed.export(get("clip"), get("start", 0), get("end", 0),
                                                 get("mode")),
                "/api/proxy": lambda: ed.make_proxy(get("clip")),
                "/api/cancel": lambda: ed.cancel(get("job")),
                "/api/youtube": lambda: ed.youtube(get("clip"), get("title")),
                "/api/reveal": lambda: (reveal_in_explorer(ed.clip_path(get("clip"))),
                                        {"ok": True})[1],
                "/api/trash": lambda: ed.trash(get("clip")),
                "/api/openfolder": lambda: (os.startfile(ed.rr.OUTPUT_DIR), {"ok": True})[1],
                "/api/open": lambda: open_request(ed, get("clip")),
            }
            action = actions.get(urllib.parse.urlsplit(self.path).path)
            if not action:
                return self._error(404, "Nicht gefunden")
            try:
                return self._json(action())
            except FileNotFoundError as e:
                return self._error(404, str(e))
            except (ValueError, RuntimeError, OSError) as e:
                return self._error(400, str(e))

    return Handler


def open_request(ed, clip):
    """Vom Tray: einen Clip (oder die Übersicht) im schon offenen Fenster zeigen."""
    ed.pending = {"clip": os.path.basename(clip)} if clip else {"show": "clips"}
    return {"ok": True}


# ---------------------------------------------------------------- Start

def clean_browser_profile(profile):
    """Überflüssige Edge-Komponenten aus dem eigenen Browser-Profil des Editors löschen
    (nur bevor sein Edge startet). Einstellungen des Fensters bleiben erhalten."""
    for name in BROWSER_JUNK:
        shutil.rmtree(os.path.join(profile, name), ignore_errors=True)


def edge_command(edge, url, profile):
    return [edge, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--disable-sync", "--disable-extensions",
            "--disable-component-update", "--disable-background-networking",
            "--disable-features=Translate", "--window-size=1320,920"]


def _state_file(rr):
    return os.path.join(rr.DATA_DIR, "editor.json")


def _read_state(rr):
    try:
        with open(_state_file(rr), encoding="utf-8") as f:
            state = json.load(f)
        return state if rr.pid_alive(int(state["pid"])) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _post(state, path, data):
    req = urllib.request.Request(
        f"http://127.0.0.1:{state['port']}{path}", data=json.dumps(data).encode("utf-8"),
        headers={"X-Token": state["token"], "Content-Type": "application/json"}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # nie über einen Proxy
    with opener.open(req, timeout=3) as r:
        return json.load(r)


def _hand_over(rr, clip):
    """Läuft schon ein Editor? Dann dort öffnen und True zurückgeben."""
    state = _read_state(rr)
    if not state or int(state["pid"]) == os.getpid():
        return False
    try:
        _post(state, "/api/open", {"clip": os.path.basename(clip) if clip else None})
    except OSError:
        return False
    focus_editor_window()
    return True


def open_editor(rr, clip=None):
    """Aus dem Tray aufgerufen: vorhandenes Fenster benutzen oder Editor-Prozess starten."""
    if _hand_over(rr, clip):
        return
    cmd = rr.start_command() + " --editor" + (f' "{clip}"' if clip else "")
    subprocess.Popen(cmd, cwd=rr.APP_DIR)


def run(rr, clip=None):
    rr.setup_logging()
    rr.load_settings()
    print("Clip-Editor startet ...")
    if _hand_over(rr, clip):
        print("Editor läuft schon, Clip dort geöffnet.")
        return
    try:
        ed = Editor(rr)
    except rr.RecorderError as e:
        rr.message_box(e)
        return
    ed.clean_cache()
    server = Server(("127.0.0.1", 0), make_handler(ed))
    ed.port = server.server_address[1]
    state_file = _state_file(rr)
    with open(state_file, "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "port": ed.port, "token": ed.token}, f)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    url = f"http://127.0.0.1:{ed.port}/?t={ed.token}"
    if clip:
        url += "#edit=" + urllib.parse.quote(os.path.basename(clip))
    edge = find_edge()
    proc = None
    try:
        if edge:
            profile = os.path.join(rr.DATA_DIR, "editor_browser")
            clean_browser_profile(profile)
            proc = subprocess.Popen(edge_command(edge, url, profile))
        else:
            os.startfile(url)  # ohne Edge: im Standardbrowser
        started = time.time()
        while True:
            time.sleep(1)
            if time.time() - started < 30 or ed.busy():
                continue
            if proc is not None and proc.poll() is None:
                continue  # Fenster ist offen
            # Fenster zu (oder Edge hat an ein schon laufendes Edge übergeben):
            # beenden, sobald die Seite sich nicht mehr meldet
            if time.time() - ed.last_ping > (8 if proc is not None else 120):
                break
    finally:
        ed.cancel_all()
        server.shutdown()
        try:
            with open(state_file, encoding="utf-8") as f:
                ours = json.load(f).get("pid") == os.getpid()
            if ours:  # erst nach dem Schließen löschen (Windows sperrt offene Dateien)
                os.remove(state_file)
        except (OSError, ValueError):
            pass
        print("Clip-Editor beendet.")
