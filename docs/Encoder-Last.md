# Encoder-Last: Warum der Task-Manager viel GPU anzeigt

Stand: 20.12.2026, Version 1.3.0

## Kurzfassung

Auf dem Desktop zeigt der Task-Manager für `ffmpeg.exe` rund 50 % GPU an. Das ist normal, solange der Replay-Recorder läuft. Belegt ist der **Video-Encoder**, ein eigener Baustein der Grafikkarte, und kaum die 3D-Einheit, die Spiele brauchen.

**Entscheidung:** Die Aufnahme bleibt beim NVENC-Preset `p4`. Kleinere Clips sind wichtiger als eine niedrigere Encoder-Last, solange man beim Spielen keinen großen Unterschied merkt.

## Ursache

- Der Recorder nimmt ständig mit 60 Bildern pro Sekunde auf, auch wenn sich auf dem Desktop nichts bewegt.
- Der Task-Manager zeigt pro Programm den am stärksten belegten Teil der Grafikkarte an, hier den Encoder.
- Im Leerlauf taktet die Karte herunter. Dieselbe Arbeit ergibt dann einen höheren Prozentwert.

Gemessen mit RTX 3080, 2560×1440, 60 fps, HEVC, CQ 21:

| Situation | Video-Encoder | 3D |
|---|---|---|
| Desktop, Leerlauf | 46–55 % | 1–3 % |
| Counter-Strike 2 | 27 % | 3 % |

In Counter-Strike 2 brauchte ffmpeg außerdem knapp 4 % und der Recorder rund 9 % eines Prozessorkerns.

## Verglichene Presets

Encoder-Last bei 60 fps, auf den vollen Video-Takt (1950 MHz) umgerechnet, Mittel aus je zwei Messungen:

| Einstellung | Encoder-Last |
|---|---|
| **HEVC `p4` (in Gebrauch)** | 23 % |
| HEVC `p3` | 16 % |
| HEVC `p2` | 15 % |
| HEVC `p1` | 10 % |
| H.264 `p4` | 24 % |

Dateigröße und Bildqualität (VMAF, höchstens 100) bei HEVC, je 6 Sekunden aus vier Clips:

| Clip | `p4` | `p1` |
|---|---|---|
| Counter-Strike 2 | 16,1 Mbit/s, VMAF 97,9 | 21,1 Mbit/s, VMAF 97,7 |
| Valheim (1) | 20,3 Mbit/s, VMAF 99,0 | 20,8 Mbit/s, VMAF 98,7 |
| Valheim (2) | 20,6 Mbit/s, VMAF 98,8 | 20,8 Mbit/s, VMAF 98,6 |
| Ohne Spielname | 20,7 Mbit/s, VMAF 96,5 | 20,4 Mbit/s, VMAF 94,8 |

`p1` senkt die Last also um mehr als die Hälfte, macht die Dateien aber je nach Spiel bis zu 30 % größer und die Qualität etwas schlechter.

## Nicht gemessen

- FPS im Spiel mit und ohne Recorder im direkten Vergleich
- zusätzlicher Stromverbrauch im Leerlauf
- AMD- und Intel-Grafikkarten

## Falls die Last doch einmal stört

- Recorder über das Tray-Menü beenden, wenn länger nicht gespielt wird.
- In `video_args()` (`replay_recorder.py`) für NVIDIA `p4` durch `p1` ersetzen. Commit `5072ac9` enthält diese Änderung fertig, wurde aber zurückgenommen. Der Clip-Editor exportiert dort weiter mit `p4`.
