# Replay-Recorder

Nimmt im Hintergrund ständig Bildschirm, Systemsound und Mikrofon auf und speichert per Tastendruck die **letzten 3 Minuten** als MP4, ähnlich wie „Instant Replay“. Läuft unauffällig als Symbol im Infobereich der Taskleiste.

## Funktionen

- **Druck-Taste** speichert die letzten 3 Minuten (Taste und Länge einstellbar)
- Aufnahme über den Video-Encoder der Grafikkarte (**NVIDIA NVENC, AMD AMF, Intel Quick Sync**), kostet im Spiel kaum Leistung. Die passende Grafikkarte wird automatisch erkannt.
- **Systemsound + Mikrofon** in einer Tonspur, Lautstärke getrennt einstellbar
- **Noise Gate** fürs Mikro, damit Atmen und Hintergrundgeräusche nicht dauerhaft zu hören sind, mit Einmess-Assistent
- **Videoqualität** (CQ 18–27) und **Format** (H.264 oder HEVC) im Tray-Menü
- **Autostart** mit Windows, an- und abschaltbar
- Benachrichtigung nach jedem gespeicherten Clip

## Voraussetzungen

- Windows 10 oder 11 (64 Bit)
- Grafikkarte mit Video-Encoder und aktuellem Treiber:
  - **NVIDIA** GeForce GTX 900 oder neuer
  - **AMD** Radeon RX 400 oder neuer (z.B. RX 6000/7000)
  - **Intel** Grafik ab 6. Generation (Quick Sync)
  - ohne passende Grafikkarte wird mit dem Prozessor aufgenommen, das belastet ihn aber deutlich
- **ffmpeg**: Der Installer bietet an, es über winget mitzuinstallieren

## Installation

1. Unter **Releases** die Datei `Replay-Recorder-Setup-<Version>.exe` herunterladen.
2. Ausführen. Admin-Rechte sind nicht nötig, installiert wird nach `%LOCALAPPDATA%\Programs\Replay-Recorder`.
3. Ist ffmpeg noch nicht installiert, die Option „ffmpeg installieren“ angehakt lassen.

Deinstallieren geht über *Einstellungen → Apps → Installierte Apps → Replay-Recorder*.

## Bedienung

| Aktion | So geht's |
|---|---|
| Letzte 3 Minuten speichern | **Druck**-Taste (oder Doppelklick aufs Tray-Symbol) |
| Clips ansehen | Tray-Menü → *Replays-Ordner öffnen* (Standard: `Videos\Replays`) |
| Beenden | Tray-Menü → *Beenden* oder **Strg+Alt+F10** |

Das Tray-Symbol ist **rot**, während aufgenommen wird, und **orange**, während ein Clip gespeichert wird. Beim Speichern wartet das Programm bis zu 10 Sekunden, bis die letzten Sekunden fertig geschrieben sind. Dafür endet der Clip genau beim Tastendruck.

## Einstellungen

Die meisten Einstellungen gibt es direkt im Tray-Menü (Rechtsklick auf das Symbol). Alle weiteren stehen in der `settings.json`. Du öffnest sie über *Einstellungen bearbeiten* und übernimmst Änderungen danach mit *Neu starten*. Jede Einstellung ist in der Datei unter `_erklärung` beschrieben.

Speicherort: `%APPDATA%\Replay-Recorder\settings.json` (dort liegt auch `recorder.log` für die Fehlersuche).

| Einstellung | Standard | Bedeutung |
|---|---|---|
| `replay_seconds` | `180` | Länge der gespeicherten Clips in Sekunden |
| `hotkey` / `hotkey_mods` | `PRINT` / `[]` | Taste zum Speichern, z.B. `F8` mit `["ALT"]` |
| `fps` | `60` | Bilder pro Sekunde |
| `monitor` | `0` | 0 = Hauptmonitor |
| `encoder` | `auto` | `auto`, `nvidia`, `amd`, `intel` oder `cpu` |
| `mic_name` | `""` | leer = Standard-Mikrofon |
| `output_dir` | `Videos\Replays` | Zielordner |

## Selbst bauen

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
winget install JRSoftware.InnoSetup
.venv\Scripts\python.exe build.py
```

Ergebnis: `dist\installer\Replay-Recorder-Setup-<Version>.exe`. Die Versionsnummer steht in `replay_recorder.py` (`APP_VERSION`).

Zum Entwickeln lässt sich das Skript auch direkt starten: `Replay-Recorder (Fehlersuche mit Konsole).bat` zeigt alle Ausgaben in einer Konsole. `make_exe.py` erzeugt `.venv\Scripts\Replay-Recorder.exe`, damit Windows auch beim Starten als Skript „Replay-Recorder“ statt „Python“ anzeigt.

## Technik

- Video: `ffmpeg` mit `ddagrab` (Desktop Duplication) → `*_nvenc` / `*_amf` / `*_qsv` / `libx264`, 10-Sekunden-Segmente im Temp-Ordner als Ringpuffer. Beim Start wird mit einem kurzen Test-Encode ermittelt, welcher Encoder funktioniert. Welcher es geworden ist, steht im Tray-Menü unter „Encoder“.
- Wechselt ein Spiel in den Vollbildmodus oder ändert die Auflösung, bricht Windows die Bildschirmaufnahme kurz ab. Der Replay-Recorder erkennt das, startet die Aufnahme in etwa 1 s neu und behält dabei den bisherigen Puffer. Gespeicherte Clips werden aus den Abschnitten nahtlos zusammengesetzt.
- Audio: WASAPI-Loopback des Standard-Ausgabegeräts + Mikrofon über [SoundCard](https://github.com/bastibe/SoundCard), in Python gemischt und an ffmpeg übergeben
- Tray: [pystray](https://github.com/moses-palmer/pystray), Tasten global über `RegisterHotKey`
