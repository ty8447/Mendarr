"""Tests of the queue order and of audio without a language."""
import hashlib, json, os, sqlite3, subprocess, unittest
from unittest import mock

from test_mendarr import Case, langs, make  # noqa: F401 (sets up the environment first)
from server import config, db, labels, media


class QueueOrder(Case):
    def setUp(self):
        super().setUp()
        for n in "ABCDEF":
            make(self.file("movies", f"{n} (2001)", f"{n}.mkv"), ["jpn", "eng"], seconds=1)
        self.scan(dry_run=False)
        self.c = self.client()

    def names(self):
        return "".join(j["label"] for j in self.c.get("/api/queue").json["items"])

    def ids(self, names):
        return [db.value("SELECT id FROM jobs WHERE label=? AND state='queued'", n) for n in names]

    def move(self, names, **where):
        if "after" in where:
            where["after"] = self.ids(where["after"])[0]
        r = self.c.post("/api/queue/move", json=dict(ids=self.ids(names), **where))
        self.assertEqual((r.status_code, r.json["count"]), (200, len(names)))
        return self.names()

    def test_move(self):
        self.assertEqual(self.names(), "ABCDEF")
        self.assertEqual(self.move("DB", to="top"), "BDACEF")  # they keep their own order, whatever order they were sent in
        self.assertEqual(self.move("BE", to="top"), "BEDACF")  # B was already there
        self.assertEqual(self.move("EF", to="bottom"), "BDACEF")
        self.assertEqual(self.move("C", after="B"), "BCDAEF")
        self.assertEqual(self.move("BC", after="A"), "DABCEF")
        self.assertEqual(self.move("ABCDEF", to="top"), "DABCEF")

    def test_worker_follows_the_order(self):
        self.move("F", to="top")
        self.move("A", to="bottom")
        self.drain()
        self.assertEqual("".join(j["label"] for j in db.rows("SELECT label FROM jobs WHERE state='done' ORDER BY finished")), "FBCDEA")

    def test_mixed_priorities(self):
        self.engine.request_fix(db.value("SELECT media_id FROM jobs WHERE label='E'"))  # by hand, so it goes first
        self.assertEqual(self.names(), "EABCDF")
        self.assertEqual(self.move("E", to="bottom"), "ABCDFE")
        self.assertEqual(self.move("C", to="top"), "CABDFE")
        self.engine.request_fix(db.value("SELECT media_id FROM jobs WHERE label='F'"))
        self.assertEqual(self.names(), "CFABDE")
        self.assertEqual(self.move("A", after="C"), "CAFBDE")
        self.assertEqual(self.move("C", after="D"), "AFBDCE")

    def test_bad_requests(self):
        for body in (dict(), dict(ids=[], to="top"), dict(ids=["1"], to="top"), dict(ids=[1], to="left"), dict(ids=[1]), dict(ids=[1], after="2"), dict(ids=[True], to="top")):
            self.assertEqual(self.c.post("/api/queue/move", json=body).status_code, 400, body)
        self.assertEqual(self.c.post("/api/queue/move", json=dict(ids=[9999], to="top")).json["count"], 0)
        self.assertEqual(self.names(), "ABCDEF")
        self.assertEqual(self.client(False).post("/api/queue/move", json=dict(ids=[1], to="top")).status_code, 401)


class Folders(Case):
    def test_remembered_folders_never_let_anything_out(self):
        inside = make(self.file("movies", "A", "a.mkv"), ["und"], seconds=1)
        secret = make(os.path.join(self.dir, "secret", "A", "a.mkv"), ["und"], seconds=1)
        self.assertTrue(config.allowed(inside))
        self.assertFalse(config.allowed(secret))
        folder = os.path.dirname(inside)
        os.rename(folder, folder + ".old")
        os.symlink(os.path.dirname(secret), folder)
        self.assertFalse(config.allowed(inside))  # at once, although the folders themselves were just looked at
        root = config.roots()[0]
        os.rename(root, root + ".old")
        os.symlink(os.path.join(self.dir, "secret"), root)
        self.assertFalse(config.allowed(os.path.join(root, "A", "a.mkv")))

    def test_the_disk_is_not_asked_for_every_file(self):
        for n in range(30):
            make(self.file("movies", f"M{n} (2001)", "m.mkv"), ["und"], seconds=1) if n < 2 else None
        self.scan()
        config._known = {"key": None}
        with mock.patch.object(config, "system_folder", wraps=config.system_folder) as asked:
            for _ in range(50):
                labels._cache = (None, [])
                labels.groups()
        self.assertLessEqual(asked.call_count, 3 * len(config.get("media_dirs")))


