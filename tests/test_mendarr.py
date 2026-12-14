"""End-to-end tests on small generated media files. Needs ffmpeg and mkvmerge: run them inside the container with
docker run --rm -v "$PWD/tests:/app/tests" --entrypoint python3 mendarr -m unittest discover -s /app/tests -v
"""
import io, json, os, shutil, sqlite3, subprocess, sys, tempfile, threading, time, unittest, zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for var in ("MEDIA_DIRS", "PREFERRED_LANGUAGES", "DRY_RUN", "SKIP_HARDLINKED", "PLEX_URL", "PLEX_TOKEN", "NOTIFY_URL",
            "FOLDER_LANGUAGES", "SAME_LANGUAGE", "COMMENTARY_LAST", "UNTAGGED_LANGUAGE", "PLEX_PATH_MAP", "ARR_PATH_MAP", "INTERVAL_MINUTES", "WEBHOOK_REQUIRE_KEY"):
    os.environ.pop(var, None)
os.environ["MIN_FILE_AGE_MINUTES"] = "0"

from server import auth, backup, config, connections, db, media, services  # noqa: E402
import server.engine as engine_module  # noqa: E402
from server.engine import Engine  # noqa: E402
import server.web as web  # noqa: E402

PASSWORD = "correct horse battery"


def make(path, langs, codec="aac", video="mpeg4", chapters=False, seconds=2, default=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={seconds}:s=320x180:r=10"]
    for i in range(len(langs)):
        cmd += ["-f", "lavfi", "-i", f"sine=f={300 + 200 * i}:d={seconds}"]
    if chapters:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=One\n"
                    "[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=Two\n")
        cmd += ["-i", f.name, "-map_metadata", str(len(langs) + 1)]
    cmd += ["-map", "0:v"]
    for i, lang in enumerate(langs):
        cmd += ["-map", f"{i + 1}:a", f"-metadata:s:a:{i}", f"language={lang}", f"-disposition:a:{i}", "default" if i == default else "0"]
    subprocess.run(cmd + ["-c:v", video, "-c:a", codec, "-f", "matroska" if path.endswith("mkv") else "mp4", path], check=True)
    return path


def langs(path):
    return media.langs_of(media.probe(path)["tracks"])


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = os.path.join(self.dir, "media")
        os.makedirs(self.root)
        patch = mock.patch.dict(os.environ, MEDIA_DIRS=self.root)
        patch.start()
        self.addCleanup(patch.stop)
        db.init(os.path.join(self.dir, "config", "state.db"))
        self.engine = web.engine = engine_module.engine = Engine()
        auth.throttle = auth.Throttle()

    def file(self, *parts):
        return os.path.join(self.root, *parts)

    def scan(self, **settings):
        self.assertEqual(config.save(settings), {})
        self.engine.run_scan()

    def drain(self):
        while self.engine.work_one():
            pass

    def status(self, path):
        return db.value("SELECT status FROM media WHERE path=?", path)

    def client(self, signed_in=True):
        c = web.app.test_client()
        c.environ_base["HTTP_X_REQUESTED_WITH"] = "mendarr"
        if signed_in:
            url = "/api/setup" if auth.setup_needed() else "/api/login"
            self.assertEqual(c.post(url, json=dict(username="cole", password=PASSWORD)).status_code, 200)
        return c


