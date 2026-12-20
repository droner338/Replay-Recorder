"""
Replay-Recorder: nimmt den Bildschirm + Systemsound + Mikro dauerhaft in einen
Ringpuffer auf und speichert per Hotkey die letzten N Sekunden als MP4.
Läuft als Symbol im Infobereich (Tray) der Taskleiste.

Video: ffmpeg ddagrab (Desktop Duplication, GPU) -> NVENC / AMF / Quick Sync / x264
Audio: WASAPI-Loopback des Standard-Ausgabegeräts + Mikrofon (soundcard)
"""

import collections
import ctypes
import ctypes.wintypes as wt
import glob
import importlib
import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import winreg
import winsound
from datetime import datetime

import numpy as np
import pystray
import soundcard as sc
from PIL import Image, ImageDraw

APP_NAME = "Replay-Recorder"
APP_VERSION = "1.3.1"

# ============ STANDARD-EINSTELLUNGEN (werden von settings.json überschrieben) ============
REPLAY_SECONDS = 180          # wie viele Sekunden gespeichert werden
HOTKEY = "PRINT"              # Taste zum Speichern: PRINT (Druck), F1-F24, ...
HOTKEY_MODS = []              # z.B. ["ALT"] oder ["CTRL", "SHIFT"]
QUIT_HOTKEY = "F10"           # beendet das Programm (mit CTRL+ALT)
FPS = 60
MONITOR = 0                   # 0 = Hauptmonitor
SHOW_INDICATOR = True         # kleines Aufnahme-Symbol unten rechts (nicht im Video)
QUALITY_CQ = 21               # NVENC-Qualität: kleiner = besser/größer (18-28)
CODEC = "h264"                # oder "hevc" (kleinere Dateien)
ENCODER = "auto"              # auto, nvidia, amd, intel oder cpu
RECORD_AUDIO = True           # Systemsound (Standard-Ausgabegerät)
SYSTEM_VOLUME = 1.0           # Lautstärke Systemsound im Clip
RECORD_MIC = True             # Mikrofon mit aufnehmen
MIC_NAME = ""                 # leer = Standard-Mikrofon, sonst Teil des Namens, z.B. "Headset"
MIC_VOLUME = 1.0              # Lautstärke Mikro im Clip (z.B. 1.5 = lauter)
MIC_GATE_DB = -45             # Noise Gate: leiser als das wird stumm (None = aus)
OUTPUT_DIR = os.path.join(os.path.expanduser("~"), "Videos", "Replays")
AUTOSTART_DELAY = 20          # Sekunden Wartezeit beim Autostart (Audio/Voicemeeter laden lassen)
AUDIO_RATE = 48000
SEGMENT_SECONDS = 10
# =========================================================================================

# Installiert (PyInstaller-EXE): Einstellungen + Log in %APPDATA%\Replay-Recorder,
# als Skript: im Programmordner.
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
DATA_DIR = (os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME) if FROZEN else APP_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
LOG_FILE = os.path.join(DATA_DIR, "recorder.log")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
CLIPS_FILE = os.path.join(DATA_DIR, "clips.json")  # Zusatzinfos je Clip (z.B. Spielname)
# Plus-Variante: Clip-Editor ist mitgeliefert (fehlt in der Standard-Variante)
EDITOR = importlib.util.find_spec("clip_editor") is not None

# Eigener Pufferordner pro Programmstart (mehrere Instanzen stören sich nicht)
BUFFER_DIR = os.path.join(tempfile.gettempdir(), f"replay_recorder_buffer_{os.getpid()}")
KEEP_SEGMENTS = REPLAY_SECONDS // SEGMENT_SECONDS + 4
AUDIO_ON = RECORD_AUDIO or RECORD_MIC
SETTINGS_BROKEN = False

# settings.json-Schlüssel -> (Variable, Typ, Erklärung)
CONFIG = {
    "replay_seconds": ("REPLAY_SECONDS", int, "Wie viele Sekunden gespeichert werden, 60 bis 900 (180 = 3 Minuten), auch im Tray-Menü"),
    "hotkey": ("HOTKEY", str, "Taste zum Speichern (einfacher im Tray-Menü unter 'Speichern-Taste ändern'): PRINT (Druck), F1-F24, PAUSE, SCROLL, INSERT, HOME, END, DELETE, PAGEUP, PAGEDOWN, NUM0-NUM9, ein Buchstabe oder eine Ziffer"),
    "hotkey_mods": ("HOTKEY_MODS", list, 'Zusatztasten zum Speichern, z.B. [] oder ["ALT"] oder ["CTRL", "SHIFT"]'),
    "quit_hotkey": ("QUIT_HOTKEY", str, "Beenden mit Strg+Alt+diese Taste"),
    "fps": ("FPS", int, "Bilder pro Sekunde (60 oder 30)"),
    "monitor": ("MONITOR", int, "0 = Hauptmonitor, 1 = zweiter Monitor, ..."),
    "quality_cq": ("QUALITY_CQ", int, "Videoqualität: kleiner = besser und größer (18-28), auch im Tray-Menü"),
    "codec": ("CODEC", str, "h264 (läuft überall) oder hevc (kleiner), auch im Tray-Menü"),
    "encoder": ("ENCODER", str, "Grafikkarte für die Aufnahme: auto (erkennt selbst), nvidia, amd, intel oder cpu"),
    "record_system_audio": ("RECORD_AUDIO", bool, "Systemsound aufnehmen (true/false)"),
    "system_volume": ("SYSTEM_VOLUME", float, "Lautstärke Systemsound (1.0 = 100 %), auch im Tray-Menü"),
    "record_mic": ("RECORD_MIC", bool, "Mikrofon aufnehmen (true/false)"),
    "mic_name": ("MIC_NAME", str, 'Leer = Standard-Mikrofon, sonst ein Teil des Gerätenamens, z.B. "Headset"'),
    "mic_volume": ("MIC_VOLUME", float, "Lautstärke Mikrofon (1.0 = 100 %), auch im Tray-Menü"),
    "mic_gate_db": ("MIC_GATE_DB", "gate", "Noise Gate in dB (z.B. -45), null = aus, auch im Tray-Menü"),
    "show_indicator": ("SHOW_INDICATOR", bool, "Kleines Aufnahme-Symbol unten rechts im Bild anzeigen, ist im Video nicht zu sehen und erscheint über Spielen im Vollbild nur kurz (true/false), auch im Tray-Menü"),
    "output_dir": ("OUTPUT_DIR", str, "Ordner für die gespeicherten Clips"),
    "autostart_delay": ("AUTOSTART_DELAY", int, "Wartezeit in Sekunden beim Start mit Windows"),
}
REPLAY_STEPS = [60, 120, 180, 300, 600, 900]  # Aufnahmelänge im Tray-Menü (1-15 min)
REPLAY_MIN, REPLAY_MAX = 60, 900
VOLUME_STEPS = [0.0, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0]
GATE_STEPS = [(None, "Aus"), (-55, "Sehr leicht (-55 dB)"), (-50, "Leicht (-50 dB)"),
              (-45, "Mittel (-45 dB)"), (-40, "Stark (-40 dB)"), (-35, "Sehr stark (-35 dB)")]
QUALITY_STEPS = [(18, "Sehr hoch (CQ 18, große Dateien)"), (21, "Hoch (CQ 21)"),
                 (24, "Mittel (CQ 24)"), (27, "Platzsparend (CQ 27)")]
CODEC_STEPS = [("h264", "H.264 (läuft überall)"),
               ("hevc", "HEVC / H.265 (ca. 35 % kleiner)")]

# Video-Encoder je Grafikkarte. "auto" probiert sie in dieser Reihenfolge durch.
ENCODERS = {
    "nvidia": ("NVIDIA (NVENC)", {"h264": "h264_nvenc", "hevc": "hevc_nvenc"}),
    "amd": ("AMD (AMF)", {"h264": "h264_amf", "hevc": "hevc_amf"}),
    # Kopiermodus: Bild über den Arbeitsspeicher, z.B. bei Laptops, deren Bildschirm an
    # der Intel-/AMD-Prozessorgrafik hängt, während die Grafikkarte kodiert
    "nvidia_copy": ("NVIDIA (NVENC, Kopiermodus)", {"h264": "h264_nvenc", "hevc": "hevc_nvenc"}),
    "amd_copy": ("AMD (AMF, Kopiermodus)", {"h264": "h264_amf", "hevc": "hevc_amf"}),
    "intel": ("Intel (Quick Sync)", {"h264": "h264_qsv", "hevc": "hevc_qsv"}),
    "cpu": ("Prozessor (x264, belastet die CPU)", {"h264": "libx264", "hevc": "libx264"}),
}
ENCODER_ORDER = ["nvidia", "amd", "nvidia_copy", "amd_copy", "intel", "cpu"]
COPY_FILTER = "hwdownload,format=bgra,format=nv12"


def video_args(backend, fmt, cq, live=True):
    """ffmpeg-Argumente für einen Encoder: (Videofilter oder None, Encoder-Optionen).
    ddagrab liefert Bilder im Grafikspeicher (D3D11). NVENC und AMF nehmen die direkt,
    Intel/CPU brauchen eine Kopie in den Arbeitsspeicher (hwdownload).
    live: laufende Aufnahme (wenig Last), sonst Export im Clip-Editor (kleinere Datei)."""
    enc = ENCODERS[backend][1][fmt]
    vf = COPY_FILTER if backend.endswith("_copy") else None
    if backend in ("nvidia", "nvidia_copy"):
        # p1 statt p4: braucht weniger als halb so viel Encoder-Leistung (gemessen 10 statt
        # 23 % bei 1440p60), bei fast gleicher Qualität (VMAF meist < 0,5 Punkte Unterschied).
        # Dafür werden die Dateien je nach Spiel bis zu 30 % größer.
        return vf, ["-c:v", enc, "-preset", "p1" if live else "p4", "-tune", "hq", "-rc", "vbr",
                    "-cq", str(cq), "-b:v", "0"]
    if backend in ("amd", "amd_copy"):
        args = ["-c:v", enc, "-quality", "balanced", "-rc", "cqp",
                "-qp_i", str(cq), "-qp_p", str(cq + 2)]
        if fmt == "h264":
            args += ["-qp_b", str(cq + 3)]
        return vf, args
    if backend == "intel":
        return COPY_FILTER, ["-c:v", enc, "-global_quality", str(cq)]
    return "hwdownload,format=bgra,format=yuv420p", ["-c:v", "libx264", "-preset", "veryfast",
                                                     "-crf", str(cq)]


def _convert(kind, value):
    if kind == "gate":
        return None if value is None else int(round(float(value)))
    if kind is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "ja", "yes", "an")
        return bool(value)
    if kind is list:
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]
    return kind(value)