class Relabel(Case):
    def content(self, path):
        """A hash of every packet, to prove that only the label changed."""
        return hashlib.sha1(subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0", "-c", "copy", "-f", "framemd5", "-"], capture_output=True, check=True).stdout).hexdigest()

    def test_in_place(self):
        for name in ("a.mkv", "a.mp4", "a.m4v"):
            for given in (["und"], ["und", "und"]):
                with self.subTest(name=name, tracks=len(given)):
                    path = make(self.file("movies", f"A{len(given)}", name), given)
                    before, st, packets = media.probe(path), os.stat(path), self.content(path)
                    unknown = [t["id"] for t in media.audio_of(before["tracks"])]
                    self.assertEqual(media.audio_of(before["tracks"])[0]["lang"], "und")
                    new = media.relabel(path, before, {unknown[-1]: "jpn"})
                    self.assertEqual(new, media.probe(path))
                    self.assertEqual(langs(path), "/".join(["und"] * (len(given) - 1) + ["jpn"]))
                    self.assertEqual(os.stat(path).st_ino, st.st_ino)
                    self.assertEqual(self.content(path), packets)
                    if not name.endswith("mkv"):
                        self.assertEqual(os.stat(path).st_size, st.st_size)

    def test_other_video_called_mkv_gets_a_full_copy(self):
        made = make(self.file("movies", "A", "a.mp4"), ["und"])
        path = self.file("movies", "A", "a.mkv")
        os.rename(made, path)
        self.scan()
        info, data = media.probe(path), open(path, "rb").read()
        self.assertGreater(info["duration"], 0)
        self.assertIsNone(media.relabel(path, info, {media.audio_of(info["tracks"])[0]["id"]: "jpn"}))
        self.assertEqual(open(path, "rb").read(), data)
        self.engine.tag_unknown([db.value("SELECT id FROM media")], ["jpn"])
        self.drain()
        self.assertEqual((langs(path), db.value("SELECT status FROM media")), ("jpn", "single_audio"))
        self.assertEqual(open(path, "rb").read(4).hex(), "1a45dfa3")

    def test_video_without_its_start_is_damaged(self):
        path = self.file("movies", "A", "a.mkv")
        os.makedirs(os.path.dirname(path))
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=5", "-c:a", "ac3", "-f", "ac3", path], check=True)  # all that is recognized
        data = open(path, "rb").read()
        with self.assertRaisesRegex(RuntimeError, "start of the file is missing"):
            media.probe(path)
        self.scan()
        self.assertEqual(db.value("SELECT status FROM media"), "error")
        self.assertEqual(media.check(path, self.file("movies"))[0], "damaged")
        # An older version took it for a file with one track.
        tracks = json.dumps([media.track(0, "audio", "und", False, False)])
        db.run("UPDATE media SET status='single_audio', detail=NULL, tries=0, unlabeled=1, tracks=?", tracks)
        self.scan()
        self.assertEqual(db.value("SELECT status FROM media"), "single_audio")  # unchanged, so it isn't read
        db.init(db._path)
        self.scan()
        self.assertEqual(db.value("SELECT status FROM media"), "error")
        self.assertEqual(open(path, "rb").read(), data)

    def test_undone_when_it_does_not_read_back(self):
        for name in ("a.mkv", "a.mp4"):
            with self.subTest(name=name):
                path = make(self.file("movies", "A", name), ["und"])
                info, data = media.probe(path), open(path, "rb").read()
                wrong = {**info, "tracks": [{**t, "codec": "other"} for t in info["tracks"]]}
                with self.assertRaises(RuntimeError):
                    media.relabel(path, wrong, {media.audio_of(info["tracks"])[0]["id"]: "jpn"})
                self.assertEqual(langs(path), "und")
                if name.endswith("mp4"):
                    self.assertEqual(open(path, "rb").read(), data)

    def test_links_and_odd_files_are_refused(self):
        path = make(self.file("movies", "A", "a.mp4"), ["und"])
        info = media.probe(path)
        link = self.file("movies", "A", "b.mp4")
        os.symlink(path, link)
        self.assertIsNone(media.relabel(link, info, {1: "jpn"}))
        self.assertIsNone(media.relabel(path, info, {7: "jpn"}))
        self.assertEqual(langs(path), "und")
        for junk in (b"", b"\0" * 64, b"\0\0\0\1moov" + b"\xff" * 8, b"\0\0\0\x10moov\0\0\0\2trak", b"\xff\xff\xff\xffmoov"):
            with open(self.file("movies", "junk"), "wb+") as f:
                f.write(junk)
                f.flush()
                self.assertEqual(media._mp4_languages(f), [])

    def test_jobs(self):
        one = make(self.file("movies", "A (2001)", "A.mp4"), ["und"])
        order = make(self.file("movies", "B (2001)", "B.mkv"), ["jpn", "und"])
        seeding = make(self.file("movies", "C (2001)", "C.mkv"), ["und"])
        other = self.file("seed.mkv")
        os.link(seeding, other)
        os.makedirs(os.path.join(self.dir, "x"), exist_ok=True)
        os.replace(other, os.path.join(self.dir, "x", "seed.mkv"))
        self.scan(dry_run=True)
        self.assertEqual(db.value("SELECT SUM(unlabeled) FROM media"), 3)
        inode = {p: os.stat(p).st_ino for p in (one, order, seeding)}
        self.assertEqual(self.engine.tag_unknown([r["id"] for r in db.rows("SELECT id FROM media")], ["eng"]), 3)
        self.drain()
        self.assertEqual([langs(p) for p in (one, order, seeding)], ["eng", "eng/jpn", "eng"])
        self.assertEqual(os.stat(one).st_ino, inode[one])  # only the label changed
        self.assertNotEqual(os.stat(order).st_ino, inode[order])
        self.assertNotEqual(os.stat(seeding).st_ino, inode[seeding])
        self.assertEqual(langs(os.path.join(self.dir, "x", "seed.mkv")), "und")  # the torrent's copy never changes
        self.assertEqual(db.value("SELECT SUM(unlabeled) FROM media"), 0)
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='done'"), 3)


class Unlabeled(Case):
    def level(self, name):
        return next(((g["suggest"], g["level"]) for g in labels.groups() if g["title"] == name), None)

    def test_suggestions(self):
        track = dict(title="", lang="und")
        s = lambda t=None, alone=True, path="/m/A (2001)/A (2001).mkv", original=None, siblings=(), folder=(): labels.suggest(
            {**track, "title": t or ""}, alone, path, original, labels.Counter(dict(siblings)), labels.Counter(dict(folder)))[:2]
        nothing = (None, None)
        self.assertEqual(s(), nothing)
        self.assertEqual(s("French 5.1"), ("fre", "likely"))
        self.assertEqual(s("French to English"), nothing)
        self.assertEqual(s("Finnishing"), nothing)
        self.assertEqual(s(path="/m/The Italian Job (2003)/The.Italian.Job.2003.1080p.mkv"), nothing)  # part of the name, not the language
        self.assertEqual(s(path="/m/The Italian Job (2003)/The.Italian.Job.2003.GERMAN.1080p.mkv"), ("ger", "likely"))
        self.assertEqual(s(original="eng"), ("eng", "likely"))
        self.assertEqual(s(original="jpn"), ("jpn", "guess"))
        self.assertEqual(s(original="jpn", alone=False), nothing)
        self.assertEqual(s(siblings={"eng": 12}), ("eng", "likely"))
        self.assertEqual(s(siblings={"eng": 12}, original="jpn"), ("eng", "guess"))
        self.assertEqual(s(siblings={"eng": 6, "jpn": 6}), nothing)
        self.assertEqual(s(folder={"eng": 40}), ("eng", "guess"))
        self.assertEqual(s(folder={"eng": 4}), nothing)

    def test_page(self):
        for e in range(1, 6):
            make(self.file("tv", "Show (2001)", "Season 1", f"Show S01E0{e}.mkv"), ["eng" if e < 4 else "und"], seconds=1)
        make(self.file("movies", "Dub (2001)", "Dub (2001).mkv"), ["und"])
        make(self.file("movies", "Two (2001)", "Two (2001).mkv"), ["und", "und"])
        make(self.file("movies", "Fine (2001)", "Fine (2001).mkv"), ["eng"])
        self.scan(dry_run=True)
        db.run("UPDATE titles SET original='jpn' WHERE name IN ('Dub', 'Two')")
        c = self.client()
        r = c.get("/api/unlabeled").json
        self.assertEqual(r["counts"], dict(all=4, likely=2, guess=1, none=1))
        self.assertEqual((r["total"], r["files"]), (3, 4))
        self.assertEqual(self.level("Show"), (["eng"], "likely"))
        self.assertEqual(self.level("Dub"), (["jpn"], "guess"))
        self.assertEqual(self.level("Two"), (["", ""], "none"))
        self.assertEqual([g["title"] for g in c.get("/api/unlabeled?filter=guess").json["items"]], ["Dub"])
        self.assertEqual(c.get("/api/unlabeled?filter=x").status_code, 400)
        self.assertEqual(c.post("/api/unlabeled/apply", json={}).json["count"], 2)  # only what is likely
        q = c.get("/api/queue").json
        self.assertEqual([j["languages"] for j in q["items"]], [["eng"], ["eng"]])
        self.assertEqual(len(q["ids"]), 2)
        self.assertEqual(c.get("/api/unlabeled").json["counts"]["all"], 2)  # what is queued is no longer listed
        self.drain()
        self.assertEqual(c.get("/api/unlabeled").json["counts"], dict(all=2, likely=0, guess=1, none=1))
        self.assertEqual({langs(self.file("tv", "Show (2001)", "Season 1", f"Show S01E0{e}.mkv")) for e in range(1, 6)}, {"eng"})

    def test_listen(self):
        make(self.file("movies", "A (2001)", "A.mkv"), ["und", "eng"], seconds=4)
        outside = make(os.path.join(self.dir, "secret", "B.mkv"), ["und"])
        self.scan(dry_run=True)
        c, fid = self.client(), db.value("SELECT id FROM media")
        r = c.get(f"/api/files/{fid}/listen?track=1&part=0.3")
        self.assertEqual((r.status_code, r.mimetype, r.data[:4]), (200, "audio/wav", b"RIFF"))
        self.assertGreater(len(r.data), 40_000)
        for bad in ("track=2", "track=-1", "part=1", "part=-1", "part=nan"):
            self.assertEqual(c.get(f"/api/files/{fid}/listen?{bad}").status_code, 404, bad)
        self.assertEqual(c.get("/api/files/999/listen").status_code, 404)
        self.assertEqual(self.client(False).get(f"/api/files/{fid}/listen").status_code, 401)
        db.run("UPDATE media SET path=?", outside)
        self.assertEqual(c.get(f"/api/files/{fid}/listen").status_code, 403)

    def test_upgrade_from_3_0(self):
        make(self.file("movies", "A (2001)", "A.mkv"), ["und", "eng"])
        self.scan(dry_run=False)
        path = os.path.join(self.dir, "config", "state.db")
        c = sqlite3.connect(path)
        c.execute("DROP INDEX media_unlabeled")
        c.execute("ALTER TABLE media DROP COLUMN unlabeled")
        c.execute("ALTER TABLE jobs DROP COLUMN rank")
        c.commit()
        c.close()
        db.init(path)
        db.init(path)
        self.assertEqual(db.value("SELECT unlabeled FROM media"), 1)
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE rank IS NULL AND state='queued'"), 1)


if __name__ == "__main__":
    unittest.main()
