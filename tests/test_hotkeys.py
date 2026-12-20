import time
import unittest
from unittest import mock

import helpers  # noqa: F401  (Suchpfad)
import hotkeys

CTRL, ALT, SHIFT, ESC, F5, A = 0xA2, 0xA4, 0xA0, 0x1B, 0x74, 0x41


class NamesTest(unittest.TestCase):
    def test_every_name_round_trips(self):
        names = [*hotkeys.SPECIAL_KEYS, *(f"F{i}" for i in range(1, 25)),
                 *(f"NUM{i}" for i in range(10)), *"AZ09"]
        self.assertEqual([hotkeys.key_name(hotkeys.vk_code(n)) for n in names], names)

    def test_unknown_names(self):
        for bad in ("", "F25", "F0", "NUM10", "Ä", "ENTER"):
            with self.assertRaises(ValueError, msg=bad):
                hotkeys.vk_code(bad)
        with self.assertRaises(ValueError):
            hotkeys.mod_flags(["HYPER"])

    def test_labels(self):
        self.assertEqual(hotkeys.label(["shift", "CTRL"], "print"), "Strg+Umschalt+Druck")
        self.assertEqual(hotkeys.label([], "NUM5"), "Num 5")

    def test_problem(self):
        def check(mods, key):
            return hotkeys.problem(mods, key, ([], "PRINT"), "F10", check_free=False)
        self.assertIsNone(check([], "PRINT"))
        self.assertIsNone(check(["ALT"], "F5"))
        self.assertIn("tippen", check([], "A"))
        self.assertIn("tippen", check(["SHIFT"], "NUM5"))
        self.assertIn("beendet", check(["ALT", "CTRL"], "F10"))

    def test_taken_combination(self):
        with mock.patch.object(hotkeys, "is_free", return_value=False):
            self.assertIn("belegt", hotkeys.problem(["ALT"], "F5", ([], "PRINT"), "F10"))


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.capture = hotkeys.KeyCapture(
            lambda mods, key: "belegt" if key == "F5" and mods == ["CTRL"] else None)

    def press(self, *keys):
        return [self.capture.feed(vk, True) for vk in keys]

    def test_combination_waits_for_release(self):
        self.assertEqual(self.press(ALT, F5), [True, True])
        self.assertEqual(self.capture.result, (["ALT"], "F5"))
        self.assertFalse(self.capture.finished())
        self.capture.feed(F5, False)
        self.capture.feed(ALT, False)
        self.assertTrue(self.capture.finished())

    def test_taken_then_other_key(self):
        self.press(CTRL, F5)
        self.assertEqual((self.capture.result, self.capture.message), (None, "belegt"))
        self.press(SHIFT, F5)
        self.assertEqual(self.capture.result, (["CTRL", "SHIFT"], "F5"))

    def test_escape_cancels(self):
        self.press(ESC)
        self.assertIs(self.capture.result, False)

    def test_key_held_before_opening_is_not_swallowed(self):
        self.assertFalse(self.capture.feed(A, False))

    def test_images(self):
        sizes = set()
        for keys in ((), (ALT,), (F5,)):
            self.press(*keys)
            sizes.add(self.capture.image(1.25).size)
        self.assertEqual(sizes, {(650, 220)})


class ThreadTest(unittest.TestCase):
    """Echte Anmeldung bei Windows, aber nur mit Tasten, die niemand benutzt (F23/F24)."""

    def start(self, mods, key, quit_key="F24"):
        thread = hotkeys.HotkeyThread(mods, key, quit_key, mock.Mock(), mock.Mock())
        thread.start()
        self.assertTrue(thread.ready.wait(5))
        self.addCleanup(thread.join, 5)
        self.addCleanup(thread.stop)
        return thread

    def test_register_rebind_and_release(self):
        mods = ["CTRL", "ALT", "SHIFT"]
        thread = self.start(mods, "F23")
        self.assertIsNone(thread.error)
        self.assertTrue(thread.quit_available)
        self.assertFalse(hotkeys.is_free(mods, "F23"))
        self.assertTrue(thread.rebind(mods, "F22"))
        self.assertTrue(hotkeys.is_free(mods, "F23"))
        # belegte Taste: die alte muss erhalten bleiben
        self.assertFalse(thread.rebind(["CTRL", "ALT"], "F24"))
        self.assertFalse(hotkeys.is_free(mods, "F22"))
        thread.stop()
        thread.join(5)
        self.assertTrue(hotkeys.is_free(mods, "F22"))

    def test_record_key(self):
        mods = ["CTRL", "ALT", "SHIFT"]
        thread = hotkeys.HotkeyThread(mods, "F23", "F24", mock.Mock(), mock.Mock(),
                                      record=(mods, "F21"), on_record=mock.Mock())
        thread.start()
        self.addCleanup(thread.stop)
        self.assertTrue(thread.ready.wait(5))
        self.assertTrue(thread.record_available)
        for hotkey_id, action in ((thread.ID_SAVE, thread.on_save),
                                  (thread.ID_RECORD, thread.on_record)):
            hotkeys.user32.PostThreadMessageW(thread.tid, hotkeys.winapi.WM_HOTKEY, hotkey_id, 0)
            deadline = time.monotonic() + 5
            while not action.called and time.monotonic() < deadline:
                time.sleep(0.01)
            action.assert_called_once()
        self.assertTrue(thread.rebind(mods, "F20", record=True))
        self.assertTrue(hotkeys.is_free(mods, "F21"))
        self.assertFalse(thread.rebind(mods, "F23", record=True))  # ist die Speichern-Taste
        self.assertFalse(hotkeys.is_free(mods, "F20"))

    def test_taken_record_key_does_not_stop_the_program(self):
        self.start(["CTRL", "SHIFT"], "F21")
        thread = hotkeys.HotkeyThread(["CTRL", "SHIFT"], "F20", "F24", mock.Mock(), mock.Mock(),
                                      record=(["CTRL", "SHIFT"], "F21"), on_record=mock.Mock())
        thread.start()
        self.addCleanup(thread.stop)
        self.assertTrue(thread.ready.wait(5))
        self.assertEqual((thread.error, thread.record_available), (None, False))

    def test_taken_key_is_reported(self):
        first = self.start(["CTRL", "SHIFT"], "F23")
        second = self.start(["CTRL", "SHIFT"], "F23")
        self.assertIsNone(first.error)
        self.assertIn("schon belegt", second.error)

    def test_invalid_key_is_reported(self):
        self.assertIn("Unbekannte", self.start([], "QUATSCH").error)


if __name__ == "__main__":
    unittest.main()
