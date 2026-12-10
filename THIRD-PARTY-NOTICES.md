# Fremde Komponenten

Der Replay-Recorder selbst steht unter der MIT-Lizenz (siehe [LICENSE](LICENSE)).
Die Installer enthalten außerdem diese Komponenten. Sie gehören ihren jeweiligen Urhebern und
stehen unter ihren eigenen Lizenzen:

| Komponente | Lizenz | Quelle |
|---|---|---|
| Python | PSF License | https://www.python.org |
| NumPy | BSD-3-Clause (mit weiteren freien Lizenzen für enthaltene Teile) | https://numpy.org |
| Pillow | MIT-CMU (HPND) | https://python-pillow.org |
| pystray | LGPL-3.0 | https://github.com/moses-palmer/pystray |
| SoundCard | BSD-3-Clause | https://github.com/bastibe/SoundCard |
| cffi | MIT-0 | https://github.com/python-cffi/cffi |
| pycparser | BSD-3-Clause | https://github.com/eliben/pycparser |
| six | MIT | https://github.com/benjaminp/six |
| PyInstaller (Startprogramm) | GPL-2.0-or-later mit Ausnahme für gebündelte Programme | https://pyinstaller.org |

**pystray (LGPL-3.0):** Die Bibliothek ist unverändert enthalten. Ihr Quellcode ist unter dem
Link oben verfügbar. Wer sie durch eine eigene Version ersetzen möchte, kann den Replay-Recorder
mit `build.py` aus diesem Repository selbst bauen.

**ffmpeg** ist nicht in den Installern enthalten. Der Installer bietet an, es separat über
winget zu installieren (Paket `Gyan.FFmpeg`). Dabei gelten die Lizenzbedingungen von ffmpeg
(GPL bzw. LGPL, siehe https://ffmpeg.org/legal.html).
