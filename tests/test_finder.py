"""Finding releases with the primary language, against the stand-in Sonarr and Radarr of test_issues."""
import os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_issues  # noqa: E402
from test_issues import World, serve  # noqa: E402
from test_mendarr import Case, make  # noqa: E402
from server import config, connections, db, finder, services  # noqa: E402

ENG, JPN = [{"id": 1, "name": "English"}], [{"id": 8, "name": "Japanese"}]


def release(title, eps=(), languages=ENG, **more):
    return {**test_issues.release(title, eps, **more), "languages": languages}


class Speaks(unittest.TestCase):
    def check(self, title, languages, expected, lang="eng", original="jpn"):
        self.assertEqual(finder.speaks({"title": title, "languages": [{"name": n} for n in languages]}, lang, original), expected, title)

    def test_what_a_release_says(self):
        self.check("Film.1999.1080p", ["English"], True)
        self.check("Film.1999.1080p", ["Japanese"], False)
        self.check("Film.1999.1080p", ["Unknown"], False)
        self.check("Film.1999.MULTi.1080p", ["Japanese", "English"], True)
        self.check("Film.1999.MULTi.1080p", ["Japanese"], False)  # could be any two languages
        self.check("Film.1999.JAPANESE.ENG.SUBS.1080p", ["Japanese", "English"], False)
        self.check("Film.1999.English.Subbed", ["English"], False)
        self.check("Film.1999.English.Dub.Eng.Subs", ["English"], True)
        self.check("[Group] Film [Dual Audio]", ["Japanese"], True)
        self.check("[Group] Film [Dual Audio]", ["English"], False, lang="spa")
        self.check("Film.1999", ["Original"], True, original="eng")
        self.check("Film.1999.Eng.Subs", ["English"], True, original="eng")
        self.check("Film.1999", ["Spanish (Latino)"], True, lang="spa")
        self.check("Film.1999", [], False)

    def test_odd_answers(self):
        for r in ({}, {"languages": None}, {"languages": ["x", 3]}, {"title": 5, "language": {"name": None}}):
            self.assertFalse(finder.speaks(r, "eng", None))