class Remux(Case):
    def fix(self, path, order=None, languages=None):
        info = media.probe(path)
        if order is None:
            status, audio = media.plan(info["tracks"], ["eng"])
            self.assertEqual(status, "needs_fix")
            order = [t["id"] for t in audio]
        media.remux(path, info, order, languages)
        self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])
        return media.probe(path)["tracks"]

    def test_mkv(self):
        p = make(self.file("a.mkv"), ["jpn", "eng", "fre"])
        tracks = self.fix(p)
        self.assertEqual(media.langs_of(tracks), "eng/jpn/fre")
        self.assertEqual([t["default"] for t in media.audio_of(tracks)], [True, False, False])

    def test_mp4(self):
        self.assertEqual(media.langs_of(self.fix(make(self.file("a.mp4"), ["jpn", "eng"]))), "eng/jpn")

    def test_mp4_with_chapters(self):
        p = make(self.file("a.mp4"), ["jpn", "eng"], chapters=True)
        self.fix(p)
        out = json.loads(media.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", p], read=[p]))
        self.assertEqual([c["tags"]["title"] for c in out["chapters"]], ["One", "Two"])

    def test_m4v_with_eac3(self):
        self.assertEqual(media.langs_of(self.fix(make(self.file("a.m4v"), ["jpn", "eng"], codec="eac3"))), "eng/jpn")

    def test_manual_order_and_language_tag(self):
        for ext in ("mkv", "mp4"):
            p = make(self.file(ext, "a." + ext), ["jpn", "und"])
            a = media.audio_of(media.probe(p)["tracks"])
            self.fix(p, [a[1]["id"], a[0]["id"]], {a[1]["id"]: "eng"})
            self.assertEqual(langs(p), "eng/jpn")

    def test_failed_verification_keeps_original(self):
        p = make(self.file("a.mkv"), ["jpn", "eng"])
        with open(p, "rb") as f:
            before = f.read()
        with mock.patch.object(media, "_verify", side_effect=RuntimeError("bad")), self.assertRaises(RuntimeError):
            self.fix(p)
        with open(p, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(self.root), ["a.mkv"])

    def test_file_replaced_during_remux_is_kept(self):
        p = make(self.file("a.mkv"), ["jpn", "eng"])
        real = media._verify

        def replace(*a):
            real(*a)
            make(p, ["ger", "eng"])
        with mock.patch.object(media, "_verify", side_effect=replace), self.assertRaisesRegex(RuntimeError, "newer file was kept"):
            self.fix(p)
        self.assertEqual(langs(p), "ger/eng")


class Names(unittest.TestCase):
    def check(self, path, root="/data/media", **want):
        got = media.describe(path, [root])
        self.assertEqual({k: got[k] for k in want}, want)

    def test_layouts(self):
        self.check("/data/media/tv/Dark (2017) {tvdb-1}/Season 01/Dark - S01E02 - x.mkv",
                   name="Dark", year=2017, kind="show", season=1, episode=2, title_path="/data/media/tv/Dark (2017) {tvdb-1}")
        self.check("/data/media/movies/Heat (1995)/Heat (1995) Bluray-1080p.mkv", name="Heat", year=1995, kind="movie",
                   title_path="/data/media/movies/Heat (1995)")
        self.check("/data/media/movies/Loose.Film.2001.1080p.mkv", name="Loose Film", year=2001, kind="movie")
        self.check("/m/Heat (1995)/Heat.mkv", root="/m", name="Heat", kind="movie")
        self.check("/data/media/tv/Friends/Specials/Friends - S00E01.mkv", name="Friends", season=0, episode=1)
        self.check("/data/media/movies/Heat (1995)/Featurettes/Making of.mkv", name="Heat", title_path="/data/media/movies/Heat (1995)")
        self.check("/data/media/tv/Show.S01E01.mkv", name="Show", kind="show", season=1)
        self.check("/data/media/movies/1917 (2019)/1917.mkv", name="1917", year=2019)

    def test_language_names(self):
        self.assertEqual([media.norm(x) for x in ("en-US", "English", "fra", "deu", "zho", None, "es-419", "xyz")],
                         ["eng", "eng", "fre", "ger", "chi", "und", "spa", "xyz"])


class Ranking(Case):
    @staticmethod
    def tracks(*specs):
        """"eng:6:c" = English, 6 channels, commentary. The first is the default."""
        out = []
        for i, spec in enumerate(specs):
            lang, channels, flag = (spec.split(":") + ["2", ""])[:3] if ":" in spec else (spec, "2", "")
            out.append(dict(id=i, type="audio", lang=lang, channels=int(channels or 2), commentary=flag == "c", default=i == 0, title="", codec=""))
        return out

    def order(self, specs, ranking, **options):
        status, audio = media.plan(self.tracks(*specs), ranking, **options)
        return status if audio is None else [t["id"] for t in audio]

    def test_order(self):
        for specs, ranking, options, expected in (
                (["fre", "jpn", "eng"], ["eng"], {}, [2, 0, 1]),
                (["fre", "jpn", "eng"], ["eng", "jpn"], {}, [2, 1, 0]),
                (["eng", "fre", "jpn"], ["eng", "jpn"], {}, [0, 2, 1]),
                (["eng", "jpn", "fre"], ["eng", "jpn"], {}, "ok"),
                (["eng", "fre"], ["spa", "eng"], {}, "ok"),
                (["jpn", "fre"], ["eng"], {}, "no_preferred"),
                (["eng:2:c", "jpn"], ["eng", "jpn"], {}, [1, 0]),
                (["eng:2", "eng:6"], ["eng"], {}, "ok"),
                (["eng:2", "eng:6"], ["eng"], dict(same="most"), [1, 0]),
                (["eng:6", "eng:2", "eng:1:c"], ["eng"], dict(same="fewest"), [1, 0, 2]),
                (["eng", "eng:2:c", "fre"], ["eng"], {}, "ok"),
                (["eng", "eng:2:c", "fre"], ["eng"], dict(commentary_last=True), [0, 2, 1]),
                (["jpn", "und"], ["eng"], {}, "no_preferred"),
                (["jpn", "und"], ["eng"], dict(untagged="eng"), [1, 0]),
                (["und", "eng"], ["eng"], dict(untagged="eng"), [1, 0])):
            self.assertEqual(self.order(specs, ranking, **options), expected, (specs, ranking, options))

    def test_title_beats_folder_beats_default(self):
        anime = self.file("anime")
        self.assertEqual(config.save(dict(preferred_languages=["eng"], folder_languages={anime: ["original", "ja", "eng"], self.file("x"): []})), {})
        self.assertEqual(config.get("folder_languages"), {anime: ["original", "jpn", "eng"]})
        rules = config.Rules()
        self.assertEqual(rules.ranking(self.file("movies", "a.mkv")), ["eng"])
        self.assertEqual(rules.ranking(self.file("anime", "a.mkv")), ["jpn", "eng"])
        self.assertEqual(rules.ranking(self.file("anime", "a.mkv"), original="kor"), ["kor", "jpn", "eng"])
        self.assertEqual(rules.ranking(self.file("anime2", "a.mkv")), ["eng"])
        self.assertEqual(rules.ranking(self.file("anime", "a.mkv"), '["fre"]'), ["fre"])
        self.assertIn("folder_languages", config.save(dict(folder_languages={anime: ["klingon"]})))
        self.assertIn("folder_languages", config.save(dict(folder_languages=[])))
        with mock.patch.dict(os.environ, FOLDER_LANGUAGES="/a=jpn, eng; /b=original"):
            db.run("DELETE FROM settings")
            self.assertEqual(config.get("folder_languages"), {"/a": ["jpn", "eng"], "/b": ["original"]})

    def test_whole_ranking_is_written(self):
        p = make(self.file("movies", "A", "a.mkv"), ["fre", "ger", "jpn", "eng"])
        self.scan(dry_run=False, preferred_languages=["eng", "jpn"])
        self.drain()
        self.assertEqual((langs(p), self.status(p)), ("eng/jpn/fre/ger", "ok"))
        self.engine.run_scan()
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'"), 0)


class Scanning(Case):
    def test_dry_run_then_fix(self):
        p = make(self.file("movies", "Heat (1995)", "Heat.mkv"), ["jpn", "eng"])
        self.scan()
        self.assertEqual(self.status(p), "needs_fix")
        self.drain()
        self.assertEqual(langs(p), "jpn/eng")
        self.scan(dry_run=False)
        self.drain()
        self.assertEqual((langs(p), self.status(p)), ("eng/jpn", "ok"))
        job = db.one("SELECT * FROM jobs")
        self.assertEqual((job["state"], job["before"], job["after"]), ("done", "jpn/eng", "eng/jpn"))
        self.engine.run_scan()
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'"), 0)

    def test_hardlinked_waits(self):
        p = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        os.link(p, os.path.join(self.dir, "seed.mkv"))
        self.scan(dry_run=False)
        self.assertEqual(self.status(p), "hardlinked")
        os.remove(os.path.join(self.dir, "seed.mkv"))
        self.engine.run_scan()
        self.drain()
        self.assertEqual(langs(p), "eng/jpn")

    def test_title_language_and_monitoring(self):
        p = make(self.file("tv", "Anime", "Season 01", "Anime S01E01.mkv"), ["eng", "jpn"])
        self.scan(dry_run=False)
        self.assertEqual(self.status(p), "ok")
        c = self.client()
        tid = db.value("SELECT id FROM titles")
        self.assertEqual(c.patch(f"/api/titles/{tid}", json=dict(monitored=False, languages=["jpn"])).json["queued"], 0)
        self.assertEqual(self.status(p), "needs_fix")
        self.assertEqual(c.patch(f"/api/titles/{tid}", json=dict(monitored=True)).json["queued"], 1)
        self.drain()
        self.assertEqual(langs(p), "jpn/eng")
        self.assertEqual(c.patch(f"/api/titles/{tid}", json=dict(languages=None)).json["queued"], 1)

    def test_manual_choice_survives_scans(self):
        p = make(self.file("movies", "A", "a.mkv"), ["eng", "jpn"])
        self.scan(dry_run=False)
        fid = db.value("SELECT id FROM media")
        c = self.client()
        self.assertEqual(c.post(f"/api/files/{fid}/fix", json=dict(order=[2, 1])).status_code, 200)
        self.drain()
        self.engine.run_scan()
        self.drain()
        self.assertEqual((langs(p), self.status(p)), ("jpn/eng", "manual"))
        c.patch(f"/api/files/{fid}", json=dict(manual=False))
        self.drain()
        self.assertEqual(langs(p), "eng/jpn")

    def test_damaged_file_stops_retrying(self):
        p = self.file("movies", "A", "a.mkv")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"not a video")
        for _ in range(5):
            self.scan()
        self.assertEqual((self.status(p), db.value("SELECT tries FROM media")), ("error", 3))

    def test_failing_fix_stops_retrying(self):
        make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        with mock.patch.object(media, "remux", side_effect=RuntimeError("disk on fire")):
            for _ in range(5):
                self.scan(dry_run=False)
                self.drain()
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='failed'"), 3)
        self.assertEqual(db.value("SELECT status FROM media"), "error")

    def test_missing_files_forgotten_only_after_a_healthy_scan(self):
        a, b = make(self.file("movies", "A", "a.mkv"), ["eng"]), make(self.file("movies", "B", "b.mkv"), ["eng"])
        self.scan()
        os.remove(a)
        self.engine.run_scan()
        self.assertIsNone(self.status(a))
        os.rename(self.root, self.root + "-away")
        os.makedirs(self.root)
        self.engine.run_scan()
        self.assertEqual(self.status(b), "single_audio")

    def test_folder_no_longer_watched(self):
        movie, photo = make(self.file("movies", "A", "a.mkv"), ["eng"]), make(self.file("photos", "00", "b.mp4"), ["jpn", "eng"])
        self.scan(dry_run=False)
        self.scan(media_dirs=[self.file("movies")])
        self.assertEqual((self.status(movie), self.status(photo)), ("single_audio", None))
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'"), 0)
        self.assertTrue(os.path.exists(photo))

    def test_cancel_running_job(self):
        p = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        self.scan(dry_run=False)
        self.engine.cancel_id = None
        real = media._execute

        def slow(cmd, *a):
            self.engine.cancel(self.engine.current["id"])
            real(["sleep", "30"], *a)
        start = time.time()
        with mock.patch.object(media, "_execute", side_effect=slow):
            self.drain()
        self.assertLess(time.time() - start, 5)
        self.assertEqual((langs(p), db.value("SELECT state FROM jobs")), ("jpn/eng", "cancelled"))
        self.engine.run_scan()
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'"), 0)

    def test_restart_resumes_running_job(self):
        p = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        self.scan(dry_run=False)
        db.run("UPDATE jobs SET state='running'")
        open(media.tmp_path(p), "w").close()
        self.engine.recover()
        self.assertFalse(os.path.exists(media.tmp_path(p)))
        self.drain()
        self.assertEqual(langs(p), "eng/jpn")

    def test_upgrade_from_old_database(self):
        path = os.path.join(self.dir, "config", "old.db")
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE files(path TEXT PRIMARY KEY, size INT, mtime REAL, status TEXT, detail TEXT, tries INT, checked REAL)")
        p = make(self.file("movies", "A", "a.mkv"), ["eng", "jpn"])
        st = os.stat(p)
        c.execute("INSERT INTO files VALUES(?,?,?,'fixed','jpn/eng',0,123)", (p, st.st_size, st.st_mtime))
        c.commit()
        c.close()
        self.assertTrue(db.init(path))
        self.assertFalse(db.init(path))
        self.engine.run_scan()
        self.assertEqual(db.one("SELECT status, fixed_at FROM media"), dict(status="ok", fixed_at=123))


