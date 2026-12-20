import json
import os
import unittest

from helpers import IsolatedTest, rr


class SettingsTest(IsolatedTest):
    def load(self, **values):
        self.write("settings.json", json.dumps(values))
        rr.load_settings()

    def file(self):
        with open(rr.SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)

    def test_missing_file_is_created_with_all_entries(self):
        rr.load_settings()
        data = self.file()
        self.assertEqual(data["hotkey"], "PRINT")
        self.assertTrue(set(rr.CONFIG) <= set(data))
        self.assertIn("ü", data["_erklärung"]["replay_seconds"])  # echte Umlaute

    def test_valid_values(self):
        self.load(replay_seconds=300, hotkey="f9", hotkey_mods=["alt"], mic_gate_db=None,
                  mic_volume=1.5, record_mic="nein", codec="hevc_nvenc")
        self.assertEqual((rr.REPLAY_SECONDS, rr.hotkey_label()), (300, "Alt+F9"))
        self.assertIsNone(rr.MIC_GATE_DB)
        self.assertEqual((rr.MIC_VOLUME, rr.RECORD_MIC, rr.CODEC), (1.5, False, "hevc"))

    def test_unknown_key_falls_back_to_default(self):
        # früher: Tasten-Thread stürzte ab, das Programm lief ohne Speichern-Taste weiter
        self.load(hotkey="QUATSCH", hotkey_mods=["HYPER"], quit_hotkey="")
        self.assertEqual((rr.HOTKEY, rr.HOTKEY_MODS, rr.QUIT_HOTKEY), ("PRINT", [], "F10"))

    def test_record_key(self):
        self.load(record_hotkey="")  # abgeschaltet
        self.assertEqual(rr.record_label(), "")
        for bad in ({"record_hotkey": "QUATSCH"}, {"record_hotkey": "R", "record_hotkey_mods": []}):
            vars(rr).update(rr.DEFAULTS)
            self.load(**bad)
            self.assertEqual(rr.record_label(), "Strg+Umschalt+Druck")

    def test_plain_letter_is_refused(self):
        self.load(hotkey="A")
        self.assertEqual(rr.HOTKEY, "PRINT")
        self.load(hotkey="A", hotkey_mods=["CTRL"])
        self.assertEqual(rr.hotkey_label(), "Strg+A")

    def test_out_of_range_and_wrong_types(self):
        self.load(fps=0, replay_seconds=99999, quality_cq="abc", system_volume=float("nan"),
                  monitor=-3, output_dir=None, mic_gate_db=-500, encoder="geforce", codec="vp9")
        self.assertEqual((rr.FPS, rr.REPLAY_SECONDS, rr.MONITOR), (10, 900, 0))
        self.assertEqual((rr.QUALITY_CQ, rr.SYSTEM_VOLUME, rr.MIC_GATE_DB), (21, 1.0, -90))
        self.assertEqual((rr.ENCODER, rr.CODEC), ("auto", "h264"))
        self.assertNotEqual(rr.OUTPUT_DIR, "None")

    def test_change_keeps_manual_edits(self):
        self.load(fps=30)
        data = self.file()
        data["fps"] = 60  # von Hand geändert, während das Programm läuft
        self.write("settings.json", json.dumps(data))
        rr.change_setting(CODEC="hevc")
        self.assertEqual((self.file()["fps"], self.file()["codec"]), (60, "hevc"))

    def test_broken_file_is_backed_up(self):
        self.write("settings.json", "{kaputt")
        rr.load_settings()
        self.assertTrue(rr.SETTINGS_BROKEN)
        rr.change_setting(FPS=30)
        self.assertEqual(self.file()["fps"], 30)
        with open(rr.SETTINGS_FILE + ".kaputt.bak", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{kaputt")

    def test_failed_write_keeps_old_file(self):
        rr.write_json(rr.SETTINGS_FILE, {"a": 1})
        with self.assertRaises(TypeError):
            rr.write_json(rr.SETTINGS_FILE, {"a": object()})
        self.assertEqual(self.file(), {"a": 1})

    def test_labels(self):
        self.assertEqual([rr.length_label(s) for s in (180, 90)], ["3 min", "1:30 min"])
        self.assertEqual([rr.duration_label(s) for s in (5, 754, 3754)], ["0:05", "12:34", "1:02:34"])
        self.assertEqual([rr.size_label(b) for b in (4.5e8, 1.55e9)], ["450 MB", "1,6 GB"])

    def test_clip_files_and_meta(self):
        for i, name in enumerate(("a.mp4", "b.MP4", "c.tmp.mp4", "d.txt")):
            path = os.path.join(rr.OUTPUT_DIR, name)
            open(path, "w").close()
            os.utime(path, (1000 + i, 1000 + i))
        self.assertEqual([os.path.basename(p) for p in rr.clip_files()], ["b.MP4", "a.mp4"])
        rr.update_clip_meta("a.mp4", game="Spiel")
        rr.update_clip_meta("a.mp4", note="x")
        self.assertEqual(rr.read_clip_meta(), {"a.mp4": {"game": "Spiel", "note": "x"}})


if __name__ == "__main__":
    unittest.main()