def _read_settings_file():
    """Liefert die Einstellungen als dict, {} wenn die Datei fehlt,
    None wenn sie kaputt ist (z.B. Tippfehler beim Bearbeiten)."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8-sig") as f:  # -sig: auch mit BOM
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"settings.json ist fehlerhaft und wird ignoriert: {e}")
        return None


def load_settings():
    """settings.json laden (überschreibt die Standardwerte oben). Fehlt sie,
    wird sie mit allen Standardwerten angelegt."""
    global KEEP_SEGMENTS, AUDIO_ON, SETTINGS_BROKEN
    data = _read_settings_file()
    SETTINGS_BROKEN = data is None
    if SETTINGS_BROKEN:
        data = {}
    for key, (name, kind, _) in CONFIG.items():
        if key in data:
            try:
                globals()[name] = _convert(kind, data[key])
            except (TypeError, ValueError):
                print(f"Ungültiger Wert für {key}: {data[key]!r} (Standard wird benutzt)")
    # alte Werte (bis 1.0.0) übernehmen: "h264_nvenc" -> "h264"
    codec = str(CODEC).split("_")[0]
    globals()["CODEC"] = codec if codec in dict(CODEC_STEPS) else "h264"
    if ENCODER not in ("auto", *ENCODERS):
        globals()["ENCODER"] = "auto"
    globals()["REPLAY_SECONDS"] = min(REPLAY_MAX, max(REPLAY_MIN, REPLAY_SECONDS))
    KEEP_SEGMENTS = REPLAY_SECONDS // SEGMENT_SECONDS + 4
    AUDIO_ON = RECORD_AUDIO or RECORD_MIC
    if not SETTINGS_BROKEN and not all(k in data for k in CONFIG):
        save_settings()  # fehlende Einträge ergänzen, damit man alles sieht


def save_settings(*names):
    """Einstellungen schreiben. Mit `names` nur diese Variablen aktualisieren,
    damit Änderungen, die jemand von Hand in der Datei gemacht hat, erhalten bleiben."""
    data = _read_settings_file()
    if data is None:  # kaputte Datei nicht einfach überschreiben, sondern sichern
        shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + ".kaputt.bak")
        print(f"Fehlerhafte settings.json gesichert als {SETTINGS_FILE}.kaputt.bak")
        data = {}
    for key, (name, _, _) in CONFIG.items():
        if not names or name in names or key not in data:
            data[key] = globals()[name]
    data["_hinweis"] = (f"Einstellungen von {APP_NAME}. Nach Änderungen hier im Tray-Menü "
                        "'Neu starten' wählen. Erklärungen siehe _erklärung.")
    data["_erklärung"] = {key: desc for key, (_, _, desc) in CONFIG.items()}
    ordered = {k: data[k] for k in ("_hinweis", *CONFIG, "_erklärung") if k in data}
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(ordered, f, indent=2, ensure_ascii=False)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
MOD = {"ALT": 0x1, "CTRL": 0x2, "SHIFT": 0x4, "WIN": 0x8}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
NO_WINDOW = subprocess.CREATE_NO_WINDOW  # keine schwarzen Konsolenfenster
BELOW_NORMAL = 0x00004000


def run_low_priority(cmd):
    """ffmpeg mit niedriger Rechen- und Festplatten-Priorität laufen lassen, damit
    das Spiel beim Speichern nicht ruckelt. Gibt ein CompletedProcess zurück."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace",
                            creationflags=NO_WINDOW | BELOW_NORMAL)
    try:  # Festplatten-Priorität "niedrig" (ProcessIoPriority = 33, Wert 1)
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtSetInformationProcess.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                  wt.ULONG]
        prio = wt.ULONG(1)
        ntdll.NtSetInformationProcess(int(proc._handle), 33, ctypes.byref(prio), 4)
    except (AttributeError, OSError):
        pass
    out, err = proc.communicate()
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
AUTOSTART_NAME = "ReplayRecorder"


def start_command() -> str:
    return autostart_command().replace(" --autostart", "")


def autostart_command() -> str:
    if FROZEN:  # installierte Version
        return f'"{sys.executable}" --autostart'
    # Als Skript: bevorzugt Replay-Recorder.exe (eigener Name in Windows, siehe make_exe.py)
    scripts = os.path.dirname(sys.executable)
    exe = os.path.join(scripts, "Replay-Recorder.exe")
    if not os.path.exists(exe):
        exe = os.path.join(scripts, "pythonw.exe")
    if not os.path.exists(exe):
        exe = sys.executable
    return f'"{exe}" "{os.path.abspath(__file__)}" --autostart'


def refresh_autostart():
    """Falls der Autostart an ist, aber noch auf ein altes Programm zeigt
    (z.B. pythonw.exe), den Eintrag auf den aktuellen Befehl umstellen."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            current = winreg.QueryValueEx(k, AUTOSTART_NAME)[0]
    except OSError:
        return
    if current != autostart_command() and autostart_enabled():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
        print("Autostart-Eintrag aktualisiert.")


def autostart_enabled() -> bool:
    """An, wenn der Run-Eintrag existiert und er nicht im Task-Manager
    (Autostart-Apps) deaktiviert wurde."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, AUTOSTART_NAME)
    except OSError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            data, _ = winreg.QueryValueEx(k, AUTOSTART_NAME)
            return not (data and data[0] & 1)  # ungerades erstes Byte = deaktiviert
    except OSError:
        return True


def set_autostart(enable: bool):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if enable:
            winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, AUTOSTART_NAME)
            except FileNotFoundError:
                pass
    # Eventuelle "deaktiviert"-Markierung aus dem Task-Manager entfernen
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, AUTOSTART_NAME)
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    """Läuft der Prozess noch? Direkt über die Windows-API (früher per 'tasklist',
    dessen Ausgabe auf deutschem Windows nicht lesbar war -> Absturz)."""
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wt.HANDLE  # 64-Bit-Handle nicht abschneiden
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    k32.CloseHandle.argtypes = [wt.HANDLE]
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = wt.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


# ---------- Zusatzinfos zu Clips (clips.json) und Spielerkennung ----------
_clips_lock = threading.Lock()

# Programmname -> lesbarer Spielname (sonst wird der Fenstertitel benutzt)
KNOWN_GAMES = {
    "cs2.exe": "Counter-Strike 2", "csgo.exe": "Counter-Strike: Global Offensive",
    "valorant-win64-shipping.exe": "VALORANT", "r5apex.exe": "Apex Legends",
    "r5apex_dx12.exe": "Apex Legends", "fortniteclient-win64-shipping.exe": "Fortnite",
    "league of legends.exe": "League of Legends", "rocketleague.exe": "Rocket League",
    "overwatch.exe": "Overwatch 2", "dota2.exe": "Dota 2", "gta5.exe": "GTA V",
    "gta5_enhanced.exe": "GTA V", "rainbowsix.exe": "Rainbow Six Siege",
    "rainbowsix_vulkan.exe": "Rainbow Six Siege", "pubg-win64-shipping.exe": "PUBG",
    "cod.exe": "Call of Duty", "eldenring.exe": "Elden Ring", "valheim.exe": "Valheim",
    "terraria.exe": "Terraria", "javaw.exe": "Minecraft", "minecraft.windows.exe": "Minecraft",
    "rustclient.exe": "Rust", "deadlock.exe": "Deadlock", "marvel-win64-shipping.exe": "Marvel Rivals",
    "thefinals.exe": "THE FINALS", "arma3_x64.exe": "Arma 3", "armareforgersteam.exe": "Arma Reforger",
    "palworld-win64-shipping.exe": "Palworld", "repo.exe": "R.E.P.O.",
    "dontstarve_steam_x64.exe": "Don't Starve Together", "projectzomboid64.exe": "Project Zomboid",
}
# Im Vordergrund, aber sicher kein Spiel -> kein Name
NOT_GAMES = {
    "explorer.exe", "msedge.exe", "chrome.exe", "firefox.exe", "opera.exe", "brave.exe",
    "discord.exe", "spotify.exe", "steam.exe", "steamwebhelper.exe", "code.exe",
    "searchhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
    "applicationframehost.exe", "taskmgr.exe", "notepad.exe", "replay-recorder.exe",
    "python.exe", "pythonw.exe", "windowsterminal.exe", "powershell.exe", "cmd.exe",
    "lockapp.exe", "voicemeeter.exe", "voicemeeterpro.exe", "voicemeeter8x64.exe", "claude.exe",
}


def foreground_game() -> str:
    """Name des Spiels im Vordergrund (leer, wenn keins erkennbar ist)."""
    try:
        u32, k32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
        u32.GetForegroundWindow.restype = wt.HWND
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        k32.OpenProcess.restype = wt.HANDLE
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        handle = k32.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            buf, size = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
            k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR,
                                                       ctypes.POINTER(wt.DWORD)]
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
        finally:
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle(handle)
        exe = os.path.basename(buf.value).lower()
        if exe in KNOWN_GAMES:
            return KNOWN_GAMES[exe]
        if not exe or exe in NOT_GAMES:
            return ""
        title = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, title, 256)
        return title.value.strip()[:60] or os.path.splitext(exe)[0]
    except Exception as e:  # Spielname ist nur ein Extra, darf nie stören
        print(f"Spielerkennung fehlgeschlagen: {e!r}")
        return ""


def fullscreen_app(hwnd=None) -> bool:
    """True, wenn das Fenster (Standard: das im Vordergrund) seinen ganzen Monitor bedeckt (Spiel im
    Vollbild). Dann keine Windows-Meldungen zeigen: Sie zwingen das Spiel in einen
    langsameren Darstellungsmodus, und manche Spiele bleiben danach darin hängen."""
    try:
        u32 = ctypes.WinDLL("user32")
        u32.GetForegroundWindow.restype = wt.HWND
        u32.MonitorFromWindow.restype = wt.HANDLE
        u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.c_void_p]
        u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        hwnd = hwnd or u32.GetForegroundWindow()
        if not hwnd:
            return False
        cls = ctypes.create_unicode_buffer(32)
        u32.GetClassNameW(hwnd, cls, 32)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
        mi = (ctypes.c_long * 10)()  # MONITORINFO: cbSize, rcMonitor, rcWork, dwFlags
        mi[0] = ctypes.sizeof(mi)
        if not u32.GetMonitorInfoW(u32.MonitorFromWindow(hwnd, 2), mi):
            return False
        if u32.IsZoomed(hwnd):  # maximiertes Fenster (bei ausgeblendeter Taskleiste auch bildfüllend)
            return False
        r = wt.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom) == tuple(mi[1:5])
    except Exception:
        return False


def read_clip_meta() -> dict:
    try:
        with open(CLIPS_FILE, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def update_clip_meta(name, **fields):
    """Zusatzinfos zu einem Clip speichern (z.B. game="Counter-Strike 2")."""
    with _clips_lock:
        data = read_clip_meta()
        data.setdefault(name, {}).update(fields)
        tmp = CLIPS_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, CLIPS_FILE)
        except OSError as e:
            print(f"clips.json konnte nicht gespeichert werden: {e}")


def latest_clip():
    clips = [f for f in glob.glob(os.path.join(OUTPUT_DIR, "*.mp4"))
             if not f.lower().endswith(".tmp.mp4")]
    return max(clips, key=os.path.getmtime) if clips else None


class RecorderError(Exception):
    """Fehler, der dem Nutzer als Meldungsfenster angezeigt wird."""


def length_label(seconds: int) -> str:
    """Anzeige der Aufnahmelänge: 180 -> 3 min, 90 -> 1:30 min."""
    m, s = divmod(int(seconds), 60)
    return f"{m} min" if not s else f"{m}:{s:02d} min"


SPECIAL_KEYS = {"PRINT": 0x2C, "PAUSE": 0x13, "SCROLL": 0x91, "INSERT": 0x2D, "HOME": 0x24,
                "END": 0x23, "DELETE": 0x2E, "PAGEUP": 0x21, "PAGEDOWN": 0x22}
KEY_LABELS = {"PRINT": "Druck", "DRUCK": "Druck", "PAUSE": "Pause", "SCROLL": "Rollen",
              "INSERT": "Einfg", "HOME": "Pos1", "END": "Ende", "DELETE": "Entf",
              "PAGEUP": "Bild auf", "PAGEDOWN": "Bild ab"}
MOD_ORDER = ["CTRL", "ALT", "SHIFT", "WIN"]
MOD_LABELS = {"CTRL": "Strg", "ALT": "Alt", "SHIFT": "Umschalt", "WIN": "Win"}
# Virtuelle Tastencodes der Zusatztasten (links/rechts und allgemein)
MOD_VKS = {0x10: "SHIFT", 0xA0: "SHIFT", 0xA1: "SHIFT", 0x11: "CTRL", 0xA2: "CTRL",
           0xA3: "CTRL", 0x12: "ALT", 0xA4: "ALT", 0xA5: "ALT", 0x5B: "WIN", 0x5C: "WIN"}


def key_label(name: str) -> str:
    name = name.upper()
    if name.startswith("NUM") and name[3:].isdigit():
        return f"Num {name[3:]}"
    return KEY_LABELS.get(name, name)


def hotkey_label(mods=None, key=None) -> str:
    """Anzeige wie "Alt+F10" (ohne Angaben: die eingestellte Speichern-Taste)."""
    mods = HOTKEY_MODS if mods is None else mods
    key = HOTKEY if key is None else key
    ordered = [m for m in MOD_ORDER if m in {x.upper() for x in mods}]
    return "+".join([MOD_LABELS[m] for m in ordered] + [key_label(key)])


def vk_code(name: str) -> int:
    name = name.upper()
    if name == "DRUCK":
        name = "PRINT"
    if name in SPECIAL_KEYS:
        return SPECIAL_KEYS[name]
    if name.startswith("F") and name[1:].isdigit() and 1 <= int(name[1:]) <= 24:
        return 0x70 + int(name[1:]) - 1
    if name.startswith("NUM") and name[3:].isdigit() and len(name) == 4:
        return 0x60 + int(name[3:])
    if len(name) == 1 and (name.isascii() and name.isalnum()):
        return ord(name)
    raise ValueError(f"Unbekannte Taste: {name}")


