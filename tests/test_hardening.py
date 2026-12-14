"""What happens when something has been taken over: a media tool, a session, or a new install that a stranger finds first."""
import hashlib, json, os, stat, sys, time, unittest
from unittest import mock

from server import auth, config, connections, db, media, sandbox, web
from test_mendarr import PASSWORD, Case, make

ATTACK = r"""
import json, os, signal, socket, sys
given, out, victim, database, parent = sys.argv[1:]
def can(what):
    try:
        what()
        return True
    except OSError:
        return False
def tcp():
    socket.create_connection(("127.0.0.1", 9), 1)
def opens(path, mode="rb"):
    with open(path, mode) as f:
        f.read(1) if mode == "rb" else f.write(b"x")
print(json.dumps(dict(
    given=can(lambda: opens(given)), out=can(lambda: opens(out, "wb")), database=can(lambda: opens(database)), victim=can(lambda: opens(victim)),
    change_given=can(lambda: opens(given, "r+b")), change_victim=can(lambda: opens(victim, "r+b")), delete=can(lambda: os.remove(victim)),
    link=can(lambda: opens(os.path.join(os.path.dirname(given), "link.mkv"))), new=can(lambda: opens(victim + ".new", "wb")),
    look=can(lambda: os.listdir(os.path.dirname(victim))), passwords=can(lambda: opens("/etc/passwd")), memory=can(lambda: opens(f"/proc/{parent}/environ")),
    network=can(lambda: socket.socket().close()), local=can(lambda: socket.socket(socket.AF_UNIX).close()), stop=can(lambda: os.kill(int(parent), signal.SIGCONT)),
    keys=[k for k in os.environ if "KEY" in k or "TOKEN" in k or "MEDIA" in k])))
"""


@unittest.skipUnless(sandbox.LANDLOCK, "this computer's kernel has no Landlock")
class TakenOver(Case):
    def attack(self):
        given, victim = make(self.file("movies", "A", "a.mkv"), ["eng"]), make(self.file("movies", "B", "b.mkv"), ["eng"])
        out = self.file("movies", "A", "out")
        open(out, "w").close()
        link = self.file("movies", "A", "link.mkv")
        os.symlink(victim, link)
        with mock.patch.dict(os.environ, PLEX_TOKEN="secret", API_KEY="secret"):
            r = sandbox.run([sys.executable, "-c", ATTACK, given, out, victim, db._path, str(os.getpid())], [given, sys.prefix, *[p for p in sys.path if os.path.isdir(p) and "python3" in p]],
                            [out], text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(victim))
        return json.loads(r.stdout)

    def test_a_media_tool_reaches_only_its_own_files(self):
        found = self.attack()
        self.assertEqual({k for k, v in found.items() if v}, {"given", "out"}, found)

    def test_without_landlock_it_still_has_no_network_or_keys(self):
        with mock.patch.object(sandbox, "LANDLOCK", 0):
            found = self.attack_calls()
        self.assertEqual((found["network"], found["stop"], found["keys"]), (False, False, []))

    def attack_calls(self):
        with mock.patch.object(os.path, "isfile", return_value=True):  # nothing protects the other file then
            return self.attack()

    def test_an_unusual_disk_turns_it_off_only_for_that_disk(self):
        p = make(self.file("movies", "A", "a.mkv"), ["jpn", "eng"])
        with mock.patch.dict(sandbox._works, clear=True):
            media.probe(p)
            self.assertEqual(set(sandbox._works.values()), {True})
            with self.assertRaises(RuntimeError):
                media.run(["ffprobe", "-v", "error", p])  # nobody said that it may read this
            self.assertEqual((set(sandbox._works.values()), sandbox.state()), ({True}, "On"))  # a failing tool doesn't change that


class NewInstall(Case):
    def create(self, host="localhost", ip="127.0.0.1"):
        c = self.client(signed_in=False)
        return c.post("/api/setup", json=dict(username="cole", password=PASSWORD), headers={"Host": host}, environ_base={"REMOTE_ADDR": ip}).status_code

    def test_a_stranger_cannot_create_the_account(self):
        for host, ip in (("192.168.1.10:8787", "8.8.8.8"), ("mendarr.example.com", "192.168.1.5"), ("evil.example", "127.0.0.1"), ("8.8.8.8", "192.168.1.5"), ("192.168.1.10", "2606:4700::1")):
            self.assertEqual(self.create(host, ip), 403, (host, ip))
        self.assertTrue(auth.setup_needed())
        for host, ip in (("tower.local:8787", "192.168.1.5"), ("192.168.1.10:8787", "::ffff:192.168.1.5"), ("[fd00::1]:8787", "fd00::2"), ("tower", "100.64.0.3")):
            self.assertEqual(self.create(host, ip), 200, (host, ip))
            db.run("DELETE FROM users")
        config.save({"allowed_hosts": ["mendarr.example.com"]})  # the owner named it
        self.assertEqual(self.create("mendarr.example.com", "192.168.1.5"), 200)

    def test_easy_passwords(self):
        for bad in ("Password123!", "1234567890", "aaaaaaaaaaaa", "cole12345678", "qwertyuiop", "Mendarr2026!"):
            self.assertIn("easy", auth.problem_with("cole", bad) or "", bad)
        for good in (PASSWORD, "tr0ub4dor&3x", "maple river 42 stone"):
            self.assertIsNone(auth.problem_with("cole", good))

    def test_old_password_hashes_are_replaced(self):
        salt = bytes(16)
        old = f"scrypt${salt.hex()}${hashlib.scrypt(PASSWORD.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26).hex()}"
        db.run("INSERT INTO users(username, password) VALUES('cole', ?)", old)
        self.assertIsNone(auth.verify("cole", "wrong"))
        self.assertEqual(db.value("SELECT password FROM users"), old)
        for _ in range(2):
            self.assertTrue(auth.verify("cole", PASSWORD))
            self.assertTrue(db.value("SELECT password FROM users").startswith("scrypt3$"))

    def test_the_database_is_private(self):
        for name in ("", "-wal", "-shm"):
            self.assertEqual(stat.S_IMODE(os.stat(db._path + name).st_mode), 0o600, name)


