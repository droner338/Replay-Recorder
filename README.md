# Replay-Recorder

Nimmt im Hintergrund ständig Bildschirm, Systemsound und Mikrofon auf und speichert per Tastendruck die **letzten 3 Minuten** als MP4, ähnlich wie „Instant Replay“. Läuft unauffällig als Symbol im Infobereich der Taskleiste.

## Funktionen

- **Druck-Taste** speichert die letzten 3 Minuten (Taste und Länge 1–15 Minuten im Tray-Menü einstellbar)
- **Normale Aufnahme:** **Strg+Umschalt+Druck** startet eine Aufnahme, die läuft, bis du sie mit derselben Taste beendest. Replays lassen sich währenddessen weiterhin speichern
- **Kleines Aufnahme-Symbol** unten rechts im Bild zeigt, dass aufgenommen wird. Im Video ist es nicht zu sehen (ab Windows 10 Version 2004, im Tray-Menü abschaltbar). Über Spielen im Vollbild erscheint es nur kurz (3 Sekunden beim Wechsel ins Spiel und beim Speichern), weil Windows ein Spiel ausbremst, solange ein Fenster darüberliegt
- Aufnahme über den Video-Encoder der Grafikkarte (**NVIDIA NVENC, AMD AMF, Intel Quick Sync**), kostet im Spiel kaum Leistung. Die passende Grafikkarte wird automatisch erkannt.
- **Systemsound + Mikrofon** in einer Tonspur, Lautstärke getrennt einstellbar
- **Noise Gate** fürs Mikro, damit Atmen und Hintergrundgeräusche nicht dauerhaft zu hören sind, mit Einmess-Assistent
- **Videoqualität** (CQ 18–27) und **Format** (H.264 oder HEVC) im Tray-Menü
- **Pause:** Der Replay-Puffer lässt sich im Tray-Menü anhalten und fortsetzen. Der Encoder der Grafikkarte ist dann frei, und was schon im Puffer ist, lässt sich weiterhin speichern
- **Autostart** mit Windows, an- und abschaltbar
- Ton und Benachrichtigung nach jedem gespeicherten Clip (über Spielen im Vollbild nur der Ton, damit das Spiel nicht ausgebremst wird)
- **Nur in der Plus-Variante:** Clip-Editor zum Zuschneiden und Hochladen auf YouTube (siehe unten)

## Zwei Varianten

| Variante | Datei | Inhalt |
|---|---|---|
| **Standard** | `Replay-Recorder-Setup-<Version>.exe` | Aufnahme und Speichern |
| **Plus** | `Replay-Recorder-Plus-Setup-<Version>.exe` | zusätzlich Clip-Übersicht, Zuschneiden und Hochladen auf YouTube |

Beide installieren sich an dieselbe Stelle. Wer später die andere Variante installiert, ersetzt damit die vorhandene. Die Einstellungen bleiben erhalten.

## Voraussetzungen

- Windows 10 oder 11 (64 Bit)
- Grafikkarte mit Video-Encoder und aktuellem Treiber:
  - **NVIDIA** GeForce GTX 900 oder neuer
  - **AMD** Radeon RX 400 oder neuer (z.B. RX 6000/7000)
  - **Intel** Grafik ab 6. Generation (Quick Sync)
  - ohne passende Grafikkarte wird mit dem Prozessor aufgenommen, das belastet ihn aber deutlich
- **ffmpeg**: Der Installer bietet an, es über winget mitzuinstallieren

## Installation

1. Unter **Releases** die gewünschte Variante herunterladen (siehe oben).
2. Ausführen. Admin-Rechte sind nicht nötig, installiert wird nach `%LOCALAPPDATA%\Programs\Replay-Recorder`.
3. Ist ffmpeg noch nicht installiert, die Option „ffmpeg installieren“ angehakt lassen.

Deinstallieren geht über *Einstellungen → Apps → Installierte Apps → Replay-Recorder*.

## Bedienung

| Aktion | So geht's |
|---|---|
| Letzte 3 Minuten speichern | **Druck**-Taste (oder Linksklick aufs Tray-Symbol) |
| Aufnahme starten und beenden | **Strg+Umschalt+Druck** oder Tray-Menü → *Aufnahme starten* / *Aufnahme beenden* |
| Andere Speichern-Taste | Tray-Menü → *Speichern-Taste ändern ...*, dann die gewünschte Taste oder Kombination drücken (z. B. **F9** oder **Alt+F10**). Gilt sofort, ohne Neustart. Esc bricht ab. |
| Andere Aufnahme-Taste | Tray-Menü → *Aufnahme-Taste ändern ...* |
| Clips ansehen | Tray-Menü → *Replays-Ordner öffnen* (Standard: `Videos\Replays`) |
| Puffer anhalten | Tray-Menü → *Replay-Puffer pausieren*, später *Replay-Puffer fortsetzen* |
| Beenden | Tray-Menü → *Beenden* oder **Strg+Alt+F10** |
| Clip zuschneiden (Plus) | Tray-Menü → *Letzten Clip bearbeiten ...* |
| Alle Clips ansehen (Plus) | Tray-Menü → *Clips ansehen und hochladen ...* |