def key_name(vk: int):
    """Name für settings.json zu einem Tastencode, oder None (Taste nicht erlaubt)."""
    for name, code in SPECIAL_KEYS.items():
        if code == vk:
            return name
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return f"NUM{vk - 0x60}"
    return None


def hotkey_problem(mods, key, try_register=True):
    """Warum diese Kombination nicht geht (Text), oder None, wenn sie passt."""
    mods = [m for m in MOD_ORDER if m in mods]
    if [m.upper() for m in HOTKEY_MODS] == mods and HOTKEY.upper() == key:
        return None  # ist schon eingestellt
    typing = len(key) == 1 or key.startswith("NUM")
    if typing and not {"CTRL", "ALT", "WIN"} & set(mods):
        return ("Buchstaben und Zahlen bitte mit Strg oder Alt kombinieren, "
                "sonst kann man sie nirgends mehr tippen.")
    if set(mods) == {"CTRL", "ALT"} and key == QUIT_HOTKEY.upper():
        return f"{hotkey_label(mods, key)} beendet schon den Replay-Recorder."
    if try_register:  # kurz probeweise belegen: Ist sie noch frei?
        flags = sum(MOD[m] for m in mods) | MOD_NOREPEAT
        if not user32.RegisterHotKey(None, 0xBFFF, flags, vk_code(key)):
            return (f"{hotkey_label(mods, key)} ist schon von Windows oder einem anderen "
                    "Programm belegt.")
        user32.UnregisterHotKey(None, 0xBFFF)
    return None


def find_ffmpeg() -> str:
    local = os.path.join(APP_DIR, "ffmpeg.exe")
    if os.path.exists(local):
        return local
    found = shutil.which("ffmpeg")
    if found:
        return found
    pattern = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet",
                           "Packages", "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe")
    hits = glob.glob(pattern)
    if hits:
        return hits[0]
    raise RecorderError("ffmpeg nicht gefunden. Installiere es mit:\n"
                        "  winget install --id Gyan.FFmpeg -e\n"
                        "oder lege ffmpeg.exe in den Replay-Recorder-Ordner.")


class NoiseGate:
    """Schaltet das Mikro stumm, solange es leiser als `threshold_db` ist
    (Atmen, Tastatur, Rauschen). Sprache öffnet das Gate sofort.

    - Hysterese: offen bleibt es bis 2 dB unter der Schwelle
    - Hold: nach dem letzten lauten Moment noch 250 ms offen (Wortenden)
    - weiche Rampen (5 ms auf, 150 ms zu), damit es nicht knackt
    """

    HYSTERESIS_DB = 2.0
    HOLD_S = 0.25
    ATTACK_S = 0.005
    RELEASE_S = 0.15

    def __init__(self, threshold_db, rate=AUDIO_RATE):
        self.threshold_db = threshold_db  # None = Gate aus
        self.rate = rate
        self.gain = 0.0
        self.hold = 0.0
        self.open = False
        self.levels = collections.deque(maxlen=2000)  # letzte Pegel (fürs Einmessen)

    def process(self, block):
        """block: float32 (n, kanäle), wird mit dem Gate-Verlauf multipliziert."""
        n = len(block)
        rms = float(np.sqrt(np.mean(np.square(block)))) + 1e-9
        level_db = 20 * np.log10(rms)
        self.levels.append(level_db)
        if self.threshold_db is None:
            self.gain, self.open = 1.0, True
            return block
        limit = self.threshold_db - (self.HYSTERESIS_DB if self.open else 0.0)
        if level_db >= limit:
            self.open = True
            self.hold = self.HOLD_S
        else:
            self.hold -= n / self.rate
            if self.hold <= 0:
                self.open = False
        target = 1.0 if self.open else 0.0
        if self.gain == target:
            return block if target else np.zeros_like(block)
        step = 1.0 / ((self.ATTACK_S if target > self.gain else self.RELEASE_S) * self.rate)
        ramp = self.gain + np.sign(target - self.gain) * step * np.arange(1, n + 1)
        ramp = np.clip(ramp, 0.0, 1.0).astype(np.float32)
        self.gain = float(ramp[-1])
        return block * ramp[:, None]


class AudioSource:
    """Eine Audioquelle (Systemsound-Loopback oder Mikrofon) mit eigenem Puffer."""

    def __init__(self, label, device, channels, volume, gate=None):
        self.label = label
        self.device = device
        self.channels = channels
        self.volume = volume
        self.gate = gate
        self.q = queue.Queue()
        self.pending = np.zeros((0, 2), dtype=np.float32)

    def reader(self, feeder):
        try:
            with self.device.recorder(samplerate=AUDIO_RATE, channels=self.channels,
                                      blocksize=1024) as rec:
                while feeder.running:
                    data = rec.record(numframes=480).astype(np.float32)  # 10 ms
                    if data.ndim == 1:
                        data = data[:, None]
                    if self.gate:  # vor der Lautstärke: Schwelle bezieht sich aufs Rohsignal
                        data = self.gate.process(data)
                    if data.shape[1] == 1:  # Mono-Mikro -> Stereo
                        data = np.repeat(data, 2, axis=1)
                    self.q.put(data[:, :2] * self.volume)
        except Exception as e:
            print(f"Audio-Fehler ({self.label}): {e}")

    def reset(self):
        while not self.q.empty():
            self.q.get_nowait()
        self.pending = np.zeros((0, 2), dtype=np.float32)

    def take(self, need):
        """Genau `need` Samples liefern, fehlende mit Stille auffüllen."""
        while not self.q.empty():
            self.pending = np.concatenate([self.pending, self.q.get_nowait()])
        # Zu viel gepuffert (Geräteuhr läuft schneller) -> Überschuss verwerfen
        if len(self.pending) > need + AUDIO_RATE // 10:
            self.pending = self.pending[-need:]
        chunk = self.pending[:need]
        self.pending = self.pending[need:]
        if len(chunk) < need:
            chunk = np.concatenate([chunk, np.zeros((need - len(chunk), 2), np.float32)])
        return chunk


class AudioFeeder:
    """Liest Systemsound und/oder Mikrofon, mischt beides und schreibt es im
    Echtzeit-Takt nach ffmpeg. Fehlende Daten (z.B. Loopback bei Stille)
    werden mit Nullen aufgefüllt, damit Bild und Ton synchron bleiben."""

    def __init__(self, pipe, video_started=None):
        self.pipe = pipe
        self.running = True
        # Wird gesetzt, sobald ffmpeg das erste Bild hat. Erst dann beginnt die Tonzeit,
        # sonst liegt der Ton um die Startzeit von ffmpeg (unter Spiel-Last bis zu
        # mehreren Sekunden) hinter dem Bild.
        self.video_started = video_started
        self.sources = []
        if RECORD_AUDIO:
            speaker = sc.default_speaker()
            loop = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            self.sources.append(AudioSource("System", loop, 2, SYSTEM_VOLUME))
            print(f"Systemsound: {speaker.name}")
        if RECORD_MIC:
            mic = sc.get_microphone(MIC_NAME) if MIC_NAME else sc.default_microphone()
            self.sources.append(AudioSource("Mikro", mic, 1, MIC_VOLUME,
                                            gate=NoiseGate(MIC_GATE_DB)))
            print(f"Mikrofon:    {mic.name}")

    def writer(self):
        if self.video_started is not None:
            self.video_started.wait(15)
            for src in self.sources:  # alles von vor dem ersten Bild verwerfen
                src.reset()
        start = time.perf_counter()
        written = 0
        while self.running:
            time.sleep(0.01)
            target = int((time.perf_counter() - start) * AUDIO_RATE)
            need = target - written
            if need <= 0:
                continue
            mix = np.zeros((need, 2), np.float32)
            for src in self.sources:
                mix += src.take(need)
            pcm = (np.clip(mix, -1.0, 1.0) * 32767).astype(np.int16)
            if not self.running:
                break
            try:
                data = memoryview(pcm.tobytes())
                while data:  # ungepufferte Leitung schreibt evtl. nur einen Teil
                    data = data[self.pipe.write(data) or 0:]
            except (OSError, ValueError):  # Leitung geschlossen (Stop/Neustart)
                break
            written += need

    def start(self):
        for src in self.sources:
            threading.Thread(target=src.reader, args=(self,), daemon=True).start()
        threading.Thread(target=self.writer, daemon=True).start()


def suggest_gate(breath_db, speech_db):
    """Schwelle aus gemessenen Pegeln (Atmen / Sprechen) vorschlagen.
    Gibt (schwelle, abstand_db) zurück."""
    b = float(np.percentile(breath_db, 95))   # lauteste Atemgeräusche
    s = float(np.percentile(speech_db, 75))   # typische Sprachlautstärke
    thr = b + 4
    if thr > s - 6:                           # wenig Abstand -> genau dazwischen
        thr = (b + s) / 2
    return int(round(thr)), s - b


