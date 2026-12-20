"""
Tonaufnahme des Replay-Recorders: Systemsound (WASAPI-Loopback) und Mikrofon lesen,
Noise Gate anwenden, mischen und im Echtzeit-Takt an ffmpeg übergeben.
"""

import collections
import queue
import threading
import time
import warnings

import numpy as np
import soundcard as sc

# Die Bibliothek schaltet diese Warnung auf "immer" und schrieb damit das Log voll
warnings.filterwarnings("ignore", message="data discontinuity in recording")

RATE = 48000
POLL_S = 0.01            # so oft wird nach neuen Daten gesehen (Windows liefert alle 10 ms)
CUSHION = RATE // 40     # 25 ms Vorrat je Quelle, gleicht ungleichmäßige Lieferung aus
MAX_PENDING = RATE // 10 # mehr als 100 ms Vorrat: Geräteuhr läuft schneller als unsere
DEVICE_BUFFER = 9600     # 200 ms Reserve im Gerät, falls der Thread kurz nicht drankommt
IDLE_S = 0.05            # so lange nichts vom Gerät -> es ist still, Nullen liefern
DEFAULT_CHECK_S = 3.0    # so oft prüfen, ob das Windows-Standardgerät gewechselt hat
RETRY_S = 2.0            # Pause, bevor ein verschwundenes Gerät erneut gesucht wird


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

    def __init__(self, threshold_db, rate=RATE):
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


def suggest_gate(breath_db, speech_db):
    """Schwelle aus gemessenen Pegeln (Atmen / Sprechen) vorschlagen.
    Gibt (schwelle, abstand_db) zurück."""
    b = float(np.percentile(breath_db, 95))   # lauteste Atemgeräusche
    s = float(np.percentile(speech_db, 75))   # typische Sprachlautstärke
    thr = b + 4
    if thr > s - 6:                           # wenig Abstand -> genau dazwischen
        thr = (b + s) / 2
    return int(round(thr)), s - b


def system_sound():
    """Loopback des Standard-Ausgabegeräts."""
    return sc.get_microphone(id=sc.default_speaker().id, include_loopback=True)


def system_sound_id():
    return sc.default_speaker().id


def microphone(name=""):
    return sc.get_microphone(name) if name else sc.default_microphone()


def microphone_id():
    return sc.default_microphone().id


def read_available(rec):
    """Alles abholen, was das Gerät gerade hat (ohne zu warten).

    recorder.record(n) fragt das Gerät beim Warten über 1000-mal pro Sekunde ab. Das machte
    fast die ganze CPU-Last des Recorders aus (gemessen 6,3 % statt 1,1 % eines Kerns)."""
    blocks = []
    while rec._capture_available_frames() > 0:
        block = rec.record(numframes=None)
        if len(block):
            blocks.append(block)
    return blocks