Das Tray-Symbol hat einen **roten Punkt**, während der Puffer läuft. Es ist **ganz rot mit weißem Punkt**, während eine normale Aufnahme läuft, **orange**, während ein Clip gespeichert wird, und **grau**, wenn gerade nicht aufgenommen wird (pausiert oder z. B. bei gesperrtem Bildschirm). Beim Speichern wartet das Programm bis zu 10 Sekunden, bis die letzten Sekunden fertig geschrieben sind. Dafür endet der Clip genau beim Tastendruck.

Wird ein Mikrofon oder Kopfhörer abgezogen oder das Standardgerät in Windows gewechselt, verbindet sich der Ton von selbst neu. Ein Neustart ist dafür nicht nötig.

### Normale Aufnahme

Die Aufnahme nutzt denselben Datenstrom wie der Replay-Puffer, sie kostet im Spiel also keine zusätzliche Leistung. Gespeichert wird sie als `Aufnahme_<Datum>_<Uhrzeit>.mp4` im Replays-Ordner.

- **Pausieren:** Solange eine Aufnahme läuft, heißt der Menüpunkt *Aufnahme pausieren*. Die Pause fehlt dann im Video.
- **Speicherplatz:** Bis zum Beenden liegt die Aufnahme im Temp-Ordner, beim Speichern braucht sie kurz doppelt so viel Platz. Wird es eng (weniger als 2 GB Reserve), endet sie von selbst und wird gespeichert.
- **Absturz:** Stürzt der PC ab oder geht er aus, wird die Aufnahme beim nächsten Start des Programms fertig gespeichert.
- **Beenden oder neu starten:** Eine laufende Aufnahme wird vorher gespeichert.
- **Andere Auflösung:** Ändert sich die Auflösung des Bildschirms mittendrin, entstehen mehrere Dateien (`_Teil1`, `_Teil2` ...).

## Clip-Editor (Plus)

Der Editor öffnet sich in einem eigenen Fenster und läuft als eigener Prozess, damit die Aufnahme nie gestört wird.

- **Übersicht:** alle Clips mit Vorschaubild, Spielname, Datum, Länge und Größe; *Ordner* zeigt die Datei im Explorer, *Löschen* verschiebt sie in den Papierkorb. Die Liste lässt sich nach Spiel filtern und sortieren und aktualisiert sich von selbst, wenn ein neuer Clip gespeichert wurde.
- **Zuschneiden:** Die gelben Griffe in der Zeitleiste ziehen oder mit **I** und **O** Anfang und Ende an der aktuellen Stelle setzen. Leertaste = Start/Pause, ← → = 1 Sekunde, Umschalt + ← → = 1 Bild, Pos1 / Ende = Anfang / Ende der Auswahl, Esc = zurück zur Übersicht.
  - *Genau* kodiert die Auswahl mit der Grafikkarte neu und schneidet bildgenau (ein paar Sekunden Wartezeit).
  - *Schnell* schneidet ohne Neukodieren in unter einer Sekunde, beginnt aber am vorherigen Schlüsselbild (bis zu 2 s früher).
  - Das Ergebnis wird als `..._geschnitten.mp4` neben dem Original gespeichert. Das Original bleibt unverändert.
- **Auf YouTube hochladen:** Der Titel wird vorgeschlagen (z.B. „Counter-Strike 2 – 10.12.2026 18:00“). Danach öffnet sich die YouTube-Upload-Seite in deinem Browser, und im Explorer ist eine Datei markiert, die wie der Titel heißt (im Unterordner `Für YouTube`, als Verknüpfung ohne zusätzlichen Speicherplatz). Datei ins YouTube-Fenster ziehen, fertig: YouTube übernimmt den Dateinamen als Titel. Der Upload läuft also über die YouTube-Webseite: Es ist keine Anmeldung im Programm nötig, und Videos können sofort öffentlich sein.

Der Spielname wird beim Speichern eines Clips aus dem Programm im Vordergrund ermittelt und in `clips.json` gemerkt.

## Einstellungen

Die meisten Einstellungen gibt es direkt im Tray-Menü (Rechtsklick auf das Symbol). Alle weiteren stehen in der `settings.json`. Du öffnest sie über *Einstellungen bearbeiten* und übernimmst Änderungen danach mit *Neu starten*. Jede Einstellung ist in der Datei unter `_erklärung` beschrieben.

