import os
import re
import threading
import time
import unittest
from unittest import mock

from helpers import FFMPEG, FakeDevice, IsolatedTest, audio, rr


class TestRecorder(rr.Recorder):
    """Wie das Original, nimmt aber ein Testbild statt des Bildschirms auf."""
    size = "640x360"

    def select_encoder(self):
        self.backend, self.video_fmt = "cpu", "h264"

    def _command(self, run, with_audio):
        cmd = super()._command(run, with_audio)
        cmd[cmd.index("-i") + 1] = f"testsrc2=size={self.size}:rate={rr.FPS},realtime"
        del cmd[cmd.index("-vf"):cmd.index("-vf") + 2]
        return cmd


def durations(path):
    """(Länge, Bild-Pakete, Ton-Pakete, größte Lücke im Ton in s)"""
    def times(stream):
        r = rr.run_ffmpeg([FFMPEG, "-loglevel", "error", "-i", path, "-map", stream, "-c", "copy",
                           "-f", "framemd5", "-"])
        num, den = map(int, re.search(r"#tb 0: (\d+)/(\d+)", r.stdout).groups())
        return [int(line.split(",")[2]) * num / den for line in r.stdout.splitlines()
                if line and not line.startswith("#")]
    video, sound = sorted(times("0:v")), times("0:a")
    return (video[-1] - video[0], len(video), len(sound),
            max(b - a for a, b in zip(sound, sound[1:])))


class BufferTest(IsolatedTest):
    """Auswahl und Aufräumen der Segmente, ohne ffmpeg."""

    def setUp(self):
        super().setUp()
        self.rec = rr.Recorder()
        self.now = time.time()
        os.makedirs(rr.BUFFER_DIR)

    def add_run(self, ago, segments, ended_ago=None):
        run = rr.Run(len(self.rec.runs), self.now - ago)
        run.end = None if ended_ago is None else self.now - ended_ago
        for i in range(segments):
            with open(run.path(i), "w") as f:
                f.write("x")
        self.rec.runs.append(run)
        return run

    def test_old_segments_are_removed(self):
        run = self.add_run(400, 41)
        self.rec.clean_buffer()
        left = rr.list_segments()[run.id]
        self.assertEqual(left[-1], 40)
        self.assertLessEqual(run.start_of(left[0]), self.now - rr.REPLAY_SECONDS)
        self.assertLess(len(left), 24)

    def test_many_short_runs_do_not_displace_older_footage(self):
        # früher zählte jedes Segment als 10 s, auch wenn es nur 1 s lang war
        first = self.add_run(170, 11, ended_ago=60)
        for i in range(25):
            self.add_run(58 - i * 2, 1, ended_ago=57 - i * 2)
        self.add_run(6, 1)
        self.rec.clean_buffer()
        self.assertEqual(len(rr.list_segments()[first.id]), 11)

    def test_empty_runs_are_forgotten_but_not_the_current_one(self):
        self.add_run(900, 2, ended_ago=880)
        current = self.add_run(5, 1)
        self.rec.clean_buffer()
        self.assertEqual(self.rec.runs, [current])

    def test_pause_keeps_buffer(self):
        run = self.add_run(4000, 10, ended_ago=3900)
        self.rec.clean_buffer()
        self.assertEqual(len(rr.list_segments()[run.id]), 10)

    def test_newest_segments_survive_wrong_clock(self):
        run = self.add_run(30000, 5)  # z.B. nach dem Ruhezustand
        self.rec.clean_buffer()
        self.assertEqual(rr.list_segments()[run.id], [2, 3, 4])

    def test_selection_by_time(self):
        run = self.add_run(100, 10)
        parts = self.rec._parts_between(self.now - 55, self.now - 35)
        self.assertEqual(parts, [(run, [4, 5, 6])])

    def test_only_matching_runs_are_joined(self):
        a, b, c = self.add_run(60, 2, 40), self.add_run(40, 2, 20), self.add_run(20, 2)
        a.info = ("hevc", "1920x1080")
        b.info = c.info = ("hevc", "2560x1440")
        parts = self.rec._matching_parts([(r, [0, 1]) for r in (a, b, c)])
        self.assertEqual([run for run, _ in parts], [b, c])

    def test_unreadable_run_does_not_spoil_the_clip(self):
        # früher: Speichern schlug ganz fehl, wenn die Aufnahme gleich wieder abbrach
        good, empty = self.add_run(60, 4, 20), self.add_run(10, 1, 9)
        good.info = ("h264", "2560x1440")
        self.rec.ffmpeg = FFMPEG
        self.assertEqual(self.rec._matching_parts([(good, [0, 1]), (empty, [0])]),
                         [(good, [0, 1])])

    def test_unreadable_last_segment_of_a_good_run(self):
        # Abbruch gleich nach einem Segmentwechsel: nur das leere Ende liegt im Zeitfenster
        run = self.add_run(60, 4, 20)
        run.info = ("h264", "2560x1440")
        self.rec.ffmpeg = FFMPEG
        self.assertEqual(self.rec._matching_parts([(run, [3])]), [])
        open(run.path(3), "w").close()
        self.assertEqual(self.rec._parts_between(run.start_of(2) + 1, self.now), [(run, [2])])

    def test_save_without_footage_reports_it(self):
        self.rec.notify = mock.Mock()
        self.rec.save()
        self.assertIn("nichts", self.rec.notify.call_args[0][0])
        self.assertFalse(self.rec.save_lock.locked())


