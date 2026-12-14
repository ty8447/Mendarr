"""Log files, host, proxy and security settings, permissions, connections, categories and the languages of the interface."""
import glob, json, logging, os, re, socket, ssl, stat, subprocess, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from test_mendarr import Case, make
from server import backup, categories, config, connections, db, logfiles, media
import server.web as web

STATIC = web.STATIC


class Logs(Case):
    def setUp(self):
        super().setUp()
        logfiles.start()
        self.addCleanup(self.stop)
        self.log = logging.getLogger("mendarr")
        self.log.setLevel("INFO")

    def stop(self):
        logging.getLogger().removeHandler(logfiles.handler)
        logfiles.handler.close()
        logfiles.handler = None

    def text(self):
        return "".join(open(os.path.join(logfiles.folder(), f["name"]), encoding="utf-8").read() for f in logfiles.listing())

    def test_download_and_clear(self):
        self.log.info("hello\nforged line")
        c = self.client()
        r = c.get("/api/logfiles").json
        self.assertEqual([f["name"] for f in r["items"]], ["mendarr.txt"])
        got = c.get("/api/logfiles/mendarr.txt")
        self.assertIn("hello forged line", got.text)
        self.assertIn("attachment", got.headers["Content-Disposition"])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(logfiles.folder(), "mendarr.txt")).st_mode), 0o600)
        self.assertEqual(c.delete("/api/logfiles").status_code, 200)
        self.assertNotIn("hello", self.text())

    def test_only_log_files_can_be_downloaded(self):
        c = self.client()
        os.symlink(os.path.join(self.dir, "config", "state.db"), os.path.join(logfiles.folder(), "mendarr.7.txt"))
        for name in ("state.db", "..%2Fstate.db", "mendarr.7.txt", "mendarr.txt%00", "mendarr.txt.bak"):
            self.assertEqual(c.get(f"/api/logfiles/{name}").status_code, 404, name)
        self.assertEqual(self.client(signed_in=False).get("/api/logfiles").status_code, 401)
        self.assertEqual(self.client(signed_in=False).get("/api/logfiles/mendarr.txt").status_code, 401)

    def test_size_limit(self):
        for _ in range(1300):
            self.log.info("x" * 1000)
        files = logfiles.listing()
        self.assertEqual([f["name"] for f in files], ["mendarr.txt", "mendarr.1.txt"])
        self.assertLessEqual(max(f["size"] for f in files), 1024 * 1024)
        self.assertTrue(config.save({"log_size_limit": 11}))

    def test_removed_folder_leaves_the_files(self):
        a, b = self.file("movies"), self.file("private")
        make(self.file("movies", "A (2000)", "a.mkv"), ["eng"])
        hidden = make(self.file("private", "B (2000)", "b.mkv"), ["eng"])
        self.scan(media_dirs=[a, b])
        self.log.warning("could not read %s: oops", hidden)
        self.log.info("still here")
        try:
            raise RuntimeError(hidden)
        except RuntimeError:
            self.log.exception("unexpected error")
        self.assertIn("private", self.text())
        self.assertEqual(self.client().put("/api/settings", json={"changes": {"media_dirs": [a]}}).status_code, 200)
        self.assertNotIn("/private", self.text())
        self.assertIn("still here", self.text())


