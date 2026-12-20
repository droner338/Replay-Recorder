"""
Replay-Recorder: nimmt den Bildschirm + Systemsound + Mikro dauerhaft in einen
Ringpuffer auf und speichert per Hotkey die letzten N Sekunden als MP4. Aus demselben
Puffer entstehen auch normale Aufnahmen, die laufen, bis man sie beendet.
Läuft als Symbol im Infobereich (Tray) der Taskleiste.

Video: ffmpeg ddagrab (Desktop Duplication, GPU) -> NVENC / AMF / Quick Sync / x264
Audio: WASAPI-Loopback des Standard-Ausgabegeräts + Mikrofon (soundcard)

Weitere Module: audio.py (Ton), hotkeys.py (Tasten), indicator.py (Symbole),
winapi.py (Windows-Schnittstelle), clip_editor.py (nur Plus-Variante).
"""

import glob
import hashlib
import importlib
import importlib.util
import json
import math
import os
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

import pystray

import audio
import hotkeys
import winapi
from indicator import GRAY, ICON_SIZES, ORANGE, RED, Indicator, make_icon
from winapi import pid_alive  # auch von clip_editor benutzt

APP_NAME = "Replay-Recorder"
APP_VERSION = "1.4.0"

# ============ STANDARD-EINSTELLUNGEN (werden von settings.json überschrieben) ============
REPLAY_SECONDS = 180          # wie viele Sekunden gespeichert werden
HOTKEY = "PRINT"              # Taste zum Speichern: PRINT (Druck), F1-F24, ...
HOTKEY_MODS = []              # z.B. ["ALT"] oder ["CTRL", "SHIFT"]
RECORD_HOTKEY = "PRINT"       # startet und beendet eine normale Aufnahme, "" = keine Taste
RECORD_HOTKEY_MODS = ["CTRL", "SHIFT"]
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
SEGMENT_SECONDS = 10
# =========================================================================================

# Installiert (PyInstaller-EXE): Einstellungen + Log in %APPDATA%\Replay-Recorder,
# als Skript: im Programmordner.
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
DATA_DIR = (os.path.join(os.environ.get("APPDATA", APP_DIR), APP_NAME) if FROZEN else APP_DIR)
os.makedirs(DATA_DIR, exist_ok=True)
LOG_FILE = os.path.join(DATA_DIR, "recorder.log")
LOG_MAX_BYTES = 1_000_000
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
CLIPS_FILE = os.path.join(DATA_DIR, "clips.json")  # Zusatzinfos je Clip (z.B. Spielname)
# Plus-Variante: Clip-Editor ist mitgeliefert (fehlt in der Standard-Variante)
EDITOR = importlib.util.find_spec("clip_editor") is not None

# Eigener Pufferordner pro Programmstart (mehrere Instanzen stören sich nicht)
BUFFER_DIR = os.path.join(tempfile.gettempdir(), f"replay_recorder_buffer_{os.getpid()}")
SETTINGS_BROKEN = False

# Normale Aufnahme: Diese Datei beschreibt sie. Stürzt das Programm oder der PC ab, wird die
# Aufnahme damit beim nächsten Start fertig gespeichert.
RECORDING_FILE = "recording.json"
DISK_RESERVE = 2e9            # so viel Platz bleibt frei, vorher endet eine Aufnahme von selbst

NO_WINDOW = subprocess.CREATE_NO_WINDOW  # keine schwarzen Konsolenfenster
BELOW_NORMAL = subprocess.BELOW_NORMAL_PRIORITY_CLASS

REPLAY_STEPS = [60, 120, 180, 300, 600, 900]  # Replay-Länge im Tray-Menü (1-15 min)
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
COPY_FILTER = "hwdownload,format=bgra,format=nv12"


# ---------------------------------------------------------------- Einstellungen

# settings.json-Schlüssel -> (Variable, Typ, Erklärung)
CONFIG = {
    "replay_seconds": ("REPLAY_SECONDS", int, "Wie viele Sekunden gespeichert werden, 60 bis 900 (180 = 3 Minuten), auch im Tray-Menü"),
    "hotkey": ("HOTKEY", str, "Taste zum Speichern (einfacher im Tray-Menü unter 'Speichern-Taste ändern'): PRINT (Druck), F1-F24, PAUSE, SCROLL, INSERT, HOME, END, DELETE, PAGEUP, PAGEDOWN, NUM0-NUM9, ein Buchstabe oder eine Ziffer"),
    "hotkey_mods": ("HOTKEY_MODS", list, 'Zusatztasten zum Speichern, z.B. [] oder ["ALT"] oder ["CTRL", "SHIFT"]'),
    "record_hotkey": ("RECORD_HOTKEY", str, 'Taste, die eine normale Aufnahme startet und beendet (einfacher im Tray-Menü unter "Aufnahme-Taste ändern"), "" = keine Taste'),
    "record_hotkey_mods": ("RECORD_HOTKEY_MODS", list, 'Zusatztasten dazu, z.B. ["CTRL", "SHIFT"]'),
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
DEFAULTS = {name: globals()[name] for name, _, _ in CONFIG.values()}
LIMITS = {"REPLAY_SECONDS": (60, 900), "FPS": (10, 240), "MONITOR": (0, 15),
          "QUALITY_CQ": (1, 51), "SYSTEM_VOLUME": (0.0, 10.0), "MIC_VOLUME": (0.0, 10.0),
          "MIC_GATE_DB": (-90, 0), "AUTOSTART_DELAY": (0, 600)}


def _convert(name, kind, value):
    """Wert aus settings.json prüfen und umwandeln. ValueError/TypeError, wenn er nicht passt."""
    if kind is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "ja", "yes", "an")
        return bool(value)
    if kind is list:
        value = [str(v).upper() for v in (value if isinstance(value, list) else [value])]
        hotkeys.mod_flags(value)  # unbekannte Zusatztaste -> ValueError
        return value
    if kind is str:
        if not isinstance(value, str):
            raise TypeError("Text erwartet")
        if name in ("HOTKEY", "QUIT_HOTKEY") or name == "RECORD_HOTKEY" and value:
            hotkeys.vk_code(value)  # unbekannte Taste -> ValueError
        elif name == "OUTPUT_DIR":
            value = os.path.expandvars(os.path.expanduser(value.strip()))
            if not value:
                raise ValueError("Ordner fehlt")
        return value
    if kind == "gate" and value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("keine Zahl")
    low, high = LIMITS[name]
    value = min(high, max(low, value))
    return float(value) if kind is float else int(round(value))


