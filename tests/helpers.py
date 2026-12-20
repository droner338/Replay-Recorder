"""Gemeinsames für die Tests: alles läuft in einem eigenen Ordner, ohne Fenster, ohne echte
Tasten und ohne Bildschirmaufnahme (ffmpeg erzeugt stattdessen ein Testbild)."""

import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

import audio  # noqa: E402
import replay_recorder as rr  # noqa: E402

FFMPEG = rr.find_ffmpeg()


class IsolatedTest(unittest.TestCase):
    """Einstellungen, Puffer und Clips in einem Wegwerf-Ordner, Globale danach wie vorher."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="replay_test_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        saved = {name: getattr(rr, name) for name in rr.DEFAULTS}
        self.addCleanup(lambda: vars(rr).update(saved))
        vars(rr).update(rr.DEFAULTS)
        self.patch(rr, DATA_DIR=self.dir, OUTPUT_DIR=self.path("clips"),
                   BUFFER_DIR=self.path("buffer"), SETTINGS_FILE=self.path("settings.json"),
                   CLIPS_FILE=self.path("clips.json"), LOG_FILE=self.path("recorder.log"))
        self.patch(rr.winsound, MessageBeep=mock.Mock())
        os.makedirs(rr.OUTPUT_DIR)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def patch(self, target, **values):
        for name, value in values.items():
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)


def ffmpeg(*args):
    result = rr.run_ffmpeg([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args])
    if result.returncode:
        raise RuntimeError(result.stderr)
    return result


def make_clip(path, seconds=4, codec="libx264", fps=30):
    """Testclip mit Ton, alle 2 s ein Schlüsselbild."""
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=640x360:rate={fps}", "-f", "lavfi", "-i",
           "sine=frequency=440:sample_rate=48000", "-t", str(seconds), "-c:v", codec,
           "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", str(fps * 2), "-c:a", "aac", path)
    return path


class FakeRecording:
    """Verhält sich wie soundcard-Recorder: liefert im Echtzeit-Takt Blöcke."""

    def __init__(self, device):
        self.device = device

    def __enter__(self):
        self.next = audio.time.perf_counter()
        return self

    def __exit__(self, *args):
        self.device.closed += 1

    def _capture_available_frames(self):
        if self.device.broken:
            raise RuntimeError("Gerät entfernt")
        return 480 if not self.device.silent and audio.time.perf_counter() >= self.next else 0

    def record(self, numframes=None):
        self.next += 0.01
        return np.full((480, self.device.channels), self.device.level, np.float32)


class FakeDevice:
    def __init__(self, name="Test", level=0.25):
        self.id = self.name = name
        self.level = level
        self.broken = self.silent = False
        self.opened = self.closed = 0

    def recorder(self, samplerate, channels, blocksize):
        self.channels = channels
        self.opened += 1
        return FakeRecording(self)
