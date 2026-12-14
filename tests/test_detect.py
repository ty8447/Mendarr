"""Tests of detecting the language of a track by listening. The model itself is tried when it is installed, as in the image."""
import json, os, subprocess, unittest
from unittest import mock

from test_mendarr import Case, make  # sets up the environment first
from server import db, hearing, labels, media


def part(silent=.1, **languages):
    return dict(silent=silent, languages=languages)


class Average(unittest.TestCase):
    def options(self, *parts):
        r = hearing.average(parts)
        return [o["lang"] for o in r["options"]], r["sure"], r["sections"]

    def test_parts_are_averaged(self):
        self.assertEqual(self.options(*[part(fr=.98)] * 9, part(en=.9)), (["fre", "eng"], True, 10))
        self.assertEqual(self.options(*[part(no=.55, sv=.35)] * 5), (["nor", "swe"], False, 5))
        self.assertEqual(self.options(*[part(en=.97)] * 5, *[part(ja=.98)] * 5), (["jpn", "eng"], False, 10))
        self.assertEqual(self.options(part(nn=.4, no=.5), part(no=.9), part(no=.9)), (["nor"], True, 3))

    def test_music_and_silence_do_not_count(self):
        self.assertEqual(self.options(*[part(.9, en=.9)] * 8, part(de=.97), part(de=.97)), (["ger"], False, 2))
        self.assertEqual(self.options(*[part(.9, en=.9)] * 10), ([], False, 0))
        self.assertEqual(self.options(), ([], False, 0))
        self.assertEqual(self.options(*[part(xx=.99)] * 5), ([], False, 5))  # nothing to choose for it

    def test_parts_are_spread_over_the_file(self):
        for length in (None, 0, 5, 60, 61, 90, 600, 7200):
            first, second = hearing.places(length), hearing.places(length, True)
            self.assertTrue(first)
            self.assertFalse({*first} & {*second})
            self.assertTrue(all(0 <= p and (p == 0 or p + 30 <= length) for p in first + second), length)
        movie = hearing.places(7200)
        self.assertEqual(len(movie), 10)
        self.assertTrue(movie[0] > 400 and movie[-1] > 5500)

    def test_several_files(self):
        one = lambda lang, share=.95, sure=True: dict(options=[dict(lang=lang, share=share)], sure=sure, sections=10, of=10)
        self.assertEqual(hearing.combine([one("ger"), one("ger")]), dict(options=[dict(lang="ger", share=.95)], sure=True, sections=20, of=20, differ=False))
        r = hearing.combine([one("ger"), one("ger"), one("eng")])
        self.assertEqual(([o["lang"] for o in r["options"]], r["sure"], r["differ"]), (["ger", "eng"], False, True))
        self.assertIsNone(hearing.combine([dict(options=[], sure=False, sections=0, of=10)]))