def write_json(path, data):
    """JSON über eine Zwischendatei schreiben: Bei einem Absturz mittendrin bleibt die alte
    Datei heil. Wiederholt kurz, falls ein anderes Programm die Datei gerade liest."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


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
    global CODEC, ENCODER, HOTKEY, HOTKEY_MODS, RECORD_HOTKEY, RECORD_HOTKEY_MODS, SETTINGS_BROKEN
    data = _read_settings_file()
    SETTINGS_BROKEN = data is None
    data = data or {}
    for key, (name, kind, _) in CONFIG.items():
        if key in data:
            try:
                globals()[name] = _convert(name, kind, data[key])
            except (TypeError, ValueError, OverflowError) as e:
                print(f"Ungültiger Wert für {key}: {data[key]!r} ({e}), Standard wird benutzt")
    CODEC = CODEC.lower().split("_")[0]  # alte Werte (bis 1.0.0): "h264_nvenc" -> "h264"
    if CODEC not in dict(CODEC_STEPS):
        CODEC = DEFAULTS["CODEC"]
    ENCODER = ENCODER.lower()
    if ENCODER not in ("auto", *ENCODERS):
        ENCODER = DEFAULTS["ENCODER"]
    if hotkeys.is_typing_key(HOTKEY_MODS, HOTKEY):
        print(f"{hotkey_label()} allein geht nicht als Speichern-Taste, Standard wird benutzt")
        HOTKEY, HOTKEY_MODS = DEFAULTS["HOTKEY"], DEFAULTS["HOTKEY_MODS"]
    if hotkeys.is_typing_key(RECORD_HOTKEY_MODS, RECORD_HOTKEY):
        print(f"{record_label()} allein geht nicht als Aufnahme-Taste, Standard wird benutzt")
        RECORD_HOTKEY = DEFAULTS["RECORD_HOTKEY"]
        RECORD_HOTKEY_MODS = DEFAULTS["RECORD_HOTKEY_MODS"]
    if not SETTINGS_BROKEN and not all(k in data for k in CONFIG):
        save_settings()  # fehlende Einträge ergänzen, damit man alles sieht


def save_settings(*names):
    """Einstellungen schreiben. Mit `names` nur diese Variablen aktualisieren,
    damit Änderungen, die jemand von Hand in der Datei gemacht hat, erhalten bleiben."""
    data = _read_settings_file()
    try:
        if data is None:  # kaputte Datei nicht einfach überschreiben, sondern sichern
            shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE + ".kaputt.bak")
            print(f"Fehlerhafte settings.json gesichert als {SETTINGS_FILE}.kaputt.bak")
            data = {}
        for key, (name, _, _) in CONFIG.items():
            if name in names or key not in data:
                data[key] = globals()[name]
        write_json(SETTINGS_FILE, {
            "_hinweis": (f"Einstellungen von {APP_NAME}. Nach Änderungen hier im Tray-Menü "
                         "'Neu starten' wählen. Erklärungen siehe _erklärung."),
            **{key: data[key] for key in CONFIG},
            "_erklärung": {key: desc for key, (_, _, desc) in CONFIG.items()}})
    except OSError as e:
        print(f"settings.json konnte nicht gespeichert werden: {e}")


def change_setting(**values):
    """Einstellungen im laufenden Programm ändern und speichern: change_setting(CODEC="hevc")."""
    globals().update(values)
    save_settings(*values)


def hotkey_label() -> str:
    """Anzeige der eingestellten Speichern-Taste, z.B. "Alt+F10"."""
    return hotkeys.label(HOTKEY_MODS, HOTKEY)


def record_label() -> str:
    """Anzeige der Aufnahme-Taste, "" wenn keine eingestellt ist."""
    return hotkeys.label(RECORD_HOTKEY_MODS, RECORD_HOTKEY) if RECORD_HOTKEY else ""


def duration_label(seconds) -> str:
    """Laufzeit: 754 -> 12:34, 3754 -> 1:02:34."""
    minutes, s = divmod(int(seconds), 60)
    hours, m = divmod(minutes, 60)
    return f"{hours}:{m:02d}:{s:02d}" if hours else f"{m}:{s:02d}"


def length_label(seconds: int) -> str:
    """Anzeige der Replay-Länge: 180 -> 3 min, 90 -> 1:30 min."""
    m, s = divmod(int(seconds), 60)
    return f"{m} min" if not s else f"{m}:{s:02d} min"


def size_label(num_bytes) -> str:
    if num_bytes >= 1e9:
        return f"{num_bytes / 1e9:.1f} GB".replace(".", ",")
    return f"{num_bytes / 1e6:.0f} MB"


# ---------------------------------------------------------------- Autostart

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
AUTOSTART_NAME = "ReplayRecorder"


def start_command() -> str:
    if FROZEN:  # installierte Version
        return f'"{sys.executable}"'
    # Als Skript: bevorzugt Replay-Recorder.exe (eigener Name in Windows, siehe make_exe.py)
    scripts = os.path.dirname(sys.executable)
    candidates = [os.path.join(scripts, n) for n in ("Replay-Recorder.exe", "pythonw.exe")]
    exe = next(filter(os.path.exists, candidates), sys.executable)
    return f'"{exe}" "{os.path.abspath(__file__)}"'


def autostart_command() -> str:
    return start_command() + " --autostart"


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


# ---------------------------------------------------------------- Clips und Spielerkennung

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
        hwnd, pid = winapi.foreground_window()
        exe = winapi.process_exe(pid) if hwnd else ""
        if exe in KNOWN_GAMES:
            return KNOWN_GAMES[exe]
        if not exe or exe in NOT_GAMES:
            return ""
        return winapi.window_title(hwnd).strip()[:60] or os.path.splitext(exe)[0]
    except Exception as e:  # Spielname ist nur ein Extra, darf nie stören
        print(f"Spielerkennung fehlgeschlagen: {e!r}")
        return ""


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
        try:
            write_json(CLIPS_FILE, data)
        except OSError as e:
            print(f"clips.json konnte nicht gespeichert werden: {e}")


def clip_files():
    """Pfade aller fertigen Clips im Replays-Ordner, neuester zuerst."""
    clips = []
    try:
        with os.scandir(OUTPUT_DIR) as entries:
            for entry in entries:
                low = entry.name.lower()
                if low.endswith(".mp4") and not low.endswith(".tmp.mp4") and entry.is_file():
                    clips.append((entry.stat().st_mtime, entry.path))
    except OSError:  # Ordner fehlt (noch)
        pass
    return [path for _, path in sorted(clips, reverse=True)]


# ---------------------------------------------------------------- ffmpeg

class RecorderError(Exception):
    """Fehler, der dem Nutzer als Meldungsfenster angezeigt wird."""


class CaptureError(RecorderError):
    """Windows gibt den Bildschirm gerade nicht her (z.B. gesperrt). Geht von selbst vorbei."""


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


def run_ffmpeg(cmd, timeout=None, flags=0, low_io=False):
    """ffmpeg ausführen und Ausgaben als Text einsammeln (CompletedProcess)."""
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW | flags)
    if low_io:
        winapi.set_low_io_priority(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def video_args(backend, fmt, cq):
    """ffmpeg-Argumente für einen Encoder: (Videofilter oder None, Encoder-Optionen).
    ddagrab liefert Bilder im Grafikspeicher (D3D11). NVENC und AMF nehmen die direkt,
    Intel/CPU brauchen eine Kopie in den Arbeitsspeicher (hwdownload)."""
    enc = ENCODERS[backend][1][fmt]
    vf = COPY_FILTER if backend.endswith("_copy") else None
    if backend in ("nvidia", "nvidia_copy"):
        # p4 statt p1: mehr Encoder-Last, aber kleinere Clips (siehe docs/Encoder-Last.md)
        return vf, ["-c:v", enc, "-preset", "p4", "-tune", "hq", "-rc", "vbr",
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


# ---------------------------------------------------------------- Puffer

class Run:
    """Ein "Durchgang": ein ffmpeg-Start mit eigenen Segmentdateien (r000_seg_...). So bleibt
    der Puffer erhalten, wenn die Aufnahme kurz neu gestartet werden muss."""

    def __init__(self, run_id, t0=None, end=None, folder=None):
        self.id = run_id
        self.t0 = t0          # Uhrzeit, zu der das erste Segment begann
        self.end = end        # Uhrzeit des Endes, None = läuft noch
        self.folder = folder  # None = Puffer
        self.info = None      # (Codec, Auflösung), für das Zusammenfügen

    def path(self, index):
        return os.path.join(self.folder or BUFFER_DIR, f"r{self.id:03d}_seg_{index:06d}.ts")

    def start_of(self, index):
        return self.t0 + index * SEGMENT_SECONDS

    def end_of(self, index):
        end = self.start_of(index + 1)
        return min(end, self.end) if self.end else end


def list_segments(folder=None):
    """Alle Segmentdateien im Puffer: {Durchgang: [Nummer, ...]}, zeitlich sortiert."""
    found = {}
    try:
        names = os.listdir(folder or BUFFER_DIR)
    except OSError:
        names = []
    for name in names:
        m = re.fullmatch(r"r(\d+)_seg_(\d+)\.ts", name)
        if m:
            found.setdefault(int(m[1]), []).append(int(m[2]))
    return {run: sorted(indexes) for run, indexes in found.items()}


def remove_leftovers():
    """Reste von abgestürzten früheren Läufen entfernen (nicht von laufenden)."""
    for old in glob.glob(os.path.join(tempfile.gettempdir(), "replay_recorder_buffer_*")):
        pid = old.rsplit("_", 1)[1]
        if (pid.isdigit() and not pid_alive(int(pid))
                and not os.path.exists(os.path.join(old, RECORDING_FILE))):
            shutil.rmtree(old, ignore_errors=True)
    for old in glob.glob(os.path.join(tempfile.gettempdir(), "replay_save_*")):
        try:
            if time.time() - os.path.getmtime(old) > 3600:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass


def unfinished_recordings():
    """Ordner mit Aufnahmen, die wegen eines Absturzes (oder voller Platte) nicht fertig
    gespeichert wurden: [(Ordner, Beschreibung)]."""
    found = []
    for pattern in ("replay_recorder_buffer_*", "replay_recording_*"):
        for path in glob.glob(os.path.join(os.path.dirname(BUFFER_DIR), pattern, RECORDING_FILE)):
            try:
                with open(path, encoding="utf-8") as f:
                    info = json.load(f)
                if not pid_alive(int(info["pid"])):
                    found.append((os.path.dirname(path), info))
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"Unvollständige Aufnahme nicht lesbar ({path}): {e!r}")
    return found


# ---------------------------------------------------------------- Aufnahme

class Recorder:
    def __init__(self):
        self.ffmpeg = find_ffmpeg()
        self.proc = None
        self.feeder = None
        self.runs = []                     # Durchgänge im Puffer, der letzte ist der aktuelle
        self._next_run = 0
        self.backend = None                # gefundener Encoder (nvidia/amd/intel/cpu)
        self.video_fmt = None              # tatsächlich benutztes Format (h264/hevc)
        self.driver_hint = None            # Grafikkarte fällt nur wegen des Treibers aus
        self.capture_lost = False          # Windows hat die Bildschirmaufnahme abgebrochen
        self._cleanup_started = False
        # `lock` schützt Puffer und ffmpeg-Prozess (Starten, Stoppen, Segmente auswählen),
        # `save_lock` sorgt dafür, dass höchstens ein Speichern gleichzeitig läuft.
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()
        self.restarting = False
        self.paused = False
        self.closing = False               # Programm wird beendet
        # Normale Aufnahme: {"start", "end", "game", "pid", "runs"}, None = keine. Ihre Segmente
        # bleiben im Puffer, bis sie beendet und fertig gespeichert ist.
        self.recording = None
        self._pause_after = False          # war vor der Aufnahme pausiert
        self._record_lock = threading.Lock()  # Starten/Beenden einer Aufnahme
        self._export_lock = threading.Lock()  # Aufnahme wird zusammengefügt (kann dauern)
        self.on_state = lambda state: None         # Zustand hat sich geändert
        self.notify = lambda title, text: None     # Meldung für den Nutzer

    @property
    def state(self):
        """"rec" = Puffer läuft, "record" = normale Aufnahme läuft, "save" = speichert,
        "wait" = unterbrochen, "pause" = pausiert."""
        if self.save_lock.locked() or self._export_lock.locked():
            return "save"
        if self.paused:
            return "pause"
        if self.restarting:
            return "wait"
        return "record" if self.recording else "rec"

    def _state_changed(self):
        try:
            self.on_state(self.state)
        except Exception as e:  # die Anzeige darf Aufnahme und Speichern nie stören
            print(f"Anzeige: {e!r}")

    # ---------- Encoder finden
    def probe_encoder(self, backend, fmt):
        """Kurzer Test: Kann dieser Encoder auf diesem PC Bildschirmbilder kodieren?"""
        vf, args = video_args(backend, fmt, QUALITY_CQ)
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", f"ddagrab=output_idx={MONITOR}:framerate=10"]
        cmd += (["-vf", vf] if vf else []) + args + ["-frames:v", "5", "-f", "null", "-"]
        try:
            r = run_ffmpeg(cmd, timeout=20)
        except subprocess.TimeoutExpired:
            print(f"Encoder-Test {backend}: Zeitüberschreitung")
            return False
        if r.returncode != 0:
            self._explain_probe_failure(backend, fmt, r.stderr)
        return r.returncode == 0

    def _explain_probe_failure(self, backend, fmt, err):
        low = err.lower()
        if "failed to enumerate dxgi output" in low:
            raise CaptureError(f"Monitor {MONITOR} wurde nicht gefunden "
                               "(Einstellung 'monitor', 0 = Hauptmonitor).")
        if "output pad on parsed_ddagrab" in low or "desktop duplication access denied" in low:
            # Liegt am Bildschirm, nicht am Encoder: Die anderen brauchen keinen Test
            raise CaptureError("Der Bildschirm kann gerade nicht aufgenommen werden "
                               "(z.B. weil der PC gesperrt ist).")
        print(f"Encoder-Test {backend} ({fmt}): nicht verfügbar")
        for line in (err.strip().splitlines() or ["?"])[-4:]:  # Details für die Fehlersuche
            print(f"    {line[:200]}")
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

    def select_encoder(self):
        self.driver_hint = None
        if ENCODER == "auto":
            order = list(ENCODERS)
        else:
            order = [ENCODER] + ([f"{ENCODER}_copy"] if ENCODER in ("nvidia", "amd") else [])
        if self.backend in order:  # zuletzt benutzten zuerst probieren
            order.remove(self.backend)
            order.insert(0, self.backend)
        for backend in order:
            # HEVC per CPU wäre zu langsam; kann eine Karte kein HEVC, dann H.264 versuchen
            formats = ["h264"] if backend == "cpu" else list(dict.fromkeys([CODEC, "h264"]))
            for fmt in formats:
                if self.probe_encoder(backend, fmt):
                    self.backend, self.video_fmt = backend, fmt
                    print(f"Video-Encoder: {ENCODERS[backend][0]}, Format {fmt.upper()}")
                    if backend != "cpu":
                        self.driver_hint = None  # Grafikkarte funktioniert
                    return
        raise RecorderError(
            "Es wurde kein funktionierender Video-Encoder gefunden.\n\n"
            + (self.driver_hint or "Bitte den Grafiktreiber aktualisieren (NVIDIA, AMD oder Intel).")
            + f"\n\nDetails stehen in {LOG_FILE}")

    # ---------- Starten und stoppen
    def _command(self, run, with_audio):
        vf, venc = video_args(self.backend, self.video_fmt, QUALITY_CQ)
        # "level+info": Zeilen mit [info]/[error] markiert, damit _read_stderr erkennt,
        # wann das erste Bild da ist ("Input #0"), ohne das Log vollzuschreiben.
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "level+info", "-nostats",
               "-f", "lavfi", "-i", f"ddagrab=output_idx={MONITOR}:framerate={FPS}:draw_mouse=1"]
        if with_audio:
            cmd += ["-f", "s16le", "-ar", str(audio.RATE), "-ac", "2", "-i", "pipe:0"]
        cmd += ["-map", "0:v"]
        if with_audio:
            cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "192k"]
        if vf:
            cmd += ["-vf", vf]
        return cmd + venc + [
            "-g", str(FPS * 2), "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})",
            "-f", "segment", "-segment_time", str(SEGMENT_SECONDS),
            "-segment_format", "mpegts", "-reset_timestamps", "0",
            os.path.join(BUFFER_DIR, f"r{run.id:03d}_seg_%06d.ts")]

    def _audio_sources(self):
        sources = []
        if RECORD_AUDIO:
            sources.append(audio.AudioSource("Systemsound", audio.system_sound, 2, SYSTEM_VOLUME,
                                             default_id=audio.system_sound_id))
        if RECORD_MIC:
            sources.append(audio.AudioSource(
                "Mikrofon", lambda: audio.microphone(MIC_NAME), 1, MIC_VOLUME,
                gate=audio.NoiseGate(MIC_GATE_DB),
                default_id=None if MIC_NAME else audio.microphone_id))
        for source in sources:
            source.on_lost = lambda label: self.notify(
                f"{label} nicht erreichbar",
                "Die Aufnahme läuft ohne diesen Ton weiter. Sobald das Gerät wieder da ist, "
                "wird es von selbst verbunden.")
        return sources

    def start(self, probe=True, keep_buffer=False):
        """Aufnahme starten. Löst RecorderError aus, wenn es nicht klappt."""
        with self.lock:
            if not keep_buffer:
                self._clear_buffer()
            try:
                os.makedirs(BUFFER_DIR, exist_ok=True)
                os.makedirs(OUTPUT_DIR, exist_ok=True)
            except OSError as e:
                raise RecorderError(f"Ein Ordner konnte nicht angelegt werden:\n{e}") from e
            if probe or self.backend is None:
                self.select_encoder()
            run = Run(self._next_run)
            self._next_run += 1
            self.capture_lost = False
            video_started = threading.Event()
            sources = self._audio_sources()
            # Ton ungepuffert (bufsize=0) übergeben: Mit Puffer kommt er in Schüben an, und
            # ffmpeg hält dann immer wieder die Bildaufnahme an, bis der Ton aufgeholt hat.
            # Das sah im Video wie regelmäßige Hänger von 100-200 ms aus.
            self.proc = subprocess.Popen(
                self._command(run, bool(sources)), bufsize=0,
                stdin=subprocess.PIPE if sources else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=subprocess.HIGH_PRIORITY_CLASS | NO_WINDOW)
            threading.Thread(target=self._read_stderr, daemon=True, name="ffmpeg-Meldungen",
                             args=(self.proc, video_started)).start()
            self.feeder = None
            if sources:
                self.feeder = audio.AudioFeeder(self.proc.stdin, sources, video_started)
                self.feeder.start()
            self._wait_for_first_segment(run, keep_buffer)
        if not self._cleanup_started:
            self._cleanup_started = True
            threading.Thread(target=self._cleanup_loop, daemon=True, name="Puffer").start()

    def _wait_for_first_segment(self, run, keep_buffer):
        deadline = time.monotonic() + 10
        while not os.path.exists(run.path(0)):
            crashed = self.proc.poll() is not None
            if crashed or time.monotonic() > deadline:
                self.stop(keep_buffer)  # Pufferordner nicht liegen lassen
                raise RecorderError(f"ffmpeg ist beim Start abgestürzt.\nDetails stehen in {LOG_FILE}"
                                    if crashed else "ffmpeg erzeugt keine Aufnahme.")
            time.sleep(0.05)
        run.t0 = time.time()  # Zeitbasis: Beginn des ersten Segments
        self.runs.append(run)
        if self.recording:
            self._write_recording_file()

    def _read_stderr(self, proc, video_started):
        """ffmpeg-Meldungen ins Log schreiben und Abbruch der Bildschirmaufnahme erkennen."""
        with proc.stderr:
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line or "Guessed Channel Layout" in line:
                    continue
                if "[info]" in line:  # Startinfos, nicht ins Log
                    if line.startswith("[info] Input #0"):
                        video_started.set()  # erstes Bild ist da -> Tonzeit startet
                    continue
                print(re.sub(r"\[(error|warning|fatal)\] ", "", line))
                if proc is self.proc and ("AcquireNextFrame failed" in line or
                                          ("in#0" in line and "Error during demuxing" in line)):
                    self.capture_lost = True

    def stop(self, keep_buffer=False):
        with self.lock:
            if self.runs and self.runs[-1].end is None:
                self.runs[-1].end = time.time()  # Ende dieses Durchgangs merken
            if self.feeder:
                self.feeder.stop()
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
                self._clear_buffer()

    def _clear_buffer(self):
        shutil.rmtree(BUFFER_DIR, ignore_errors=True)
        self.runs = []

    def shutdown(self):
        """Programmende: eine Aufnahme beenden und laufendes Speichern fertig werden lassen,
        dann aufräumen."""
        if self.closing:
            return
        self.closing = True  # ab jetzt weder neue Aufnahmen noch Neustarts
        self.end_recording()
        if self.save_lock.locked() or self._export_lock.locked():
            print("Warte, bis alles fertig gespeichert ist ...")
        # Die Sperren werden nicht mehr freigegeben: kein neues Speichern
        self._record_lock.acquire(timeout=60)
        self._export_lock.acquire(timeout=1800)
        self.save_lock.acquire(timeout=120)
        self.stop()

    # ---------- Neustart, Unterbrechung, Pause
    def healthy(self):
        return self.proc is not None and self.proc.poll() is None and not self.capture_lost

    def restart(self):
        """Aufnahme mit neuen Einstellungen (Qualität/Format) neu starten.
        Der bisherige Puffer wird dabei verworfen."""
        if self.paused:
            self.backend = None  # beim Fortsetzen Encoder und Format neu wählen
            return
        self.restarting = True
        self._state_changed()
        try:
            with self.lock:
                keep = self.recording is not None  # eine laufende Aufnahme nie verwerfen
                self.stop(keep_buffer=keep)
                try:
                    self.start(keep_buffer=keep)
                    return
                except CaptureError as e:
                    print(f"Aufnahme kann gerade nicht starten: {e}")
            self.recover()
        finally:
            self.restarting = False
            self._state_changed()

    def recover(self):
        """Aufnahme nach einer Unterbrechung wieder starten, Puffer behalten.
        Typischer Fall: ein Spiel wechselt in den Vollbildmodus oder ändert die
        Auflösung, dann bricht Windows die Bildschirmaufnahme ab (DXGI_ERROR_ACCESS_LOST).
        Versucht es so lange, bis es klappt (z.B. auch bei gesperrtem Bildschirm)."""
        self.restarting = True
        self._state_changed()
        began, attempt = time.monotonic(), 0
        try:
            while True:
                with self.lock:
                    if self.paused or self.closing or self.healthy():
                        return
                    self.stop(keep_buffer=True)
                    try:
                        # erst ohne neuen Encoder-Test (schneller), bei Problemen mit
                        self.start(probe=attempt >= 3, keep_buffer=True)
                        print(f"[{datetime.now():%H:%M:%S}] Aufnahme läuft wieder.")
                        break
                    except (RecorderError, OSError) as e:
                        attempt += 1
                        if attempt in (1, 4):  # den genauen Grund liefert erst der Encoder-Test
                            print(f"Neustart der Aufnahme fehlgeschlagen ({e}), "
                                  "versuche es weiter ...")
                if attempt == 12:  # ca. 1 Minute ohne Erfolg
                    self.notify("Aufnahme unterbrochen",
                                "Der Bildschirm kann gerade nicht aufgenommen werden. "
                                "Es wird automatisch weiter versucht.")
                time.sleep(2 if attempt < 5 else 5 if attempt < 30 else 15)
            if time.monotonic() - began > 60:
                self.notify("Aufnahme läuft wieder", "Der Replay-Puffer wird wieder gefüllt.")
        finally:
            self.restarting = False
            self._state_changed()

    def pause(self):
        """Aufnahme anhalten. Der Puffer bleibt, man kann also noch speichern."""
        with self.lock:
            self.paused = True
            self.stop(keep_buffer=True)
        print(f"[{datetime.now():%H:%M:%S}] Aufnahme pausiert.")
        self._state_changed()

    def resume(self):
        self.restarting = True  # vor `paused`, damit die Überwachung nicht dazwischenfunkt
        self.paused = False
        self.recover()

    # ---------- Ton im laufenden Betrieb
    def _source(self, label):
        return self.feeder.source(label) if self.feeder else None

    def set_volume(self, label, volume):
        """Lautstärke einer Quelle ("Systemsound"/"Mikrofon") sofort ändern."""
        source = self._source(label)
        if source:
            source.volume = volume

    def mic_gate(self):
        source = self._source("Mikrofon")
        return source.gate if source else None

    def set_gate(self, threshold_db):
        """Noise-Gate-Schwelle des Mikros sofort ändern (None = aus)."""
        gate = self.mic_gate()
        if gate:
            gate.threshold_db = threshold_db

    # ---------- Puffer pflegen
    def estimate_bytes(self, seconds):
        """Ungefähre Clipgröße aus den zuletzt geschriebenen Abschnitten (None = noch unbekannt)."""
        run = self.runs[-1] if self.runs else None
        done = list_segments().get(run.id, [])[-7:-1] if run else []  # der letzte ist in Arbeit
        if len(done) < 2:
            return None
        try:
            size = sum(os.path.getsize(run.path(i)) for i in done)
        except OSError:
            return None
        return size / (len(done) * SEGMENT_SECONDS) * seconds

    def clean_buffer(self):
        """Abschnitte löschen, die für keinen Clip mehr gebraucht werden. Nach Zeit statt nach
        Anzahl: Viele kurze Durchgänge (Vollbild-Wechsel) verdrängen sonst ältere Aufnahmen."""
        if not self.runs:
            return
        current = self.runs[-1]
        latest = current.end or time.time()  # in der Pause den Puffer nicht leerlaufen lassen
        limit = latest - REPLAY_SECONDS - 3 * SEGMENT_SECONDS
        if self.recording:  # alles seit dem Beginn der Aufnahme behalten
            limit = min(limit, self.recording["start"])
        found = list_segments()
        for run in list(self.runs):
            indexes = found.get(run.id, [])
            keep = {i for i in indexes if run.end_of(i) >= limit}
            if run is current:
                keep |= set(indexes[-3:])  # das Neueste immer behalten
            for index in set(indexes) - keep:
                try:
                    os.remove(run.path(index))
                except OSError:
                    pass
            if not keep and run is not current:
                self.runs.remove(run)

    def _cleanup_loop(self):
        while True:
            time.sleep(5)
            if self.lock.acquire(blocking=False):  # sonst beim nächsten Mal
                try:
                    self.clean_buffer()
                except Exception as e:  # darf nie aufhören, sonst läuft die Platte voll
                    print(f"Puffer aufräumen: {e!r}")
                finally:
                    self.lock.release()
            try:
                self._check_space()
            except Exception as e:
                print(f"Speicherplatz prüfen: {e!r}")

    # ---------- Normale Aufnahme
    def _check_space(self):
        """Aufnahme rechtzeitig beenden, bevor das Laufwerk voll ist."""
        if self.recording and not self._record_lock.locked() and not self.enough_space():
            print("Der Speicherplatz wird knapp.")
            threading.Thread(target=self.end_recording, daemon=True, kwargs={
                "reason": "Beendet, weil der Speicherplatz knapp wurde:"}).start()

    def recording_bytes(self):
        """Bisherige Größe der laufenden Aufnahme."""
        recording, found, total = self.recording, list_segments(), 0
        if not recording:
            return 0
        start = recording["start"]
        for run in list(self.runs):
            for i in found.get(run.id, []):
                if run.end_of(i) > start:
                    try:
                        total += os.path.getsize(run.path(i))
                    except OSError:
                        pass
        return total

    def enough_space(self):
        """Reicht der Platz, um die Aufnahme jetzt noch fertig zu speichern? Dafür liegt sie
        kurz doppelt vor: als Abschnitte im Puffer und als fertige Datei."""
        size = self.recording_bytes()
        try:
            return (shutil.disk_usage(os.path.dirname(BUFFER_DIR)).free > DISK_RESERVE
                    and shutil.disk_usage(OUTPUT_DIR).free > size + DISK_RESERVE)
        except OSError as e:
            print(f"Freier Speicherplatz nicht lesbar: {e}")
            return True

    def _write_recording_file(self):
        info = dict(self.recording, runs=[[run.id, run.t0, run.end] for run in self.runs])
        try:
            write_json(os.path.join(BUFFER_DIR, RECORDING_FILE), info)
        except OSError as e:  # die Aufnahme läuft trotzdem, nur ohne Schutz vor Abstürzen
            print(f"Aufnahme-Beschreibung nicht gespeichert: {e}")

    def toggle_recording(self, pressed=None):
        if self.recording:
            self.end_recording(pressed)
        else:
            self.begin_recording(pressed)

    def begin_recording(self, pressed=None):
        """Normale Aufnahme beginnen. Sie läuft, bis end_recording() sie beendet."""
        pressed = pressed or time.time()
        if not self._record_lock.acquire(blocking=False):
            print("Die vorige Aufnahme wird gerade beendet, bitte kurz warten ...")
            return
        try:
            if self.recording or self.closing:
                return
            if not self.enough_space():
                print("Aufnahme nicht gestartet: zu wenig Speicherplatz.")
                winsound.MessageBeep(winsound.MB_ICONHAND)
                self.notify("Aufnahme nicht gestartet", "Auf dem Laufwerk ist zu wenig Platz frei.")
                return
            game = foreground_game()
            with self.lock:
                self._pause_after = self.paused
                self.recording = {"start": pressed, "end": None, "game": game,
                                  "pid": os.getpid(), "runs": []}
                self._write_recording_file()
            print(f"[{datetime.now():%H:%M:%S}] Aufnahme gestartet.")
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        finally:
            self._record_lock.release()
        if self.paused:
            self.resume()
        self._state_changed()
        self.notify("Aufnahme läuft", "Sie läuft, bis du sie beendest.")

    def end_recording(self, pressed=None, reason=""):
        """Normale Aufnahme beenden und als MP4 speichern."""
        pressed = pressed or time.time()
        if not self._record_lock.acquire(blocking=False):
            return  # wird schon beendet
        starting_or_ending = self._record_lock
        try:
            if not self.recording:
                return
            print(f"[{datetime.now():%H:%M:%S}] Aufnahme beendet, speichere ...")
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            with self._export_lock:  # wartet, falls die vorige noch zusammengefügt wird
                self._state_changed()
                folder, info = self._take_recording(pressed)
                if self._pause_after and not self.closing:
                    self.pause()
                # Das Zusammenfügen kann dauern: So lange darf schon die nächste beginnen
                starting_or_ending.release()
                starting_or_ending = None
                self._export_recording(folder, info, reason)
        except Exception as e:
            print(f"Aufnahme beenden fehlgeschlagen: {e!r}")
            winsound.MessageBeep(winsound.MB_ICONHAND)
            self.notify("Aufnahme beenden fehlgeschlagen", f"Details in {LOG_FILE}")
        finally:
            if starting_or_ending:
                starting_or_ending.release()
            self._state_changed()

    def _take_recording(self, end):
        """Die laufende Aufnahme aus dem Puffer in einen eigenen Ordner übernehmen."""
        folder = tempfile.mkdtemp(prefix="replay_recording_", dir=os.path.dirname(BUFFER_DIR))
        try:
            with self.lock:
                info = self._collect_recording(end, folder)
                self.recording = None  # ab hier räumt der Puffer wieder auf
                try:
                    os.remove(os.path.join(BUFFER_DIR, RECORDING_FILE))
                except OSError:
                    pass
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)  # die Aufnahme läuft weiter
            raise
        return folder, info

    def _collect_recording(self, end, folder):
        """Alle Segmente der Aufnahme nach `folder` verlinken, mit Beschreibung."""
        if self.runs and self.runs[-1].end:  # pausiert oder unterbrochen
            end = min(end, self.runs[-1].end)
        self._wait_until_written(end)
        parts = self._link_parts(
            self._parts_between(self.runs, self.recording["start"], end), folder)
        info = dict(self.recording, end=end, runs=[[r.id, r.t0, r.end] for r, _ in parts])
        write_json(os.path.join(folder, RECORDING_FILE), info)
        return info

    def _export_recording(self, folder, info, reason=""):
        """Abschnitte in `folder` zu einer MP4 zusammenfügen. Hat sich unterwegs die Auflösung
        geändert, werden es mehrere Dateien. `folder` bleibt bei einem Fehler erhalten, beim
        nächsten Programmstart wird es dann noch einmal versucht."""
        start, end = info["start"], info["end"] or math.inf
        runs = [Run(*run, folder) for run in info["runs"]]
        try:
            groups = self._split_parts(self._parts_between(runs, start, end))
            if not groups:
                shutil.rmtree(folder, ignore_errors=True)
                print("Die Aufnahme enthält nichts.")
                winsound.MessageBeep(winsound.MB_ICONHAND)
                self.notify("Aufnahme nicht gespeichert", "Es wurde nichts aufgenommen.")
                return
            stem = os.path.join(OUTPUT_DIR,
                                f"Aufnahme_{datetime.fromtimestamp(start):%Y-%m-%d_%H-%M-%S}")
            names, size = [], 0
            for number, parts in enumerate(groups, 1):
                out = stem + (f"_Teil{number}" if len(groups) > 1 else "") + ".mp4"
                self._join(parts, start, end if parts is groups[-1] else math.inf, folder, out,
                           faststart=False)  # würde die ganze Datei noch einmal umschreiben
                names.append(os.path.basename(out))
                size += os.path.getsize(out)
                if info.get("game"):
                    update_clip_meta(names[-1], game=info["game"])
            shutil.rmtree(folder, ignore_errors=True)
        except Exception as e:
            known = isinstance(e, RecorderError)
            print(f"Aufnahme speichern fehlgeschlagen: {e if known else repr(e)}\n"
                  f"Die Abschnitte liegen noch in {folder}")
            winsound.MessageBeep(winsound.MB_ICONHAND)
            self.notify("Aufnahme nicht gespeichert",
                        (str(e) if known else f"Details in {LOG_FILE}")
                        + " Beim nächsten Start wird es noch einmal versucht.")
            return
        print(f"[{datetime.now():%H:%M:%S}] Aufnahme gespeichert: {', '.join(names)} "
              f"({size_label(size)})")
        winsound.MessageBeep(winsound.MB_OK)
        parts_hint = (f" und {len(names) - 1} weitere (die Auflösung hat sich geändert)"
                      if len(names) > 1 else "")
        self.notify("Aufnahme gespeichert",
                    f"{reason} {names[0]}{parts_hint} ({size_label(size)})".strip())

    def finish_old_recordings(self):
        """Aufnahmen fertig speichern, bei denen das Programm oder der PC abgestürzt ist."""
        for folder, info in unfinished_recordings():
            print(f"Speichere unterbrochene Aufnahme aus {folder} ...")
            with self._export_lock:
                self._state_changed()
                self._export_recording(folder, info, "Nach einem Abbruch gerettet:")
            self._state_changed()

    # ---------- Replay speichern
    def save(self, pressed=None):
        """Die letzten REPLAY_SECONDS bis zum Tastendruck (`pressed`, Uhrzeit) speichern."""
        pressed = pressed or time.time()
        if not self.save_lock.acquire(blocking=False):
            print("Speichere bereits, bitte kurz warten ...")
            return
        print(f"[{datetime.now():%H:%M:%S}] Taste erkannt, speichere ...")
        work = None
        try:
            self._state_changed()
            game = foreground_game()  # welches Spiel war gerade im Vordergrund?
            work = tempfile.mkdtemp(prefix="replay_save_")
            with self.lock:  # wartet, falls die Aufnahme gerade neu startet
                if self.runs and self.runs[-1].end:  # pausiert oder unterbrochen
                    pressed = min(pressed, self.runs[-1].end)
                parts = self._collect(pressed, work)
            if not parts:
                print("Noch nichts aufgenommen.")
                winsound.MessageBeep(winsound.MB_ICONHAND)
                self.notify("Noch nichts zu speichern", "Es wurde noch nichts aufgenommen.")
                return
            out = os.path.join(
                OUTPUT_DIR, f"Replay_{datetime.fromtimestamp(pressed):%Y-%m-%d_%H-%M-%S}.mp4")
            self._join(parts, pressed - REPLAY_SECONDS, pressed, work, out)
            name, size = os.path.basename(out), size_label(os.path.getsize(out))
            print(f"[{datetime.now():%H:%M:%S}] Gespeichert: {out} ({size})")
            winsound.MessageBeep(winsound.MB_OK)
            if game:
                update_clip_meta(name, game=game)
            self.notify("Replay gespeichert", f"{name} ({size})")
        except Exception as e:
            known = isinstance(e, RecorderError)
            print(f"Speichern fehlgeschlagen: {e if known else repr(e)}")
            winsound.MessageBeep(winsound.MB_ICONHAND)
            self.notify("Speichern fehlgeschlagen", str(e) if known else f"Details in {LOG_FILE}")
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            self.save_lock.release()
            self._state_changed()

    def _collect(self, pressed, work):
        """Segmente für den Clip auswählen und nach `work` verlinken: [(Durchgang, [Nummern])]."""
        if not self.runs:
            return []
        self._wait_until_written(pressed)
        groups = self._split_parts(
            self._parts_between(self.runs, pressed - REPLAY_SECONDS, pressed))
        if not groups:
            return []
        if len(groups[-1]) > 1:
            print(f"Clip aus {len(groups[-1])} Abschnitten (Aufnahme war kurz unterbrochen).")
        return self._link_parts(groups[-1], work)

    def _link_parts(self, parts, folder):
        """Zweite Namen für die Abschnitte (Hardlinks): Danach kann die Aufnahme ungestört
        weiterlaufen, aufräumen oder neu starten. Kostet anders als Kopien keinen Plattenzugriff."""
        linked = []
        for run, indexes in parts:
            copy = Run(run.id, run.t0, run.end, folder)
            copy.info = run.info
            for i in indexes:
                self._link(run.path(i), folder)
            linked.append((copy, indexes))
        return linked

    @staticmethod
    def _link(path, folder):
        target = os.path.join(folder, os.path.basename(path))
        try:
            os.link(path, target)
        except OSError:  # Laufwerk ohne Hardlinks
            shutil.copyfile(path, target)

    def _wait_until_written(self, pressed):
        """Warten, bis das Segment mit dem Tastendruck fertig geschrieben ist
        (ffmpeg schreibt mit Verzögerung; sonst fehlen die letzten Sekunden)."""
        run = self.runs[-1]
        if run.end or pressed < run.t0:
            return
        following = run.path(int((pressed - run.t0) // SEGMENT_SECONDS) + 1)
        deadline = time.monotonic() + SEGMENT_SECONDS + 5
        while (not os.path.exists(following) and time.monotonic() < deadline
               and self.proc.poll() is None):
            time.sleep(0.1)

    @staticmethod
    def _parts_between(runs, start, end):
        """Segmente im Zeitfenster: [(Durchgang, [Nummern])], zeitlich sortiert. Leere (beim
        Anlegen abgebrochene) Dateien zählen nicht."""
        found = list_segments(runs[0].folder) if runs else {}
        parts = [(run, [i for i in found.get(run.id, [])
                        if run.end_of(i) > start and run.start_of(i) <= end
                        and os.path.getsize(run.path(i))])
                 for run in runs]
        return [(run, indexes) for run, indexes in parts if indexes]

    def _split_parts(self, parts):
        """Aufteilen in Gruppen mit gleichem Codec und gleicher Auflösung (z.B. spielt ein Spiel
        in einer anderen Auflösung als der Desktop), nur die lassen sich verbinden.
        Abschnitte ohne lesbares Bild (gleich nach dem Anlegen abgebrochen) werden übergangen,
        sonst scheitert daran der ganze Clip."""
        groups = []
        for run, indexes in parts:
            if len(indexes) == 1:
                run.info = None  # gemerkt von anderen Abschnitten: diesen einen selbst prüfen
            info = self._run_info(run, indexes)
            if info is None:
                continue
            if groups and groups[-1][-1][0].info == info:
                groups[-1].append((run, indexes))
            else:
                groups.append([(run, indexes)])
        return groups

    def _run_info(self, run, indexes):
        if run.info is None:
            r = run_ffmpeg([self.ffmpeg, "-hide_banner", "-i", run.path(indexes[0])])
            m = re.search(r"Video: (\w+).*?, (\d{2,5}x\d{2,5})", r.stderr)
            run.info = m.groups() if m else None  # (noch) nicht lesbar -> nicht merken
        return run.info

    def _join(self, parts, start, end, work, out, faststart=True):
        """Segmente ohne Neukodieren zu einer MP4 zusammenfügen, von `start` bis `end` (Uhrzeit,
        math.inf = bis zum Schluss)."""
        first_run, first_indexes = parts[0]
        begin = first_run.start_of(first_indexes[0])
        offset = max(0.0, start - begin)
        # Lücken zwischen Durchgängen (Neustart der Aufnahme) vom Clip abziehen,
        # damit er trotzdem am Tastendruck endet
        gaps = sum(max(0.0, b.t0 - max(a.end_of(indexes[-1]), start))
                   for (a, indexes), (b, _) in zip(parts, parts[1:]))
        duration = max(1.0, end - max(start, begin) - gaps)
        tmp = out[:-4] + ".tmp.mp4"  # erst fertig umbenennen: nie halbe Clips in der Übersicht
        # Abschnitte eines Durchgangs als ein Strom (concat-Protokoll): Die
        # Original-Zeitstempel bleiben erhalten. Der concat-Demuxer allein setzte jeden
        # Abschnitt neu an und riss dabei an jeder Naht ~40 ms Lücke in den Ton.
        listfile = os.path.join(work, "list.txt")
        with open(listfile, "w", encoding="utf-8") as f:
            for run, indexes in parts:
                stream = "|".join(run.path(i).replace(os.sep, "/") for i in indexes)
                f.write("file 'concat:" + stream.replace("'", r"'\''") + "'\n")
        # Genau auf einem Keyframe beginnen, damit Bild und Ton zusammen starten
        # (sonst beginnt das Bild am Keyframe davor und der Ton woanders).
        cut, extra = self.keyframe_cut(first_run.path(first_indexes[0]), offset)
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        try:
            r = run_ffmpeg(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "concat", "-safe", "0", "-protocol_whitelist", "file,concat",
                 "-i", listfile,
                 # Kein -ss bei 0: Der erste Keyframe kann eine leicht negative
                 # Dekodier-Zeit haben und würde sonst verworfen.
                 *(["-ss", f"{cut:.3f}"] if cut > 0 else []),
                 *(["-t", f"{duration + extra:.3f}"] if math.isfinite(duration) else []),
                 "-c", "copy", "-bsf:a", "aac_adtstoasc", "-avoid_negative_ts", "make_zero",
                 *(["-tag:v", "hvc1"] if first_run.info[0] == "hevc" else []),  # Kompatibilität
                 *(["-movflags", "+faststart"] if faststart else []), tmp],
                flags=BELOW_NORMAL, low_io=True)  # das Spiel soll dabei nicht ruckeln
            if r.returncode != 0 or not os.path.exists(tmp):
                print(r.stderr[-2000:])
                raise RecorderError("Auf dem Laufwerk ist kein Platz mehr frei."
                                    if "No space left" in r.stderr else f"Details in {LOG_FILE}")
            os.replace(tmp, out)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def keyframe_cut(self, first_seg, offset):
        """Schnittpunkt im zusammengefügten Strom: der letzte Keyframe bis `offset` s nach
        Beginn des ersten Abschnitts. Gibt (Schnitt in s, zusätzliche Länge davor) zurück.
        Nutzt nur ffmpeg (dekodiert die 5 Keyframes des Abschnitts, ~0,2 s)."""
        try:
            r = run_ffmpeg(
                [self.ffmpeg, "-hide_banner", "-nostats", "-copyts", "-skip_frame", "nokey",
                 "-i", first_seg, "-map", "0:v", "-vf", "showinfo", "-f", "null", "-"],
                timeout=20, flags=BELOW_NORMAL)
            base = float(re.search(r"start: (-?[0-9.]+)", r.stderr)[1])
            keys = [float(k) for k in re.findall(r"pts_time:(-?[0-9.]+)", r.stderr)]
            first = min(keys)  # jeder Abschnitt beginnt mit einem Keyframe
            target = first + offset
            key = max([k for k in keys if k <= target + 0.001], default=first)
            # ffmpeg schneidet beim Kopieren nach der Dekodier-Zeit (dts). Mit B-Frames liegt
            # sie vor der Anzeige-Zeit des Keyframes -> dts des Keyframes nachschlagen.
            r = run_ffmpeg(
                [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-copyts", "-i", first_seg,
                 "-map", "0:v", "-c", "copy", "-f", "framemd5", "-"],
                timeout=20, flags=BELOW_NORMAL)
            num, den = map(int, re.search(r"#tb 0: (\d+)/(\d+)", r.stdout).groups())
            key_dts = key
            for line in r.stdout.splitlines():
                fields = line.split(",")
                if len(fields) > 2 and fields[0].strip() == "0":
                    if abs(int(fields[2]) * num / den - key) < 0.002:
                        key_dts = min(key, int(fields[1]) * num / den)
                        break
            cut = max(0.0, key_dts - base - 0.0005)  # knapp davor, damit der Keyframe drin ist
            return cut, max(0.0, target - key)
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as e:
            print(f"Keyframe nicht gefunden ({e!r}), schneide ungefähr")
            return offset, 0.0


# ---------------------------------------------------------------- Oberfläche (Tray)

ICON_REC = make_icon(RED)  # auch Symbol des Clip-Editors
MB_ERROR, MB_INFO, MB_OK_CANCEL, MB_TOPMOST = 0x10, 0x40, 0x1, 0x40000


def message_box(text, title=APP_NAME, error=True):
    winapi.user32.MessageBoxW(None, str(text), title, MB_ERROR if error else MB_INFO)


def ask(text, title):
    return winapi.user32.MessageBoxW(None, text, title,
                                     MB_OK_CANCEL | MB_INFO | MB_TOPMOST) == 1  # OK


def in_background(func):
    """Menü-Aktion in einem eigenen Thread ausführen, damit das Tray-Menü nicht hängt."""
    def action(*_):
        threading.Thread(target=func, daemon=True).start()
    return action


class TrayIcon(pystray.Icon):
    """pystray lädt das Symbol in der großen Standardgröße, Windows verkleinert es dann
    noch einmal für den Infobereich. Hier wird es direkt in der Tray-Größe geladen."""

    def _assert_icon_handle(self):
        if self._icon_handle:
            return
        from pystray._util import win32
        u32 = winapi.user32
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

    def _on_notify(self, wparam, lparam):
        if lparam == 0x0205:  # WM_RBUTTONUP: gleich geht das Menü auf, also Texte auffrischen
            self.update_menu()
        return super()._on_notify(wparam, lparam)


class TrayApp:
    """Das laufende Programm: Tray-Symbol mit Menü, Tasten, Aufnahme-Symbol, Überwachung."""

    def __init__(self, rec):
        self.rec = rec
        self.restart_requested = False
        self._capturing = threading.Lock()  # Fenster "Taste drücken" ist offen
        self._quitting = threading.Lock()
        self._images = {"rec": ICON_REC, "record": make_icon(RED, recording=True),
                        "save": make_icon(ORANGE),
                        "wait": make_icon(GRAY), "pause": make_icon(GRAY)}
        self.icon = TrayIcon("ReplayRecorder", ICON_REC, self._title())
        self.indicator = Indicator(MONITOR, SHOW_INDICATOR)
        self.hotkeys = hotkeys.HotkeyThread(
            HOTKEY_MODS, HOTKEY, QUIT_HOTKEY, on_save=rec.save, on_quit=self.quit,
            record=(RECORD_HOTKEY_MODS, RECORD_HOTKEY), on_record=rec.toggle_recording)

    # ---------- Start und Ende
    def run(self):
        """Läuft bis zum Beenden. Gibt eine Fehlermeldung zurück, wenn es nicht losgehen kann."""
        self.hotkeys.start()
        self.hotkeys.ready.wait(5)
        if self.hotkeys.error:
            self.rec.stop()
            return self.hotkeys.error
        self.indicator.start()
        self.indicator.ready.wait(5)
        self.rec.notify = self.notify
        self.rec.on_state = self._show_state
        self.icon.menu = self._menu()
        try:
            self.icon.run(setup=self._ready)
        finally:
            self.hotkeys.stop()
            self.hotkeys.join(3)  # Tasten freigeben, bevor eine neue Instanz sie belegt
            self.indicator.stop()
            self.rec.shutdown()
            print("Beendet.")
        return None

    def _ready(self, icon):
        icon.visible = True
        threading.Thread(target=self._watchdog, daemon=True, name="Überwachung").start()
        threading.Thread(target=self.rec.finish_old_recordings, daemon=True).start()
        print(f"Aufnahme läuft ({FPS} fps, Monitor {MONITOR}), Speichern mit {hotkey_label()}.")
        if self.rec.driver_hint:  # Grafikkarte da, aber Treiber zu alt -> CPU-Ersatz läuft
            threading.Thread(target=message_box, daemon=True, args=(
                self.rec.driver_hint + "\n\nBis dahin nimmt der Replay-Recorder mit dem "
                "Prozessor auf. Das funktioniert, belastet den PC beim Spielen aber spürbar.",
                "Replay-Recorder: Treiber veraltet", False)).start()
        if SETTINGS_BROKEN:
            icon.notify("settings.json enthält einen Fehler, es werden Standardwerte "
                        "benutzt. Bitte über 'Einstellungen bearbeiten' prüfen.", "Einstellungen")
        else:
            icon.notify(f"{hotkey_label()} speichert die letzten {length_label(REPLAY_SECONDS)}.",
                        "Replay-Recorder läuft")

    def quit(self, *_):
        """Beenden. Erst wird alles fertig gespeichert, so lange bleibt das Symbol sichtbar."""
        if not self._quitting.acquire(blocking=False):
            return  # läuft schon

        def finish():
            try:
                self.hotkeys.stop()
                if self.rec.recording:
                    self.notify("Aufnahme wird gespeichert",
                                "Danach beendet sich der Replay-Recorder.")
                self.rec.shutdown()
            finally:
                self.indicator.stop()
                self.icon.stop()
        threading.Thread(target=finish, name="Beenden").start()

    def restart_app(self, *_):
        self.restart_requested = True
        self.quit()

    def _watchdog(self):
        """Aufnahme wieder starten, wenn sie abbricht. Häufigster Grund: ein Spiel
        wechselt in den Vollbildmodus, dann entzieht Windows kurz den Bildschirmzugriff."""
        last = time.time()
        while True:
            time.sleep(1)
            last, pause = time.time(), time.time() - last
            rec = self.rec
            if rec.restarting or rec.paused or rec.closing or not self.icon.visible:
                continue
            if pause > 30:  # danach stimmt die Zuordnung von Uhrzeit und Aufnahme nicht mehr
                reason = "PC war im Ruhezustand oder die Uhr wurde umgestellt"
                rec.capture_lost = True
            elif rec.capture_lost:
                reason = "Bildschirmaufnahme von Windows unterbrochen (z.B. Vollbild-Wechsel)"
            elif not rec.healthy():
                reason = "ffmpeg wurde unerwartet beendet"
            else:
                continue
            print(f"[{datetime.now():%H:%M:%S}] {reason}, starte Aufnahme neu (Puffer bleibt) ...")
            try:
                rec.recover()
            except Exception as e:  # die Überwachung selbst darf nie ausfallen
                print(f"Neustart der Aufnahme: {e!r}")

    # ---------- Anzeige
    def _title(self):
        state = self.rec.state
        if state == "pause":
            return "Replay-Recorder: pausiert"
        if state == "wait":
            return "Replay-Recorder: Aufnahme unterbrochen, verbinde neu ..."
        recording = self.rec.recording
        if recording:
            since = datetime.fromtimestamp(recording["start"])
            hint = f" ({record_label()} = beenden)" if self.hotkeys.record_available else ""
            return f"Replay-Recorder: Aufnahme seit {since:%H:%M} Uhr{hint}"
        return f"Replay-Recorder: nimmt auf ({hotkey_label()} = speichern)"

    def _show_state(self, state):
        self.icon.icon = self._images[state]
        self.icon.title = self._title()
        self.indicator.set_state(state)

    def notify(self, title, text):
        """Windows-Meldung, aber nie über einem Vollbild-Spiel: Sie zwingt das Spiel in einen
        langsameren Darstellungsmodus, und manche bleiben danach darin hängen. Ton und Symbol
        reichen dann als Rückmeldung. Gilt auch, wenn das Spiel gerade nicht aktiv ist, aber
        den aufgenommenen Monitor füllt (zwei Monitore)."""
        try:
            if winapi.fullscreen_app() or self.indicator.game_on_monitor():
                return
        except Exception as e:
            print(f"Vollbild-Erkennung: {e!r}")
        self.icon.notify(text, title)

    # ---------- Menü-Aktionen
    def toggle_pause(self):
        if self.rec.paused:
            self.rec.resume()
        else:
            self.rec.pause()

    def change_video(self, setting, value, text):
        """Qualität/Format ändern -> Aufnahme neu starten."""
        if globals()[setting] == value:
            return
        change_setting(**{setting: value})
        print(f"Video: {setting} = {value}, starte Aufnahme neu ...")

        def restart():
            try:
                self.rec.restart()
            except RecorderError as e:
                print(f"FEHLER: {e}")
                message_box(e)
                self.quit()
                return
            self.icon.notify("Gilt, sobald die Aufnahme fortgesetzt wird." if self.rec.paused
                             else "Aufnahme wurde neu gestartet. Die Sekunden davor sind "
                             "nicht mehr im Puffer.", text)
        threading.Thread(target=restart, daemon=True).start()

    def set_length(self, seconds):
        if seconds == REPLAY_SECONDS:
            return
        longer = seconds > REPLAY_SECONDS
        change_setting(REPLAY_SECONDS=seconds)
        print(f"Replay-Länge: {length_label(seconds)}")
        text = f"{hotkey_label()} speichert jetzt die letzten {length_label(seconds)}."
        size = self.rec.estimate_bytes(seconds)
        if size:
            text += (f" Ein Clip wird gerade ca. {size_label(size)} groß "
                     "(bei schnellen Spielszenen mehr).")
            free = shutil.disk_usage(tempfile.gettempdir()).free
            if free < size * 3:  # Puffer + Kopie beim Speichern + fertiger Clip
                text += f" Achtung: Auf dem Laufwerk sind nur noch {size_label(free)} frei."
        elif longer:
            text += " Der Puffer füllt sich ab jetzt bis zur neuen Länge."
        self.icon.notify(text, "Replay-Länge")

    def set_volume(self, label, setting, value):
        change_setting(**{setting: value})
        self.rec.set_volume(label, value)
        print(f"Lautstärke {label}: {value:.0%}")

    def set_gate(self, value):
        change_setting(MIC_GATE_DB=value)
        self.rec.set_gate(value)
        print(f"Noise Gate: {'aus' if value is None else f'{value} dB'}")

    def calibrate_gate(self):
        title = "Noise Gate einmessen"
        steps = ("Schritt 1 von 2: ATMEN\n\nNach OK 5 Sekunden lang ganz normal "
                 "atmen, aber NICHT sprechen.\nSitz dabei so wie beim Spielen.",
                 "Schritt 2 von 2: SPRECHEN\n\nNach OK 5 Sekunden lang in normaler "
                 "Lautstärke sprechen (z.B. zählen).")
        levels = []
        for text in steps:
            if not ask(text, title):
                return
            gate = self.rec.mic_gate()  # jedes Mal neu: wechselt bei einem Neustart
            if gate:
                gate.levels.clear()
                time.sleep(5)
            levels.append(list(gate.levels) if gate else [])
        if min(map(len, levels)) < 100:
            message_box("Es kamen keine Mikrofon-Daten an.")
            return
        threshold, gap = audio.suggest_gate(*levels)
        self.set_gate(threshold)
        text = f"Noise Gate auf {threshold} dB eingestellt."
        if gap < 8:
            text += ("\n\nAchtung: Deine Stimme ist kaum lauter als dein Atmen "
                     f"(nur {gap:.0f} dB Unterschied). Das Mikro etwas weiter vom "
                     "Mund weg oder seitlich ausrichten hilft.")
        message_box(text, title, error=False)

    def toggle_indicator(self, *_):
        change_setting(SHOW_INDICATOR=not SHOW_INDICATOR)
        self.indicator.set_enabled(SHOW_INDICATOR)
        print(f"Aufnahme-Symbol im Bild {'an' if SHOW_INDICATOR else 'aus'}")

    def toggle_autostart(self, *_):
        enable = not autostart_enabled()
        try:
            set_autostart(enable)
        except OSError as e:
            message_box(f"Autostart konnte nicht geändert werden:\n{e}")
            return
        print(f"Autostart {'an' if enable else 'aus'}")
        self.icon.notify("Startet jetzt automatisch mit Windows." if enable
                         else "Startet nicht mehr automatisch mit Windows.", "Autostart")

    def open_editor(self, clip=None):
        """Clip-Editor öffnen (eigener Prozess, stört die Aufnahme nicht)."""
        try:
            importlib.import_module("clip_editor").open_editor(sys.modules[__name__], clip)
        except Exception as e:
            print(f"Editor konnte nicht geöffnet werden: {e!r}")
            self.icon.notify(str(e), "Editor konnte nicht geöffnet werden")

    def edit_latest(self):
        clips = clip_files()
        if clips:
            self.open_editor(clips[0])
        else:
            self.icon.notify("Speichere zuerst einen Replay.", "Noch keine Clips")

    def open_folder(self, *_):
        try:
            os.makedirs(OUTPUT_DIR, exist_ok=True)
            os.startfile(OUTPUT_DIR)
        except OSError as e:
            message_box(f"Der Replays-Ordner konnte nicht geöffnet werden:\n{e}")

    def change_hotkey(self, setting="HOTKEY"):
        """Neue Speichern- oder Aufnahme-Taste: Fenster zeigen, nächste Taste/Kombination
        übernehmen. `setting`: "HOTKEY" oder "RECORD_HOTKEY"."""
        if not self._capturing.acquire(blocking=False):
            return  # Fenster ist schon offen
        record = setting == "RECORD_HOTKEY"
        what, other_name = (("Aufnahme-Taste", "Speichern-Taste") if record
                            else ("Speichern-Taste", "Aufnahme-Taste"))
        try:
            def get(name):
                return globals()[name + "_MODS"], globals()[name]
            current, other = get(setting), get("HOTKEY" if record else "RECORD_HOTKEY")
            result = hotkeys.KeyCapture(
                lambda mods, key: hotkeys.problem(mods, key, current, QUIT_HOTKEY,
                                                  taken=(*other, other_name)),
                f"{what} festlegen").run()
            active = not record or self.hotkeys.record_available
            if not result or active and result == (hotkeys.sort_mods(current[0]),
                                                   current[1].upper()):
                return
            mods, key = result
            if not self.hotkeys.rebind(mods, key, record):
                message_box(f"{hotkeys.label(mods, key)} konnte nicht belegt werden. "
                            "Es bleibt bei der bisherigen Einstellung.", what)
                return
            change_setting(**{setting: key, setting + "_MODS": mods})
            print(f"{what}: {hotkeys.label(mods, key)}")
            self.icon.title = self._title()
            self.icon.notify(
                f"{record_label()} startet und beendet jetzt eine Aufnahme." if record else
                f"{hotkey_label()} speichert jetzt die letzten {length_label(REPLAY_SECONDS)}.",
                f"{what} geändert")
        except Exception as e:
            print(f"{what} ändern fehlgeschlagen: {e!r}")
        finally:
            self._capturing.release()

    def edit_settings(self, *_):
        if not os.path.exists(SETTINGS_FILE):
            save_settings()
        subprocess.Popen(["notepad.exe", SETTINGS_FILE])
        self.icon.notify("Nach dem Speichern im Tray-Menü 'Neu starten' wählen, "
                         "damit die Änderungen wirken.", "Einstellungen")

    # ---------- Menü
    @staticmethod
    def _choices(options, setting, choose):
        """Untermenü zum Auswählen: options = [(Wert, Text)], Haken beim aktuellen Wert."""
        def item(value, text):
            return pystray.MenuItem(text, lambda *_: choose(value, text), radio=True,
                                    checked=lambda _: globals()[setting] == value)
        return [item(value, text) for value, text in options]

    def _volume_menu(self, label, setting):
        return pystray.Menu(*self._choices(
            [(v, f"{v:.0%}" if v else "Aus") for v in VOLUME_STEPS], setting,
            lambda value, _: self.set_volume(label, setting, value)))

    def _gate_menu(self):
        known = [value for value, _ in GATE_STEPS]
        return pystray.Menu(
            *self._choices(GATE_STEPS, "MIC_GATE_DB", lambda value, _: self.set_gate(value)),
            pystray.MenuItem(lambda _: f"Eingemessen ({MIC_GATE_DB} dB)", lambda *_: None,
                             checked=lambda _: True, radio=True,
                             visible=lambda _: MIC_GATE_DB not in known),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Einmessen ...", in_background(self.calibrate_gate)))

    def _record_text(self, _=None):
        recording = self.rec.recording
        text = (f"Aufnahme beenden (läuft {duration_label(time.time() - recording['start'])})"
                if recording else "Aufnahme starten")
        return text + (f" ({record_label()})" if self.hotkeys.record_available else "")

    def _record_key_text(self):
        if not RECORD_HOTKEY:
            return "keine"
        return record_label() + ("" if self.hotkeys.record_available else ", schon belegt")

    def _pause_text(self, _=None):
        what = "Aufnahme" if self.rec.recording else "Replay-Puffer"
        return f"{what} {'fortsetzen' if self.rec.paused else 'pausieren'}"

    def _menu(self):
        item, line = pystray.MenuItem, pystray.Menu.SEPARATOR
        # eigene Länge aus settings.json mit anbieten
        lengths = [(s, length_label(s)) for s in sorted({*REPLAY_STEPS, REPLAY_SECONDS})]
        quit_hint = (f" ({hotkeys.label(['CTRL', 'ALT'], QUIT_HOTKEY)})"
                     if self.hotkeys.quit_available else "")
        return pystray.Menu(
            item(lambda _: f"Letzte {length_label(REPLAY_SECONDS)} speichern ({hotkey_label()})",
                 in_background(self.rec.save), default=True),  # auch per Linksklick aufs Symbol
            item(self._record_text, in_background(self.rec.toggle_recording)),
            item(self._pause_text, in_background(self.toggle_pause)),
            line,
            item("Letzten Clip bearbeiten ...", in_background(self.edit_latest), visible=EDITOR),
            item("Clips ansehen und hochladen ...", in_background(self.open_editor),
                 visible=EDITOR),
            item("Replays-Ordner öffnen", self.open_folder),
            line,
            item("Mikrofon-Lautstärke", self._volume_menu("Mikrofon", "MIC_VOLUME"),
                 visible=RECORD_MIC),
            item("Mikrofon Noise Gate (Atmen ausblenden)", self._gate_menu(), visible=RECORD_MIC),
            item("Systemsound-Lautstärke", self._volume_menu("Systemsound", "SYSTEM_VOLUME"),
                 visible=RECORD_AUDIO),
            line,
            item(lambda _: f"Replay-Länge ({length_label(REPLAY_SECONDS)})",
                 pystray.Menu(*self._choices(lengths, "REPLAY_SECONDS",
                                             lambda value, _: self.set_length(value)))),
            # gesperrt, solange eine Aufnahme läuft: Sie würde sonst in zwei Dateien zerfallen
            item("Videoqualität", enabled=lambda _: not self.rec.recording, action=pystray.Menu(*self._choices(
                QUALITY_STEPS, "QUALITY_CQ",
                lambda value, text: self.change_video("QUALITY_CQ", value,
                                                      f"Videoqualität: {text}")))),
            item("Videoformat", enabled=lambda _: not self.rec.recording, action=pystray.Menu(*self._choices(
                CODEC_STEPS, "CODEC",
                lambda value, text: self.change_video("CODEC", value, f"Videoformat: {text}")))),
            item(lambda _: "Encoder: " + (ENCODERS[self.rec.backend][0] if self.rec.backend
                                          else "-"), None, enabled=False),
            line,
            item(lambda _: f"Speichern-Taste ändern ({hotkey_label()}) ...",
                 in_background(self.change_hotkey)),
            item(lambda _: f"Aufnahme-Taste ändern ({self._record_key_text()}) ...",
                 in_background(lambda: self.change_hotkey("RECORD_HOTKEY"))),
            item("Aufnahme-Symbol (im Vollbild nur kurz)", self.toggle_indicator,
                 checked=lambda _: SHOW_INDICATOR, enabled=lambda _: not self.indicator.error),
            item("Einstellungen bearbeiten", self.edit_settings),
            item("Mit Windows starten", self.toggle_autostart,
                 checked=lambda _: autostart_enabled()),
            line,
            item("Neu starten", self.restart_app),
            item(f"Beenden{quit_hint}", self.quit))


# ---------------------------------------------------------------- Programmstart

def setup_logging():
    """Ohne Konsole (pythonw) gehen Ausgaben in recorder.log (die vorige Datei bleibt als
    recorder.old.log erhalten, sobald sie zu groß wird)."""
    if sys.stdout is None or sys.stderr is None:
        try:
            if os.path.getsize(LOG_FILE) > LOG_MAX_BYTES:
                os.replace(LOG_FILE, LOG_FILE[:-4] + ".old.log")
        except OSError:  # fehlt noch, oder ein anderer Prozess schreibt gerade hinein
            pass
        sys.stdout = sys.stderr = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    print(f"\n===== Start {datetime.now():%Y-%m-%d %H:%M:%S} (Version {APP_VERSION}) =====")


def start_recording(rec, patient):
    """Aufnahme starten. `patient` (Autostart): bis zu einer Minute warten, falls der
    Bildschirm direkt nach der Anmeldung noch nicht aufgenommen werden kann."""
    for attempts_left in range(12 if patient else 0, -1, -1):
        try:
            rec.start()
            return
        except CaptureError as e:
            if not attempts_left:
                raise
            print(f"{e} Nächster Versuch in 5 s ...")
            time.sleep(5)


def main():
    winapi.enable_dpi_awareness()
    setup_logging()
    autostart = "--autostart" in sys.argv
    # Nur ein Recorder je Einstellungsordner (schon vor der Autostart-Wartezeit belegen)
    folder_id = hashlib.sha1(os.path.normcase(DATA_DIR).encode("utf-8")).hexdigest()[:16]
    instance = winapi.SingleInstance(f"ReplayRecorder_{folder_id}")
    if not instance.acquired:
        print("Läuft schon.")
        if not autostart:
            message_box("Der Replay-Recorder läuft schon. Du findest ihn als rundes Symbol "
                        "im Infobereich der Taskleiste (neben der Uhr).", error=False)
        return
    load_settings()
    try:
        refresh_autostart()
    except OSError as e:
        print(f"Autostart konnte nicht aktualisiert werden: {e}")
    if autostart:
        # Nach der Anmeldung kurz warten, bis Treiber/Voicemeeter bereit sind
        print(f"Autostart: warte {AUTOSTART_DELAY} s ...")
        time.sleep(AUTOSTART_DELAY)
    remove_leftovers()
    try:
        rec = Recorder()
        start_recording(rec, patient=autostart)
    except RecorderError as e:
        print(f"FEHLER: {e}")
        message_box(e)
        return
    app = TrayApp(rec)
    error = app.run()
    instance.release()
    if error:
        print(f"FEHLER: {error}")
        message_box(error)
    elif app.restart_requested:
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