class AudioSource:
    """Eine Tonquelle (Systemsound oder Mikrofon) mit eigenem Puffer.

    Verschwindet das Gerät (Headset abgezogen) oder wechselt das Windows-Standardgerät,
    wird von selbst neu verbunden. Bis dahin ist die Quelle stumm, die Aufnahme läuft weiter."""

    def __init__(self, label, find_device, channels, volume, gate=None, default_id=None):
        self.label = label
        self.find_device = find_device  # sucht das Gerät, wird bei jedem Verbinden aufgerufen
        self.default_id = default_id    # liefert die ID des Standardgeräts (None: festes Gerät)
        self.channels = channels
        self.volume = volume
        self.gate = gate
        self.q = queue.Queue()
        self.pending = np.zeros((0, 2), dtype=np.float32)
        self.buffering = True           # wartet, bis der Vorrat (CUSHION) gefüllt ist
        self.failures = 0               # Fehlversuche in Folge (0 = verbunden)
        self.on_lost = lambda label: None

    def reader(self, feeder):
        last_error = None
        while feeder.running:
            try:
                device = self.find_device()
                with device.recorder(samplerate=RATE, channels=self.channels,
                                     blocksize=DEVICE_BUFFER) as rec:
                    read_available(rec)  # erst wenn das klappt, gilt es als verbunden
                    print(f"{self.label}: {device.name}")
                    self.failures, last_error = 0, None
                    self._read(rec, device.id, feeder)
            except Exception as e:  # alles, was Treiber und Bibliothek so werfen
                self.failures += 1
                if str(e) != last_error:  # dieselbe Meldung nicht alle 2 s ins Log
                    last_error = str(e)
                    print(f"Audio-Fehler ({self.label}): {e}")
                if self.failures == 3:
                    self.on_lost(self.label)
                feeder.stopped.wait(RETRY_S)

    def _read(self, rec, device_id, feeder):
        """Lesen, bis die Aufnahme endet oder das Standardgerät wechselt."""
        last_data = last_check = time.perf_counter()
        idle = False
        while feeder.running:
            time.sleep(POLL_S)
            blocks = read_available(rec)
            now = time.perf_counter()
            if blocks:
                last_data, idle = now, False
                for block in blocks:
                    self.q.put(self._prepare(block))
            elif idle or now - last_data > IDLE_S:
                # Bei Stille liefern manche Geräte gar nichts. Die Zeit mit Nullen füllen,
                # damit der Vorrat nicht leerläuft und der nächste Ton sauber einsetzt.
                self.q.put(np.zeros((int((now - last_data) * RATE), 2), np.float32))
                last_data, idle = now, True
            if self.default_id and now - last_check > DEFAULT_CHECK_S:
                last_check = now
                if self.default_id() != device_id:
                    print(f"{self.label}: Standardgerät wurde gewechselt")
                    return

    def _prepare(self, data):
        if self.gate:  # vor der Lautstärke: Schwelle bezieht sich aufs Rohsignal
            data = self.gate.process(data)
        if data.shape[1] == 1:  # Mono-Mikro -> Stereo
            data = np.repeat(data, 2, axis=1)
        return data[:, :2] * self.volume

    def reset(self):
        self._drain()
        self.pending = np.zeros((0, 2), dtype=np.float32)
        self.buffering = True

    def _drain(self):
        blocks = []
        try:
            while True:
                blocks.append(self.q.get_nowait())
        except queue.Empty:
            return blocks

    def take(self, need):
        """Genau `need` Samples liefern. Fehlen welche, einmal kurz Stille liefern, bis wieder
        ein Vorrat da ist. Nur die fehlenden aufzufüllen ergäbe viele winzige Lücken
        hintereinander, die man als Knistern hört."""
        blocks = self._drain()
        if blocks:
            self.pending = np.concatenate([self.pending, *blocks])
        if self.buffering:
            if len(self.pending) < need + CUSHION:
                return np.zeros((need, 2), np.float32)
            self.buffering = False
        if len(self.pending) > need + MAX_PENDING:
            self.pending = self.pending[-(need + CUSHION):]
        chunk, self.pending = self.pending[:need], self.pending[need:]
        if len(chunk) < need:
            self.buffering = True
            chunk = np.concatenate([chunk, np.zeros((need - len(chunk), 2), np.float32)])
        return chunk


class AudioFeeder:
    """Mischt alle Quellen und schreibt sie im Echtzeit-Takt nach ffmpeg. Fehlende Daten
    werden mit Stille aufgefüllt, damit Bild und Ton synchron bleiben."""

    def __init__(self, pipe, sources, video_started=None):
        self.pipe = pipe
        self.sources = sources
        self.stopped = threading.Event()
        # Wird gesetzt, sobald ffmpeg das erste Bild hat. Erst dann beginnt die Tonzeit,
        # sonst liegt der Ton um die Startzeit von ffmpeg (unter Spiel-Last bis zu
        # mehreren Sekunden) hinter dem Bild.
        self.video_started = video_started

    @property
    def running(self):
        return not self.stopped.is_set()

    def source(self, label):
        return next((s for s in self.sources if s.label == label), None)

    def writer(self):
        if self.video_started is not None:
            self.video_started.wait(15)
            for src in self.sources:  # alles von vor dem ersten Bild verwerfen
                src.reset()
        start = time.perf_counter()
        written = 0
        while self.running:
            time.sleep(POLL_S)
            need = int((time.perf_counter() - start) * RATE) - written
            if need <= 0:
                continue
            mix = np.zeros((need, 2), np.float32)
            for src in self.sources:
                mix += src.take(need)
            pcm = (np.clip(mix, -1.0, 1.0) * 32767).astype(np.int16)
            try:
                data = memoryview(pcm.tobytes())
                while data and self.running:  # die Leitung schreibt evtl. nur einen Teil
                    data = data[self.pipe.write(data) or 0:]
            except (OSError, ValueError):  # Leitung geschlossen (Stop/Neustart)
                break
            written += need

    def start(self):
        for src in self.sources:
            threading.Thread(target=src.reader, args=(self,), daemon=True,
                             name=f"Ton {src.label}").start()
        threading.Thread(target=self.writer, daemon=True, name="Ton-Mischer").start()

    def stop(self):
        self.stopped.set()