class StolenSession(Case):
    def setUp(self):
        super().setUp()
        self.c = self.client()
        self.said = []
        patch = mock.patch.object(web, "alert", self.said.append)
        patch.start()
        self.addCleanup(patch.stop)

    def old(self):
        db.run("UPDATE sessions SET confirmed=?", time.time() - auth.CONFIRMED - 1)

    def test_what_needs_the_password(self):
        self.c.post("/api/tasks/backup", json={})
        name = self.c.get("/api/backups").json[0]["name"]
        config_before = db.rows("SELECT * FROM settings")
        db.run("INSERT INTO connections(id, name, type, events, config) VALUES(7, 'x', 'webhook', '[\"security\"]', '{\"url\": \"http://x\"}')")
        ways = [("GET", f"/api/backups/{name}", None), ("DELETE", f"/api/backups/{name}", None), ("POST", "/api/apikey", {}), ("GET", "/api/folders?path=/", None),
                ("DELETE", "/api/connections/7", None), ("PUT", "/api/connections/7", {}),
                *[("PUT", "/api/settings", dict(changes=ch)) for ch in (dict(media_dirs=["/"]), dict(allowed_networks=["1.2.3.4"]), dict(certificate_validation="local"),
                                                                       dict(proxy_enabled=True, proxy_host="evil"), dict(webhook_require_key=False), dict(backup_folder="x"))],
                ("PUT", "/api/settings", dict(reset=["allowed_hosts"]))]
        for confirmed in (None, time.time() - auth.CONFIRMED - 1, time.time() + 9999):
            db.run("UPDATE sessions SET confirmed=?", confirmed)
            for method, url, data in ways:
                r = self.c.open(url, method=method, json=data)
                self.assertEqual((r.status_code, r.json.get("confirm")), (403, True), (method, url, data))
        self.assertEqual(db.rows("SELECT * FROM settings"), config_before)
        self.assertEqual(self.c.put("/api/settings", json=dict(changes=dict(dry_run=True, media_dirs=config.get("media_dirs")))).status_code, 200)  # nothing that matters changes
        self.assertEqual(self.c.post("/api/confirm", json=dict(password="wrong wrong")).status_code, 400)
        self.assertEqual(self.c.get("/api/confirm").status_code, 403)
        self.assertEqual(self.c.post("/api/confirm", json=dict(password=PASSWORD)).status_code, 200)
        self.assertEqual(self.c.get(f"/api/backups/{name}").status_code, 200)
        self.assertEqual(self.c.get("/api/folders?path=/").status_code, 200)
        self.assertTrue(any("backup was downloaded" in m for m in self.said))

    def test_guessing_the_password_there_is_limited_too(self):
        self.old()
        codes = [self.c.post("/api/confirm", json=dict(password=f"wrong {i}")).status_code for i in range(7)]
        self.assertEqual(codes, [400] * 5 + [429] * 2)

    def test_the_user_hears_about_sign_ins(self):
        other = web.app.test_client()
        sign_in = lambda ip, password=PASSWORD: other.post("/api/login", json=dict(username="cole", password=password), headers={"X-Requested-With": "mendarr"}, environ_base={"REMOTE_ADDR": ip}).status_code
        self.assertEqual((sign_in("127.0.0.1"), self.said), (200, []))
        self.assertEqual((sign_in("10.0.0.7"), len(self.said)), (200, 1))
        self.assertEqual((sign_in("10.0.0.7"), len(self.said)), (200, 1))
        for i in range(9):  # one network, however many addresses it has
            last = sign_in(f"2001:db8:1:2::{i}", "wrong wrong")
        self.assertEqual((last, len(self.said), "keeps trying" in self.said[-1]), (429, 2, True))

    def test_other_sites_cannot_ask(self):
        self.assertEqual(self.c.get("/api/status", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.c.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 200)
        self.assertEqual(self.c.get("/api/status", headers={"Sec-Fetch-Site": "same-origin"}).status_code, 200)

    def test_addresses_that_hand_out_keys(self):
        for url in ("http://169.254.169.254/latest", "http://[fe80::1]/", "http://[::ffff:169.254.169.254]/", "http://100.100.100.200/"):
            with self.assertRaisesRegex(ValueError, "isn't allowed"):
                connections.http(url)


if __name__ == "__main__":
    unittest.main()