class Finding(Case):
    def setUp(self):
        super().setUp()
        self.w = World()
        server = serve(self.w)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for kind in ("sonarr", "radarr"):
            services.save(dict(type=kind, name=kind.title(), url=f"http://127.0.0.1:{server.server_port}", api_key="k"))
        self.f = self.engine.finder
        self.w.movie_path, self.w.show_path = self.file("movies", "Film (1999)"), self.file("tv", "Serial")
        self.movie = make(self.file("movies", "Film (1999)", "Film.mkv"), ["jpn"])
        self.w.movie_files[0]["path"] = self.movie
        for n, f in enumerate(self.w.files, 1):
            f["path"] = self.file("tv", "Serial", "Season 01", f"Show S01E0{n}.mkv")
        self.said = []
        patch = mock.patch.object(connections, "notify", side_effect=lambda *a: self.said.append(a))
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.assertLessEqual(self.w.methods, {"GET", "POST"})  # nothing may ever be deleted
        super().tearDown()

    def episodes(self, *languages):
        for n, langs in enumerate(languages, 1):
            make(self.w.files[n - 1]["path"], langs)

    def read(self, **settings):
        self.scan(min_file_age_minutes=0, **settings)

    def title(self, name):
        return db.value("SELECT id FROM titles WHERE name=?", name)

    def find(self, name="Film", season=finder.NO_SEASON):
        n = self.f.add([(self.title(name), season)])
        self.step()
        return n

    def step(self):
        self.f.searched_at = self.f.follow_due = 0
        self.f.step()

    def hunt(self, status, text="", label="Film (1999)"):
        row = db.one("SELECT * FROM hunts WHERE label=?", label)
        self.assertEqual(row and row["status"], status, row and row["detail"])
        self.assertIn(text, row["detail"] or "")
        return row

    def arrives(self, langs, name="Film new.mkv"):
        path = make(self.file("movies", "Film (1999)", name), langs)
        self.w.movie_files[:] = [{**self.w.movie_files[0], "id": 901, "path": path}]
        self.w.queue = []
        self.f.file_arrived()
        self.f.step()

    def test_movie_is_replaced_and_the_new_file_checked(self):
        self.read()
        self.w.releases["movie"] = [release("Film.JAPANESE", languages=JPN), release("Film.1080p-OLD"), release("Film.720p", q="720"), release("Film.1080p-BLOCKED", rejections=["Release is blocklisted"]),
                                    release("Film.1080p-ENG"), release("Film.1080p-SPARE")]
        self.assertEqual(self.find(), 1)
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG"])
        self.hunt("searching", "Film.1080p-ENG")
        self.w.queue = [dict(id=1, downloadId="d", title="Film.1080p-ENG", size=100, sizeleft=25, trackedDownloadState="downloading")]
        self.step()
        self.hunt("searching", "Downloading")
        self.assertEqual(self.f.progress[1][0], 0.75)
        self.arrives(["eng", "jpn"])
        self.hunt("done", "Replaced with a file that has English audio")
        self.assertEqual(self.said, [("language", "Film (1999): Replaced with a file that has English audio")])
        self.assertTrue(os.path.exists(self.movie))  # removing the old one is up to Radarr
        self.assertEqual((len(self.w.grabs), self.f.progress), (1, {}))

    def test_release_that_lied_is_noticed_and_not_repeated(self):
        self.read()
        self.w.releases["movie"] = [release("Film.1080p-ENG"), release("Film.1080p-OTHER")]
        self.find()
        self.arrives(["jpn"])
        self.hunt("problem", "it only has Japanese")
        self.assertEqual(config.save({"find_language": True, "dry_run": False}), {})
        db.run("UPDATE hunts SET finished=1")
        self.f.auto_due = 0
        self.step()
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG"])

    def test_file_outside_the_root_folders_is_never_opened(self):
        self.read()
        self.w.releases["movie"] = [release("Film.1080p-ENG")]
        self.find()
        outside = make(os.path.join(self.dir, "secret", "Film.mkv"), ["eng"])
        self.w.movie_files[:] = [{**self.w.movie_files[0], "id": 901, "path": outside}]
        with mock.patch.object(finder.media, "probe") as probe:
            self.step()
        probe.assert_not_called()
        self.hunt("problem", "outside the root folders")

    def test_nothing_found(self):
        self.read()
        self.w.releases["movie"] = [release("Film.JAPANESE", languages=JPN), release("Film.B", languages=JPN), release("Film.720p", q="720")]
        self.find()
        self.hunt("not_found", "2x not in English, 1x lower quality")
        self.assertEqual((self.w.grabs, self.said), ([], []))

    def test_season(self):
        self.episodes(["jpn"], ["jpn"], ["eng"], ["jpn"], ["jpn"])
        self.read()
        self.w.releases["season"] = [release("Show.S01-PACK", [101, 102, 103, 104, 105], full=True), release("Show.S01E01-ENG", [101]), release("Show.S01E02-JPN", [102], JPN),
                                     release("Show.S01E04-ENG", [104]), release("Show.S01E05-ENG", [105])]
        self.find("Serial", 1)
        self.assertEqual(self.w.grabs, ["Show.S01E01-ENG", "Show.S01E04-ENG", "Show.S01E05-ENG"])  # the pack would also replace episode 3
        for n in (1, 4, 5):
            self.w.files.append({**self.w.files[n - 1], "id": 1500 + n, "path": make(self.file("tv", "Serial", "Season 01", f"Show S01E0{n} new.mkv"), ["eng"] if n < 5 else ["jpn"])})
        self.w.imported(101, 104)
        self.step()
        self.hunt("searching", label="Serial season 1")
        self.w.imported(105)
        self.step()
        self.hunt("problem", "2 of 4 episodes have English audio now; 1 new files turned out not to have it, and no release was found for 1", "Serial season 1")

    def test_download_that_never_arrives(self):
        self.read()
        self.w.releases["movie"] = [release("Film.1080p-ENG")]
        self.find()
        self.step()
        self.hunt("searching")
        with mock.patch.object(finder, "QUIET", -1):
            self.step()
        self.hunt("problem", "didn't arrive")

    def test_what_counts_as_missing(self):
        make(self.file("movies", "Unlabeled (2000)", "a.mkv"), ["und"])
        make(self.file("movies", "Silent (1920)", "a.mkv"), ["zxx"])
        make(self.file("movies", "English (2001)", "a.mkv"), ["jpn", "eng"])
        make(self.file("movies", "Ignored (2002)", "a.mkv"), ["jpn"])
        talk = make(self.file("movies", "Commentary (2003)", "a.mkv"), ["jpn", "eng"])
        bonus = make(self.file("movies", "Bonus (2004)", "a.mkv"), ["eng"])
        self.read()
        db.run("UPDATE media SET tracks=replace(tracks, '\"commentary\": false', '\"commentary\": true') WHERE path=?", bonus)
        db.run("UPDATE titles SET monitored=0 WHERE name='Ignored'")
        tracks = db.value("SELECT tracks FROM media WHERE path=?", talk)
        first, second = tracks.rsplit('"commentary": false', 1)
        db.run("UPDATE media SET tracks=? WHERE path=?", first + '"commentary": true' + second, talk)
        found = {u["title"]["name"]: (len(u["files"]), u["unsure"]) for u in finder.missing().values()}
        self.assertEqual(found, {"Film": (1, 0), "Commentary": (1, 0), "Unlabeled": (0, 1)})
        self.assertEqual(self.find("Unlabeled"), 0)  # may be English already
        self.read(untagged_language="eng")
        self.assertNotIn("Unlabeled", {u["title"]["name"] for u in finder.missing().values()})
        self.read(preferred_languages=["original", "eng"])  # made in an unknown language, so nothing is known to be missing
        self.assertEqual(finder.missing(), {})
        db.run("UPDATE titles SET original='jpn' WHERE name='Film'")
        self.assertEqual(finder.missing(self.title("Film")), {})
        db.run("UPDATE titles SET original='kor' WHERE name='Film'")
        self.assertEqual([u["lang"] for u in finder.missing(self.title("Film")).values()], ["kor"])

    def test_by_itself_only_when_asked_and_within_the_limit(self):
        self.episodes(["jpn"])
        self.read()
        self.f.auto_due = 0
        self.step()
        self.assertEqual(self.w.searches, [])
        self.assertEqual(config.save({"find_language": True, "language_searches_per_day": 1}), {})
        self.f.auto_due = 0
        self.step()  # dry run is on
        self.assertEqual(self.w.searches, [])
        self.assertEqual(config.save({"dry_run": False}), {})
        self.f.auto_due = 0
        for _ in range(3):
            self.step()
        self.assertEqual(len(self.w.searches), 1)
        self.assertEqual(sorted(r["status"] for r in db.rows("SELECT status FROM hunts")), ["not_found", "queued"])
        self.assertEqual(config.save({"language_searches_per_day": 50}), {})
        self.step()
        self.assertEqual(len(self.w.searches), 2)
        self.f.auto_due = 0
        self.step()
        self.assertEqual(len(self.w.searches), 2)  # not again so soon
        db.run("UPDATE hunts SET finished=?", time.time() - 31 * 86400)
        self.f.auto_due = 0
        self.step()
        self.assertEqual(len(self.w.searches), 3)

    def test_waits_while_enough_is_downloading(self):
        self.episodes(["jpn"])
        self.read(language_at_once=1)
        self.w.releases["movie"], self.w.releases[101] = [release("Film.1080p-ENG")], [release("Show.S01E01-ENG", [101])]
        self.f.add([(self.title("Film"), -1), (self.title("Serial"), 1)])
        self.step()
        self.step()
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG"])
        self.arrives(["eng"])
        self.step()
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG", "Show.S01E01-ENG"])

    def test_stop(self):
        self.read(language_searches_per_day=1)
        config.set_internal("language_searches", [time.time()])
        self.find()
        self.hunt("queued")
        c = self.client()
        self.assertEqual(c.post("/api/language/stop", json={}).json, {"count": 1})
        self.hunt("stopped")
        config.set_internal("language_searches", [])
        self.assertEqual(config.save({"find_language": True, "dry_run": False}), {})
        self.f.auto_due = 0
        self.step()
        self.assertEqual(self.w.searches, [])  # what a person stopped stays stopped
        self.w.releases["movie"] = [release("Film.1080p-ENG")]
        self.find()
        self.assertEqual(c.post("/api/language/stop", json={"items": [[self.title("Film"), None]]}).json, {"count": 1})
        self.step()
        self.hunt("stopped", "carries on")

    def test_radarr_is_down_or_does_not_know_the_file(self):
        self.read()
        self.w.down = True
        self.find()
        self.hunt("queued", "Will try again")
        self.step()
        self.w.down = False
        self.f.library.clear()
        db.run("UPDATE hunts SET job=json_remove(job, '$.next_try')")
        self.w.movie_files[0]["path"] = self.file("movies", "Film (1999)", "another.mkv")
        self.step()
        self.hunt("problem", "don't manage this file")

    def test_one_app_that_is_down_does_not_hold_up_the_other(self):
        self.episodes(["jpn"])
        self.read()
        db.run("UPDATE services SET url='http://127.0.0.1:9' WHERE type='sonarr'")
        self.w.releases["movie"] = [release("Film.1080p-ENG")]
        self.f.add([(self.title("Serial"), 1), (self.title("Film"), -1)])
        self.step()
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG"])
        self.hunt("queued", "Will try again", "Serial season 1")
        db.run("DELETE FROM services WHERE type='radarr'")
        self.step()
        self.hunt("problem", "no longer connected")

    def test_what_needs_no_search_does_not_hold_up_the_rest(self):
        for n in range(3):
            make(self.file("movies", f"Loose {n} (2005)", "a.mkv"), ["jpn"])
        self.read()
        self.w.releases["movie"] = [release("Film.1080p-ENG")]
        self.f.add([(self.title(f"Loose {n}"), -1) for n in range(3)] + [(self.title("Film"), -1)])
        self.step()
        self.assertEqual(self.w.grabs, ["Film.1080p-ENG"])

    def test_interrupted_search_starts_over_but_not_forever(self):
        self.read()
        self.f.add([(self.title("Film"), -1)])
        with mock.patch.object(self.f, "search", side_effect=KeyError("boom")):
            for _ in range(8):
                self.step()
        self.hunt("problem", "interrupted")

    def test_web(self):
        self.episodes(["jpn"], ["jpn"])
        self.read()
        c = self.client()
        r = c.get("/api/language").json
        self.assertEqual([(i["name"], i["season"], i["files"], i["has"], i["lang"]) for i in r["items"]], [("Film", None, 1, ["jpn"], "eng"), ("Serial", 1, 2, ["jpn"], "eng")])
        self.assertEqual((r["counts"][""], r["left"], r["connected"]), (2, 50, ["radarr", "sonarr"]))
        self.assertEqual(c.get(f"/api/titles/{self.title('Film')}").json["lacks_language"], "eng")
        for bad in ({}, {"items": []}, {"items": [1]}, {"items": [["1", None]]}, {"items": [[1, "x"]]}, {"items": [[True, None]]}):
            self.assertEqual(c.post("/api/language/find", json=bad).status_code, 400, bad)
        self.assertEqual(self.client(signed_in=False).get("/api/language").status_code, 401)
        self.assertEqual(c.post("/api/language/find", json={"items": r["keys"] + [[999, None]]}).json, {"count": 2})
        self.assertEqual(c.get("/api/language?filter=working").json["total"], 2)
        self.assertEqual(c.get(f"/api/language?title={self.title('Serial')}").json["total"], 1)
        db.run("DELETE FROM services")
        self.assertEqual(c.post("/api/language/find", json={"items": r["keys"]}).status_code, 409)