class ProbeTest(IsolatedTest):
    def test_locked_screen_stops_probing(self):
        # früher wurden bei gesperrtem PC alle 2-15 s elf ffmpeg-Prozesse gestartet
        rec = rr.Recorder()
        failed = mock.Mock(returncode=1, stderr="Failed to configure output pad on Parsed_ddagrab_0")
        with mock.patch.object(rr, "run_ffmpeg", return_value=failed) as run:
            with self.assertRaises(rr.CaptureError):
                rec.select_encoder()
        self.assertEqual(run.call_count, 1)

    def test_next_encoder_and_driver_hint(self):
        rec = rr.Recorder()
        old = mock.Mock(returncode=1, stderr="Driver does not support the required nvenc API version")
        good = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(rr, "run_ffmpeg", side_effect=[old, good]):
            rec.select_encoder()
        self.assertEqual((rec.backend, rec.driver_hint), ("amd", None))


class RecordingTest(IsolatedTest):
    """Echte Aufnahme mit ffmpeg (Testbild + künstlicher Ton), 2-s-Segmente."""

    def setUp(self):
        super().setUp()
        self.patch(rr, SEGMENT_SECONDS=2, FPS=30, REPLAY_SECONDS=6,
                   foreground_game=lambda: "Testspiel")
        self.patch(audio, system_sound=lambda: FakeDevice("System"), system_sound_id=lambda: "System",
                   microphone=lambda name: FakeDevice("Mikro"), microphone_id=lambda: "Mikro")
        self.rec = TestRecorder()
        self.states = []
        self.rec.on_state = self.states.append
        self.addCleanup(self.rec.stop)

    def clips(self):
        return [p for p in rr.clip_files()]

    def test_save_recover_pause_and_resume(self):
        rec = self.rec
        rec.start()
        time.sleep(7.5)
        rec.save()
        clip, = self.clips()
        length, frames, _, gap = durations(clip)
        # beginnt am Schlüsselbild davor, ist also bis zu 2 s länger als eingestellt
        self.assertTrue(5.9 <= length <= 8.1, length)
        self.assertAlmostEqual(frames / rr.FPS, length, delta=0.1)
        self.assertLess(gap, 0.03)  # Ton lückenlos über die Nähte
        self.assertEqual(rr.read_clip_meta()[os.path.basename(clip)], {"game": "Testspiel"})
        self.assertEqual(self.states, ["save", "rec"])
        self.assertEqual([n for n in os.listdir(rr.OUTPUT_DIR) if ".tmp." in n], [])

        # Abbruch: neuer Durchgang, Puffer bleibt, Clip aus zwei Abschnitten
        rec.proc.kill()
        rec.proc.wait(5)
        self.assertFalse(rec.healthy())
        rec.recover()
        self.assertTrue(rec.healthy())
        self.assertEqual(len(rec.runs), 2)
        deadline = time.monotonic() + 15
        while not os.path.exists(rec.runs[-1].path(1)) and time.monotonic() < deadline:
            time.sleep(0.05)  # erstes Segment vollständig

        # Pause: ffmpeg aus, Speichern geht trotzdem und endet beim Pausieren
        rec.pause()
        self.assertEqual(rec.state, "pause")
        self.assertIsNotNone(rec.proc.poll())
        time.sleep(1.2)
        rec.save()
        self.assertEqual(len(self.clips()), 2)
        # (das Testbild hat wenig Daten, beim Stoppen fehlt deshalb mehr vom Ende als sonst)
        self.assertGreater(durations(self.clips()[0])[0], 3)
        self.assertEqual(rec.state, "pause")
        rec.resume()
        self.assertEqual((rec.state, rec.healthy()), ("rec", True))

        # Andere Auflösung passt nicht zum alten Puffer
        rec.size = "320x240"
        rec.proc.kill()
        rec.proc.wait(5)
        rec.recover()
        time.sleep(2.5)
        rec.save()
        self.assertEqual(len(self.clips()), 3)
        self.assertIn("320x240", rr.run_ffmpeg([FFMPEG, "-i", self.clips()[0]]).stderr)

    def test_shutdown_finishes_running_save(self):
        # früher ging ein Clip verloren, wenn man während des Speicherns beendet hat
        self.rec.start()
        time.sleep(2.2)
        saving = threading.Thread(target=self.rec.save)
        saving.start()
        while not self.rec.save_lock.locked():
            time.sleep(0.01)
        self.rec.shutdown()
        self.assertEqual(len(self.clips()), 1)
        self.assertFalse(os.path.exists(rr.BUFFER_DIR))
        self.assertIsNotNone(self.rec.proc.poll())

    def test_full_disk_is_explained(self):
        self.rec.start()
        self.rec.notify = mock.Mock()
        real = rr.run_ffmpeg

        def fake(cmd, **kwargs):
            if cmd[-1].endswith(".tmp.mp4"):
                open(cmd[-1], "w").close()
                return mock.Mock(returncode=1, stderr="av_interleaved_write_frame(): No space left on device")
            return real(cmd, **kwargs)
        with mock.patch.object(rr, "run_ffmpeg", fake):
            self.rec.save()
        self.assertIn("kein Platz", self.rec.notify.call_args[0][1])
        self.assertEqual(os.listdir(rr.OUTPUT_DIR), [])

    def test_crash_at_start_raises(self):
        self.rec.size = "kaputt"
        with self.assertRaises(rr.RecorderError):
            self.rec.start()
        self.assertFalse(os.path.exists(rr.BUFFER_DIR))

    def test_unusable_output_folder_raises(self):
        self.write("datei", "")
        self.patch(rr, OUTPUT_DIR=self.path("datei", "unterordner"))
        with self.assertRaises(rr.RecorderError):
            self.rec.start()