class Recorder:
    def __init__(self, notify=None):
        self.ffmpeg = find_ffmpeg()
        self.proc = None
        self.t0 = None  # Wallclock beim Start des ersten Segments
        self.saving = threading.Lock()
        self.notify = notify or (lambda title, text: None)
        self.on_state = lambda saving: None  # Tray-Symbol umfärben
        self.feeder = None
        self.restarting = False
        self._cleanup_started = False
        self.backend = None    # gefundener Encoder (nvidia/amd/intel/cpu)
        self.video_fmt = None  # tatsächlich benutztes Format (h264/hevc)
        self.driver_hint = None  # Hinweis, falls die Grafikkarte nur wegen des Treibers ausfällt
        # Jeder ffmpeg-Start ist ein "Durchgang" mit eigenen Segmentdateien (r000_seg_...).
        # So bleibt der Puffer erhalten, wenn die Aufnahme kurz neu gestartet werden muss.
        self.runs = []         # [{"id", "t0", "end"}], t0/end = Wallclock
        self.run_id = -1
        self.capture_lost = False  # Windows hat die Bildschirmaufnahme abgebrochen
        self.video_started = threading.Event()
        self._run_info = {}    # Durchgang -> (Codec, Auflösung), für das Zusammenfügen

    def probe_encoder(self, backend, fmt):
        """Kurzer Test: Kann dieser Encoder auf diesem PC Bildschirmbilder kodieren?"""
        vf, args = video_args(backend, fmt, QUALITY_CQ)
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", f"ddagrab=output_idx={MONITOR}:framerate=10"]
        cmd += (["-vf", vf] if vf else []) + args + ["-frames:v", "5", "-f", "null", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=20, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            print(f"Encoder-Test {backend}: Zeitüberschreitung")
            return False
        if r.returncode != 0:
            err = r.stderr or ""
            lines = err.strip().splitlines() or ["?"]
            print(f"Encoder-Test {backend} ({fmt}): nicht verfügbar")
            for line in lines[-4:]:  # Details für die Fehlersuche
                print(f"    {line[:200]}")
            low = err.lower()
            # Grafikkarte vorhanden, aber Treiber zu alt -> später gezielt darauf hinweisen
            if backend.startswith("nvidia") and "driver" in low and (
                    "nvenc" in low or "api version" in low):
                self.driver_hint = ("Der NVIDIA-Treiber ist zu alt für die Aufnahme mit der "
                                    "Grafikkarte. Bitte den aktuellen Treiber von "
                                    "nvidia.de/drivers installieren und danach neu starten.")
            elif backend.startswith("amd") and ("amfrt" in low or "amf version" in low):
                self.driver_hint = ("Der AMD-Treiber ist zu alt oder fehlt. Bitte den aktuellen "
                                    "AMD-Software-Adrenalin-Treiber von amd.com installieren "
                                    "und danach neu starten.")
        return r.returncode == 0

    def select_encoder(self):
        self.driver_hint = None
        if ENCODER == "auto":
            order = ENCODER_ORDER
        else:
            order = [ENCODER] + ([f"{ENCODER}_copy"] if ENCODER in ("nvidia", "amd") else [])
        if self.backend in order:  # zuletzt benutzten zuerst probieren
            order = [self.backend] + [b for b in order if b != self.backend]
        for backend in order:
            # HEVC per CPU wäre zu langsam; kann eine Karte kein HEVC, dann H.264 versuchen
            formats = ["h264"] if backend == "cpu" else list(dict.fromkeys([CODEC, "h264"]))
            for f in formats:
                if self.probe_encoder(backend, f):
                    self.backend, self.video_fmt = backend, f
                    print(f"Video-Encoder: {ENCODERS[backend][0]}, Format {f.upper()}")
                    if backend != "cpu":
                        self.driver_hint = None  # Grafikkarte funktioniert
                    return
        raise RecorderError(
            "Es wurde kein funktionierender Video-Encoder gefunden.\n\n"
            + (self.driver_hint or "Bitte den Grafiktreiber aktualisieren (NVIDIA, AMD oder Intel).")
            + f"\n\nDetails stehen in {LOG_FILE}")

    def restart(self):
        """Aufnahme mit neuen Einstellungen (Qualität/Format) neu starten.
        Der bisherige Puffer wird dabei verworfen."""
        with self.saving:  # falls gerade gespeichert wird: erst fertig werden lassen
            self.restarting = True
            try:
                self.stop()
                self.start()
            finally:
                self.restarting = False

    def recover(self):
        """Aufnahme nach einer Unterbrechung wieder starten, Puffer behalten.
        Typischer Fall: ein Spiel wechselt in den Vollbildmodus oder ändert die
        Auflösung, dann bricht Windows die Bildschirmaufnahme ab (DXGI_ERROR_ACCESS_LOST).
        Versucht es so lange, bis es klappt (z.B. auch bei gesperrtem Bildschirm)."""
        self.restarting = True
        self.on_state(True)
        first_fail = None
        attempt = 0
        try:
            while True:
                with self.saving:  # nicht mitten in ein Speichern hinein
                    self.stop(keep_buffer=True)
                    try:
                        # erst ohne neuen Encoder-Test (schneller), bei Problemen mit
                        self.start(probe=attempt >= 3, keep_buffer=True)
                        print(f"[{datetime.now():%H:%M:%S}] Aufnahme läuft wieder.")
                        if first_fail and time.time() - first_fail > 60:
                            self.notify("Aufnahme läuft wieder", "Der Replay-Puffer wird wieder gefüllt.")
                        return
                    except RecorderError as e:
                        attempt += 1
                        if attempt == 1:
                            first_fail = time.time()
                            print(f"Neustart der Aufnahme fehlgeschlagen ({e}), versuche es weiter ...")
                        if attempt == 12:  # ca. 1 Minute ohne Erfolg
                            self.notify("Aufnahme unterbrochen",
                                        "Der Bildschirm kann gerade nicht aufgenommen werden. "
                                        "Es wird automatisch weiter versucht.")
                time.sleep(2 if attempt < 5 else 5 if attempt < 30 else 15)
        finally:
            self.restarting = False
            self.on_state(False)

    def _read_stderr(self, proc):
        """ffmpeg-Meldungen ins Log schreiben und Abbruch der Bildschirmaufnahme erkennen."""
        for raw in proc.stderr:
            line = (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw).rstrip()
            if not line:
                continue
            if "[info]" in line or "Guessed Channel Layout" in line:  # Startinfos, nicht ins Log
                if line.startswith("[info] Input #0") and proc is self.proc:
                    self.video_started.set()  # erstes Bild ist da -> Tonzeit startet
                continue
            print(line.replace("[error] ", "").replace("[warning] ", "").replace("[fatal] ", ""))
            if proc is self.proc and ("AcquireNextFrame failed" in line or
                                      ("in#0" in line and "Error during demuxing" in line)):
                self.capture_lost = True

    def start(self, probe=True, keep_buffer=False):
        # Reste von abgestürzten früheren Läufen entfernen (nicht von laufenden)
        for old in glob.glob(os.path.join(tempfile.gettempdir(), "replay_recorder_buffer*")):
            try:
                if pid_alive(int(old.rsplit("_", 1)[1])):
                    continue
            except ValueError:
                # alter Ordner ohne PID: nur löschen, wenn seit 1 min unbenutzt
                files = glob.glob(os.path.join(old, "*"))
                if files and time.time() - max(map(os.path.getmtime, files)) < 60:
                    continue
            shutil.rmtree(old, ignore_errors=True)
        if not keep_buffer:
            shutil.rmtree(BUFFER_DIR, ignore_errors=True)
            self.runs, self._run_info = [], {}
        os.makedirs(BUFFER_DIR, exist_ok=True)
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        if probe or self.backend is None:
            self.select_encoder()
        vf, venc = video_args(self.backend, self.video_fmt, QUALITY_CQ)
        self.run_id += 1
        self.capture_lost = False
        self.video_started = threading.Event()

        # "level+info": Zeilen mit [info]/[error] markiert, damit _read_stderr erkennt,
        # wann das erste Bild da ist ("Input #0"), ohne das Log vollzuschreiben.
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "level+info", "-nostats",
               "-f", "lavfi", "-i", f"ddagrab=output_idx={MONITOR}:framerate={FPS}:draw_mouse=1"]
        if AUDIO_ON:
            cmd += ["-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", "2", "-i", "pipe:0"]
        cmd += ["-map", "0:v"]
        if AUDIO_ON:
            cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "192k"]
        if vf:
            cmd += ["-vf", vf]
        cmd += venc + ["-g", str(FPS * 2),
                "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})",
                "-f", "segment", "-segment_time", str(SEGMENT_SECONDS),
                "-segment_format", "mpegts", "-reset_timestamps", "0",
                os.path.join(BUFFER_DIR, f"r{self.run_id:03d}_seg_%06d.ts")]

        # Ton ungepuffert (bufsize=0) übergeben: Mit Puffer kommt er in Schüben an, und
        # ffmpeg hält dann immer wieder die Bildaufnahme an, bis der Ton aufgeholt hat.
        # Das sah im Video wie regelmäßige Hänger von 100-200 ms aus.
        self.proc = subprocess.Popen(
            cmd, bufsize=0, stdin=subprocess.PIPE if AUDIO_ON else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=subprocess.HIGH_PRIORITY_CLASS | NO_WINDOW)
        threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()
        self.feeder = None
        if AUDIO_ON:
            self.feeder = AudioFeeder(self.proc.stdin, self.video_started)
            self.feeder.start()

        # Warten bis das erste Segment existiert -> Zeitbasis
        for _ in range(100):
            if self.proc.poll() is not None:
                self.stop(keep_buffer)  # Pufferordner nicht liegen lassen
                raise RecorderError("ffmpeg ist beim Start abgestürzt.\n"
                                    f"Details stehen in {LOG_FILE}")
            if self.segments(self.run_id):
                self.t0 = time.time()
                self.runs.append({"id": self.run_id, "t0": self.t0, "end": None})
                break
            time.sleep(0.1)
        else:
            self.stop(keep_buffer)
            raise RecorderError("ffmpeg erzeugt keine Aufnahme.")
        if not self._cleanup_started:
            self._cleanup_started = True
            threading.Thread(target=self.cleanup_loop, daemon=True).start()

    def set_volume(self, label, volume):
        """Lautstärke einer Quelle ("System"/"Mikro") sofort ändern."""
        if self.feeder:
            for src in self.feeder.sources:
                if src.label == label:
                    src.volume = volume

    def mic_gate(self):
        if self.feeder:
            for src in self.feeder.sources:
                if src.gate:
                    return src.gate
        return None

    def set_gate(self, threshold_db):
        """Noise-Gate-Schwelle des Mikros sofort ändern (None = aus)."""
        gate = self.mic_gate()
        if gate:
            gate.threshold_db = threshold_db

    def segments(self, run=None):
        """Segmentdateien eines Durchgangs (oder aller), in zeitlicher Reihenfolge."""
        pattern = "r*_seg_*.ts" if run is None else f"r{run:03d}_seg_*.ts"
        return sorted(glob.glob(os.path.join(BUFFER_DIR, pattern)))

    @staticmethod
    def seg_index(path):
        return int(os.path.basename(path).rsplit("_", 1)[1][:-3])

    def run_info(self, run, first_seg):
        """(Codec, Auflösung) eines Durchgangs, damit nur Passendes zusammengefügt wird
        (z.B. spielt ein Spiel in einer anderen Auflösung als der Desktop)."""
        if run not in self._run_info:
            r = subprocess.run([self.ffmpeg, "-hide_banner", "-i", first_seg],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", creationflags=NO_WINDOW)
            m = re.search(r"Video: (\w+).*?, (\d{2,5}x\d{2,5})", r.stderr or "")
            if not m:
                return None  # (noch) nicht lesbar -> nicht zwischenspeichern
            self._run_info[run] = m.groups()
        return self._run_info[run]

    def estimate_bytes(self, seconds):
        """Ungefähre Clipgröße aus den zuletzt geschriebenen Abschnitten (None = noch unbekannt)."""
        segs = self.segments()[-7:-1]  # der letzte wird gerade noch geschrieben
        if len(segs) < 2:
            return None
        try:
            per_second = sum(os.path.getsize(s) for s in segs) / (len(segs) * SEGMENT_SECONDS)
        except OSError:
            return None
        return per_second * seconds

    def cleanup_loop(self):
        while True:
            time.sleep(5)
            if self.saving.locked() or self.restarting:
                continue
            segs = self.segments()
            for old in segs[:-KEEP_SEGMENTS]:
                try:
                    os.remove(old)
                except OSError:
                    pass
            # Durchgänge ohne Dateien vergessen (der laufende bleibt)
            alive = {int(os.path.basename(s)[1:4]) for s in segs[-KEEP_SEGMENTS:]}
            self.runs = [r for r in self.runs if r["id"] in alive or r["id"] == self.run_id]

    def save(self):
        if not self.saving.acquire(blocking=False):
            print("Speichere bereits, bitte kurz warten ...")
            return
        print(f"[{datetime.now():%H:%M:%S}] Taste erkannt, speichere ...")
        self.on_state(True)
        try:
            press_wall = time.time()  # Zeitpunkt des Tastendrucks
            game = foreground_game()  # welches Spiel war gerade im Vordergrund?
            if not self.runs:
                print("Noch nichts aufgenommen.")
                return
            cur = self.runs[-1]
            press_idx = int((press_wall - cur["t0"]) // SEGMENT_SECONDS)
            # Warten, bis das Segment mit dem Tastendruck fertig geschrieben ist
            # (ffmpeg schreibt mit Verzögerung; sonst fehlen die letzten Sekunden)
            next_seg = os.path.join(BUFFER_DIR, f"r{cur['id']:03d}_seg_{press_idx + 1:06d}.ts")
            deadline = time.time() + SEGMENT_SECONDS + 5
            while (cur["end"] is None and not os.path.exists(next_seg)
                   and time.time() < deadline and self.proc.poll() is None):
                time.sleep(0.2)

            # Passende Segmente aus allen Durchgängen im Zeitfenster sammeln
            want_start = press_wall - REPLAY_SECONDS
            chosen = []  # (Datei, Startzeit, Durchgang)
            for run in list(self.runs):
                for s in self.segments(run["id"]):
                    start = run["t0"] + self.seg_index(s) * SEGMENT_SECONDS
                    end = run["end"] if run["end"] and s == self.segments(run["id"])[-1] \
                        else start + SEGMENT_SECONDS
                    if end > want_start and start <= press_wall:
                        chosen.append((s, start, run))
            if not chosen:
                print("Noch nichts aufgenommen.")
                return
            # Nur Durchgänge mit gleichem Codec/Auflösung wie der letzte zusammenfügen
            last_info = self.run_info(chosen[-1][2]["id"], chosen[-1][0])
            ids = []
            for _, _, run in reversed(chosen):
                if run["id"] in ids:
                    continue
                first = self.segments(run["id"])[0]
                if ids and self.run_info(run["id"], first) != last_info:
                    break
                ids.append(run["id"])
            chosen = [c for c in chosen if c[2]["id"] in ids]
            segs = [c[0] for c in chosen]
            offset = max(0.0, want_start - chosen[0][1])
            # Lücken zwischen Durchgängen (Neustart der Aufnahme) vom Clip abziehen,
            # damit er trotzdem am Tastendruck endet
            gaps = 0.0
            runs_used = [r for r in self.runs if r["id"] in ids]
            for a, b in zip(runs_used, runs_used[1:]):
                if a["end"]:
                    gaps += max(0.0, b["t0"] - max(a["end"], want_start))
            duration = max(1.0, REPLAY_SECONDS - gaps)
            if len(runs_used) > 1:
                print(f"Clip aus {len(runs_used)} Abschnitten (Aufnahme war kurz unterbrochen).")

            # Zweite Namen für die Abschnitte (Hardlinks), damit das Aufräumen nichts
            # weglöscht. Kostet anders als Kopien keinen Plattenzugriff.
            work = tempfile.mkdtemp(prefix="replay_save_")
            copies = []
            for s in segs:
                dst = os.path.join(work, os.path.basename(s))
                try:
                    os.link(s, dst)
                except OSError:
                    shutil.copyfile(s, dst)
                copies.append(dst)
            # Abschnitte eines Durchgangs als ein Strom (concat-Protokoll): Die
            # Original-Zeitstempel bleiben erhalten. Der concat-Demuxer allein setzte jeden
            # Abschnitt neu an und riss dabei an jeder Naht ~40 ms Lücke in den Ton.
            listfile = os.path.join(work, "list.txt")
            with open(listfile, "w", encoding="utf-8") as f:
                for rid in ids[::-1]:
                    part = [c for c, (_, _, run) in zip(copies, chosen) if run["id"] == rid]
                    f.write("file 'concat:" + "|".join(p.replace(os.sep, "/") for p in part) + "'\n")
            # Genau auf einem Keyframe beginnen, damit Bild und Ton zusammen starten
            # (sonst beginnt das Bild am Keyframe davor und der Ton woanders).
            cut, extra = self.keyframe_cut(copies[0], offset)

            name = datetime.fromtimestamp(press_wall).strftime("Replay_%Y-%m-%d_%H-%M-%S.mp4")
            out = os.path.join(OUTPUT_DIR, name)
            r = run_low_priority(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "concat", "-safe", "0", "-protocol_whitelist", "file,concat",
                 "-i", listfile,
                 # Kein -ss bei 0: Der erste Keyframe kann eine leicht negative
                 # Dekodier-Zeit haben und würde sonst verworfen.
                 *(["-ss", f"{cut:.3f}"] if cut > 0 else []), "-t", f"{duration + extra:.3f}",
                 "-c", "copy", "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero",
                 *(["-tag:v", "hvc1"] if self.video_fmt == "hevc" else []),  # HEVC-Kompatibilität
                 "-movflags", "+faststart", out])
            shutil.rmtree(work, ignore_errors=True)
            if r.returncode == 0 and os.path.exists(out):
                mb = os.path.getsize(out) / 1e6
                print(f"[{datetime.now():%H:%M:%S}] Gespeichert: {out} ({mb:.0f} MB)")
                winsound.MessageBeep(winsound.MB_OK)
                if game:
                    update_clip_meta(name, game=game)
                self.notify("Replay gespeichert", f"{name} ({mb:.0f} MB)")
            else:
                print("Speichern fehlgeschlagen:\n" + r.stderr[-2000:])
                winsound.MessageBeep(winsound.MB_ICONHAND)
                self.notify("Speichern fehlgeschlagen", f"Details in {LOG_FILE}")
        except Exception as e:
            print(f"Fehler beim Speichern: {e!r}")
            self.notify("Speichern fehlgeschlagen", str(e))
        finally:
            self.saving.release()
            self.on_state(False)

    def keyframe_cut(self, first_seg, offset):
        """Schnittpunkt im zusammengefügten Strom: der letzte Keyframe bis `offset` s nach
        Beginn des ersten Abschnitts. Gibt (Schnitt in s, zusätzliche Länge davor) zurück.
        Nutzt nur ffmpeg (dekodiert die 5 Keyframes des Abschnitts, ~0,2 s)."""
        try:
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-nostats", "-copyts", "-skip_frame", "nokey",
                 "-i", first_seg, "-map", "0:v", "-vf", "showinfo", "-f", "null", "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=NO_WINDOW | BELOW_NORMAL)
            base = float(re.search(r"start: (-?[0-9.]+)", r.stderr).group(1))
            keys = [float(k) for k in re.findall(r"pts_time:(-?[0-9.]+)", r.stderr)]
            v0 = min(keys)  # jeder Abschnitt beginnt mit einem Keyframe
            target = v0 + offset
            key = max([k for k in keys if k <= target + 0.001], default=v0)
            # ffmpeg schneidet beim Kopieren nach der Dekodier-Zeit (dts). Mit B-Frames liegt
            # sie vor der Anzeige-Zeit des Keyframes -> dts des Keyframes nachschlagen.
            r = subprocess.run(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-copyts", "-i", first_seg,
                 "-map", "0:v", "-c", "copy", "-f", "framemd5", "-"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=20, creationflags=NO_WINDOW | BELOW_NORMAL)
            num, den = map(int, re.search(r"#tb 0: (\d+)/(\d+)", r.stdout).groups())
            key_dts = key
            for line in r.stdout.splitlines():
                parts = line.split(",")
                if len(parts) > 2 and parts[0].strip() == "0":
                    if abs(int(parts[2]) * num / den - key) < 0.002:
                        key_dts = min(key, int(parts[1]) * num / den)
                        break
            cut = max(0.0, key_dts - base - 0.0005)  # knapp davor, damit der Keyframe drin ist
            return cut, max(0.0, target - key)
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            return offset, 0.0

    def stop(self, keep_buffer=False):
        if self.runs and self.runs[-1]["id"] == self.run_id and self.runs[-1]["end"] is None:
            self.runs[-1]["end"] = time.time()  # Ende dieses Durchgangs merken
        if self.feeder:
            self.feeder.running = False  # Audio-Threads beenden
        if self.proc and self.proc.stdin:
            try:
                self.proc.stdin.close()  # Audio-Leitung sauber schließen
            except OSError:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if not keep_buffer:
            shutil.rmtree(BUFFER_DIR, ignore_errors=True)


def make_icon(color, size=256) -> Image.Image:
    """Rundes Aufnahme-Symbol (roter Punkt im dunklen Ring). Wird 4-fach größer gezeichnet
    und dann verkleinert, damit die Kanten auch auf hochauflösenden Bildschirmen glatt sind."""
    big = size * 4
    k = big / 64  # Maße unten in einem 64er-Raster
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2 * k, 2 * k, 62 * k, 62 * k), fill=(30, 30, 30, 255),
              outline=(230, 230, 230, 255), width=round(4 * k))
    d.ellipse((16 * k, 16 * k, 48 * k, 48 * k), fill=color)
    return img.resize((size, size), Image.LANCZOS)