Speicherort: `%APPDATA%\Replay-Recorder\settings.json` (dort liegt auch `recorder.log` für die Fehlersuche).

| Einstellung | Standard | Bedeutung |
|---|---|---|
| `replay_seconds` | `180` | Länge der gespeicherten Clips in Sekunden (60–900), auch im Tray-Menü unter *Replay-Länge* |
| `hotkey` / `hotkey_mods` | `PRINT` / `[]` | Taste zum Speichern, z.B. `F8` mit `["ALT"]`. Einfacher über das Tray-Menü (*Speichern-Taste ändern*). |
| `record_hotkey` / `record_hotkey_mods` | `PRINT` / `["CTRL", "SHIFT"]` | Taste, die eine normale Aufnahme startet und beendet, `""` = keine |
| `fps` | `60` | Bilder pro Sekunde |
| `monitor` | `0` | 0 = Hauptmonitor |
| `show_indicator` | `true` | Aufnahme-Symbol unten rechts im Bild (nicht im Video) |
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

Ergebnis: `dist\installer\Replay-Recorder-Setup-<Version>.exe` und `Replay-Recorder-Plus-Setup-<Version>.exe` (nur eine Variante: `build.py standard` bzw. `build.py plus`). Die Versionsnummer steht in `replay_recorder.py` (`APP_VERSION`).

Zum Entwickeln lässt sich das Skript auch direkt starten: `Replay-Recorder (Fehlersuche mit Konsole).bat` zeigt alle Ausgaben in einer Konsole. `make_exe.py` erzeugt `.venv\Scripts\Replay-Recorder.exe`, damit Windows auch beim Starten als Skript „Replay-Recorder“ statt „Python“ anzeigt.

### Aufbau des Codes

| Datei | Inhalt |
|---|---|
| `replay_recorder.py` | Einstellungen, Aufnahme mit Ringpuffer, Speichern, Tray-Menü, Programmstart |
| `audio.py` | Systemsound und Mikrofon lesen, mischen, Noise Gate |
| `hotkeys.py` | Tasten anmelden und im Einstell-Fenster erkennen |
| `indicator.py` | Aufnahme-Symbol am Bildschirmrand |
| `winapi.py` | Alle direkten Windows-Aufrufe |
| `clip_editor.py`, `editor_ui/` | Clip-Editor (nur Plus) |
| `tests/` | Automatische Tests |

### Tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

Die Tests laufen in einem Wegwerf-Ordner mit Testbild und künstlichem Ton. Sie nehmen weder Bildschirm noch Mikrofon auf und ändern keine Einstellungen. Nötig ist nur ffmpeg.

## Technik

- Video: `ffmpeg` mit `ddagrab` (Desktop Duplication) → `*_nvenc` / `*_amf` / `*_qsv` / `libx264`, 10-Sekunden-Segmente im Temp-Ordner als Ringpuffer. Beim Start wird mit einem kurzen Test-Encode ermittelt, welcher Encoder funktioniert. Welcher es geworden ist, steht im Tray-Menü unter „Encoder“. Warum der Task-Manager dabei viel GPU-Last anzeigt, steht in [docs/Encoder-Last.md](docs/Encoder-Last.md).
- Wechselt ein Spiel in den Vollbildmodus oder ändert die Auflösung, bricht Windows die Bildschirmaufnahme kurz ab. Der Replay-Recorder erkennt das, startet die Aufnahme in etwa 1 s neu und behält dabei den bisherigen Puffer. Gespeicherte Clips werden aus den Abschnitten nahtlos zusammengesetzt.
- Audio: WASAPI-Loopback des Standard-Ausgabegeräts + Mikrofon über [SoundCard](https://github.com/bastibe/SoundCard), in Python gemischt und an ffmpeg übergeben
- Clip-Editor (Plus): `clip_editor.py` startet einen lokalen Server (nur `127.0.0.1`, mit zufälligem Token) und zeigt die Oberfläche aus `editor_ui/` in einem Microsoft-Edge-App-Fenster. Die Standard-Variante enthält beides nicht.
- Tray: [pystray](https://github.com/moses-palmer/pystray), Tasten global über `RegisterHotKey`

## Lizenz

MIT-Lizenz, siehe [LICENSE](LICENSE). Du darfst den Code frei nutzen, ändern und weitergeben, solange der Copyright-Hinweis erhalten bleibt.

Die Installer enthalten fremde Bibliotheken unter ihren eigenen Lizenzen, siehe [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). ffmpeg wird nicht mitgeliefert, sondern bei Bedarf separat über winget installiert.