class StartTest(IsolatedTest):
    def test_autostart_waits_for_screen(self):
        rec = mock.Mock()
        rec.start.side_effect = [rr.CaptureError("gesperrt"), None]
        with mock.patch.object(rr.time, "sleep"):
            rr.start_recording(rec, patient=True)
            rec.start.side_effect = rr.CaptureError("gesperrt")
            with self.assertRaises(rr.CaptureError):
                rr.start_recording(rec, patient=False)
        self.assertEqual(rec.start.call_count, 3)

    def test_single_instance(self):
        name = f"ReplayRecorder_Test_{os.getpid()}"
        first = rr.winapi.SingleInstance(name)
        second = rr.winapi.SingleInstance(name)
        self.assertEqual((first.acquired, second.acquired), (True, False))
        first.release()
        second.release()
        third = rr.winapi.SingleInstance(name)
        self.assertTrue(third.acquired)
        third.release()


class TrayTest(IsolatedTest):
    """Menü und Aktionen, ohne das Symbol anzuzeigen."""

    def setUp(self):
        super().setUp()
        self.rec = mock.Mock(spec=rr.Recorder, state="rec", paused=False, backend="nvidia")
        self.rec.estimate_bytes.return_value = 4e8
        self.app = rr.TrayApp(self.rec)
        self.app.icon = mock.Mock()
        self.app.indicator = mock.Mock(error=None)
        self.app.indicator.game_on_monitor.return_value = False

    def item(self, *path):
        items = self.app._menu().items
        for text in path:
            found = next(i for i in items if i.text.startswith(text))
            items = found.submenu.items if found.submenu else ()
        return found

    def test_pause_entry(self):
        self.assertEqual(self.item("Aufnahme p").text, "Aufnahme pausieren")
        self.app.toggle_pause()
        self.rec.pause.assert_called_once()
        self.rec.paused = True
        self.assertEqual(self.item("Aufnahme f").text, "Aufnahme fortsetzen")
        self.app.toggle_pause()
        self.rec.resume.assert_called_once()

    def test_volume_and_gate(self):
        self.item("Mikrofon-Lautstärke", "150").__call__(None)
        self.rec.set_volume.assert_called_with("Mikrofon", 1.5)
        self.assertTrue(self.item("Mikrofon-Lautstärke", "150").checked)
        self.item("Mikrofon Noise Gate", "Aus").__call__(None)
        self.rec.set_gate.assert_called_with(None)
        rr.change_setting(MIC_GATE_DB=-42)
        self.assertTrue(self.item("Mikrofon Noise Gate", "Eingemessen (-42").visible)

    def test_length_and_codec(self):
        self.item("Aufnahmelänge", "5 min").__call__(None)
        self.assertEqual(rr.REPLAY_SECONDS, 300)
        self.assertIn("400 MB", self.app.icon.notify.call_args[0][0])
        self.item("Videoformat", "HEVC").__call__(None)
        self.assertEqual(rr.CODEC, "hevc")

    def test_no_notification_over_games(self):
        with mock.patch.object(rr.winapi, "fullscreen_app", return_value=True):
            self.app.notify("a", "b")
        self.app.icon.notify.assert_not_called()
        with mock.patch.object(rr.winapi, "fullscreen_app", return_value=False):
            self.app.notify("a", "b")
        self.app.icon.notify.assert_called_once_with("b", "a")

    def test_states_have_icon_and_title(self):
        for state in ("rec", "save", "wait", "pause"):
            self.rec.state = state
            self.app._show_state(state)
            self.app.indicator.set_state.assert_called_with(state)
        self.assertIn("pausiert", self.app.icon.title)


if __name__ == "__main__":
    unittest.main()
