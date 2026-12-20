"""
Aufnahme-Symbole: das gezeichnete Symbol (Tray, Fenster) und das kleine Symbol unten
rechts im Bild, das zeigt, dass gerade aufgenommen wird.
"""

import ctypes.wintypes as wt
import threading
import time

from PIL import Image, ImageDraw

import winapi
from winapi import user32

RED, ORANGE, GRAY = (220, 30, 30, 255), (255, 170, 0, 255), (130, 130, 130, 255)
ICON_SIZES = [(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)]


def make_icon(color, size=256, recording=False) -> Image.Image:
    """Rundes Aufnahme-Symbol (farbiger Punkt im dunklen Ring). Bei einer laufenden normalen
    Aufnahme umgekehrt: ganz in der Farbe, mit weißem Punkt in der Mitte. Wird 4-fach größer gezeichnet
    und dann verkleinert, damit die Kanten auch auf hochauflösenden Bildschirmen glatt sind."""
    big = size * 4
    k = big / 64  # Maße unten in einem 64er-Raster
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2 * k, 2 * k, 62 * k, 62 * k), fill=color if recording else (30, 30, 30, 255),
              outline=(230, 230, 230, 255), width=round(4 * k))
    if recording:
        d.ellipse((21 * k, 21 * k, 43 * k, 43 * k), fill=(255, 255, 255, 255))
    else:
        d.ellipse((16 * k, 16 * k, 48 * k, 48 * k), fill=color)
    return img.resize((size, size), Image.LANCZOS)


class Indicator(threading.Thread):
    """Kleines Aufnahme-Symbol unten rechts auf dem aufgenommenen Monitor. Über Spielen
    im Vollbild nur kurz: beim Wechsel ins Spiel und beim Speichern (siehe position()).

    Das Fenster ist für Bildschirmaufnahmen gesperrt: Man sieht es am Bildschirm, im Video
    ist an der Stelle das Bild darunter."""

    SIZE, MARGIN = 14, 6          # in Pixeln bei 100 % Skalierung
    FLASH = 3.0                   # Sekunden sichtbar über Vollbild-Spielen
    OPACITY = 230                 # leicht durchsichtig
    WM_STATE, WM_STOP = winapi.WM_APP + 1, winapi.WM_APP + 2

    def __init__(self, monitor=0, enabled=True):
        super().__init__(daemon=True, name="Aufnahme-Symbol")
        self.monitor = monitor
        self.enabled = enabled    # vom Nutzer eingeschaltet
        self.state = "rec"        # "rec", "record", "save" oder etwas anderes (dann unsichtbar)
        self.error = None
        self.ready = threading.Event()
        self.window = None
        self._shown = None        # zuletzt gezeichnet: (x, y, Größe, Zustand)
        self._ticks = 0
        self._full = None         # Vollbild-Fenster auf dem aufgenommenen Monitor
        self._flash_until = 0.0   # bis dahin auch über Vollbild-Spielen zeigen

    # --- von anderen Threads aus aufrufen ---
    def set_state(self, state):
        # Tastendruck auch im Spiel bestätigen (nach "save" geht es nur normal weiter)
        if state != self.state and (state == "save" or state == "record" and self.state != "save"):
            self._flash_until = time.monotonic() + self.FLASH
        self.state = state
        self._post(self.WM_STATE)

    def set_enabled(self, enabled):
        self.enabled = enabled
        self._post(self.WM_STATE)

    def stop(self):
        self._post(self.WM_STOP)

    def _post(self, message):
        if self.window:
            self.window.post(message)

    def game_on_monitor(self):
        """True, wenn gerade ein Vollbild-Spiel den aufgenommenen Monitor füllt."""
        return bool(self.position()[3])

    # --- Fenster-Thread ---
    def run(self):
        try:
            window = winapi.OverlayWindow("ReplayRecorderIndicator")
            if not window.hide_from_capture():
                # Älteres Windows: Das Symbol wäre im Video zu sehen, also lieber gar nicht
                window.destroy()
                raise OSError("Windows-Version zu alt, das Symbol wäre im Video zu sehen")
        except OSError as e:
            self.error = str(e)
            print(f"Aufnahme-Symbol nicht verfügbar: {e}")
            self.ready.set()
            return
        self.window = window
        window.set_timer(1, 1000)  # Position und "ganz oben" regelmäßig prüfen
        self._safe_update()
        self.ready.set()
        for msg in winapi.messages():
            if msg.message == self.WM_STOP:
                break
            if msg.message in (self.WM_STATE, winapi.WM_TIMER):
                self._safe_update()
            else:
                winapi.dispatch(msg)
        self.window = None
        window.destroy()

    def position(self):
        """(x, y, Größe, Vollbild-Fenster oder None) für das Symbol.

        Über einem Vollbild-Spiel darf das Symbol nur kurz zu sehen sein: Jedes Fenster
        darüber zwingt Windows in einen langsameren Darstellungsmodus (gemessen mit
        PresentMon in Valheim: ca. 22 statt 220 fps, "Composed: Flip" statt "Hardware:
        Independent Flip"). Eigene Hardware-Ebenen (MPO), die das vermeiden würden,
        bieten viele Monitore/Treiber nicht an."""
        found = winapi.monitors()
        hmon, info = found[self.monitor if 0 <= self.monitor < len(found) else 0]
        # Welches Fenster liegt oben auf dem aufgenommenen Monitor? (Nicht nur das im
        # Vordergrund: Bei zwei Monitoren kann das Spiel vorne liegen, ohne aktiv zu sein.)
        m = info.rcMonitor
        top = user32.WindowFromPoint(wt.POINT((m.left + m.right) // 2, (m.top + m.bottom) // 2))
        top = user32.GetAncestor(top, 2) if top else None  # GA_ROOT
        full = top if top and winapi.fullscreen_app(top) else None
        area = m if full else info.rcWork  # im Vollbild ist die Taskleiste verdeckt
        scale = winapi.monitor_scale(hmon)
        size, margin = round(self.SIZE * scale), round(self.MARGIN * scale)
        return area.right - margin - size, area.bottom - margin - size, size, full

    def _safe_update(self):
        try:
            self._update()
        except Exception as e:  # Anzeige darf die Aufnahme nie stören
            print(f"Aufnahme-Symbol: {e!r}")

    def _hide(self):
        if self._shown:
            self.window.hide()
            self._shown = None

    def _update(self):
        if not self.enabled or self.state not in ("rec", "record", "save"):
            self._hide()
            return
        x, y, size, full = self.position()
        now = time.monotonic()
        if full != self._full:  # Spiel ist gerade ins Vollbild gekommen -> kurz zeigen
            self._full = full
            if full:
                self._flash_until = now + self.FLASH
        if full:
            if now >= self._flash_until:  # Zeit um: weg, damit das Spiel schnell bleibt
                self.window.kill_timer(2)
                self._hide()
                return
            # pünktlich wieder ausblenden (der Sekundentakt wäre bis zu 1 s zu spät)
            self.window.set_timer(2, (self._flash_until - now) * 1000 + 20)
        shown = (x, y, size, self.state)
        self._ticks += 1
        if shown == self._shown:
            if self._ticks % 5 == 0:  # ab und zu wieder nach ganz oben
                self.window.to_top()
            return
        self.window.draw(make_icon(ORANGE if self.state == "save" else RED, size,
                                   recording=self.state == "record"), x, y, self.OPACITY)
        self._shown = shown