class Detect(Case):
    def setUp(self):
        super().setUp()
        self.show = [make(self.file("tv", "Haus", "Season 01", f"Haus S01E0{n}.mkv"), ["und"], seconds=1) for n in range(1, 6)]
        self.movie = make(self.file("movies", "Two (2001)", "Two.mkv"), ["und", "und"], seconds=1)
        self.named = make(self.file("movies", "Nom (2001)", "Nom.2001.FRENCH.mkv"), ["und"], seconds=1)
        self.scan()
        self.c = self.client()
        for target, value in (("available", lambda: True), ("judge", lambda sound: [part(de=.97)] * 3), ("clip", lambda *a: b"x")):
            p = mock.patch.object(hearing, target, value)
            p.start()
            self.addCleanup(p.stop)

    def rows(self):
        return {g["title"]: g for g in self.c.get("/api/unlabeled").json["items"]}

    def detect(self, *titles):
        rows = self.rows()
        r = self.c.post("/api/unlabeled/detect", json=dict(groups=[rows[t]["id"] for t in titles]) if titles else {})
        self.assertEqual(r.status_code, 200, r.json)
        while self.engine.to_hear:
            self.engine._listener()
        return r.json["count"]

    def test_all(self):
        self.assertEqual(self.c.get("/api/unlabeled").json["detect"]["left"], 2)
        self.assertEqual(self.detect(), 4)  # three episodes and the movie; the file name already says what Nom is
        rows = self.rows()
        self.assertEqual((rows["Haus"]["level"], rows["Haus"]["suggest"], rows["Haus"]["listened"]), ("likely", ["ger"], 3))
        self.assertEqual((rows["Two"]["level"], rows["Two"]["suggest"]), ("likely", ["ger", "ger"]))
        self.assertEqual(rows["Nom"]["listened"], 0)
        self.assertEqual(self.detect(), 0)
        self.assertEqual(self.c.get("/api/unlabeled").json["detect"]["left"], 0)
        self.assertEqual(self.c.post("/api/unlabeled/apply", json={}).json["count"], 7)

    def test_never_sure_against_the_file_name(self):
        self.detect("Nom")
        row = self.rows()["Nom"]
        self.assertEqual((row["level"], row["suggest"]), ("guess", ["ger"]))
        self.assertIn("file name", row["why"])

    def test_several_options_are_listed_in_order(self):
        with mock.patch.object(hearing, "judge", lambda sound: [part(no=.55, sv=.4)] * 3):
            self.detect("Haus")
        row = self.rows()["Haus"]
        self.assertEqual((row["level"], [o["lang"] for o in row["heard"][0]["options"]]), ("guess", ["nor", "swe"]))

    def test_forgotten_when_the_file_changes(self):
        self.detect("Two")
        self.assertEqual(db.value("SELECT COUNT(*) FROM heard"), 2)
        make(self.movie, ["und", "und", "eng"], seconds=1)
        self.engine.look(self.movie)
        self.assertEqual(db.value("SELECT COUNT(*) FROM heard"), 0)

    def test_only_inside_the_root_folders(self):
        self.detect("Two")
        outside = make(os.path.join(self.dir, "private.mkv"), ["und"], seconds=1)
        i = db.value("SELECT id FROM media WHERE path=?", self.show[0])
        os.remove(self.show[0])
        os.symlink(outside, self.show[0])
        with mock.patch.object(hearing, "listen", side_effect=AssertionError("listened outside the root folders")):
            self.engine.run_detect(i)
        self.assertEqual(self.c.put("/api/settings", json={"changes": {"media_dirs": [self.file("tv")]}}).status_code, 200)
        self.assertEqual(db.value("SELECT COUNT(*) FROM heard"), 0)  # goes with the file

    def test_failure_and_stop(self):
        with mock.patch.object(hearing, "judge", side_effect=RuntimeError("broken")), self.assertLogs("mendarr", "WARNING"):
            self.detect("Two")
        d = self.c.get("/api/unlabeled").json["detect"]
        self.assertEqual((d["error"], d["file"], d["waiting"]), ("broken", None, []))
        self.c.post("/api/unlabeled/detect", json={})
        self.assertEqual(self.c.post("/api/unlabeled/detect/stop", json={}).status_code, 200)
        self.assertEqual(self.engine.to_hear, [])
        self.assertIsNone(hearing.listen(self.movie, 0, 600, lambda: True))

    def test_requests(self):
        for groups in ("x", [5], ["x"] * 5001):
            self.assertEqual(self.c.post("/api/unlabeled/detect", json=dict(groups=groups)).status_code, 400)
        self.assertEqual(self.c.post("/api/unlabeled/detect", json=dict(groups=["../../etc"])).json["count"], 0)
        self.assertEqual(self.client(signed_in=False).post("/api/unlabeled/detect", json={}).status_code, 401)
        with mock.patch.object(hearing, "available", lambda: False):
            self.assertEqual(self.c.post("/api/unlabeled/detect", json={}).status_code, 409)


@unittest.skipUnless(hearing.available(), "the model is only in the container image")
class Model(Case):
    def test_it_runs(self):
        p = make(self.file("a.mkv"), ["und"], seconds=2)
        sound = hearing.clip(p, 0, 0)
        self.assertEqual(len(sound), hearing.BYTES)
        parts = hearing.judge(bytes(hearing.BYTES) + sound)
        self.assertEqual(len(parts), 2)
        self.assertGreater(parts[0]["silent"], hearing.SILENT)  # silence
        self.assertLessEqual(sum(parts[0]["languages"].values()), 1.01)
        self.assertEqual(hearing.listen(p, 0, 2)["options"], [])  # a beep is no language


if __name__ == "__main__":
    unittest.main()
