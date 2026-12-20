"""
Globale Tasten des Replay-Recorders: Tastennamen, Prüfung von Kombinationen, der Thread,
der die Tasten bei Windows anmeldet, und das Fenster zum Festlegen einer neuen Taste.
"""

import ctypes
import ctypes.wintypes as wt
import threading
import time

from PIL import Image, ImageDraw, ImageFont

import winapi
from winapi import user32

MODS = {"CTRL": 0x2, "ALT": 0x1, "SHIFT": 0x4, "WIN": 0x8}  # in Anzeige-Reihenfolge
MOD_NOREPEAT = 0x4000
MOD_LABELS = {"CTRL": "Strg", "ALT": "Alt", "SHIFT": "Umschalt", "WIN": "Win"}
SPECIAL_KEYS = {"PRINT": 0x2C, "PAUSE": 0x13, "SCROLL": 0x91, "INSERT": 0x2D, "HOME": 0x24,
                "END": 0x23, "DELETE": 0x2E, "PAGEUP": 0x21, "PAGEDOWN": 0x22}
KEY_LABELS = {"PRINT": "Druck", "DRUCK": "Druck", "PAUSE": "Pause", "SCROLL": "Rollen",
              "INSERT": "Einfg", "HOME": "Pos1", "END": "Ende", "DELETE": "Entf",
              "PAGEUP": "Bild auf", "PAGEDOWN": "Bild ab"}
# Virtuelle Tastencodes der Zusatztasten (links/rechts und allgemein)
MOD_VKS = {0x10: "SHIFT", 0xA0: "SHIFT", 0xA1: "SHIFT", 0x11: "CTRL", 0xA2: "CTRL",
           0xA3: "CTRL", 0x12: "ALT", 0xA4: "ALT", 0xA5: "ALT", 0x5B: "WIN", 0x5C: "WIN"}
VK_ESCAPE = 0x1B


# ---------------------------------------------------------------- Namen und Codes

def sort_mods(mods):
    """Zusatztasten in einheitlicher Schreibweise und Reihenfolge."""
    wanted = {str(m).upper() for m in mods}
    return [m for m in MODS if m in wanted]


def key_label(key: str) -> str:
    key = key.upper()
    if key.startswith("NUM") and key[3:].isdigit():
        return f"Num {key[3:]}"
    return KEY_LABELS.get(key, key)


def label(mods, key) -> str:
    """Anzeige wie "Alt+F10"."""
    return "+".join([MOD_LABELS[m] for m in sort_mods(mods)] + [key_label(key)])


def mod_flags(mods) -> int:
    flags = 0
    for mod in mods:
        if str(mod).upper() not in MODS:
            raise ValueError(f"Unbekannte Zusatztaste: {mod}")
        flags |= MODS[str(mod).upper()]
    return flags


def vk_code(key: str) -> int:
    key = key.upper()
    if key == "DRUCK":
        key = "PRINT"
    if key in SPECIAL_KEYS:
        return SPECIAL_KEYS[key]
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x70 + int(key[1:]) - 1
    if key.startswith("NUM") and key[3:].isdigit() and len(key) == 4:
        return 0x60 + int(key[3:])
    if len(key) == 1 and key.isascii() and key.isalnum():
        return ord(key)
    raise ValueError(f"Unbekannte Taste: {key}")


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


def is_typing_key(mods, key) -> bool:
    """Würde diese Taste beim normalen Schreiben fehlen? (z.B. "A" ohne Strg/Alt)"""
    key = key.upper()
    typing = len(key) == 1 or (key.startswith("NUM") and key[3:].isdigit())
    return typing and not {"CTRL", "ALT", "WIN"} & set(sort_mods(mods))


def is_free(mods, key) -> bool:
    """Kombination kurz probeweise belegen: Ist sie noch frei?"""
    if not user32.RegisterHotKey(None, 0xBFFF, mod_flags(mods) | MOD_NOREPEAT, vk_code(key)):
        return False
    user32.UnregisterHotKey(None, 0xBFFF)
    return True