class Security(Case):
    def test_everything_needs_a_login(self):
        c = self.client(signed_in=False)
        for rule in web.app.url_map.iter_rules():
            if rule.endpoint in web.PUBLIC:
                continue
            url = rule.rule.replace("<int:tid>", "1").replace("<int:fid>", "1").replace("<int:job_id>", "1").replace("<int:cid>", "1").replace("<int:sid>", "1").replace("<int:iid>", "1").replace("<name>", "scan")
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                self.assertEqual(c.open(url, method=method, json={}).status_code, 401, f"{method} {url}")

    def test_setup_only_once_and_password_rules(self):
        c = self.client(signed_in=False)
        self.assertEqual(c.post("/api/setup", json=dict(username="cole", password="short")).status_code, 400)
        self.client()
        self.assertEqual(c.post("/api/setup", json=dict(username="evil", password=PASSWORD)).status_code, 409)
        self.assertEqual(db.value("SELECT COUNT(*) FROM users"), 1)

    def test_cookie_and_headers(self):
        c = self.client(signed_in=False)
        r = c.post("/api/setup", json=dict(username="cole", password=PASSWORD))
        self.assertIn("HttpOnly", r.headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", r.headers["Set-Cookie"])
        self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        token = r.headers["Set-Cookie"].split("=", 1)[1].split(";")[0]
        self.assertNotIn(token, str(db.rows("SELECT * FROM sessions")))
        self.assertNotIn(PASSWORD, str(db.rows("SELECT * FROM users")))

    def test_other_sites_cannot_post(self):
        c = self.client()
        c.environ_base.pop("HTTP_X_REQUESTED_WITH")
        self.assertEqual(c.post("/api/tasks/scan", json={}).status_code, 403)

    def test_login_is_throttled(self):
        self.client()
        c = self.client(signed_in=False)
        codes = [c.post("/api/login", json=dict(username="cole", password="wrong wrong")).status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(c.post("/api/login", json=dict(username="cole", password=PASSWORD)).status_code, 429)

    def test_forwarded_address_needs_trusted_proxy(self):
        env = {"REMOTE_ADDR": "10.0.0.9", "HTTP_X_FORWARDED_FOR": "6.6.6.6, 1.2.3.4", "HTTP_X_FORWARDED_PROTO": "https", "wsgi.url_scheme": "http"}
        self.assertEqual(auth.client(env), ("10.0.0.9", False))
        self.assertEqual(config.save({"trusted_proxies": ["10.0.0.0/24"]}), {})
        self.assertEqual(auth.client(env), ("1.2.3.4", True))

    def test_password_change_signs_out_others(self):
        a, b = self.client(), self.client()
        self.assertEqual(a.post("/api/account", json=dict(current="nope", new="maple river stone")).status_code, 400)
        self.assertEqual(a.post("/api/account", json=dict(current=PASSWORD, new="maple river stone")).status_code, 200)
        self.assertEqual((a.get("/api/status").status_code, b.get("/api/status").status_code), (200, 401))

    def test_logout(self):
        c = self.client()
        c.post("/api/logout")
        self.assertEqual(c.get("/api/status").status_code, 401)

    def test_secrets_never_leave(self):
        c = self.client()
        self.assertEqual(c.put("/api/settings", json=dict(changes=dict(plex_token="tok-secret", plex_url="http://plex:32400"))).status_code, 200)
        self.assertNotIn("tok-secret", c.get("/api/settings").text)
        r = c.post("/api/settings/test/plex", json=dict(url="http://evil.example", token=""))
        self.assertEqual((r.status_code, "token" in r.json["error"]), (400, True))

    def test_settings_validation(self):
        c = self.client()
        r = c.put("/api/settings", json=dict(changes=dict(plex_url="file:///etc/passwd", interval_minutes=0, preferred_languages=["klingon"],
                                                         media_dirs=["/nope"], plex_path_map=["x"], dry_run="no", bogus=1)))
        self.assertEqual((r.status_code, len(r.json["fields"])), (400, 7))
        self.assertEqual(db.value("SELECT COUNT(*) FROM settings WHERE k NOT LIKE '\\_%' ESCAPE '\\'"), 0)

    def test_static_files_stay_in_folder(self):
        c = self.client(signed_in=False)
        for path in ("/static/../web.py", "/static/%2e%2e/web.py", "/static/..%2fweb.py"):
            self.assertEqual(c.get(path).status_code, 404)


class OnlyRootFolders(Case):
    """Files outside the root folders must never be read, listed or changed."""
    def library(self, **settings):
        movie, photo = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"]), make(self.file("photos", "Trip", "b.mp4"), ["jpn", "eng"])
        self.scan(**settings)
        return movie, photo

    def assert_gone(self, c, photo):
        for url in ("/api/titles?q=Trip", "/api/titles?q=photos", "/api/titles", "/api/queue", "/api/history", "/api/logs", "/api/status"):
            r = c.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertNotIn("photos", r.text, url)
            self.assertNotIn("Trip", r.text, url)
        self.assertEqual(db.value("SELECT COUNT(*) FROM titles WHERE path LIKE '%photos%'"), 0)
        self.assertEqual(langs(photo), "jpn/eng")

    def test_removed_folder_disappears_at_once(self):
        movie, photo = self.library(dry_run=False)
        c = self.client()
        fid, tid = db.one("SELECT id, title_id FROM media WHERE path=?", photo).values()
        db.run("INSERT INTO jobs(media_id, path, label, state, source, finished) VALUES(?,?,'Trip','failed','scan',1)", fid, photo)
        engine_module.log_buffer.handle(engine_module.logging.LogRecord("x", 40, "", 0, f"{photo}: broken", (), None))
        cached = os.path.join(self.dir, "config", "posters", f"{tid}-0.jpg")
        os.makedirs(os.path.dirname(cached))
        open(cached, "w").close()
        self.assertEqual(c.put("/api/settings", json=dict(changes=dict(media_dirs=[self.file("movies")]))).status_code, 200)
        self.assert_gone(c, photo)  # no scan in between
        self.assertFalse(os.path.exists(cached))
        self.assertIsNotNone(self.status(movie))
        for method, url in (("get", f"files/{fid}"), ("get", f"titles/{tid}"), ("get", f"titles/{tid}/poster"), ("post", f"files/{fid}/scan"),
                            ("post", f"files/{fid}/fix"), ("post", f"titles/{tid}/fix"), ("post", f"titles/{tid}/scan")):
            self.assertEqual(getattr(c, method)("/api/" + url, **(dict(json={}) if method == "post" else {})).status_code, 404, url)

    def test_startup_cleans_up(self):
        _, photo = self.library()
        with mock.patch.dict(os.environ, MEDIA_DIRS=self.file("movies")), mock.patch.object(engine_module.threading, "Thread"):
            self.engine.start()
            self.assert_gone(self.client(), photo)

    def test_folder_removed_while_a_file_is_being_read_or_fixed(self):
        _, photo = self.library(dry_run=False)
        db.run("DELETE FROM jobs WHERE path!=?", photo)
        real = media._execute

        def slow(cmd, *a):
            config.save(dict(media_dirs=[self.file("movies")]))
            self.engine.enforce_folders()
            real(["sleep", "30"], *a)
        start = time.time()
        with mock.patch.object(media, "_execute", side_effect=slow):
            self.drain()
        self.assertLess(time.time() - start, 5)
        self.assert_gone(self.client(), photo)
        config.save(dict(media_dirs=[self.root]))
        probe = media.probe

        def switch(path):
            config.save(dict(media_dirs=[self.file("movies")]))
            self.engine.enforce_folders()
            return probe(path)
        with mock.patch.object(media, "probe", side_effect=switch):
            self.engine.look(photo)
        self.assertIsNone(self.status(photo))

    def test_links_cannot_lead_outside(self):
        movie, photo = self.library(dry_run=False, media_dirs=[self.file("movies")])
        link, folder = self.file("movies", "A", "link.mp4"), self.file("movies", "B")
        os.symlink(photo, link)
        os.symlink(self.file("photos", "Trip"), folder)
        with open(self.file("photos", "private.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xffprivate")
        os.symlink(self.file("photos", "private.jpg"), self.file("movies", "A", "poster.jpg"))
        self.engine.run_scan()
        for p in (link, os.path.join(folder, "b.mp4")):
            self.engine.look(p, "webhook")
            self.assertIsNone(self.status(p))
        self.assertEqual(self.client().get(f"/api/titles/{db.value('SELECT id FROM titles')}/poster").status_code, 404)
        os.remove(movie)  # swapped for a link after it was queued
        os.symlink(photo, movie)
        self.drain()
        self.assertEqual(langs(photo), "jpn/eng")
        self.assertTrue(os.path.islink(movie))

    def test_planted_temporary_file_is_not_followed(self):
        movie, photo = self.library(dry_run=False, media_dirs=[self.file("movies")])
        os.symlink(photo, media.tmp_path(movie))
        self.drain()
        self.assertEqual((langs(movie), langs(photo)), ("eng/jpn", "jpn/eng"))

    def test_playlist_pretending_to_be_a_video(self):
        _, photo = self.library(media_dirs=[self.file("movies")])
        for name, text in (("c.mp4", f"ffconcat version 1.0\nfile '{photo}'\n"),
                           ("d.mp4", f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nfile://{photo}\n#EXT-X-ENDLIST\n")):
            with open(self.file("movies", "A", name), "w") as f:
                f.write(text)
            with self.assertRaises(RuntimeError):
                media.probe(f.name)

    def test_container_folders_are_refused(self):
        c = self.client()
        for p in ("/", "/etc", "/proc/self", "/usr/lib", os.path.join(self.dir, "config"), os.path.dirname(web.STATIC)):
            self.assertIn("media_dirs", config.save(dict(media_dirs=[p])), p)
            if p != "/":
                self.assertEqual(c.get("/api/folders", query_string=dict(path=p)).status_code, 400, p)
            with mock.patch.dict(os.environ, MEDIA_DIRS=p):
                self.assertEqual(config.roots(), [])
        names = c.get("/api/folders?path=/").json["folders"]
        self.assertFalse({"etc", "proc", "root", "usr"} & set(names))


class Webhook(Case):
    def post(self, path, url="/api/webhook", **kw):
        return web.app.test_client().post(url, json=dict(eventType="Download", episodeFile=dict(path=path)), **kw)

    def test_key_required(self):
        key = config.api_key()
        p = self.file("a.mkv")
        self.assertEqual(self.post(p).status_code, 401)
        self.assertEqual(self.post(p, f"/api/webhook?apikey={key}").json, {"checking": 1})
        self.assertEqual(self.post(p, "/", headers={"X-Api-Key": key}).json, {"checking": 1})
        self.assertEqual(self.post(p, auth=("sonarr", key)).json, {"checking": 1})
        config.save(dict(webhook_require_key=False))
        self.assertEqual(self.post(p, "/").json, {"checking": 1})

    def test_paths_outside_media_ignored(self):
        h = {"X-Api-Key": config.api_key()}
        for p in ("/etc/a.mkv", self.root + "2/a.mkv", self.root + "/../x/a.mkv"):
            self.assertEqual(self.post(p, headers=h).json, {"checking": 0}, p)

    def test_path_map(self):
        config.save(dict(arr_path_map=[f"/tv:{self.root}"]))
        h = {"X-Api-Key": config.api_key()}
        self.assertEqual(self.post("/tv/a.mkv", headers=h).json, {"checking": 1})
        self.assertEqual(self.post("/tv2/a.mkv", headers=h).json, {"checking": 0})


class Plex(Case):
    def test_posters_and_refresh(self):
        seen = []
        jpeg = b"\xff\xd8\xff" + b"0" * 50

        class Fake(BaseHTTPRequestHandler):
            def do_GET(s):
                seen.append((s.path, s.headers["X-Plex-Token"]))
                out = {"MediaContainer": {}}
                if s.path == "/library/sections":
                    out = {"MediaContainer": {"Directory": [{"key": "1", "type": "show", "title": "TV", "Location": [{"path": "/plex/tv"}]}]}}
                elif "/all?" in s.path:
                    out = {"MediaContainer": {"Metadata": [{"grandparentThumb": "/library/metadata/5/thumb/1", "Media": [
                        {"Part": [{"file": "/plex/tv/Show/Season 01/Show S01E01.mkv"}]}]}]}}
                data = jpeg if s.path.startswith("/photo") else json.dumps(out).encode()
                s.send_response(200)
                s.end_headers()
                s.wfile.write(data)

            def log_message(s, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        make(self.file("tv", "Show", "Season 01", "Show S01E01.mkv"), ["jpn", "eng"])
        self.scan(dry_run=False, plex_url=f"http://127.0.0.1:{srv.server_port}", plex_token="tok", plex_path_map=[f"{self.root}:/plex"])
        self.engine.sync_art()
        self.assertIsNone(self.engine.plex_error)
        lookups = len(seen)
        self.engine.sync_art()
        self.assertEqual(len(seen), lookups)  # nothing missing, so Plex isn't asked again
        r = self.client().get(f"/api/titles/{db.value('SELECT id FROM titles')}/poster")
        self.assertEqual((r.data, r.mimetype), (jpeg, "image/jpeg"))
        self.drain()
        self.assertIn(("/library/sections/1/refresh?path=/plex/tv/Show/Season%2001", "tok"), seen)


class Connections(Case):
    TOKEN = "123456:" + "a" * 30

    def test_secrets_are_kept_but_never_shown(self):
        c = self.client()
        new = dict(type="telegram", name="Phone", events=["fixed"], config=dict(token=self.TOKEN, chat_id="42"))
        self.assertEqual(c.post("/api/connections", json=new).status_code, 200)
        r = c.get("/api/connections")
        self.assertNotIn(self.TOKEN, r.text)
        item = r.json["items"][0]
        self.assertEqual((item["config"], item["events"]), (dict(token="", chat_id="42"), ["fixed"]))
        item.update(events=["failed"], config=dict(token="", chat_id="43"))
        self.assertEqual(c.put(f"/api/connections/{item['id']}", json=item).status_code, 200)
        self.assertEqual(json.loads(db.value("SELECT config FROM connections")), dict(token=self.TOKEN, chat_id="43"))
        self.assertEqual(c.delete(f"/api/connections/{item['id']}").status_code, 200)
        self.assertEqual(c.get("/api/connections").json["items"], [])

    def test_rejects_bad_input(self):
        c = self.client()
        for bad in (dict(type="smoke"), dict(type="discord", name="x", events=[], config=dict(url="file:///etc/passwd")),
                    dict(type="discord", name="", events=[], config=dict(url="https://x")), dict(type="ntfy", name="x", events=["nope"], config={}),
                    dict(type="telegram", name="x", events=[], config=dict(token="../../x", chat_id="1"))):
            self.assertEqual(c.post("/api/connections", json=bad).status_code, 400, bad)

    def test_events_reach_the_right_connection(self):
        for name, events in (("good", ["fixed"]), ("bad", ["failed"])):
            connections.save(dict(type="webhook", name=name, events=events, config=dict(url=f"https://{name}.example")))
        make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        with open(make(self.file("movies", "B", "b.mkv"), ["jpn", "eng"]), "rb"):
            sent = []
            with mock.patch.object(connections, "deliver", side_effect=lambda kind, cfg, event, text: sent.append((cfg["url"], event, text))):
                self.scan(dry_run=False)
                real = media.remux
                with mock.patch.object(media, "remux", side_effect=lambda p, *a: real(p, *a) if p.endswith("a.mkv") else (_ for _ in ()).throw(RuntimeError("boom"))):
                    self.drain()
        self.assertEqual(sorted(x[:2] for x in sent), [("https://bad.example", "failed"), ("https://good.example", "fixed")])
        self.assertIn("boom", next(x[2] for x in sent if x[1] == "failed"))

    def test_health_is_reported_once(self):
        connections.save(dict(type="webhook", name="x", events=["health"], config=dict(url="https://x.example")))
        sent = []
        with mock.patch.object(connections, "deliver", side_effect=lambda *a: sent.append(a[3])):
            self.engine.plex_error = "unreachable"
            self.engine.report_health()
            self.engine.report_health()
        self.assertEqual(len([s for s in sent if "unreachable" in s]), 1)

    def test_old_notify_url_becomes_a_connection(self):
        with mock.patch.dict(os.environ, NOTIFY_URL="https://discord.com/api/webhooks/1/x"):
            connections.import_notify_url()
            connections.import_notify_url()
        self.assertEqual([(c["type"], c["name"]) for c in db.rows("SELECT * FROM connections")], [("discord", "Discord")])


class SystemPages(Case):
    def test_backup_round_trip(self):
        c = self.client()
        self.assertEqual(c.post("/api/tasks/backup", json={}).status_code, 200)
        (item,) = c.get("/api/backups").json
        r = c.get(f"/api/backups/{item['name']}")
        path = os.path.join(self.dir, "restored")
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            z.extractall(path)
        r.close()
        old = sqlite3.connect(os.path.join(path, "state.db"))
        self.assertEqual(old.execute("SELECT username, (SELECT COUNT(*) FROM sessions) FROM users").fetchone(), ("cole", 0))
        old.close()
        for bad in ("..%2fstate.db", "state.db", "%2e%2e"):
            self.assertIn(c.get(f"/api/backups/{bad}").status_code, (404, 405), bad)
        self.assertEqual(c.delete(f"/api/backups/{item['name']}").status_code, 200)
        self.assertEqual(os.listdir(backup.folder()), [])

    def test_old_scheduled_backups_are_removed(self):
        keep, gone = backup.create("manual"), backup.create("scheduled")
        for n in (keep, gone):
            os.utime(os.path.join(backup.folder(), n), (0, 0))
        backup.clean()
        self.assertEqual([b["name"] for b in backup.listing()], [keep])

    def test_folders(self):
        make(self.file("movies", "A", "a.mkv"), ["eng"])
        self.scan()
        c = self.client()
        self.assertEqual(c.get("/api/folders", query_string=dict(path=self.root)).json["folders"], ["movies"])
        self.assertEqual(c.get("/api/folders", query_string=dict(path=self.root + "/nope")).status_code, 400)
        self.assertEqual([(d["path"], d["files"]) for d in c.get("/api/rootfolders").json], [(self.root, 1)])

    def test_username_change(self):
        c = self.client()
        self.assertEqual(c.post("/api/account", json=dict(current=PASSWORD, username="sam")).json, {"user": "sam"})
        self.assertEqual(c.get("/api/session").json["user"], "sam")


class FakeApp:
    """Answers like another app: {"GET /path": data or callable}. Keeps what it was asked."""
    def __init__(self, case, header, value, answers):
        self.seen = seen = []

        class Handler(BaseHTTPRequestHandler):
            def answer(s):
                data = s.rfile.read(int(s.headers.get("Content-Length") or 0))
                seen.append((f"{s.command} {s.path}", json.loads(data) if data else None))
                found = next((v for k, v in answers.items() if f"{s.command} {s.path}".startswith(k)), None)
                good = s.headers.get(header) == value
                s.send_response(200 if good and found is not None else 404 if good else 401)
                s.end_headers()
                if good and found is not None:
                    s.wfile.write(found if isinstance(found, bytes) else json.dumps(found).encode())
            do_GET = do_POST = do_DELETE = answer

            def log_message(s, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        case.addCleanup(srv.server_close)
        case.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}"

    def asked(self, start):
        return [x for x in self.seen if x[0].startswith(start)]


JPEG = b"\xff\xd8\xff" + b"0" * 50


class Services(Case):
    def add(self, kind, app, **more):
        return services.save(dict(type=kind, name=kind.title(), url=app.url, api_key="k3y", **more))

    def sonarr(self, folder, files=(), history=(), **more):
        return FakeApp(self, "X-Api-Key", "k3y", {
            "GET /api/v3/system/status": dict(appName="Sonarr", version="4.0"),
            "GET /api/v3/series": [dict(id=7, path=folder, tvdbId=70, tmdbId=71, originalLanguage=dict(id=8, name="Japanese")), dict(id=8, path=None)],
            "GET /api/v3/episodefile?seriesId=7": [dict(id=i, path=p) for i, p in files],
            "GET /api/v3/episode?episodeFileId=": [dict(id=501)], "GET /api/v3/history/series?seriesId=7": list(history),
            "GET /api/v3/config/downloadclient": dict(autoRedownloadFailed=False), "DELETE /api/v3/episodefile/": {},
            "POST /api/v3/history/failed/": {}, "POST /api/v3/command": dict(id=1), **more})

    def test_original_language_from_sonarr(self):
        p = make(self.file("tv", "Friends", "Season 01", "Friends S01E01.mkv"), ["eng", "jpn"])
        app = self.sonarr("/tv/Friends/")
        self.add("sonarr", app, path_map=[f"{self.file('tv')}:/tv"])
        self.scan(dry_run=False, preferred_languages=["original", "eng"])
        self.assertEqual(self.status(p), "ok")  # not known yet
        self.engine.sync_services()
        self.assertEqual(db.one("SELECT original, tvdb, tmdb FROM titles"), dict(original="jpn", tvdb=70, tmdb=71))
        self.assertEqual(self.status(p), "needs_fix")
        self.drain()
        self.assertEqual(langs(p), "jpn/eng")
        self.assertEqual(app.asked("POST /api/v3/command"), [("POST /api/v3/command", dict(name="RescanSeries", seriesId=7))])
        lookups = len(app.asked("GET /api/v3/series"))
        self.engine.sync_services()
        self.assertEqual(len(app.asked("GET /api/v3/series")), lookups)  # once an hour is enough

    def test_jellyfin_and_emby(self):
        for kind, header, value in (("jellyfin", "Authorization", 'MediaBrowser Client="Mendarr", Token="k3y"'), ("emby", "X-Emby-Token", "k3y")):
            movie = make(self.file(kind, "A (2001)", "a.mkv"), ["jpn", "eng"])
            make(self.file(kind, "Friends", "Season 01", "Friends S01E01.mkv"), ["eng"])
            app = FakeApp(self, header, value, {
                "GET /System/Info": dict(ServerName="Home", Version="10.11", ProductName="Jellyfin Server" if kind == "jellyfin" else "Emby Server"),
                "GET /Items?": dict(Items=[
                    dict(Id="ab12", Type="Movie", Path=f"/m/A (2001)/a.mkv", ImageTags=dict(Primary="t1"), ProviderIds=dict(Tmdb="603")),
                    dict(Id="cd34", Type="Series", Path="/m/Friends", ImageTags=dict(Primary="t2"), ProviderIds=dict(Tvdb="9")),
                    dict(Id="../../etc", Type="Series", Path="/m/Evil", ImageTags=dict(Primary="t2")), dict(Id="5", Path=None)]),
                "GET /Items/ab12/Images/Primary?": JPEG, "POST /Library/Media/Updated": b""})
            mapped = [f"{self.file(kind)}:/m"]
            c = self.client()
            data = dict(type=kind, name=kind.title(), url=app.url, api_key="k3y", path_map=mapped)
            self.assertIn("Home", c.post("/api/services/test", json=data).json["message"])
            self.assertEqual(c.post("/api/services/test", json={**data, "type": "emby" if kind == "jellyfin" else "jellyfin"}).status_code, 400)
            self.assertEqual(c.post("/api/services", json=data).status_code, 200)
            self.scan(dry_run=False)
            self.engine.sync_services()
            t = db.one("SELECT * FROM titles WHERE path=?", self.file(kind, "A (2001)"))
            self.assertEqual(t["tmdb"], 603)
            self.assertEqual(c.get(f"/api/titles/{t['id']}/poster").data, JPEG)
            self.assertTrue(db.value("SELECT art FROM titles WHERE path=?", self.file(kind, "Friends")).endswith(":cd34:t2"))
            self.drain()
            self.assertEqual(app.asked("POST"), [("POST /Library/Media/Updated", dict(Updates=[dict(Path="/m/A (2001)/a.mkv", UpdateType="Modified")]))])
            self.assertEqual(langs(movie), "eng/jpn")
            sid = db.value("SELECT id FROM services WHERE type=?", kind)
            self.assertEqual(c.delete(f"/api/services/{sid}").status_code, 200)
            self.assertIsNone(db.value("SELECT art FROM titles WHERE id=?", t["id"]))

    def test_requested_titles_go_first(self):
        for name in ("A", "B {tmdb-5}", "C [tmdbid-6]"):
            make(self.file("movies", name, "x.mkv"), ["jpn", "eng"])
        app = FakeApp(self, "X-Api-Key", "k3y", {"GET /api/v1/auth/me": dict(id=1), "GET /api/v1/request?take=100&skip=0&": dict(results=[
            dict(type="movie", status=2, media=dict(tmdbId=5), requestedBy=dict(displayName="Sam")),
            dict(type="movie", status=3, media=dict(tmdbId=6), requestedBy=dict(displayName="Declined")),
            dict(type="tv", status=2, media=dict(tmdbId=6), requestedBy=dict(displayName="Not a movie"))])})
        self.add("seerr", app)
        self.scan()
        self.engine.sync_services()
        self.assertEqual({t["name"]: t["requested_by"] for t in db.rows("SELECT * FROM titles")}, {"A": None, "B": "Sam", "C": None})
        self.scan(dry_run=False)
        self.assertEqual(db.value("SELECT label FROM jobs ORDER BY priority DESC, id LIMIT 1"), "B")
        services.delete(1)
        self.assertEqual(db.value("SELECT COUNT(*) FROM titles WHERE requested_by IS NOT NULL"), 0)

    def test_keys_stay_safe(self):
        app, c = self.sonarr(self.root), self.client()
        data = dict(type="sonarr", name="Sonarr", url=app.url, api_key="k3y")
        self.assertIn("Connected to Sonarr 4.0", c.post("/api/services/test", json=data).json["message"])
        self.assertEqual(c.post("/api/services/test", json={**data, "type": "radarr"}).status_code, 400)
        self.assertIn("rejected", c.post("/api/services/test", json={**data, "api_key": "wrong"}).json["error"])
        self.assertEqual(c.post("/api/services", json=data).status_code, 200)
        self.assertNotIn("k3y", c.get("/api/services").text)
        edit = {**data, "api_key": "", "name": "TV"}
        self.assertEqual(c.put("/api/services/1", json=edit).status_code, 200)
        for path, method in (("/api/services/1", "put"), ("/api/services/1/test", "post")):  # never to another address
            self.assertEqual(getattr(c, method)(path, json={**edit, "url": "http://evil.example"}).status_code, 400)
        self.assertEqual(services.get(1)["api_key"], "k3y")
        for bad in (dict(type="x"), dict(url="file:///etc"), dict(api_key="a\nb"), dict(api_key=""), dict(name=""), dict(path_map=["x"]), dict(type=["sonarr"])):
            self.assertEqual(c.post("/api/services", json={**data, **bad}).status_code, 400, bad)
        self.assertEqual(web.app.test_client().get("/api/services").status_code, 401)

    def test_a_dead_service_stops_nothing(self):
        p = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        services.save(dict(type="radarr", name="Radarr", url="http://127.0.0.1:9", api_key="k"))
        self.engine.sync_services()
        self.assertIn("Radarr", self.client().get("/api/system").json["health"][0]["message"] + str(self.engine.service_errors))
        self.scan(dry_run=False)
        self.drain()
        self.assertEqual(langs(p), "eng/jpn")


class BrokenFiles(Case):
    add, sonarr = Services.add, Services.sonarr

    def broken(self, text=b""):
        p = self.file("tv", "Friends", "Season 01", "Friends S01E01.mkv")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(text)
        self.scan()
        self.assertEqual(self.status(p), "error")
        return p, db.value("SELECT id FROM media WHERE path=?", p)

    def check(self, fid):
        self.engine.check(fid)
        self.engine.run_check(self.engine.to_check.get_nowait())
        return self.engine.checks.get(fid)

    def test_reasons(self):
        p, fid = self.broken()
        self.assertEqual(self.check(fid)["kind"], "empty")
        with open(p, "wb") as f:
            f.write(b"not a video" * 99)
        self.assertEqual(self.check(fid)["kind"], "damaged")
        os.remove(p)
        self.assertEqual(self.check(fid)["kind"], "missing")
        os.rename(self.root, self.root + "-away")  # a share that isn't mounted is no reason to replace anything
        os.makedirs(self.root)
        self.assertEqual((self.check(fid)["kind"], self.engine.checks[fid]["replaceable"]), ("unavailable", False))
        os.rmdir(self.root)
        os.rename(self.root + "-away", self.root)
        make(p, ["jpn", "eng"], seconds=20)
        good = open(p, "rb").read()
        with open(p, "wb") as f:
            f.write(good[:len(good) // 2])
        found = self.check(fid)
        self.assertEqual((found["kind"], found["deep"]), ("damaged", True), found)
        with open(p, "wb") as f:
            f.write(good)
        self.assertIsNone(self.check(fid)["kind"])
        self.assertEqual(self.status(p), "needs_fix")  # back to normal
        if os.geteuid():
            os.chmod(p, 0)
            self.assertEqual(self.check(fid)["kind"], "permission")
            self.assertFalse(self.engine.checks[fid]["replaceable"])

    def history(self, *episodes):
        return [dict(id=90 + e, episodeId=e, eventType="grabbed", downloadId="D") for e in episodes] + [
            dict(id=80, episodeId=501, eventType="downloadFolderImported", downloadId="D", data=dict(fileId="33"))]

    def test_redownload(self):
        p, fid = self.broken()
        app = self.sonarr("/tv/Friends", [(32, "/tv/Friends/Season 01/Friends S01E02.mkv"), (33, "/tv/Friends/Season 01/Friends S01E01.mkv")], self.history(501))
        self.add("sonarr", app, path_map=[f"{self.file('tv')}:/tv"])
        c = self.client()
        r = c.post(f"/api/files/{fid}/redownload", json={})
        self.assertEqual(r.json, {"message": "Sonarr is looking for a new copy."})
        self.assertEqual([x for x in app.seen if not x[0].startswith("GET")], [
            ("DELETE /api/v3/episodefile/33", None), ("POST /api/v3/history/failed/591", {}),
            ("POST /api/v3/command", dict(name="EpisodeSearch", episodeIds=[501]))])
        self.assertIsNone(self.status(p))
        self.assertEqual(c.get("/api/history").json["items"][0]["state"], "replaced")

    def test_season_pack_is_not_failed(self):
        _, fid = self.broken()
        app = self.sonarr(self.file("tv", "Friends"), [(33, self.file("tv", "Friends", "Season 01", "Friends S01E01.mkv"))], self.history(501, 502))
        self.add("sonarr", app)
        self.engine.redownload(fid)
        self.assertEqual([x[0] for x in app.seen if not x[0].startswith("GET")], ["DELETE /api/v3/episodefile/33", "POST /api/v3/command"])

    def test_nothing_is_deleted_without_good_reason(self):
        p, fid = self.broken()
        c = self.client()
        self.assertIn("Connect Sonarr", c.post(f"/api/files/{fid}/redownload", json={}).json["error"])
        app = self.sonarr(self.file("tv", "Friends"), [(33, self.file("tv", "Friends", "Season 01", "another.mkv"))])
        self.add("sonarr", app)
        self.assertIn("manage this file", c.post(f"/api/files/{fid}/redownload", json={}).json["error"])
        make(p, ["jpn", "eng"])  # healthy again, though the library still says error
        self.assertIn("can be read", c.post(f"/api/files/{fid}/redownload", json={}).json["error"])
        self.assertEqual([x for x in app.seen if not x[0].startswith("GET")], [])
        self.assertEqual(web.app.test_client().post(f"/api/files/{fid}/redownload", headers={"X-Requested-With": "mendarr"}).status_code, 401)


class Library(Case):
    def test_filter_counts_match_the_lists(self):
        for e in range(1, 5):
            make(self.file("tv", "Course", "Season 01", f"Course S01E0{e}.mkv"), ["und", "fre"])
        for n in "ABC":
            make(self.file("movies", n, "x.mkv"), ["jpn", "eng"] if n == "A" else ["eng"])
        self.scan()
        c = self.client()
        r = c.get("/api/titles").json
        self.assertEqual((r["total"], r["filters"]["all"], r["filters"]["no_preferred"]), (4, dict(titles=4, files=7), dict(titles=1, files=4)))
        for query in ("", "&kind=movie", "&q=Course", "&q=x.mkv"):
            filters = c.get("/api/titles?" + query).json["filters"]
            for f in web.FILTERS:
                self.assertEqual(c.get(f"/api/titles?filter={f}{query}").json["total"], filters[f]["titles"], f + query)
        pages = [c.get(f"/api/titles?size=3&page={p}").json["items"] for p in (1, 2, 3)]
        self.assertEqual([len(p) for p in pages], [3, 1, 0])
        self.assertEqual(len({t["id"] for p in pages for t in p}), 4)

    def test_filter_by_audio_language(self):
        for n, tracks in dict(Both=["jpn", "eng"], English=["eng"], French=["fre"], Untold=["und"]).items():
            make(self.file("movies", n, "x.mkv"), tracks)
        for e, lang in ((1, "eng"), (2, "spa")):
            make(self.file("tv", "Serial", "Season 01", f"Serial S01E0{e}.mkv"), [lang])
        self.scan()
        c = self.client()
        names = lambda q: [t["name"] for t in c.get("/api/titles?" + q).json["items"]]

        def check():
            self.assertEqual(names("audio=eng"), ["Both", "English", "Serial"])
            self.assertEqual(names("audio=jpn,fre"), ["Both", "French"])  # any of them
            self.assertEqual(names("audio=spa"), ["Serial"])
            self.assertEqual(names("audio=und"), ["Untold"])
            self.assertEqual(c.get("/api/titles").json["audio"], dict(eng=3, jpn=1, fre=1, spa=1, und=1))
        check()
        for none in ("audio=ger", "audio=en", "audio=%25", "audio=eng%20jpn%20x", "audio=')%20OR%201=1--"):
            self.assertEqual(names(none), [], none)
        self.assertEqual(len(names("audio=")), 5)
        self.assertEqual(len(names("audio=" + "eng," * 5000)), 3)
        self.assertEqual(names("audio=eng&kind=movie&q=Bot"), ["Both"])
        r = c.get("/api/titles?audio=spa,fre").json
        self.assertEqual((r["filters"]["all"], r["audio"]["eng"]), (dict(titles=2, files=2), 3))  # each language keeps its own count
        both = c.get("/api/titles?audio=eng&filter=no_preferred").json
        self.assertEqual(both["total"], both["filters"]["no_preferred"]["titles"])
        db.run("ALTER TABLE media DROP COLUMN audio")  # a database from before 3.7
        db.init(db._path)
        check()

    def test_unknown_language_is_set_by_hand(self):
        a, b, two = (make(self.file("tv", "Course", "Season 01", f"Course S01E0{i + 1}.{x}"), l) for i, (x, l) in enumerate((("mkv", ["fre", "und"]), ("mp4", ["und"]), ("mkv", ["und", "und"]))))
        self.scan()
        c = self.client()
        tid, fid = db.value("SELECT id FROM titles"), db.value("SELECT id FROM media WHERE path=?", a)
        ids = [t["id"] for t in media.probe(a)["tracks"] if t["type"] == "audio"]
        self.assertEqual(c.post(f"/api/files/{fid}/plan", json=dict(languages={str(ids[1]): "eng"})).json["order"], ids[::-1])
        everything = [m["id"] for m in db.rows("SELECT id FROM media")]
        tag = lambda *given: c.post("/api/files/bulk", json=dict(ids=everything, action="language", languages=given))
        for bad in (("klingon",), (), ("",), (5,)):
            self.assertEqual(tag(*bad).status_code, 400)
        self.assertEqual(tag("eng").json, {"count": 2})
        self.drain()
        self.assertEqual([langs(p) for p in (a, b, two)], ["eng/fre", "eng", "und/und"])
        self.assertEqual(tag("jpn", "eng").json, {"count": 1})
        self.drain()
        self.assertEqual(langs(two), "eng/jpn")
        self.assertEqual([self.status(p) for p in (a, b)], ["ok", "single_audio"])

    def test_sorting_letters_and_neighbours(self):
        for n, size in (("Beta (2001)", 1), ("alpha (2003)", 3), ("7 Up (2002)", 2)):
            make(self.file("movies", n, "x.mkv"), ["eng"], seconds=size)
        self.scan()
        c = self.client()
        names = lambda q: [t["name"] for t in c.get("/api/titles?" + q).json["items"]]
        for q, expected in (("", "7 Up,alpha,Beta"), ("dir=desc", "Beta,alpha,7 Up"), ("sort=year", "Beta,7 Up,alpha"), ("sort=size&dir=desc", "alpha,7 Up,Beta"), ("sort=x;drop", "7 Up,alpha,Beta")):
            self.assertEqual(names(q), expected.split(","), q)
        r = c.get("/api/titles").json
        self.assertEqual(r["letters"], {"#": 0, "A": 1, "B": 2})
        self.assertEqual(r["size"], db.value("SELECT SUM(size) FROM media"))
        ids = [t["id"] for t in r["items"]]
        mid = c.get(f"/api/titles/{ids[1]}").json
        self.assertEqual((mid["previous"], mid["next"]), (ids[0], ids[2]))
        self.assertIsNone(c.get(f"/api/titles/{ids[0]}").json["previous"])

    def test_wanted_and_bulk_actions(self):
        a, b = (make(self.file("movies", n, "x.mkv"), ["jpn", "eng"]) for n in "AB")
        self.scan()
        c = self.client()
        r = c.get("/api/files?filter=needs_fix&size=1").json
        self.assertEqual((r["total"], len(r["items"]), len(r["ids"]), r["items"][0]["title"], r["items"][0]["ranking"]), (2, 1, 2, "A", ["eng"]))
        self.assertEqual(c.get("/api/files?filter=nope").status_code, 400)
        bulk = lambda **kw: c.post("/api/files/bulk", json=kw)
        for bad in (dict(ids=[], action="fix"), dict(ids=["1"], action="fix"), dict(ids=r["ids"], action="delete"), dict(action="fix")):
            self.assertEqual(bulk(**bad).status_code, 400)
        self.assertEqual(bulk(ids=[*r["ids"], 999], action="unmonitor").json, {"count": 2})
        self.assertEqual(bulk(ids=r["ids"], action="monitor").json, {"count": 2})
        self.assertEqual(bulk(ids=[*r["ids"], 999], action="fix").json, {"count": 2})
        jobs = [j["id"] for j in c.get("/api/queue").json["items"]]
        self.assertEqual(c.post("/api/queue/remove", json=dict(ids=jobs[1:])).json, {"count": 1})
        self.drain()
        self.assertEqual([langs(p) for p in (a, b)], ["eng/jpn", "jpn/eng"])
        tid = db.value("SELECT title_id FROM media WHERE path=?", a)
        self.assertEqual([c.get(f"/api/history?title={t}").json["total"] for t in (tid, tid + 1)], [1, 0])
        self.assertEqual([c.get(f"/api/history?filter={f}").json["total"] for f in ("done", "failed")], [1, 0])

    def test_monitoring(self):
        ep = lambda s, e, extra="": make(self.file("tv", "Friends", f"Season 0{s}", f"Friends S0{s}E0{e}{extra}.mkv"), ["jpn", "eng"])
        files = [ep(1, 1), ep(1, 2), ep(2, 1)]
        self.scan(dry_run=False)
        c = self.client()
        tid = db.value("SELECT id FROM titles")
        on = lambda: {os.path.basename(m["path"])[8:14]: m["monitored"] for m in db.rows("SELECT path, monitored FROM media ORDER BY path")}
        queued = lambda: db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'")
        self.assertEqual(c.patch(f"/api/titles/{tid}", json=dict(season=1, season_monitored=False)).status_code, 200)
        self.assertEqual((on(), queued()), ({"S01E01": 0, "S01E02": 0, "S02E01": 1}, 1))
        ep(1, 3), ep(2, 2)
        self.engine.run_scan()
        self.assertEqual((on()["S01E03"], on()["S02E02"]), (0, 1))  # new episodes follow their season
        upgrade = db.value("SELECT id FROM media WHERE path=?", files[2])
        c.patch(f"/api/files/{upgrade}", json=dict(monitored=False))
        os.remove(files[2])
        new = ep(2, 1, " 1080p")
        self.engine.look(new, "webhook")
        self.assertEqual(db.value("SELECT monitored FROM media WHERE path=?", new), 0)  # an upgrade keeps the choice
        for which, now, later in (("all", 1, 1), ("future", 0, 1), ("none", 0, 0)):
            self.assertEqual(c.patch(f"/api/titles/{tid}", json=dict(episodes=which)).status_code, 200)
            self.assertEqual(set(on().values()), {now})
            p = ep(1, 9)
            self.engine.look(p, "webhook")
            self.assertEqual(db.value("SELECT monitored FROM media WHERE path=?", p), later, which)
            os.remove(p)
            db.run("DELETE FROM jobs")
            db.run("DELETE FROM media WHERE path=?", p)
        c.patch(f"/api/titles/{tid}", json=dict(episodes="all"))
        self.assertGreater(queued(), 0)
        self.assertEqual(c.patch("/api/titles", json=dict(ids=[tid], monitored=False)).status_code, 200)
        self.assertEqual(queued(), 0)
        self.assertEqual(c.patch("/api/titles", json=dict(ids=["x"], monitored=False)).status_code, 400)
        config.save(dict(monitor_new=False))
        q = make(self.file("movies", "New", "n.mkv"), ["jpn", "eng"])
        self.engine.look(q, "webhook")
        self.assertEqual((self.status(q), queued()), ("needs_fix", 0))

    def test_upgrade_from_2_2(self):
        path = os.path.join(self.dir, "config", "old.db")
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE titles(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL, year INTEGER, kind TEXT NOT NULL, languages TEXT, "
                  "monitored INTEGER NOT NULL DEFAULT 1, art TEXT, added REAL)")
        c.execute("INSERT INTO titles(path, name, kind, languages) VALUES('/x', 'X', 'movie', '[\"jpn\"]')")
        c.commit()
        c.close()
        db.init(path)
        db.init(path)
        self.assertEqual(db.one("SELECT languages, original, seasons_off FROM titles"), dict(languages='["jpn"]', original=None, seasons_off=None))


class SecretsStayHome(Case):
    def test_saved_token_never_goes_to_a_new_address(self):
        good, evil = "http://plex:32400", "http://evil.example"
        with mock.patch.dict(os.environ, PLEX_URL=good, PLEX_TOKEN="real"):
            self.assertIn("plex_url", config.save(dict(plex_url=evil)))
            self.assertEqual(config.save(dict(plex_url=evil, plex_token="fake")), {})
            self.assertIn("plex_url", config.save({}, ["plex_token"]))  # would pair the container's token with evil
            self.assertEqual(config.save({}, ["plex_token", "plex_url"]), {})
            self.assertEqual((config.get("plex_url"), config.get("plex_token")), (good, "real"))
        self.assertEqual(config.save(dict(plex_url=good, plex_token="typed")), {})
        self.assertEqual(config.save(dict(plex_url=good, plex_path_map=[])), {})
        self.assertIn("plex_url", config.save(dict(plex_url=evil)))
        self.assertEqual(config.save(dict(plex_token="")), {})

    def test_redirects_are_not_followed(self):
        seen = []

        class Fake(BaseHTTPRequestHandler):
            def do_GET(s):
                seen.append(s.path)
                s.send_response(302)
                s.send_header("Location", "/stolen")
                s.end_headers()

            def log_message(s, *a):
                pass
        srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with self.assertRaises(OSError) as e:
            connections.http(f"http://127.0.0.1:{srv.server_port}/a", headers={"X-Plex-Token": "t"})
        self.assertIn("redirects", connections.explain(e.exception))
        e.exception.close()
        self.assertEqual(seen, ["/a"])

    def test_sessions_end_eventually(self):
        c = self.client()
        self.assertEqual(c.get("/api/status").status_code, 200)
        db.run("UPDATE sessions SET created=created-?", auth.OLDEST)
        self.assertEqual(c.get("/api/status").status_code, 401)


class Hosts(Case):
    def test_allowed_hosts(self):
        c = self.client()
        c.set_cookie(auth.COOKIE, c.get_cookie(auth.COOKIE).value, domain="nas")
        get = lambda host: c.get("/api/ping", headers={"Host": host}).status_code
        self.assertEqual(get("evil.example"), 200)
        save = lambda hosts, host="nas:8787": c.put("/api/settings", json=dict(changes=dict(allowed_hosts=hosts)), headers={"Host": host})
        self.assertIn("lock yourself out", save(["other"]).json["fields"]["allowed_hosts"])
        self.assertIn("allowed_hosts", save(["http://nas"], "localhost").json["fields"])
        self.assertEqual(save(["NAS", "*.home.example"]).status_code, 200)
        self.assertEqual([get(x) for x in ("nas:8787", "nas", "audio.home.example", "localhost:8787", "127.0.0.1", "[::1]:8787")], [200] * 6)
        self.assertEqual([get(x) for x in ("evil.example", "nas.evil.example", "home.example", "[bad")], [400] * 4)


class Reasons(unittest.TestCase):
    def test_connection_problems_in_plain_words(self):
        import socket, urllib.error
        for e, expected in ((ConnectionRefusedError(111, "Connection refused"), "nothing answers at that address and port"), (TimeoutError(), "it took too long to answer"),
                            (socket.gaierror(-2, "Name or service not known"), "that name can't be found"), (OSError(113, "No route to host"), "No route to host")):
            self.assertEqual((connections.explain(e), connections.explain(urllib.error.URLError(e))), (expected, expected))
        self.assertEqual(connections.explain(ValueError("http://x/secret")), "ValueError")


class Updates(Case):
    def test_update_check(self):
        c = self.client()
        r = c.get("/api/updates").json
        self.assertEqual((r["changes"][0]["version"], r["newer"]), (config.VERSION, None))
        for answer, expected in ((b'[{"version": "99.0.0"}]', "99.0.0"), (b'[{"version": "1.0.0"}]', None)):
            with mock.patch.object(connections, "http", return_value=answer):
                self.assertEqual(c.post("/api/updates/check").json["newer"], expected)
        with mock.patch.object(connections, "http", return_value=b"<html>"):
            self.assertEqual(c.post("/api/updates/check").status_code, 502)  # says so instead of "nothing newer"
        self.assertEqual(c.get("/api/system").json["about"]["Version"], config.VERSION)


class PlexAddress(Case):
    def test_http_is_optional(self):
        with mock.patch.dict(os.environ, PLEX_URL="192.168.1.10:32400/"):
            self.assertEqual(config.get("plex_url"), "http://192.168.1.10:32400")
        self.assertEqual(config.save(dict(plex_url="plex:32400")), {})
        self.assertEqual(config.get("plex_url"), "http://plex:32400")
        self.assertIn("plex_url", config.save(dict(plex_url="file:///etc/passwd")))


if __name__ == "__main__":
    unittest.main()
