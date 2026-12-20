import time
import unittest
from unittest import mock

import numpy as np
from helpers import FakeDevice, audio


def wait_for(condition, timeout=5):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("Zeitüberschreitung")
        time.sleep(0.01)


class GateTest(unittest.TestCase):
    def block(self, level):
        return np.full((480, 1), level, np.float32)

    def test_quiet_is_muted_and_speech_passes(self):
        gate = audio.NoiseGate(-40)
        self.assertEqual(gate.process(self.block(0.001)).max(), 0)
        gate.process(self.block(0.1))
        np.testing.assert_allclose(gate.process(self.block(0.1)), 0.1, rtol=1e-5)

    def test_closes_softly_after_hold(self):
        gate = audio.NoiseGate(-40)
        gate.process(self.block(0.1))
        out = [gate.process(self.block(0.001)).max() for _ in range(60)]
        self.assertGreater(out[10], 0)   # noch offen (250 ms Nachlauf)
        self.assertEqual(out[-1], 0)     # nach 600 ms zu

    def test_off(self):
        np.testing.assert_array_equal(audio.NoiseGate(None).process(self.block(0.001)),
                                      self.block(0.001))

    def test_suggestion_lies_between_breath_and_speech(self):
        threshold, gap = audio.suggest_gate([-50] * 100, [-20] * 100)
        self.assertEqual((threshold, gap), (-46, 30))
        self.assertEqual(audio.suggest_gate([-40] * 100, [-36] * 100)[0], -38)


class TakeTest(unittest.TestCase):
    def source(self):
        return audio.AudioSource("Test", None, 2, 1.0)

    def test_order_padding_and_rest(self):
        src = self.source()
        src.buffering = False
        src.q.put(np.full((100, 2), 1, np.float32))
        src.q.put(np.full((100, 2), 2, np.float32))
        self.assertEqual(src.take(150)[:, 0].tolist(), [1] * 100 + [2] * 50)
        self.assertEqual(src.take(100)[:, 0].tolist(), [2] * 50 + [0] * 50)

    def test_surplus_is_dropped(self):
        src = self.source()
        src.q.put(np.zeros((audio.RATE, 2), np.float32))
        self.assertEqual((len(src.take(480)), len(src.pending)), (480, audio.CUSHION))

    def test_waits_for_cushion_once_instead_of_many_tiny_gaps(self):
        src = self.source()
        block = np.ones((480, 2), np.float32)
        out = []
        for _ in range(20):
            src.q.put(block)
            out.append(src.take(490).sum() / 2)  # etwas schneller, als geliefert wird
        self.assertEqual(out[:3], [0, 0, 0])
        self.assertEqual(out[3:], [490] * 17)


class FeederTest(unittest.TestCase):
    def setUp(self):
        for name, value in (("RETRY_S", 0.05), ("DEFAULT_CHECK_S", 0.1)):
            patcher = mock.patch.object(audio, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.data = bytearray()
        self.pipe = mock.Mock()
        self.pipe.write = lambda chunk: self.data.extend(chunk) or len(chunk)

    def start(self, *sources):
        feeder = audio.AudioFeeder(self.pipe, sources)
        self.addCleanup(feeder.stop)
        feeder.start()
        return feeder

    def samples(self):
        return np.frombuffer(bytes(self.data[:len(self.data) // 4 * 4]), np.int16).reshape(-1, 2)

    def test_mix_in_real_time(self):
        self.start(audio.AudioSource("A", lambda: FakeDevice(level=0.25), 2, 1.0),
                   audio.AudioSource("B", lambda: FakeDevice(level=0.5), 1, 0.5))
        began = time.perf_counter()
        time.sleep(1.0)
        samples, elapsed = self.samples(), time.perf_counter() - began
        self.assertAlmostEqual(len(samples) / audio.RATE, elapsed, delta=0.1)
        tail = samples[len(samples) // 2:]  # eingeschwungen: beide Quellen, lückenlos
        np.testing.assert_allclose(tail / 32767, 0.5, atol=0.01)

    def test_silent_device_delivers_zeros(self):
        device = FakeDevice()
        device.silent = True
        src = audio.AudioSource("Still", lambda: device, 2, 1.0)
        self.start(src)
        time.sleep(0.4)
        self.assertGreater(len(self.samples()), 0.3 * audio.RATE)
        self.assertEqual(self.samples().max(), 0)

    def test_lost_device_is_reconnected(self):
        broken, good = FakeDevice("alt"), FakeDevice("neu")
        current = [broken]
        src = audio.AudioSource("Mikrofon", lambda: current[0], 1, 1.0)
        src.on_lost = mock.Mock()
        self.start(src)
        wait_for(lambda: broken.opened)
        broken.broken = True
        wait_for(lambda: src.on_lost.called)
        src.on_lost.assert_called_once_with("Mikrofon")
        current[0] = good
        wait_for(lambda: good.opened and src.failures == 0)

    def test_missing_device_does_not_stop_the_other(self):
        def missing():
            raise IndexError("kein Gerät")
        self.start(audio.AudioSource("Mikrofon", missing, 1, 1.0),
                   audio.AudioSource("System", lambda: FakeDevice(level=0.5), 2, 1.0))
        time.sleep(0.6)
        self.assertAlmostEqual(self.samples()[-1][0] / 32767, 0.5, places=2)

    def test_follows_default_device(self):
        first, second = FakeDevice("Lautsprecher"), FakeDevice("Headset")
        current = [first]
        self.start(audio.AudioSource("System", lambda: current[0], 2, 1.0,
                                     default_id=lambda: current[0].id))
        wait_for(lambda: first.opened)
        current[0] = second
        wait_for(lambda: second.opened)
        self.assertEqual(first.closed, 1)

    def test_closed_pipe_ends_writer(self):
        self.pipe.write = mock.Mock(side_effect=ValueError("zu"))
        feeder = audio.AudioFeeder(self.pipe, [])
        feeder.writer()  # kehrt zurück, statt endlos zu laufen


if __name__ == "__main__":
    unittest.main()