def problem(mods, key, current, quit_key, check_free=True, taken=None):
    """Warum diese Kombination nicht geht (Text), oder None, wenn sie passt.
    `current`: die bisherige Taste als (Zusatztasten, Taste), `taken`: eine andere Taste des
    Programms als (Zusatztasten, Taste, Name)."""
    if (sort_mods(mods), key.upper()) == (sort_mods(current[0]), current[1].upper()):
        return None  # ist schon eingestellt
    if is_typing_key(mods, key):
        return ("Buchstaben und Zahlen bitte mit Strg oder Alt kombinieren, "
                "sonst kann man sie nirgends mehr tippen.")
    if sort_mods(mods) == ["CTRL", "ALT"] and key.upper() == quit_key.upper():
        return f"{label(mods, key)} beendet schon den Replay-Recorder."
    if taken and (sort_mods(mods), key.upper()) == (sort_mods(taken[0]), taken[1].upper()):
        return f"{label(mods, key)} ist schon die {taken[2]}."
    if check_free and not is_free(mods, key):
        return (f"{label(mods, key)} ist schon von Windows oder einem anderen "
                "Programm belegt.")
    return None


# ---------------------------------------------------------------- Angemeldete Tasten

class HotkeyThread(threading.Thread):
    """Globale Tasten (funktionieren auch im Spiel) über RegisterHotKey."""

    ID_SAVE, ID_QUIT, ID_RECORD = 1, 2, 3
    WM_REBIND = winapi.WM_APP + 1

    def __init__(self, mods, key, quit_key, on_save, on_quit, record=None, on_record=None):
        super().__init__(daemon=True, name="Tasten")
        self.keys = {self.ID_SAVE: (list(mods), key)}
        if record and record[1]:        # Aufnahme starten/beenden, darf fehlen
            self.keys[self.ID_RECORD] = record
        self.quit_key = quit_key
        self.on_record = on_record      # bekommt ebenfalls den Zeitpunkt
        self.record_available = False   # Aufnahme-Taste konnte belegt werden
        self.on_save = on_save          # bekommt den Zeitpunkt des Tastendrucks
        self.on_quit = on_quit
        self.tid = None
        self.ready = threading.Event()
        self.error = None               # Speichern-Taste ist schon belegt
        self.quit_available = False     # Strg+Alt+Beenden-Taste konnte belegt werden
        self._request = None            # (Nummer, (Zusatztasten, Taste)) für rebind()
        self._answer = threading.Event()
        self._ok = False

    @staticmethod
    def _register(hotkey_id, mods, key):
        return bool(user32.RegisterHotKey(None, hotkey_id, mod_flags(mods) | MOD_NOREPEAT,
                                          vk_code(key)))

    def rebind(self, mods, key, record=False):
        """Speichern- oder Aufnahme-Taste wechseln (aus einem anderen Thread). True, wenn es
        geklappt hat."""
        self._request = (self.ID_RECORD if record else self.ID_SAVE, (list(mods), key))
        self._answer.clear()
        user32.PostThreadMessageW(self.tid, self.WM_REBIND, 0, 0)
        return self._answer.wait(5) and self._ok

    def _do_rebind(self):
        hotkey_id, new = self._request
        user32.UnregisterHotKey(None, hotkey_id)
        self._ok = self._register(hotkey_id, *new)
        if self._ok:
            self.keys[hotkey_id] = new
            if hotkey_id == self.ID_RECORD:
                self.record_available = True
        elif hotkey_id in self.keys:  # alte Taste wieder belegen
            self._register(hotkey_id, *self.keys[hotkey_id])
        self._answer.set()

    def run(self):
        self.tid = winapi.kernel32.GetCurrentThreadId()
        try:
            # legt die Nachrichtenschlange an, damit ein frühes stop() nicht verloren geht
            user32.PeekMessageW(ctypes.byref(wt.MSG()), None, 0, 0, 0)
            save_key = self.keys[self.ID_SAVE]
            if not self._register(self.ID_SAVE, *save_key):
                self.error = (f"Die Taste {label(*save_key)} ist schon belegt.\n"
                              "Läuft der Replay-Recorder vielleicht schon (Symbol im Tray)?")
                return
            self.quit_available = self._register(self.ID_QUIT, ["CTRL", "ALT"], self.quit_key)
            if not self.quit_available:
                print(f"{label(['CTRL', 'ALT'], self.quit_key)} (Beenden) ist schon belegt, "
                      "Beenden geht nur über das Tray-Menü.")
            if self.ID_RECORD in self.keys:
                record_key = self.keys[self.ID_RECORD]
                self.record_available = self._register(self.ID_RECORD, *record_key)
                if not self.record_available:
                    print(f"{label(*record_key)} (Aufnahme) ist schon belegt, Aufnahmen lassen "
                          "sich nur über das Tray-Menü starten.")
        except ValueError as e:
            self.error = str(e)
            return
        finally:
            self.ready.set()
        for msg in winapi.messages():
            if msg.message == self.WM_REBIND:
                self._do_rebind()
            elif msg.message == winapi.WM_HOTKEY and msg.wParam in (self.ID_SAVE, self.ID_RECORD):
                action = self.on_save if msg.wParam == self.ID_SAVE else self.on_record
                threading.Thread(target=action, args=(time.time(),), daemon=True,
                                 name="Speichern").start()
            elif msg.message == winapi.WM_HOTKEY and msg.wParam == self.ID_QUIT:
                self.on_quit()
        for hotkey_id in (self.ID_SAVE, self.ID_QUIT, self.ID_RECORD):
            user32.UnregisterHotKey(None, hotkey_id)

    def stop(self):
        if self.tid:
            user32.PostThreadMessageW(self.tid, winapi.WM_QUIT, 0, 0)