ICON_SIZES = [(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)]


def enable_dpi_awareness():
    """Dem System sagen, dass wir hohe DPI selbst beherrschen. Sonst zeichnet Windows
    Tray-Symbol und Menüs klein und vergrößert sie danach unscharf (z.B. bei 125 %)."""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-Monitor V2
    except (AttributeError, OSError):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT),
                                     wt.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class Indicator(threading.Thread):
    """Kleines Aufnahme-Symbol unten rechts auf dem aufgenommenen Monitor. Über Spielen
    im Vollbild nur kurz: beim Wechsel ins Spiel und beim Speichern (siehe position()).

    Das Fenster ist für Bildschirmaufnahmen gesperrt (WDA_EXCLUDEFROMCAPTURE, ab Windows 10
    2004): Man sieht es am Bildschirm, im Video ist an der Stelle das Bild darunter. Klicks
    gehen durch das Fenster hindurch, und es nimmt dem Spiel nie den Fokus weg."""

    SIZE, MARGIN = 14, 6          # in Pixeln bei 100 % Skalierung
    FLASH = 3.0                   # Sekunden sichtbar über Vollbild-Spielen
    WM_APP_STATE, WM_APP_QUIT = 0x8001, 0x8002

    def __init__(self):
        super().__init__(daemon=True, name="Indicator")
        self.hwnd = None
        self.saving = False
        self.visible = SHOW_INDICATOR
        self.error = None
        self.ready = threading.Event()
        self._cache = {}
        self._shown = None   # zuletzt gezeichnet: (x, y, Größe, speichert)
        self._ticks = 0
        self._full = None         # Vollbild-Fenster auf dem aufgenommenen Monitor
        self._flash_until = 0.0   # bis dahin auch über Vollbild-Spielen zeigen

    # --- von anderen Threads aus aufrufen ---
    def set_saving(self, saving):
        if saving:  # Tastendruck bestätigen, auch über Vollbild-Spielen (kurz)
            self._flash_until = time.monotonic() + self.FLASH
        self.saving = saving
        self._post(self.WM_APP_STATE)

    def set_visible(self, visible):
        self.visible = visible
        self._post(self.WM_APP_STATE)

    def stop(self):
        self._post(self.WM_APP_QUIT)

    def _post(self, msg):
        if self.hwnd:
            ctypes.windll.user32.PostMessageW(self.hwnd, msg, 0, 0)

    # --- Fenster-Thread ---
    def run(self):
        u32, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")  # eigene Prototypen
        u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.CreateWindowExW.restype = wt.HWND
        u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        u32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                                            ctypes.POINTER(wt.SIZE), wt.HDC,
                                            ctypes.POINTER(wt.POINT), wt.COLORREF,
                                            ctypes.POINTER(_BLENDFUNCTION), wt.DWORD]
        u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wt.UINT]
        u32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
        u32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
        u32.DestroyWindow.argtypes = [wt.HWND]
        u32.GetForegroundWindow.restype = wt.HWND
        u32.WindowFromPoint.restype = wt.HWND
        u32.WindowFromPoint.argtypes = [wt.POINT]
        u32.GetAncestor.restype = wt.HWND
        u32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
        u32.MonitorFromWindow.restype = wt.HANDLE
        u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
        u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u32.EnumDisplayMonitors.argtypes = [wt.HDC, ctypes.c_void_p, MONITORENUMPROC, wt.LPARAM]
        gdi.CreateDIBSection.restype = wt.HBITMAP
        gdi.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                         ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        gdi.CreateCompatibleDC.restype = wt.HDC
        gdi.CreateCompatibleDC.argtypes = [wt.HDC]
        gdi.SelectObject.restype = wt.HANDLE
        gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
        gdi.DeleteDC.argtypes = [wt.HDC]
        try:
            self._proc = WNDPROC(lambda h, m, w, l: u32.DefWindowProcW(h, m, w, l))
            hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
            wc = _WNDCLASSEXW(cbSize=ctypes.sizeof(_WNDCLASSEXW), lpfnWndProc=self._proc,
                              hInstance=hinst, lpszClassName="ReplayRecorderIndicator")
            u32.RegisterClassExW(ctypes.byref(wc))
            # LAYERED | TRANSPARENT (Klicks gehen durch) | TOPMOST | TOOLWINDOW | NOACTIVATE
            ex = 0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000
            self.hwnd = u32.CreateWindowExW(ex, "ReplayRecorderIndicator", "Replay-Recorder",
                                            0x80000000, 0, 0, 1, 1, None, None, hinst, None)
            if not self.hwnd:
                raise OSError("Fenster konnte nicht erstellt werden")
            if not u32.SetWindowDisplayAffinity(self.hwnd, 0x11):  # WDA_EXCLUDEFROMCAPTURE
                # Älteres Windows: Das Symbol wäre im Video zu sehen, also lieber gar nicht zeigen
                u32.DestroyWindow(self.hwnd)
                self.hwnd = None
                raise OSError("Windows-Version zu alt, das Symbol wäre im Video zu sehen")
        except OSError as e:
            self.error = str(e)
            print(f"Aufnahme-Symbol nicht verfügbar: {e}")
            self.ready.set()
            return
        self._u32, self._gdi = u32, gdi
        u32.SetTimer(self.hwnd, 1, 1000, None)  # Position und "ganz oben" regelmäßig prüfen
        self._update()
        self.ready.set()
        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_APP_QUIT:
                break
            if msg.message in (self.WM_APP_STATE, 0x113):  # eigene Nachricht oder WM_TIMER
                try:
                    self._update()
                except Exception as e:  # Anzeige darf die Aufnahme nie stören
                    print(f"Aufnahme-Symbol: {e!r}")
                continue
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        u32.DestroyWindow(self.hwnd)
        self.hwnd = None

    def _monitor(self):
        """Monitor, den ffmpeg aufnimmt: 0 = Hauptmonitor, danach die übrigen."""
        u32 = self._u32
        handles = []
        cb = MONITORENUMPROC(lambda h, dc, r, l: handles.append(h) or True)
        u32.EnumDisplayMonitors(None, None, cb, 0)
        infos = []
        for h in handles:
            mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
            u32.GetMonitorInfoW(h, ctypes.byref(mi))
            infos.append((h, mi))
        infos.sort(key=lambda x: not (x[1].dwFlags & 1))  # Hauptmonitor zuerst
        return infos[MONITOR] if 0 <= MONITOR < len(infos) else infos[0]

    def position(self):
        """(x, y, Größe, Vollbild-Fenster oder None) für das Symbol.

        Über einem Vollbild-Spiel darf das Symbol nur kurz zu sehen sein: Jedes Fenster
        darüber zwingt Windows in einen langsameren Darstellungsmodus (gemessen mit
        PresentMon in Valheim: ca. 22 statt 220 fps, "Composed: Flip" statt "Hardware:
        Independent Flip"). Eigene Hardware-Ebenen (MPO), die das vermeiden würden,
        bieten viele Monitore/Treiber nicht an."""
        u32 = self._u32
        hmon, mi = self._monitor()
        area = mi.rcWork
        # Welches Fenster liegt oben auf dem aufgenommenen Monitor? (Nicht nur das im
        # Vordergrund: Bei zwei Monitoren kann das Spiel vorne liegen, ohne aktiv zu sein.)
        m = mi.rcMonitor
        top = u32.WindowFromPoint(wt.POINT((m.left + m.right) // 2, (m.top + m.bottom) // 2))
        top = u32.GetAncestor(top, 2) if top else None  # GA_ROOT
        full = top if top and fullscreen_app(top) else None
        if full:
            area = m  # ganz in die Ecke, die Taskleiste ist verdeckt
        dpi = ctypes.c_uint(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(wt.HANDLE(hmon), 0, ctypes.byref(dpi),
                                                  ctypes.byref(ctypes.c_uint()))
        except (AttributeError, OSError):
            pass
        scale = dpi.value / 96
        size, margin = round(self.SIZE * scale), round(self.MARGIN * scale)
        return area.right - margin - size, area.bottom - margin - size, size, full

    def game_on_monitor(self):
        """True, wenn gerade ein Vollbild-Spiel den aufgenommenen Monitor füllt."""
        return bool(self.hwnd) and bool(self.position()[3])

    def _update(self):
        u32, gdi = self._u32, self._gdi
        if not (self.visible and SHOW_INDICATOR):
            if self._shown:
                u32.ShowWindow(self.hwnd, 0)
                self._shown = None
            return
        x, y, size, full = self.position()
        now = time.monotonic()
        if full != self._full:  # Spiel ist gerade ins Vollbild gekommen -> kurz zeigen
            self._full = full
            if full:
                self._flash_until = now + self.FLASH
        if full:
            if now >= self._flash_until:  # Zeit um: weg, damit das Spiel schnell bleibt
                u32.KillTimer(self.hwnd, 2)
                if self._shown:
                    u32.ShowWindow(self.hwnd, 0)
                    self._shown = None
                return
            # pünktlich wieder ausblenden (der Sekundentakt wäre bis zu 1 s zu spät)
            u32.SetTimer(self.hwnd, 2, int((self._flash_until - now) * 1000) + 20, None)
        state = (x, y, size, self.saving)
        self._ticks += 1
        if state == self._shown:
            # Nichts geändert: nicht neu zeichnen, nur ab und zu wieder nach ganz oben
            if self._ticks % 5 == 0:
                u32.SetWindowPos(self.hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
            return
        self._shown = state
        bitmap = self._bitmap(size)
        hdc = gdi.CreateCompatibleDC(None)
        old = gdi.SelectObject(hdc, bitmap)
        blend = _BLENDFUNCTION(0, 0, 230, 1)  # AC_SRC_ALPHA, leicht durchsichtig
        u32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(wt.POINT(x, y)),
                                ctypes.byref(wt.SIZE(size, size)), hdc,
                                ctypes.byref(wt.POINT(0, 0)), 0, ctypes.byref(blend), 2)
        gdi.SelectObject(hdc, old)
        gdi.DeleteDC(hdc)
        # ganz nach oben, ohne Fokus (SWP_NOSIZE|NOMOVE|NOACTIVATE|SHOWWINDOW)
        u32.SetWindowPos(self.hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)

    def _bitmap(self, size):
        key = (size, self.saving)
        if key not in self._cache:
            color = (255, 170, 0, 255) if self.saving else (220, 30, 30, 255)
            px = np.asarray(make_icon(color, size), dtype=np.float32)
            a = px[..., 3:4] / 255
            bgra = np.concatenate([px[..., 2::-1] * a, px[..., 3:4]], axis=2)  # vormultipliziert
            data = np.ascontiguousarray(bgra.round().astype(np.uint8))
            bih = _BITMAPINFOHEADER(biSize=ctypes.sizeof(_BITMAPINFOHEADER), biWidth=size,
                                    biHeight=-size, biPlanes=1, biBitCount=32)
            bits = ctypes.c_void_p()
            hbm = self._gdi.CreateDIBSection(None, ctypes.byref(bih), 0, ctypes.byref(bits),
                                             None, 0)
            ctypes.memmove(bits, data.ctypes.data, data.nbytes)
            self._cache[key] = hbm
        return self._cache[key]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KeyCapture:
    """Kleines Fenster "Taste drücken ...": Die nächste Taste oder Kombination wird die
    neue Speichern-Taste. Solange das Fenster offen ist, fängt ein Tastatur-Hook alle Tasten
    ab (auch Druck oder Alt, die sonst Screenshot bzw. Menüs auslösen würden). Der Hook ist
    nur in diesen Sekunden aktiv."""

    TIMEOUT = 20      # Sekunden, dann Abbruch
    WIDTH, HEIGHT = 520, 176
    WM_APP_REDRAW, WM_APP_QUIT = 0x8001, 0x8002

    def __init__(self, try_register=True):
        self.try_register = try_register
        self.held = set()        # gedrückte Zusatztasten (Namen)
        self.swallowed = set()   # Tastencodes, deren Drücken abgefangen wurde
        self.result = None       # (Zusatztasten, Taste), False = abgebrochen
        self.message = ""        # Hinweis, warum die letzte Taste nicht geht
        self.tid = None
        self._done_at = None

    # --- Ablauf (ohne Windows-Teil, damit testbar) ---
    def feed(self, vk, down):
        """Ein Tastenereignis verarbeiten. Gibt True zurück, wenn es abgefangen wird."""
        if down:
            self.swallowed.add(vk)
            if self.result is not None:
                return True
            mod = MOD_VKS.get(vk)
            if mod:
                self.held.add(mod)
                self.message = ""
                return True
            if vk == 0x1B and not self.held:  # Esc
                self.result = False
                return True
            name = key_name(vk)
            mods = [m for m in MOD_ORDER if m in self.held]
            if name is None:
                self.message = "Diese Taste geht leider nicht, bitte eine andere."
                return True
            problem = hotkey_problem(mods, name, self.try_register)
            if problem:
                self.message = problem
                return True
            self.result = (mods, name)
            return True
        if vk in self.swallowed:  # Loslassen nur abfangen, wenn das Drücken abgefangen wurde
            self.swallowed.discard(vk)
            mod = MOD_VKS.get(vk)
            if mod and not any(MOD_VKS.get(v) == mod for v in self.swallowed):
                self.held.discard(mod)
            return True
        return False

    def finished(self):
        """Fertig, sobald ein Ergebnis da ist und alle abgefangenen Tasten losgelassen sind."""
        return self.result is not None and not self.swallowed

    def image(self, scale=1.0):
        """Fensterinhalt als RGBA-Bild."""
        from PIL import ImageFont
        w, h = round(self.WIDTH * scale), round(self.HEIGHT * scale)
        big = 4  # größer zeichnen, dann verkleinern (glatte Kanten)
        img = Image.new("RGBA", (w * big, h * big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        k = scale * big

        def font(px, bold=False):
            try:
                return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", round(px * k))
            except OSError:
                return ImageFont.load_default(round(px * k))

        d.rounded_rectangle((0, 0, w * big - 1, h * big - 1), radius=round(14 * k),
                            fill=(32, 32, 32, 245), outline=(90, 90, 90, 255),
                            width=max(1, round(1.5 * k)))
        d.ellipse((20 * k, 22 * k, 34 * k, 36 * k), fill=(220, 30, 30, 255))
        d.text((44 * k, 16 * k), "Speichern-Taste festlegen", font=font(17, True),
               fill=(240, 240, 240, 255))
        if self.result:
            main, color = hotkey_label(*self.result), (120, 220, 120, 255)
        elif self.held:
            main, color = hotkey_label(self.held, "").rstrip("+") + " + …", (255, 255, 255, 255)
        else:
            main, color = "Taste drücken …", (255, 255, 255, 255)
        d.text((20 * k, 52 * k), main, font=font(32, True), fill=color)
        if self.result:
            hint, hcolor = "Wird übernommen.", (170, 170, 170, 255)
        elif self.message:
            hint, hcolor = self.message, (255, 140, 120, 255)
        else:
            hint, hcolor = ("Eine Taste wie Druck oder F9, oder eine Kombination "
                            "wie Alt+F10."), (170, 170, 170, 255)
        f = font(14)
        lines, line = [], ""
        for word in hint.split():  # auf die Fensterbreite umbrechen
            test = f"{line} {word}".strip()
            if d.textlength(test, font=f) > (self.WIDTH - 40) * k and line:
                lines.append((line, hcolor))
                line = word
            else:
                line = test
        lines.append((line, hcolor))
        if not self.result:
            lines.append(("Esc bricht ab.", (170, 170, 170, 255)))
        for i, (text, color) in enumerate(lines[:3]):
            d.text((20 * k, (110 + i * 20) * k), text, font=f, fill=color)
        return img.resize((w, h), Image.LANCZOS)

    # --- Windows-Teil ---
    def run(self):
        """Fenster zeigen und warten. Gibt (Zusatztasten, Taste) oder None zurück."""
        u32, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        k32 = ctypes.WinDLL("kernel32")
        u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.CreateWindowExW.restype = wt.HWND
        u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        u32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                                            ctypes.POINTER(wt.SIZE), wt.HDC,
                                            ctypes.POINTER(wt.POINT), wt.COLORREF,
                                            ctypes.POINTER(_BLENDFUNCTION), wt.DWORD]
        u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wt.UINT]
        u32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
        u32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
        u32.DestroyWindow.argtypes = [wt.HWND]
        u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.MonitorFromPoint.restype = wt.HANDLE
        u32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
        u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
        u32.SetWindowsHookExW.restype = wt.HANDLE
        u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
        u32.CallNextHookEx.restype = ctypes.c_ssize_t
        u32.CallNextHookEx.argtypes = [wt.HANDLE, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        u32.UnhookWindowsHookEx.argtypes = [wt.HANDLE]
        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        u32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
        shcore = ctypes.WinDLL("shcore")
        shcore.GetDpiForMonitor.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.POINTER(wt.UINT),
                                            ctypes.POINTER(wt.UINT)]
        gdi.CreateDIBSection.restype = wt.HBITMAP
        gdi.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                         ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        gdi.CreateCompatibleDC.restype = wt.HDC
        gdi.CreateCompatibleDC.argtypes = [wt.HDC]
        gdi.SelectObject.restype = wt.HANDLE
        gdi.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
        gdi.DeleteObject.argtypes = [wt.HANDLE]
        gdi.DeleteDC.argtypes = [wt.HDC]
        k32.GetModuleHandleW.restype = wt.HINSTANCE

        self.tid = k32.GetCurrentThreadId()
        hinst = k32.GetModuleHandleW(None)
        proc = WNDPROC(lambda h, m, w, l: u32.DefWindowProcW(h, m, w, l))
        wc = _WNDCLASSEXW(cbSize=ctypes.sizeof(_WNDCLASSEXW), lpfnWndProc=proc,
                          hInstance=hinst, lpszClassName="ReplayRecorderKeyCapture")
        u32.RegisterClassExW(ctypes.byref(wc))
        # LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE
        hwnd = u32.CreateWindowExW(0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000,
                                   "ReplayRecorderKeyCapture", "Replay-Recorder", 0x80000000,
                                   0, 0, 1, 1, None, None, hinst, None)
        if not hwnd:
            return None
        u32.SetWindowDisplayAffinity(hwnd, 0x11)  # nicht in Aufnahmen

        # Mitte des Monitors mit dem Mauszeiger (dort wurde das Tray-Menü geöffnet)
        pt = wt.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        mon = u32.MonitorFromPoint(pt, 2)
        mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        u32.GetMonitorInfoW(mon, ctypes.byref(mi))
        dpi_x, dpi_y = wt.UINT(96), wt.UINT(96)
        try:
            shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        except (AttributeError, OSError):
            pass
        scale = dpi_x.value / 96
        work = mi.rcWork
        w, h = round(self.WIDTH * scale), round(self.HEIGHT * scale)
        x = work.left + (work.right - work.left - w) // 2
        y = work.top + (work.bottom - work.top - h) // 2

        def draw():
            px = np.asarray(self.image(scale), dtype=np.float32)
            a = px[..., 3:4] / 255
            bgra = np.ascontiguousarray(
                np.concatenate([px[..., 2::-1] * a, px[..., 3:4]], axis=2).round().astype(np.uint8))
            bih = _BITMAPINFOHEADER(biSize=ctypes.sizeof(_BITMAPINFOHEADER), biWidth=w,
                                    biHeight=-h, biPlanes=1, biBitCount=32)
            bits = ctypes.c_void_p()
            hbm = gdi.CreateDIBSection(None, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
            ctypes.memmove(bits, bgra.ctypes.data, bgra.nbytes)
            hdc = gdi.CreateCompatibleDC(None)
            old = gdi.SelectObject(hdc, hbm)
            u32.UpdateLayeredWindow(hwnd, None, ctypes.byref(wt.POINT(x, y)),
                                    ctypes.byref(wt.SIZE(w, h)), hdc, ctypes.byref(wt.POINT(0, 0)),
                                    0, ctypes.byref(_BLENDFUNCTION(0, 0, 255, 1)), 2)
            gdi.SelectObject(hdc, old)
            gdi.DeleteDC(hdc)
            gdi.DeleteObject(hbm)
            u32.SetWindowPos(hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)

        def on_key(code, wparam, lparam):
            if code == 0:
                info = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                down = wparam in (0x100, 0x104)   # WM_KEYDOWN, WM_SYSKEYDOWN
                if down or wparam in (0x101, 0x105):
                    before = (self.result, frozenset(self.held), self.message)
                    swallow = self.feed(info.vkCode, down)
                    if (self.result, frozenset(self.held), self.message) != before:
                        u32.PostMessageW(hwnd, self.WM_APP_REDRAW, 0, 0)
                    if self.finished():
                        u32.PostMessageW(hwnd, self.WM_APP_QUIT, 0, 0)
                    if swallow:
                        return 1
            return u32.CallNextHookEx(None, code, wparam, lparam)

        hook_proc = HOOKPROC(on_key)
        hook = u32.SetWindowsHookExW(13, hook_proc, hinst, 0)  # WH_KEYBOARD_LL
        try:
            if not hook:
                return None
            draw()
            u32.SetTimer(hwnd, 1, int(self.TIMEOUT * 1000), None)  # Abbruch nach 20 s
            u32.SetTimer(hwnd, 2, 250, None)                  # Nachlauf prüfen
            msg = wt.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_APP_REDRAW:
                    draw()
                    if self.result and self._done_at is None:
                        self._done_at = time.monotonic()
                elif msg.message == self.WM_APP_QUIT:
                    break
                elif msg.message == 0x113:  # WM_TIMER
                    if msg.wParam == 1 and self.result is None:
                        self.result = False
                        break
                    # Ergebnis da, aber eine Taste klemmt im "abgefangen"-Zustand: nach 2 s
                    # trotzdem fertig (die Taste wird dann nicht mehr abgefangen).
                    if self._done_at and time.monotonic() - self._done_at > 2:
                        break
                else:
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
            if self.result:
                time.sleep(0.5)  # Ergebnis kurz zeigen
        finally:
            # Aufräumen darf das Ergebnis nie verhindern
            try:
                if hook:
                    u32.UnhookWindowsHookEx(hook)
                u32.DestroyWindow(hwnd)
                u32.UnregisterClassW("ReplayRecorderKeyCapture", hinst)
            except Exception as e:
                print(f"Tastenfenster aufräumen: {e!r}")
        return self.result or None


class TrayIcon(pystray.Icon):
    """pystray lädt das Symbol in der großen Standardgröße, Windows verkleinert es dann
    noch einmal für den Infobereich. Hier wird es direkt in der Tray-Größe geladen."""

    def _assert_icon_handle(self):
        if self._icon_handle:
            return
        from pystray._util import win32
        u32 = ctypes.windll.user32
        try:
            size = u32.GetSystemMetricsForDpi(49, u32.GetDpiForSystem())  # SM_CXSMICON
        except AttributeError:
            size = u32.GetSystemMetrics(49)
        fd, path = tempfile.mkstemp(suffix=".ico")
        os.close(fd)
        try:
            self.icon.save(path, format="ICO", sizes=ICON_SIZES)
            self._icon_handle = win32.LoadImage(None, path, win32.IMAGE_ICON, size, size,
                                                win32.LR_LOADFROMFILE)
        finally:
            os.remove(path)


ICON_REC = make_icon((220, 30, 30, 255))     # rot: nimmt auf
ICON_SAVE = make_icon((255, 170, 0, 255))    # orange: speichert gerade


def message_box(text, title="Replay-Recorder", error=True):
    user32.MessageBoxW(None, str(text), title, 0x10 if error else 0x40)


def setup_logging():
    """Ohne Konsole (pythonw) gehen Ausgaben in recorder.log."""
    if sys.stdout is None or sys.stderr is None:
        log = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    print(f"\n===== Start {datetime.now():%Y-%m-%d %H:%M:%S} =====")


class HotkeyThread(threading.Thread):
    """Globale Tasten (funktionieren auch im Spiel) über RegisterHotKey."""

    def __init__(self, rec, on_quit):
        super().__init__(daemon=True)
        self.rec = rec
        self.on_quit = on_quit
        self.tid = None
        self.ready = threading.Event()
        self.error = None
        self._request = None     # (Zusatztasten, Taste) für rebind()
        self._answer = threading.Event()
        self._ok = False

    WM_APP_REBIND = 0x8001

    def rebind(self, mods, key):
        """Speichern-Taste wechseln (aus einem anderen Thread). True, wenn es geklappt hat."""
        self._request = (mods, key)
        self._answer.clear()
        user32.PostThreadMessageW(self.tid, self.WM_APP_REBIND, 0, 0)
        return self._answer.wait(5) and self._ok

    def _do_rebind(self):
        mods, key = self._request
        user32.UnregisterHotKey(None, 1)
        flags = sum(MOD[m.upper()] for m in mods) | MOD_NOREPEAT
        self._ok = bool(user32.RegisterHotKey(None, 1, flags, vk_code(key)))
        if not self._ok:  # alte Taste wieder belegen
            old = sum(MOD[m.upper()] for m in HOTKEY_MODS) | MOD_NOREPEAT
            user32.RegisterHotKey(None, 1, old, vk_code(HOTKEY))
        self._answer.set()

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        mods = sum(MOD[m.upper()] for m in HOTKEY_MODS) | MOD_NOREPEAT
        if not user32.RegisterHotKey(None, 1, mods, vk_code(HOTKEY)):
            self.error = (f"Die Taste {hotkey_label()} ist schon belegt.\n"
                          "Läuft der Replay-Recorder vielleicht schon (Symbol im Tray)?")
            self.ready.set()
            return
        user32.RegisterHotKey(None, 2, MOD["CTRL"] | MOD["ALT"] | MOD_NOREPEAT,
                              vk_code(QUIT_HOTKEY))
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_APP_REBIND:
                self._do_rebind()
            elif msg.message == WM_HOTKEY:
                if msg.wParam == 1:
                    threading.Thread(target=self.rec.save, daemon=True).start()
                elif msg.wParam == 2:
                    self.on_quit()
        user32.UnregisterHotKey(None, 1)
        user32.UnregisterHotKey(None, 2)

    def stop(self):
        if self.tid:
            user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)


def main():
    enable_dpi_awareness()
    setup_logging()
    load_settings()
    try:
        refresh_autostart()
    except OSError as e:
        print(f"Autostart konnte nicht aktualisiert werden: {e}")
    if "--autostart" in sys.argv:
        # Nach der Anmeldung kurz warten, bis Treiber/Voicemeeter bereit sind
        print(f"Autostart: warte {AUTOSTART_DELAY} s ...")
        time.sleep(AUTOSTART_DELAY)
    try:
        rec = Recorder()
        rec.start()
    except RecorderError as e:
        print(f"FEHLER: {e}")
        message_box(e)
        return

    def tray_title():
        return f"Replay-Recorder: nimmt auf ({hotkey_label()} = speichern)"

    icon = TrayIcon("ReplayRecorder", ICON_REC, tray_title())
    def notify(title, text):
        # Spiel nicht stören: Ton und Symbol reichen als Rückmeldung. Auch wenn das Spiel
        # gerade nicht aktiv ist, aber den aufgenommenen Monitor füllt (zwei Monitore).
        try:
            covered = indicator.game_on_monitor()
        except Exception:
            covered = False
        if fullscreen_app() or covered:
            return
        icon.notify(text, title)

    rec.notify = notify

    indicator = Indicator()
    indicator.start()

    def set_state(saving):
        icon.icon = ICON_SAVE if saving else ICON_REC
        indicator.set_saving(saving)

    rec.on_state = set_state

    def quit_app(*_):
        hotkeys.stop()
        indicator.stop()
        icon.stop()

    hotkeys = HotkeyThread(rec, quit_app)
    hotkeys.start()
    hotkeys.ready.wait(5)
    if hotkeys.error:
        rec.stop()
        print(f"FEHLER: {hotkeys.error}")
        message_box(hotkeys.error)
        return

    def watchdog():
        """Aufnahme wieder starten, wenn sie abbricht. Häufigster Grund: ein Spiel
        wechselt in den Vollbildmodus, dann entzieht Windows kurz den Bildschirmzugriff."""
        while True:
            time.sleep(1)
            if rec.restarting or not icon.visible:
                continue
            if rec.capture_lost:
                reason = "Bildschirmaufnahme von Windows unterbrochen (z.B. Vollbild-Wechsel)"
            elif rec.proc.poll() is not None:
                reason = "ffmpeg wurde unerwartet beendet"
            else:
                continue
            print(f"[{datetime.now():%H:%M:%S}] {reason}, starte Aufnahme neu (Puffer bleibt) ...")
            rec.recover()

    def change_video(setting, value, label):
        """Qualität/Format ändern -> Aufnahme neu starten (im Hintergrund)."""
        if globals()[setting] == value:
            return

        def run():
            globals()[setting] = value
            save_settings(setting)
            print(f"Video: {setting} = {value}, starte Aufnahme neu ...")
            icon.icon = ICON_SAVE
            try:
                rec.restart()
            except RecorderError as e:
                print(f"FEHLER: {e}")
                message_box(e)
                quit_app()
                return
            finally:
                icon.icon = ICON_REC
            icon.notify("Aufnahme wurde neu gestartet. Die Sekunden davor sind "
                        "nicht mehr im Puffer.", label)
        threading.Thread(target=run, daemon=True).start()

    def choice_menu(setting, steps, title):
        def choose(value, text):
            return lambda ic, item: change_video(setting, value, f"{title}: {text}")

        def is_current(value):
            return lambda item: globals()[setting] == value

        return pystray.Menu(*[pystray.MenuItem(text, choose(v, text), checked=is_current(v),
                                               radio=True) for v, text in steps])

    def set_length(seconds):
        """Aufnahmelänge ändern. Wirkt sofort, ohne Neustart: Der Puffer behält einfach
        mehr (oder weniger) Abschnitte. Länger wird es erst, wenn so lange aufgenommen wurde."""
        def action(ic, item):
            global REPLAY_SECONDS, KEEP_SEGMENTS
            if seconds == REPLAY_SECONDS:
                return
            longer = seconds > REPLAY_SECONDS
            REPLAY_SECONDS = seconds
            KEEP_SEGMENTS = seconds // SEGMENT_SECONDS + 4
            save_settings("REPLAY_SECONDS")
            print(f"Aufnahmelänge: {length_label(seconds)}")
            icon.title = tray_title()
            text = f"{hotkey_label()} speichert jetzt die letzten {length_label(seconds)}."
            size = rec.estimate_bytes(seconds)
            if size:
                free = shutil.disk_usage(tempfile.gettempdir()).free
                amount = (f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.0f} MB")
                text += (f" Ein Clip wird gerade ca. {amount.replace('.', ',')} groß "
                         "(bei schnellen Spielszenen mehr).")
                if free < size * 3:  # Puffer + Kopie beim Speichern + fertiger Clip
                    text += f" Achtung: Auf dem Laufwerk sind nur noch {free / 1e9:.0f} GB frei."
            elif longer:
                text += " Der Puffer füllt sich ab jetzt bis zur neuen Länge."
            icon.notify(text, "Aufnahmelänge")
        return action

    def length_menu():
        steps = sorted(set(REPLAY_STEPS) | {REPLAY_SECONDS})  # eigener Wert aus settings.json
        return pystray.Menu(*[pystray.MenuItem(
            length_label(s), set_length(s), radio=True,
            checked=lambda item, s=s: REPLAY_SECONDS == s) for s in steps])

    def toggle_indicator(ic, item):
        global SHOW_INDICATOR
        SHOW_INDICATOR = not SHOW_INDICATOR
        indicator.set_visible(SHOW_INDICATOR)
        save_settings("SHOW_INDICATOR")
        print(f"Aufnahme-Symbol im Bild {'an' if SHOW_INDICATOR else 'aus'}")

    def toggle_autostart(ic, item):
        enable = not autostart_enabled()
        try:
            set_autostart(enable)
            print(f"Autostart {'an' if enable else 'aus'}")
            ic.notify("Startet jetzt automatisch mit Windows." if enable
                      else "Startet nicht mehr automatisch mit Windows.", "Autostart")
        except OSError as e:
            message_box(f"Autostart konnte nicht geändert werden:\n{e}")

    def volume_menu(label, setting):
        """Untermenü mit Lautstärke-Stufen; Haken bei der aktuellen Stufe."""

        def choose(value):
            def action(ic, item):
                globals()[setting] = value
                rec.set_volume(label, value)
                save_settings(setting)
                print(f"Lautstärke {label}: {value:.0%}")
            return action

        def is_current(value):
            return lambda item: abs(globals()[setting] - value) < 1e-6

        return pystray.Menu(*[
            pystray.MenuItem("Aus" if v == 0 else f"{v:.0%}", choose(v),
                             checked=is_current(v), radio=True)
            for v in VOLUME_STEPS])

    def apply_gate(value):
        global MIC_GATE_DB
        MIC_GATE_DB = value
        rec.set_gate(value)
        save_settings("MIC_GATE_DB")
        print(f"Noise Gate: {'aus' if value is None else f'{value} dB'}")

    def calibrate_gate(*_):
        def run():
            gate = rec.mic_gate()
            if not gate:
                return
            ask = lambda text: user32.MessageBoxW(None, text, "Noise Gate einmessen",
                                                  0x1 | 0x40 | 0x40000) == 1  # OK/Abbr.
            if not ask("Schritt 1 von 2: ATMEN\n\nNach OK 5 Sekunden lang ganz normal "
                       "atmen, aber NICHT sprechen.\nSitz dabei so wie beim Spielen."):
                return
            gate.levels.clear()
            time.sleep(5)
            breath = list(gate.levels)
            if not ask("Schritt 2 von 2: SPRECHEN\n\nNach OK 5 Sekunden lang in normaler "
                       "Lautstärke sprechen (z.B. zählen)."):
                return
            gate.levels.clear()
            time.sleep(5)
            speech = list(gate.levels)
            if len(breath) < 100 or len(speech) < 100:
                message_box("Es kamen keine Mikrofon-Daten an.")
                return
            thr, gap = suggest_gate(breath, speech)
            apply_gate(thr)
            text = f"Noise Gate auf {thr} dB eingestellt."
            if gap < 8:
                text += ("\n\nAchtung: Deine Stimme ist kaum lauter als dein Atmen "
                         f"(nur {gap:.0f} dB Unterschied). Das Mikro etwas weiter vom "
                         "Mund weg oder seitlich ausrichten hilft.")
            user32.MessageBoxW(None, text, "Noise Gate einmessen", 0x40 | 0x40000)
        threading.Thread(target=run, daemon=True).start()

    def gate_menu():
        def choose(value):
            return lambda ic, item: apply_gate(value)

        def is_current(value):
            return lambda item: MIC_GATE_DB == value

        known = [v for v, _ in GATE_STEPS]
        items = [pystray.MenuItem(text, choose(v), checked=is_current(v), radio=True)
                 for v, text in GATE_STEPS]
        items.append(pystray.MenuItem(
            lambda item: f"Eingemessen ({MIC_GATE_DB} dB)", lambda *_: None,
            checked=lambda item: True, radio=True,
            visible=lambda item: MIC_GATE_DB not in known))
        items += [pystray.Menu.SEPARATOR,
                  pystray.MenuItem("Einmessen ...", calibrate_gate)]
        return pystray.Menu(*items)

    restart_requested = threading.Event()

    def restart_app(*_):
        restart_requested.set()
        quit_app()

    def open_editor(clip):
        """Clip-Editor öffnen (eigener Prozess, stört die Aufnahme nicht)."""
        def run():
            try:
                importlib.import_module("clip_editor").open_editor(sys.modules[__name__], clip)
            except Exception as e:
                print(f"Editor konnte nicht geöffnet werden: {e!r}")
                icon.notify(str(e), "Editor konnte nicht geöffnet werden")
        threading.Thread(target=run, daemon=True).start()

    def edit_latest(*_):
        clip = latest_clip()
        if clip:
            open_editor(clip)
        else:
            icon.notify("Speichere zuerst einen Replay.", "Noch keine Clips")

    capturing = threading.Lock()

    def change_hotkey(*_):
        """Neue Speichern-Taste: Fenster zeigen, nächste Taste/Kombination übernehmen."""
        def run():
            global HOTKEY, HOTKEY_MODS
            if not capturing.acquire(blocking=False):
                return  # Fenster ist schon offen
            try:
                result = KeyCapture().run()
                if not result:
                    return
                mods, key = result
                if mods == [m.upper() for m in HOTKEY_MODS] and key == HOTKEY.upper():
                    return
                old = hotkey_label()
                if not hotkeys.rebind(mods, key):
                    message_box(f"{hotkey_label(mods, key)} konnte nicht belegt werden. "
                                f"Es bleibt bei {old}.", "Speichern-Taste")
                    return
                HOTKEY, HOTKEY_MODS = key, mods
                save_settings("HOTKEY", "HOTKEY_MODS")
                print(f"Speichern-Taste: {hotkey_label()} (vorher {old})")
                icon.title = tray_title()
                icon.notify(f"{hotkey_label()} speichert jetzt die letzten "
                            f"{length_label(REPLAY_SECONDS)}.", "Speichern-Taste geändert")
            except Exception as e:
                print(f"Speichern-Taste ändern fehlgeschlagen: {e!r}")
            finally:
                capturing.release()
        threading.Thread(target=run, daemon=True).start()

    def edit_settings(*_):
        if not os.path.exists(SETTINGS_FILE):
            save_settings()
        subprocess.Popen(["notepad.exe", SETTINGS_FILE])
        icon.notify("Nach dem Speichern im Tray-Menü 'Neu starten' wählen, "
                    "damit die Änderungen wirken.", "Einstellungen")

    icon.menu = pystray.Menu(
        pystray.MenuItem(lambda item: f"Letzte {length_label(REPLAY_SECONDS)} speichern "
                         f"({hotkey_label()})",
                         lambda *_: threading.Thread(target=rec.save, daemon=True).start(),
                         default=True),  # auch per Doppelklick aufs Symbol
        pystray.MenuItem("Letzten Clip bearbeiten ...", edit_latest, visible=EDITOR),
        pystray.MenuItem("Clips ansehen und hochladen ...", lambda *_: open_editor(None),
                         visible=EDITOR),
        pystray.MenuItem("Replays-Ordner öffnen", lambda *_: os.startfile(OUTPUT_DIR)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Mikrofon-Lautstärke", volume_menu("Mikro", "MIC_VOLUME"),
                         visible=RECORD_MIC),
        pystray.MenuItem("Mikrofon Noise Gate (Atmen ausblenden)", gate_menu(),
                         visible=RECORD_MIC),
        pystray.MenuItem("Systemsound-Lautstärke", volume_menu("System", "SYSTEM_VOLUME"),
                         visible=RECORD_AUDIO),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: f"Aufnahmelänge ({length_label(REPLAY_SECONDS)})",
                         length_menu()),
        pystray.MenuItem("Videoqualität", choice_menu("QUALITY_CQ", QUALITY_STEPS,
                                                       "Videoqualität")),
        pystray.MenuItem("Videoformat", choice_menu("CODEC", CODEC_STEPS, "Videoformat")),
        pystray.MenuItem(lambda item: f"Encoder: {ENCODERS[rec.backend][0]}"
                         if rec.backend else "Encoder: -", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda item: f"Speichern-Taste ändern ({hotkey_label()}) ...",
                         change_hotkey, enabled=lambda item: not hotkeys.error),
        pystray.MenuItem("Aufnahme-Symbol (im Vollbild nur kurz)", toggle_indicator,
                         checked=lambda item: SHOW_INDICATOR,
                         enabled=lambda item: not indicator.error),
        pystray.MenuItem("Einstellungen bearbeiten", edit_settings),
        pystray.MenuItem("Mit Windows starten", toggle_autostart,
                         checked=lambda item: autostart_enabled()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Neu starten", restart_app),
        pystray.MenuItem(f"Beenden (Strg+Alt+{QUIT_HOTKEY})", quit_app),
    )

    def on_ready(ic):
        ic.visible = True
        threading.Thread(target=watchdog, daemon=True).start()
        print(f"Aufnahme läuft ({FPS} fps, Monitor {MONITOR}), Speichern mit {hotkey_label()}.")
        if rec.driver_hint:  # Grafikkarte da, aber Treiber zu alt -> CPU-Ersatz läuft
            threading.Thread(target=message_box, daemon=True, args=(
                rec.driver_hint + "\n\nBis dahin nimmt der Replay-Recorder mit dem Prozessor "
                "auf. Das funktioniert, belastet den PC beim Spielen aber spürbar.",
                "Replay-Recorder: Treiber veraltet", False)).start()
        if SETTINGS_BROKEN:
            ic.notify("settings.json enthält einen Fehler, es werden Standardwerte "
                      "benutzt. Bitte über 'Einstellungen bearbeiten' prüfen.", "Einstellungen")
        else:
            ic.notify(f"{hotkey_label()} speichert die letzten {length_label(REPLAY_SECONDS)}.",
                      "Replay-Recorder läuft")

    try:
        icon.run(setup=on_ready)
    finally:
        hotkeys.stop()
        hotkeys.join(3)  # Tasten freigeben, bevor eine neue Instanz sie belegt
        indicator.stop()
        rec.stop()
        print("Beendet.")
    if restart_requested.is_set():
        print("Starte neu ...")
        subprocess.Popen(start_command(), cwd=APP_DIR)


if __name__ == "__main__":
    try:
        if "--editor" in sys.argv and EDITOR:  # Clip-Editor (nur Plus-Variante)
            rest = sys.argv[sys.argv.index("--editor") + 1:]
            importlib.import_module("clip_editor").run(sys.modules[__name__],
                                                       rest[0] if rest else None)
        else:
            main()
    except Exception:  # unerwarteter Fehler: verständliche Meldung statt Absturzfenster
        import traceback
        details = traceback.format_exc()
        print("UNERWARTETER FEHLER:\n" + details)
        message_box("Der Replay-Recorder ist auf einen unerwarteten Fehler gestoßen und wurde "
                    f"beendet.\n\n{details.strip().splitlines()[-1]}\n\n"
                    f"Details stehen in {LOG_FILE}")