class Host(Case):
    def test_url_base(self):
        self.assertEqual(config.save({"url_base": "mendarr/"}), {})
        c = self.client()
        self.assertEqual(config.get("url_base"), "/mendarr")
        self.assertEqual(c.get("/mendarr").headers["Location"], "/mendarr/")
        for url in ("/mendarr/", "/mendarr/api/status", "/mendarr/static/app.js", "/api/status", "/"):
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertEqual(self.client(signed_in=False).get("/mendarr/api/status").status_code, 401)
        self.assertEqual(c.get("/mendarrx/api/status").status_code, 404)
        for bad in ("/api", "/a/../b", "//evil.example", "/a b", "/static/x"):
            if bad == "//evil.example":
                self.assertEqual(config.save({"url_base": bad}), {})
                self.assertEqual(config.get("url_base"), "/evil.example")  # a path, not another site
            else:
                self.assertIn("url_base", config.save({"url_base": bad}), bad)

    def test_allowed_networks(self):
        c = self.client()
        r = c.put("/api/settings", json={"changes": {"allowed_networks": ["10.0.0.0/8"]}})
        self.assertEqual((r.status_code, "lock yourself out" in r.json["fields"]["allowed_networks"]), (400, True))
        self.assertEqual(c.put("/api/settings", json={"changes": {"allowed_networks": ["10.0.0.0/8", "127.0.0.1"]}}).status_code, 200)
        away = dict(environ_base={"REMOTE_ADDR": "8.8.8.8"})
        for url in ("/", "/api/ping", "/static/app.js", "/api/summary?apikey=" + config.api_key()):
            self.assertEqual(c.get(url, **away).status_code, 403, url)
        self.assertEqual(c.post("/api/webhook?apikey=" + config.api_key(), json={}, **away).status_code, 403)
        self.assertEqual(c.get("/api/status", environ_base={"REMOTE_ADDR": "10.1.2.3"}).status_code, 200)
        # A forwarded address is only believed from a trusted proxy.
        self.assertEqual(c.get("/api/ping", environ_base={"REMOTE_ADDR": "8.8.8.8"}, headers={"X-Forwarded-For": "10.1.2.3"}).status_code, 403)
        self.assertEqual(config.save({"allowed_networks": ["10.0.0.0/8"]}), {})
        self.assertEqual((c.get("/api/ping").status_code, c.get("/api/status").status_code), (200, 403))  # the health check keeps working

    def test_trusting_a_proxy_cannot_lock_you_out(self):
        c = self.client()
        self.assertEqual(config.save({"allowed_networks": ["127.0.0.1"]}), {})
        r = c.put("/api/settings", json={"changes": {"trusted_proxies": ["127.0.0.1"]}}, headers={"X-Forwarded-For": "9.9.9.9"})
        self.assertIn("trusted_proxies", r.json["fields"])
        for bad in ("0.0.0.0/0", "::/0", "nonsense", "10.0.0.0/40"):
            self.assertIn("trusted_proxies", config.save({"trusted_proxies": [bad]}), bad)

    def test_way_back_in(self):
        self.assertEqual(config.save({"allowed_networks": ["10.0.0.1"], "allowed_hosts": ["nas"]}), {})
        c = web.app.test_client()
        self.assertEqual(c.get("/").status_code, 403)
        root = os.path.dirname(os.path.dirname(os.path.abspath(web.__file__)))
        subprocess.run([sys.executable, os.path.join(root, "mendarr.py"), "reset-access"], env={**os.environ, "STATE_DB": db._path}, check=True, capture_output=True)
        self.assertEqual((c.get("/").status_code, c.get("/api/status").status_code), (200, 401))

    def test_session_length_and_attempts(self):
        self.assertEqual(config.save({"session_hours": 1, "login_attempts": 3}), {})
        c = self.client()
        db.run("UPDATE sessions SET seen=seen-3700")
        self.assertEqual(c.get("/api/status").status_code, 401)
        codes = [c.post("/api/login", json=dict(username="cole", password="wrong")).status_code for _ in range(4)]
        self.assertEqual(codes, [401, 401, 401, 429])
        self.assertTrue(config.save({"login_attempts": 1000}))

    def test_backup_folder(self):
        make(self.file("A (2000)", "a.mkv"), ["eng"])
        home = os.path.join(self.dir, "config")
        self.assertEqual(config.save({"backup_folder": "safe"}), {})
        name = backup.create()
        self.assertTrue(os.path.isfile(os.path.join(home, "safe", name)))
        self.assertEqual(self.client().get(f"/api/backups/{name}").status_code, 200)
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(self.root, os.path.join(home, "sneaky"))
        for bad in ("..", ".", "logs", "posters/x", self.root, self.file("A (2000)"), "sneaky", "/etc", "/usr/lib", os.path.join(self.dir, "missing")):
            self.assertIn("backup_folder", config.save({"backup_folder": bad}), bad)
        self.assertEqual(config.save({"backup_folder": elsewhere}), {})
        target = os.path.join(elsewhere, ".mendarr-backup.part")
        victim = os.path.join(self.dir, "victim")
        open(victim, "w").write("precious")
        os.symlink(victim, target)  # planted by something else that can write there
        name = backup.create()
        self.assertEqual((open(victim).read(), [b["name"] for b in backup.listing()]), ("precious", [name]))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(elsewhere, name)).st_mode), 0o600)
        os.symlink(os.path.join(home, "state.db"), os.path.join(elsewhere, "mendarr_manual_v3.2.0_2026.01.01_00.00.00.zip"))
        self.assertIsNone(backup.path_of("mendarr_manual_v3.2.0_2026.01.01_00.00.00.zip"))
        # A folder that has become a media folder since is not used any more.
        config.save({"media_dirs": [self.root, elsewhere]})
        self.assertEqual(backup.folder(), os.path.join(home, "backups"))


