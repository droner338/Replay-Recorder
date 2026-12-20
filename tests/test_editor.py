import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

import clip_editor
from helpers import FFMPEG, IsolatedTest, ffmpeg, make_clip, rr

NAME = "Replay_2026-12-01_20-15-00.mp4"


class EditorTest(IsolatedTest):
    """Server des Clip-Editors über HTTP, Explorer/Browser/Zwischenablage sind ersetzt."""

    def setUp(self):
        super().setUp()
        self.clip = make_clip(os.path.join(rr.OUTPUT_DIR, NAME), seconds=6)
        rr.update_clip_meta(NAME, game="Testspiel")
        self.patch(clip_editor, reveal_in_explorer=mock.Mock(), set_clipboard=mock.Mock())
        self.patch(os, startfile=mock.Mock())
        self.ed = clip_editor.Editor(rr)
        server = clip_editor.Server(("127.0.0.1", 0), clip_editor.make_handler(self.ed))
        self.ed.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def request(self, path, body=None, token=True, headers=None):
        headers = dict(headers or {})
        if token:
            headers["X-Token"] = self.ed.token
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.ed.port}{path}", data, headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def api(self, path, body=None):
        return json.loads(self.request(path, body)[2])

    def wait(self, job):
        while True:
            state = self.api(f"/api/job?id={job}")
            if state["status"] != "running":
                return state
            time.sleep(0.05)

    def test_clip_list(self):
        data = self.api("/api/clips")
        clip, = data["clips"]
        self.assertEqual((clip["game"], clip["codec"], clip["width"]), ("Testspiel", "h264", 640))
        self.assertAlmostEqual(clip["duration"], 6, delta=0.1)
        self.assertEqual(clip["title"], "Testspiel – 01.12.2026 20:15")
        self.assertEqual(data["stamp"], self.api("/api/pending")["stamp"])
        make_clip(os.path.join(rr.OUTPUT_DIR, "neu.mp4"), seconds=1)
        self.assertNotEqual(data["stamp"], self.api("/api/pending")["stamp"])

    def test_access_is_protected(self):
        for path in ("/api/clips", f"/media/{NAME}", "/api/pending"):
            self.assertEqual(self.request(path, token=False)[0], 403, path)
        self.assertEqual(self.request(f"/api/trash?t={self.ed.token}", {"clip": NAME},
                                      token=False)[0], 403)
        self.assertEqual(self.request("/api/clips", headers={"Host": "boese.example"})[0], 403)
        self.assertEqual(self.request("/api/info?clip=" + urllib.parse.quote("../settings.json"))[0],
                         400)
        self.assertTrue(os.path.exists(self.clip))

    def test_static_files(self):
        for path, (name, ctype) in clip_editor.STATIC.items():
            status, headers, body = self.request(path, token=False)
            self.assertEqual((status, headers["Content-Type"]), (200, ctype))
            self.assertTrue(body, name)

    def test_range_requests(self):
        with open(self.clip, "rb") as f:
            content = f.read()
        size = len(content)
        for spec, expected in (("bytes=0-99", content[:100]), ("bytes=100-", content[100:]),
                               ("bytes=-50", content[-50:])):
            status, headers, body = self.request(f"/media/{NAME}", headers={"Range": spec})
            self.assertEqual((status, body), (206, expected), spec)
        self.assertEqual(self.request(f"/media/{NAME}", headers={"Range": f"bytes={size}-"})[0], 416)

    def test_thumbnail_and_strip(self):
        status, headers, body = self.request(f"/thumb/{NAME}?v=1")
        self.assertEqual((status, body[:2]), (200, b"\xff\xd8"))
        self.assertIn("max-age", headers["Cache-Control"])
        self.assertEqual(self.request(f"/thumb/{NAME}")[1]["Cache-Control"], "no-store")
        with mock.patch.object(self.ed, "_strip_by_reading") as slow:
            body = self.request(f"/strip/{NAME}")[2]
        slow.assert_not_called()
        with open(self.path("strip.jpg"), "wb") as f:
            f.write(body)
        self.assertIn("3840x90", rr.run_ffmpeg([FFMPEG, "-i", self.path("strip.jpg")]).stderr)

    def test_pictures_of_unusual_clips(self):
        make_clip(os.path.join(rr.OUTPUT_DIR, "kurz.mp4"), seconds=0.5)
        # nur ein Schlüsselbild, wie bei selbst geschnittenen Clips
        ffmpeg("-i", self.clip, "-c:v", "libx264", "-preset", "ultrafast", "-g", "999",
               os.path.join(rr.OUTPUT_DIR, "ein_schlüsselbild.mp4"))
        for name in ("kurz.mp4", urllib.parse.quote("ein_schlüsselbild.mp4")):
            for kind in ("thumb", "strip"):
                status, _, body = self.request(f"/{kind}/{name}")
                self.assertEqual((status, body[:2]), (200, b"\xff\xd8"), (kind, name, body[:200]))

    def test_export_exact_and_fast(self):
        self.ed.encoders = {"h264": ("cpu", "h264")}
        for mode, tolerance in (("exact", 0.1), ("fast", 2.1)):
            job = self.api("/api/export", {"clip": NAME, "start": 1.5, "end": 4, "mode": mode})
            state = self.wait(job["job"])
            self.assertEqual(state["status"], "done", state)
            info = self.api("/api/info?clip=" + state["result"])
            self.assertAlmostEqual(info["duration"], 2.5, delta=tolerance)
            self.assertEqual((info["game"], info["edited"]), ("Testspiel", True))
            self.assertEqual(self.request("/thumb/" + state["result"])[0], 200)
        self.assertTrue(self.api("/api/export", {"clip": NAME, "start": 0, "end": 99})["unchanged"])
        self.assertIn("zu kurz", self.api("/api/export", {"clip": NAME, "start": 2, "end": 2})["error"])

    def test_cancel_removes_partial_file(self):
        self.ed.encoders = {"h264": ("cpu", "h264")}
        job = self.api("/api/export", {"clip": NAME, "start": 1, "end": 5, "mode": "exact"})["job"]
        self.api("/api/cancel", {"job": job})
        state = self.wait(job)
        self.assertEqual((state["status"], state["error"]), ("error", "Abgebrochen."))
        self.assertEqual(os.listdir(rr.OUTPUT_DIR), [NAME])

    def test_proxy_is_made_once(self):
        # früher schrieben zwei ffmpeg gleichzeitig in dieselbe Datei
        self.ed.encoders = {"h264": ("cpu", "h264")}
        first = self.api("/api/proxy", {"clip": NAME})
        second = self.api("/api/proxy", {"clip": NAME})
        self.assertTrue(second == first or second == {"ready": True})
        self.assertEqual(self.wait(first["job"])["status"], "done")
        self.assertEqual(self.api("/api/proxy", {"clip": NAME}), {"ready": True})
        self.assertEqual(self.request(f"/media/{NAME}?proxy=1")[0], 200)

    def test_youtube_and_trash(self):
        result = self.api("/api/youtube", {"clip": NAME, "title": "Mein Titel: Teil 1/2?"})
        upload = os.path.join(rr.OUTPUT_DIR, clip_editor.UPLOAD_FOLDER, result["file"])
        self.assertTrue(os.path.samefile(upload, self.clip))
        clip_editor.set_clipboard.assert_called_with("Mein Titel: Teil 1/2?")
        os.startfile.assert_called_with(clip_editor.YOUTUBE_UPLOAD_URL)
        with mock.patch.object(clip_editor, "send_to_recycle_bin", os.remove):
            self.assertEqual(self.api("/api/trash", {"clip": NAME}), {"ok": True})
        self.assertFalse(os.path.exists(upload))  # belegte sonst weiter den ganzen Platz
        self.assertEqual(self.api("/api/clips")["clips"], [])

    def test_cache_is_cleaned(self):
        self.request(f"/thumb/{NAME}")
        self.api("/api/clips")
        thumb, = [n for n in os.listdir(self.ed.cache) if n.startswith("thumb")]
        for name in ("proxy_0123456789abcdef.mp4", "strip_0123456789abcdef.jpg",
                     thumb.replace(".jpg", ".tmp.jpg")):
            open(os.path.join(self.ed.cache, name), "w").close()
        self.ed._info["weg.mp4|1|1"] = {}
        self.ed.clean_cache()
        self.assertEqual(sorted(os.listdir(self.ed.cache)), ["info.json", thumb])
        self.assertEqual(len(self.ed._info), 1)

    def test_browser_profile_cleanup_keeps_settings(self):
        profile = self.path("profil")
        for name in ("component_crx_cache", "Default"):
            os.makedirs(os.path.join(profile, name))
        clip_editor.clean_browser_profile(profile)
        self.assertEqual(os.listdir(profile), ["Default"])

    def test_tray_request_reaches_window(self):
        self.api("/api/open", {"clip": NAME})
        self.assertEqual(self.api("/api/pending")["clip"], NAME)
        self.assertNotIn("clip", self.api("/api/pending"))

    def test_bad_requests(self):
        self.assertEqual(self.request("/api/export", [1])[0], 400)
        self.assertEqual(self.request("/api/gibtsnicht", {})[0], 404)
        self.assertEqual(self.request("/api/info?clip=fehlt.mp4")[0], 404)


class FilenameTest(unittest.TestCase):
    def test_title_to_filename(self):
        name = clip_editor.title_to_filename('A: "B" <C> 1/2? x-y_z. ')
        self.assertFalse(set(name) & set('<>:"/\\|?*-_'))
        self.assertFalse(name.endswith((".", " ")))


if __name__ == "__main__":
    unittest.main()