# ---------------------------------------------------------------- Taste festlegen

class KeyCapture:
    """Kleines Fenster "Taste drücken ...": Die nächste Taste oder Kombination wird die
    neue Taste. Solange das Fenster offen ist, fängt ein Tastatur-Hook alle Tasten
    ab (auch Druck oder Alt, die sonst Screenshot bzw. Menüs auslösen würden). Der Hook ist
    nur in diesen Sekunden aktiv."""

    TIMEOUT = 20      # Sekunden, dann Abbruch
    STUCK = 2         # so lange höchstens auf das Loslassen der Tasten warten
    WIDTH, HEIGHT = 520, 176
    WM_REDRAW, WM_DONE = winapi.WM_APP + 1, winapi.WM_APP + 2
    WHITE, GRAY = (255, 255, 255, 255), (170, 170, 170, 255)
    GREEN, RED = (120, 220, 120, 255), (255, 140, 120, 255)

    def __init__(self, check, title="Speichern-Taste festlegen"):
        self.title = title
        self.check = check       # (Zusatztasten, Taste) -> Problem als Text oder None
        self.held = set()        # gedrückte Zusatztasten (Namen)
        self.swallowed = set()   # Tastencodes, deren Drücken abgefangen wurde
        self.result = None       # (Zusatztasten, Taste), False = abgebrochen
        self.message = ""        # Hinweis, warum die letzte Taste nicht geht

    # --- Ablauf (ohne Windows-Teil, damit testbar) ---
    def feed(self, vk, down):
        """Ein Tastenereignis verarbeiten. Gibt True zurück, wenn es abgefangen wird."""
        mod = MOD_VKS.get(vk)
        if not down:
            if vk not in self.swallowed:  # Loslassen nur abfangen, wenn das Drücken es wurde
                return False
            self.swallowed.discard(vk)
            if mod and not any(MOD_VKS.get(v) == mod for v in self.swallowed):
                self.held.discard(mod)
            return True
        self.swallowed.add(vk)
        if self.result is not None:
            return True
        if mod:
            self.held.add(mod)
            self.message = ""
        elif vk == VK_ESCAPE and not self.held:
            self.result = False
        else:
            mods, key = sort_mods(self.held), key_name(vk)
            self.message = (self.check(mods, key) if key
                            else "Diese Taste geht leider nicht, bitte eine andere.") or ""
            if not self.message:
                self.result = (mods, key)
        return True

    def finished(self):
        """Fertig, sobald ein Ergebnis da ist und alle abgefangenen Tasten losgelassen sind."""
        return self.result is not None and not self.swallowed

    def _state(self):
        return self.result, frozenset(self.held), self.message

    def image(self, scale=1.0):
        """Fensterinhalt als RGBA-Bild."""
        w, h = round(self.WIDTH * scale), round(self.HEIGHT * scale)
        big = 4  # größer zeichnen, dann verkleinern (glatte Kanten)
        k = scale * big
        img = Image.new("RGBA", (w * big, h * big), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        def font(px, bold=False):
            try:
                return ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", round(px * k))
            except OSError:
                return ImageFont.load_default(round(px * k))

        d.rounded_rectangle((0, 0, w * big - 1, h * big - 1), radius=round(14 * k),
                            fill=(32, 32, 32, 245), outline=(90, 90, 90, 255),
                            width=max(1, round(1.5 * k)))
        d.ellipse((20 * k, 22 * k, 34 * k, 36 * k), fill=(220, 30, 30, 255))
        d.text((44 * k, 16 * k), self.title, font=font(17, True),
               fill=(240, 240, 240, 255))

        main, main_color = "Taste drücken …", self.WHITE
        hint, hint_color = ("Eine Taste wie Druck oder F9, oder eine Kombination wie Alt+F10.",
                            self.GRAY)
        if self.result:
            main, main_color = label(*self.result), self.GREEN
            hint = "Wird übernommen."
        elif self.held:
            main = " + ".join([MOD_LABELS[m] for m in sort_mods(self.held)] + ["…"])
        if self.message and not self.result:
            hint, hint_color = self.message, self.RED
        d.text((20 * k, 52 * k), main, font=font(32, True), fill=main_color)

        small = font(14)
        lines = [(text, hint_color)
                 for text in self._wrap(d, hint, small, (self.WIDTH - 40) * k)]
        if not self.result:
            lines.append(("Esc bricht ab.", self.GRAY))
        for i, (text, color) in enumerate(lines[:3]):
            d.text((20 * k, (110 + i * 20) * k), text, font=small, fill=color)
        return img.resize((w, h), Image.LANCZOS)

    @staticmethod
    def _wrap(draw, text, font, width):
        lines = [""]
        for word in text.split():
            test = f"{lines[-1]} {word}".strip()
            if lines[-1] and draw.textlength(test, font=font) > width:
                lines.append(word)
            else:
                lines[-1] = test
        return lines

    # --- Windows-Teil ---
    def run(self):
        """Fenster zeigen und warten. Gibt (Zusatztasten, Taste) oder None zurück."""
        window = winapi.OverlayWindow("ReplayRecorderKeyCapture")
        hook = None
        try:
            window.hide_from_capture()
            x, y, scale = self._placement()

            def on_key(code, wparam, lparam):
                down = wparam in (0x100, 0x104)         # WM_KEYDOWN, WM_SYSKEYDOWN
                if code == 0 and (down or wparam in (0x101, 0x105)):  # ... oder KEYUP
                    info = ctypes.cast(lparam, ctypes.POINTER(winapi.KBDLLHOOKSTRUCT)).contents
                    before = self._state()
                    swallow = self.feed(info.vkCode, down)
                    if self._state() != before:
                        window.post(self.WM_REDRAW)
                    if self.finished():
                        window.post(self.WM_DONE)
                    if swallow:
                        return 1
                return user32.CallNextHookEx(None, code, wparam, lparam)

            hook_proc = winapi.HOOKPROC(on_key)  # Referenz halten, solange der Hook aktiv ist
            hook = user32.SetWindowsHookExW(13, hook_proc,  # WH_KEYBOARD_LL
                                            winapi.kernel32.GetModuleHandleW(None), 0)
            if not hook:
                raise OSError("Die Tastatur konnte nicht abgefragt werden.")
            window.draw(self.image(scale), x, y)
            self._loop(window, lambda: window.draw(self.image(scale), x, y))
            if self.result:
                time.sleep(0.5)  # Ergebnis kurz zeigen
        finally:
            if hook:
                user32.UnhookWindowsHookEx(hook)
            window.destroy()
        return self.result or None

    def _loop(self, window, redraw):
        started, done_at = time.monotonic(), None
        window.set_timer(1, 250)
        for msg in winapi.messages():
            now = time.monotonic()
            if msg.message == self.WM_REDRAW:
                redraw()
                if self.result and done_at is None:
                    done_at = now
            elif msg.message == self.WM_DONE:
                return
            elif msg.message == winapi.WM_TIMER:
                if self.result is None and now - started > self.TIMEOUT:
                    self.result = False
                    return
                # Ergebnis da, aber eine Taste gilt noch als gedrückt: trotzdem fertig werden
                if done_at and now - done_at > self.STUCK:
                    return
            else:
                winapi.dispatch(msg)

    def _placement(self):
        """Mitte des Monitors mit dem Mauszeiger (dort wurde das Tray-Menü geöffnet)."""
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        mon = user32.MonitorFromPoint(pt, 2)
        work, scale = winapi.monitor_info(mon).rcWork, winapi.monitor_scale(mon)
        return (work.left + (work.right - work.left - round(self.WIDTH * scale)) // 2,
                work.top + (work.bottom - work.top - round(self.HEIGHT * scale)) // 2, scale)