class Permissions(Case):
    def test_rewritten_file(self):
        p = make(self.file("movies", "A (2000)", "A.mkv"), ["jpn", "eng"])
        q = make(self.file("movies", "B (2000)", "B.mkv"), ["eng"])
        os.chmod(p, 0o600), os.chmod(q, 0o600)
        self.scan(dry_run=False, set_permissions=True, chmod_files="640", chown_group=str(os.getegid()))
        self.drain()
        self.assertEqual([stat.S_IMODE(os.stat(x).st_mode) for x in (p, q)], [0o640, 0o600])  # untouched files keep theirs
        self.assertTrue(config.save({"chmod_files": "777"}))
        self.assertIn("chown_group", config.save({"chown_group": "no-such-group"}))

    def test_group_that_is_out_of_reach(self):
        with mock.patch.object(os, "geteuid", return_value=99), mock.patch.object(os, "getegid", return_value=100), mock.patch.object(os, "getgroups", return_value=[100]):
            self.assertIn("PGID", config.save({"chown_group": "0"})["chown_group"])

    def test_minimum_free_space(self):
        p = make(self.file("movies", "A (2000)", "A.mkv"), ["jpn", "eng"])
        before = open(p, "rb").read()
        self.scan(dry_run=False, min_free_space_gb=100_000)
        self.drain()
        self.assertEqual((self.status(p), open(p, "rb").read() == before), ("error", True))


class Recorder(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        self.send_response(self.server.code)
        self.end_headers()
        self.wfile.write(self.server.answer)

    do_GET = do_POST

    def do_CONNECT(self):
        self.server.seen.append((self.command, self.path, dict(self.headers), b""))
        self.send_error(self.server.code)

    def log_message(self, *a):
        pass


def recorder(test, code=200, answer=b"{}"):
    s = HTTPServer(("127.0.0.1", 0), Recorder)
    s.seen, s.code, s.answer = [], code, answer
    threading.Thread(target=s.serve_forever, daemon=True).start()
    test.addCleanup(s.server_close)
    test.addCleanup(s.shutdown)
    s.url = f"http://127.0.0.1:{s.server_port}"
    return s


SAMPLES = {
    "apprise": dict(url="http://10.0.0.1", key="abc"), "discord": dict(url="https://discord.com/api/webhooks/1/x"),
    "email": dict(server="smtp.example.com", username="me", password="pw", sender="a@example.com", to="b@example.com, c@example.com"),
    "gotify": dict(url="http://10.0.0.1", token="tok"), "join": dict(key="k"), "kodi": dict(url="http://10.0.0.1", username="kodi", password="pw"),
    "mailgun": dict(key="k", domain="mg.example.com", sender="a@example.com", to="b@example.com"), "notifiarr": dict(key="k" * 20, channel="123456789"),
    "ntfy": dict(url="https://ntfy.sh/t", token="tk"), "prowl": dict(key="k"), "pushbullet": dict(token="t"), "pushcut": dict(name="My note", key="k"),
    "pushover": dict(token="t", user="u"), "pushsafer": dict(key="k"), "sendgrid": dict(key="k", sender="a@example.com", to="b@example.com"),
    "signal": dict(url="http://10.0.0.1", number="+15550001111", to="+15550002222"), "simplepush": dict(key="k"), "slack": dict(url="https://hooks.slack.com/x"),
    "telegram": dict(token="123:" + "a" * 30, chat_id="5"), "webhook": dict(url="http://10.0.0.1/x")}


class Connections(Case):
    def ready(self, kind, **more):
        return connections.validate(dict(type=kind, name="n", events=["fixed"], config={**SAMPLES[kind], **more}))[3]

    def test_every_type_sends(self):
        self.assertEqual(set(SAMPLES), set(connections.TYPES))
        config.save({"application_url": "http://nas:8787", "instance_name": "Home"})
        for kind in SAMPLES:
            if kind == "email":
                continue
            with mock.patch.object(connections, "http", return_value=b'{"status": 1, "success": true}') as http:
                connections.deliver(kind, self.ready(kind), "fixed", "Fixed <b>&")
            url, data = http.call_args[0][0], http.call_args[0][1] if len(http.call_args[0]) > 1 else b""
            self.assertTrue(url.startswith("http"), kind)
            self.assertIn(b"Fixed", (data or url.encode()), kind)
            for secret in (k for k, f in connections.TYPES[kind][1].items() if f.secret and k != "url"):
                value = SAMPLES[kind].get(secret)
                sent = json.dumps([url, (data or b"").decode(), {k: str(v) for k, v in (http.call_args[0][2] if len(http.call_args[0]) > 2 else {}).items()}])
                self.assertTrue(not value or value in sent or "Basic" in sent, (kind, secret))
        with mock.patch.object(connections, "http", return_value=b"") as http:
            connections.deliver("slack", self.ready("slack"), "fixed", "<!channel> a&b")
        self.assertIn("&lt;!channel&gt; a&amp;b", json.loads(http.call_args[0][1])["text"])

    def test_a_refusal_in_the_text_counts(self):
        s = recorder(self, answer=b'{"jsonrpc": "2.0", "id": 1, "error": "Method not found"}')
        r = self.client().post("/api/connections/test", json=dict(type="kodi", name="k", events=[], config=dict(url=s.url)))
        self.assertEqual((r.status_code, "Method not found" in r.json["error"]), (400, True))

    def test_email(self):
        with mock.patch.object(connections.smtplib, "SMTP") as smtp:
            connections.deliver("email", self.ready("email"), "failed", "Could not fix it")
        server = smtp.return_value.__enter__.return_value
        self.assertEqual([c[0] for c in server.method_calls], ["starttls", "login", "send_message"])
        m = server.send_message.call_args[0][0]
        self.assertEqual((m["To"], m["Subject"]), ("b@example.com, c@example.com", "Mendarr: Fix Failed"))
        self.assertEqual(server.starttls.call_args[1]["context"].verify_mode, ssl.CERT_REQUIRED)
        for bad in (dict(to="b@example.com\nBcc: x@example.com"), dict(sender="a@example.com, b@example.com"), dict(encryption="none"), dict(port="99999"), dict(server="http://x")):
            with self.assertRaises(ValueError, msg=bad):
                self.ready("email", **bad)

    def test_saved_secrets_stay_with_their_address(self):
        c = self.client()
        for kind, change in (("gotify", dict(url="http://evil.example")), ("kodi", dict(url="http://evil.example")), ("email", dict(server="evil.example")),
                             ("email", dict(encryption="none")), ("ntfy", dict(url="https://evil.example/t")), ("signal", dict(url="http://evil.example"))):
            full = {**SAMPLES[kind], **(dict(username="u", password="p") if kind == "signal" else {})}
            self.assertEqual(c.post("/api/connections", json=dict(type=kind, name="n", events=[], config=full)).status_code, 200)
            item = c.get("/api/connections").json["items"][-1]
            hidden = [k for k, f in connections.TYPES[kind][1].items() if f.secret]
            self.assertFalse(any(item["config"][k] for k in hidden), kind)
            for url, send in ((f"/api/connections/{item['id']}/test", c.post), (f"/api/connections/{item['id']}", c.put)):
                r = send(url, json={**item, "config": {**item["config"], **change}})
                self.assertEqual((r.status_code, "again" in r.json["error"] or "encryption" in r.json["error"]), (400, True), (kind, change, r.json))
            self.assertEqual(c.put(f"/api/connections/{item['id']}", json=item).status_code, 200, kind)  # nothing changed
            c.delete(f"/api/connections/{item['id']}")

    def test_old_connection_without_the_new_fields(self):
        db.run("INSERT INTO connections(name, type, events, config) VALUES('n','ntfy','[\"fixed\"]','{\"url\": \"http://127.0.0.1:1/x\"}')")
        with mock.patch.object(connections, "http") as http:
            connections.notify("fixed", "hi")
        self.assertEqual(http.call_count, 1)

    def test_restored_and_update(self):
        sent = []
        with mock.patch.object(connections, "notify", lambda e, m: sent.append((e, m))):
            with mock.patch("server.engine.health", return_value=[dict(level="warning", message="Plex: down", fix="Look")]):
                self.engine.report_health()
            with mock.patch("server.engine.health", return_value=[]):
                self.engine.report_health()
            with mock.patch.object(connections, "http", return_value=b'[{"version": "99.0.0"}]'):
                self.engine.look_for_update()
                self.engine.look_for_update()
        self.assertEqual([e for e, _ in sent], ["health", "restored", "update"])


class Proxy(Case):
    def local(self, yes):
        return mock.patch.object(connections, "is_local", side_effect=lambda host: host in yes)

    def test_only_the_internet_over_https_goes_through_it(self):
        s = recorder(self, code=407)
        self.assertEqual(config.save(dict(proxy_enabled=True, proxy_host="127.0.0.1", proxy_port=s.server_port, proxy_username="me", proxy_password="p@ss:1", proxy_ignored=["*.direct.example"])), {})
        with self.local(()):
            with self.assertRaises(Exception) as e:
                connections.http("https://api.example.com/bot123/send", b"secret text", {"X-Plex-Token": "tok"}, 5)
        (how, where, headers, _), = s.seen
        self.assertEqual((how, where), ("CONNECT", "api.example.com:443"))
        self.assertIn("Proxy-Authorization", headers)
        self.assertNotIn("X-Plex-Token", headers)  # the proxy sees where it goes, nothing else
        self.assertIn("proxy rejected", connections.explain(e.exception))
        with self.local(("nas.example",)):
            for url in ("http://api.example.com/x", "https://a.direct.example/x", "https://nas.example/x"):
                self.assertIsNone(connections.proxy_for(url), url)
        plain = recorder(self)
        connections.http(plain.url + "/x", timeout=5)
        self.assertEqual((len(plain.seen), len(s.seen)), (1, 1))

    def test_password_is_kept_safe(self):
        self.assertEqual(config.save(dict(proxy_enabled=True, proxy_host="proxy", proxy_username="me", proxy_password="hunter2hunter2")), {})
        self.assertNotIn("hunter2", self.client().get("/api/settings").text)
        self.assertIn("proxy_host", config.save({"proxy_host": "evil.example"}))
        self.assertIn("proxy_host", config.save({"proxy_port": 1}))
        self.assertEqual(config.save({"proxy_username": "", "proxy_host": "other"}), {})
        self.assertEqual(config.get("proxy_password"), "")
        self.assertIn("proxy_host", config.save({"proxy_host": ""}))

    def test_what_counts_as_local(self):
        for host in ("sonarr", "nas.local", "192.168.1.5", "10.0.0.1", "127.0.0.1", "::1", "fe80::1"):
            self.assertTrue(connections.is_local(host), host)
        for host in ("8.8.8.8", "2606:4700::1111", "999.1.1.1"):
            self.assertFalse(connections.is_local(host), host)
        with mock.patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("192.168.1.2", 0)), (0, 0, 0, "", ("8.8.8.8", 0))]):
            self.assertFalse(connections.is_local("mixed.example"))

    def test_certificates(self):
        self.assertEqual(connections.tls("nas.local").verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(config.save({"certificate_validation": "local"}), {})
        self.assertEqual(connections.tls("nas.local").verify_mode, ssl.CERT_NONE)
        self.assertEqual(connections.tls("8.8.8.8").verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(config.save({"certificate_validation": "disabled"}))


class Courses(Case):
    def describe(self, path, root="/data/media/courses"):
        d = media.describe(path, [root])
        return d["name"], d["kind"], d["season"], d["chapter"]

    def test_only_courses(self):
        at = "/data/media/courses/After Effects/"
        self.assertEqual(self.describe(at + "10. Rotoscoping/1  Make a Selection.mp4"), ("After Effects", "show", 10, "10. Rotoscoping"))
        self.assertEqual(self.describe(at + "03 - Light/02 - Shadows.mp4"), ("After Effects", "show", 3, "03 - Light"))
        self.assertEqual(self.describe(at + "11. Screens/4  CC 2019 Update Mocha.mp4")[3], "11. Screens")
        self.assertEqual(self.describe(at + "11. Screens/5  What is new in 2020.mp4")[3], "11. Screens")
        for path, name in (("/data/media/courses/Bond/1. Dr No/01.Dr.No.1962.1080p.mkv", "1. Dr No"), (at + "10. Rotoscoping/Notes.mp4", "10. Rotoscoping"), ("/data/media/courses/10. Rotoscoping/1 a.mp4", "10. Rotoscoping"),
                           ("/data/media/courses/Bond/01. Dr No (1962)/01 Dr No.mkv", "01. Dr No"), ("/data/media/courses/Bond/1. Dr No/007 Dr No (1962).mkv", "1. Dr No"),
                           ("/data/media/courses/movies/10. Film/1 a.mkv", "10. Film"), ("/data/media/courses/Shows/9-1-1 (2018)/9-1-1 S01E01.mkv", "9-1-1")):
            got = self.describe(path)
            self.assertEqual((got[0], got[3]), (name, None), path)

    def test_chapters_become_one_title(self):
        # The year in a lesson's name kept it apart in 3.3.0.
        files = {k: make(self.file("After Effects", *k.split("/")), ["eng"]) for k in ("2. Basics/1 Intro.mkv", "2. Basics/10 End.mkv", "2. Basics/2 Next.mkv", "10. Masks/1 CC 2019 Mask.mkv", "Welcome.mkv")}
        self.scan()
        c = self.client()
        shown = lambda: [(t["name"], t["kind"], t["files"]) for t in c.get("/api/titles").json["items"]]
        self.assertEqual(shown(), [("After Effects", "show", 5)])
        one = c.get("/api/titles/%d" % c.get("/api/titles").json["items"][0]["id"]).json
        self.assertEqual(one["chapters"], {"2": "2. Basics", "10": "10. Masks"})
        self.assertEqual([f["name"] for f in one["files"]], ["1 Intro.mkv", "2 Next.mkv", "10 End.mkv", "1 CC 2019 Mask.mkv", "Welcome.mkv"])
        # How 3.2 stored it: a title per chapter, one of them not monitored.
        with db.transaction():
            for n, name in ((2, "2. Basics"), (10, "10. Masks")):
                t = db.run("INSERT INTO titles(path, name, kind, monitored, languages) VALUES(?,?,'movie',?,?)", self.file("After Effects", name), name, int(n == 2), '["ger"]').lastrowid
                db.run("UPDATE media SET title_id=?, season=NULL WHERE season=?", t, n)
                db.run("INSERT INTO jobs(path, title_id, state, source) VALUES(?,?,'done','scan')", self.file("After Effects", name, "1 x.mkv"), t)
            db.run("DELETE FROM media WHERE path=?", files["Welcome.mkv"])
            db.run("DELETE FROM titles WHERE name='After Effects'")
        self.assertEqual(len(shown()), 2)
        self.engine.enforce_folders()
        self.assertEqual(shown(), [("After Effects", "show", 4)])
        t = db.one("SELECT * FROM titles WHERE name='After Effects'")
        self.assertEqual((t["monitored"], t["languages"], t["seasons_off"]), (1, '["ger"]', "[10]"))
        self.assertEqual(db.value("SELECT monitored FROM media WHERE path=?", files["10. Masks/1 CC 2019 Mask.mkv"]), 0)
        self.assertEqual((db.value("SELECT COUNT(*) FROM titles"), db.value("SELECT COUNT(*) FROM jobs WHERE title_id=?", t["id"])), (1, 2))
        self.engine.run_scan()
        self.assertEqual(shown(), [("After Effects", "show", 5)])
        with db.transaction():  # one lesson left behind next to the course, as 3.3.0 did
            t2 = db.run("INSERT INTO titles(path, name, kind) VALUES(?,'10. Masks','movie')", self.file("After Effects", "10. Masks")).lastrowid
            db.run("UPDATE media SET title_id=?, season=NULL WHERE path=?", t2, files["10. Masks/1 CC 2019 Mask.mkv"])
        self.engine.enforce_folders()
        self.assertEqual(shown(), [("After Effects", "show", 5)])
        self.assertEqual(db.value("SELECT languages FROM titles WHERE id=?", t["id"]), '["ger"]')


class Categories(Case):
    def setUp(self):
        super().setUp()
        make(self.file("movies", "Alpha (2000)", "a.mkv"), ["eng"])
        make(self.file("broadway", "Cats (1998)", "c.mkv"), ["eng"])
        make(self.file("broadway2", "Other (1998)", "o.mkv"), ["eng"])
        make(self.file("courses", "Cooking", "Season 01", "x.S01E01.mkv"), ["eng"])
        self.scan(media_dirs=[self.file(x) for x in ("movies", "broadway", "broadway2", "courses")])
        self.c = self.client()

    def names(self, query):
        return [t["name"] for t in self.c.get("/api/titles?" + query).json["items"]]

    def test_tabs_from_folders(self):
        b = self.c.post("/api/categories", json=dict(name="Broadway", folders=[self.file("broadway") + "/"], separate=True)).json["id"]
        both = self.c.post("/api/categories", json=dict(name="Both", folders=[self.file("broadway"), self.file("courses")])).json["id"]
        self.assertEqual(self.names(f"category={b}"), ["Cats"])  # and not broadway2
        self.assertEqual(self.names(f"category={both}"), ["Cats", "Cooking"])
        self.assertEqual(self.names("kind=movie"), ["Alpha", "Other"])
        self.assertEqual(self.names("kind=show"), ["Cooking"])
        self.assertEqual(len(self.names("")), 4)
        self.assertEqual(self.names("category=999"), [])
        r = self.c.get(f"/api/titles?category={b}").json
        self.assertEqual((r["filters"]["all"]["titles"], r["letters"]), (1, {"C": 0}))
        self.c.post("/api/categories/order", json=dict(ids=[both, b]))
        self.assertEqual([x["name"] for x in self.c.get("/api/categories").json if not x["kind"]], ["Both", "Broadway"])
        self.assertEqual(self.c.put(f"/api/categories/{b}", json=dict(name="Shows", folders=[self.file("courses")], separate=False)).status_code, 200)
        self.assertEqual(self.names(f"category={b}"), ["Cooking"])
        self.assertEqual(self.c.delete(f"/api/categories/{b}").status_code, 200)

    def test_never_outside_the_root_folders(self):
        for folders in ([], ["/"], ["/etc"], [self.root], [self.file("broadway", "..", "..")], ["broadway"], [5], "x"):
            r = self.c.post("/api/categories", json=dict(name="X", folders=folders))
            self.assertEqual(r.status_code, 400, folders)
        for name in ("", "x" * 41, "a\nb", None):
            self.assertEqual(self.c.post("/api/categories", json=dict(name=name, folders=[self.file("broadway")])).status_code, 400, name)
        found = [f["path"] for f in self.c.get("/api/categories/folders").json]
        self.assertEqual(found, sorted(self.file(x) for x in ("movies", "broadway", "broadway2", "courses")))
        self.assertEqual(self.client(signed_in=False).get("/api/categories/folders").status_code, 401)

    def test_removed_root_folder_leaves_its_category(self):
        save = lambda name, *f: self.c.post("/api/categories", json=dict(name=name, folders=[self.file(x) for x in f]))
        save("Broadway", "broadway"), save("Both", "broadway", "courses")
        self.assertEqual(save("both", "courses").status_code, 400)  # the name is taken
        self.c.put("/api/settings", json={"changes": {"media_dirs": [self.file("movies"), self.file("courses")]}})
        self.assertEqual([(c["name"], c["folders"]) for c in categories.all() if not c["kind"]], [("Both", [self.file("courses")])])

    def test_movies_and_tv_shows_can_be_linked(self):
        movies, shows = self.c.get("/api/categories").json
        self.assertEqual([movies["name"], movies["folders"], shows["name"]], ["Movies", [], "TV Shows"])
        link = lambda *f: self.c.put(f"/api/categories/{movies['id']}", json=dict(folders=[self.file(x) for x in f])).status_code
        self.assertEqual(link("movies", "courses"), 200)
        self.assertEqual(self.names("kind=movie"), ["Alpha", "Cooking"])  # what is in the folders, whatever kind it is
        self.assertEqual(self.names("kind=show"), ["Cooking"])
        self.assertEqual(self.c.put(f"/api/categories/{movies['id']}", json=dict(folders=["/etc"])).status_code, 400)
        # A separate tab stays out, unless it is linked on purpose.
        self.c.post("/api/categories", json=dict(name="Own", folders=[self.file("movies", "Alpha (2000)"), self.file("broadway")], separate=True))
        self.assertEqual(self.names("kind=movie"), ["Cooking"])
        self.assertEqual(link("broadway"), 200)
        self.assertEqual(self.names("kind=movie"), ["Cats"])
        self.c.put("/api/settings", json={"changes": {"media_dirs": [self.file("movies")]}})  # back to every movie
        self.assertEqual(categories.all()[0]["folders"], [])
        self.assertEqual(self.c.delete(f"/api/categories/{movies['id']}").status_code, 200)
        self.assertEqual([c["name"] for c in categories.all()][:2], ["Movies", "TV Shows"])  # these two always stay
        self.assertEqual(self.c.post("/api/categories", json=dict(name="movies", folders=[self.file("movies")])).status_code, 400)
        self.c.post("/api/categories/order", json=dict(ids=[shows["id"], movies["id"]]))
        db.init(db._path)
        self.assertEqual([c["kind"] for c in categories.all() if c["kind"]], ["show", "movie"])

    def test_every_sort(self):
        for sort in web.SORTS:
            for way in ("asc", "desc"):
                self.assertEqual(len(self.names(f"sort={sort}&dir={way}")), 4, sort)
        db.run("UPDATE titles SET original='jpn' WHERE name='Cats'")
        db.run("UPDATE titles SET original='dut' WHERE name='Alpha'")
        self.assertEqual(self.names("sort=original")[:2], ["Alpha", "Cats"])
        self.assertEqual(self.names("sort=original&dir=desc")[:2], ["Cats", "Alpha"])  # unknown stays last
        self.assertEqual(self.names("sort=path")[0], "Cats")


class Languages(Case):
    def test_files_are_complete(self):
        files = glob.glob(os.path.join(STATIC, "lang", "*.json"))
        self.assertGreaterEqual(len(files), 3)
        everything = [json.load(open(f, encoding="utf-8")) for f in files]
        for path, words in zip(files, everything):
            self.assertEqual(set(words), set(everything[0]), path)
            for key, text in words.items():
                self.assertTrue(text.strip(), (path, key))
                if key != "_name":
                    self.assertEqual(len(re.findall(r"\{\d?\}", text)), key.count("{}"), (path, key))
                    self.assertEqual((key[:1] == " ", key[-1:] == " "), (text[:1] == " ", text[-1:] == " "), (path, key))

    def test_marked_text_is_translated(self):
        words = json.load(open(glob.glob(os.path.join(STATIC, "lang", "*.json"))[0], encoding="utf-8"))
        for path in glob.glob(os.path.join(STATIC, "*.js")):
            code = open(path, encoding="utf-8").read()
            for text in re.findall(r'\btr\("((?:[^"\\]|\\.)+)"\)', code) + re.findall(r'(?:tool|fieldset|modal)\((?:"[a-z]+", )?"([A-Z][^"]+)"', code):
                self.assertIn(text.replace('\\"', '"'), words, path)

    def test_choosing_one(self):
        c = self.client()
        codes = c.get("/api/settings").json["ui_languages"]
        self.assertIn("en", codes)
        for code in codes:
            self.assertEqual(config.save({"ui_language": code}), {})
            if code != "en":
                self.assertEqual(self.client(signed_in=False).get(f"/static/lang/{code}.json").status_code, 200)
        self.assertTrue(config.save({"ui_language": "../../x"}))


if __name__ == "__main__":
    unittest.main()
