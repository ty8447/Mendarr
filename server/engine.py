"""Finds files, decides what needs fixing, and works through the queue one remux at a time."""
import collections, glob, http.client, json, logging, os, queue, shutil, stat, threading, time, urllib.parse

from . import backup, config, connections, db, media

log = logging.getLogger("audiofix")
MAX_TRIES = 3
PRIORITY = {"scan": 0, "webhook": 1, "manual": 2}


class LogBuffer(logging.Handler):
    """Keeps recent log lines for the Logs page."""
    def __init__(self):
        super().__init__()
        self.lines = collections.deque(maxlen=1000)

    def emit(self, r):
        self.lines.append(dict(time=r.created, level=r.levelname.lower(), message=r.getMessage()))

    def forget(self, paths):
        with self.lock:
            keep = [l for l in self.lines if not any(p in l["message"] for p in paths)]
            self.lines.clear()
            self.lines.extend(keep)


log_buffer = LogBuffer()


def plex(path, url=None, token=None, raw=False, timeout=30):
    url, token = url or config.get("plex_url"), token or config.get("plex_token")
    body = connections.http(url + path, headers={"Accept": "*/*" if raw else "application/json", "X-Plex-Token": token}, timeout=timeout)
    return body if raw else (json.loads(body) if body.strip().startswith(b"{") else {})


def plex_ready():
    return bool(config.get("plex_url") and config.get("plex_token"))


def health():
    """Things that need the user's attention: [{level, message, fix}]."""
    out = []
    add = lambda level, message, fix: out.append(dict(level=level, message=message, fix=fix))
    for tool in ("mkvmerge", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            add("error", f"{tool} is not installed", "Use the published container image, which includes it.")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        add("info", "The app runs as root", "Remove PUID=0 from the container, or set PUID and PGID to the owner of your media.")
    for d in config.get("media_dirs"):
        if config.system_folder(d):
            add("error", f"Root folder {d} belongs to the container itself and is ignored", "Choose the folder that holds your media in Settings > Media Management.")
        elif not os.path.isdir(d):
            add("error", f"Root folder {d} doesn't exist in the container", "Check the volume mapping, or remove the folder in Settings > Media Management.")
        elif not os.access(d, os.W_OK):
            add("error", f"Root folder {d} is read-only", "Map it read/write and check PUID and PGID.")
    if engine.plex_error:
        add("warning", f"Plex: {engine.plex_error}", "Test the connection in Settings > Connect.")
    if not config.get("webhook_require_key"):
        add("warning", "The Sonarr/Radarr webhook accepts requests without a key",
            "Copy the address from Settings > Connect into Sonarr and Radarr, then turn on Require API Key.")
    if config.get("dry_run"):
        add("info", "Dry run is on, so nothing is fixed automatically", "Turn it off in Settings > Media Management when the library looks right.")
    return out


class Engine:
    def __init__(self):
        self.wake, self.scan_now, self.stop = threading.Event(), threading.Event(), threading.Event()
        self.folders_changed = threading.Event()
        self.intake = queue.Queue(maxsize=20000)  # (path, source) to look at right away
        self.pending, self.pending_lock = set(), threading.Lock()
        self.current = None          # live progress of the running remux
        self.cancel_id = None
        self.scan = dict(running=False, done=0, total=0, path=None, started=None, last=None, next=None)
        self.plex_error = None
        self.art_index, self.art_due, self.art_now = {}, 0, threading.Event()
        self.fixed_names, self.failed_names = [], []  # since the queue was last empty, for notifications
        self.ran = {}                # task name: (started, seconds it took)
        self.reported = None         # health problems already notified about
        self.plex_dirs = set()
        self.eval_lock = threading.RLock()

    # ---- looking at files ----

    def submit(self, path, source):
        """Look at a file soon. Repeats of a waiting request are dropped, so requests can't pile up."""
        with self.pending_lock:
            if (path, source) in self.pending:
                return
            try:
                self.intake.put_nowait((path, source))
                self.pending.add((path, source))
            except queue.Full:
                log.warning("too many files are waiting to be checked; the next scan will pick up the rest")

    def _drop(self, media_ids):
        """Forget files, inside a transaction. A fix that is running on one of them is stopped; the original stays."""
        cur = self.current
        for i in media_ids:
            if cur and cur["media_id"] == i:
                self.cancel_id = cur["id"]
            db.run("DELETE FROM jobs WHERE media_id=? AND state IN ('queued','running')", i)
            db.run("DELETE FROM media WHERE id=?", i)

    def enforce_folders(self):
        """Erase everything known about files outside the root folders. Runs at startup, as soon as the folders change and
        before every scan. record() refuses such files too, so the database never holds any."""
        with db.transaction():
            roots = config.roots()
            outside = lambda table: [r for r in db.rows(f"SELECT id, path FROM {table}") if not config.inside(r["path"], roots)]
            gone = outside("media")
            self._drop([r["id"] for r in gone])
            for r in outside("jobs"):  # history
                db.run("DELETE FROM jobs WHERE id=?", r["id"])
            titles = [r["id"] for r in outside("titles") if not db.value("SELECT 1 FROM media WHERE title_id=?", r["id"])]
            for i in titles:
                db.run("DELETE FROM titles WHERE id=?", i)
        for i in titles:
            for poster in glob.glob(os.path.join(glob.escape(os.path.dirname(os.path.abspath(db._path))), "posters", f"{i}-*.jpg")):
                os.remove(poster)
        if gone:
            log_buffer.forget([r["path"] for r in gone])
            log.info("removed %d files outside the root folders from the library", len(gone))

    def record(self, path, st, info, error=None):
        """Store what we know about a file and return its id, or None if its folder isn't watched (any more)."""
        d = media.describe(path, config.roots())
        now = time.time()
        with db.transaction():
            if not config.inside(path, config.roots()):  # checked in the transaction: the folders may have just changed
                return None
            db.run("INSERT INTO titles(path, name, year, kind, added) VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                   "name=excluded.name, year=excluded.year, kind=excluded.kind", d["title_path"], d["name"], d["year"], d["kind"], now)
            title = db.value("SELECT id FROM titles WHERE path=?", d["title_path"])
            db.run("INSERT INTO media(path, added) VALUES(?, ?) ON CONFLICT(path) DO NOTHING", path, now)
            db.run("UPDATE media SET title_id=?, season=?, episode=?, size=?, mtime=?, nlink=?, checked=? WHERE path=?",
                   title, d["season"], d["episode"], st.st_size, st.st_mtime, st.st_nlink, now, path)
            if error:
                db.run("UPDATE media SET status='error', detail=?, tries=tries+1 WHERE path=?", error[:500], path)
            else:
                db.run("UPDATE media SET tracks=?, duration=? WHERE path=?", json.dumps(info["tracks"]), info["duration"], path)
            return db.value("SELECT id FROM media WHERE path=?", path)

    def look(self, path, source="scan", force=False):
        """Check one file if it is new, changed or due a retry, then queue a fix if it needs one."""
        try:
            path.encode()
        except UnicodeEncodeError:
            log.warning("skipped a file whose name is not valid UTF-8: %r", path)
            return
        row = db.one("SELECT * FROM media WHERE path=?", path)
        if not config.allowed(path):  # for example a link that leads out of the root folders
            if row:
                with db.transaction():
                    self._drop([row["id"]])
            return
        try:
            st = os.stat(path)
        except OSError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        if row and db.value("SELECT 1 FROM jobs WHERE media_id=? AND state='running'", row["id"]):
            return
        if source == "scan" and not force and time.time() - st.st_mtime < config.get("min_file_age_minutes") * 60:
            return  # may still be copying
        changed = not row or (row["size"], row["mtime"]) != (st.st_size, st.st_mtime)
        if row and changed:
            db.run("UPDATE media SET manual=0, tries=0 WHERE id=?", row["id"])
        elif row and force:
            db.run("UPDATE media SET tries=0 WHERE id=?", row["id"])
        retry = row and row["status"] == "error" and row["tries"] < MAX_TRIES
        if changed or force or retry or not row["tracks"]:
            if row and row["status"] == "error" and not (changed or force or retry):
                return  # unreadable file that already used up its retries
            try:
                info = media.probe(path)
            except Exception as e:
                log.error("%s: %s", path, e)
                self.record(path, st, None, str(e))
                return
            row = {"id": self.record(path, st, info)}
            if row["id"] is None:
                return
        elif row["status"] == "error":
            return
        elif row["nlink"] != st.st_nlink:
            db.run("UPDATE media SET nlink=? WHERE id=?", st.st_nlink, row["id"])
        self.evaluate([row["id"]], source, include_errors=True)

    def evaluate(self, ids=None, source="scan", title=None, include_errors=False):
        """Re-decide the status of known files from stored track lists; never reads the media itself."""
        with self.eval_lock:
            preferred, dry, skip = config.get("preferred_languages"), config.get("dry_run"), config.get("skip_hardlinked")
            sql = ("SELECT m.*, t.languages, t.monitored AS title_monitored, t.name FROM media m JOIN titles t ON t.id=m.title_id "
                   "WHERE m.tracks IS NOT NULL")
            found = ([db.one(sql + " AND m.id=?", i) for i in ids] if ids is not None else
                     db.rows(sql + " AND m.title_id=?", title) if title is not None else db.rows(sql))
            queued = 0
            with db.transaction():
                for m in filter(None, found):
                    if m["status"] == "error" and not include_errors:
                        continue
                    status, order = media.plan(json.loads(m["tracks"]), json.loads(m["languages"] or "null") or preferred)
                    if m["manual"]:
                        status = "manual"
                    elif status == "needs_fix" and skip and (m["nlink"] or 1) > 1:
                        status = "hardlinked"
                    if status != m["status"] or m["detail"]:
                        db.run("UPDATE media SET status=?, detail=NULL WHERE id=?", status, m["id"])
                    if status == "needs_fix" and not dry and m["monitored"] and m["title_monitored"] and m["tries"] < MAX_TRIES:
                        queued += self._enqueue(m, source)
                    else:
                        db.run("DELETE FROM jobs WHERE media_id=? AND state='queued' AND source!='manual'", m["id"])
            if queued:
                self.wake.set()
            return queued

    def _enqueue(self, m, source, request=None):
        label = m["name"]
        if m["episode"] is not None:
            label += f" S{m['season'] or 0:02d}E{m['episode']:02d}"
        return db.run("INSERT OR IGNORE INTO jobs(media_id, path, label, title_id, state, source, priority, request, size, before, created) "
                      "VALUES(?,?,?,?,'queued',?,?,?,?,?,?)", m["id"], m["path"], label, m["title_id"], source, PRIORITY[source],
                      json.dumps(request) if request else None, m["size"], media.langs_of(json.loads(m["tracks"])), time.time()).rowcount

    def request_fix(self, media_id, order=None, languages=None):
        """A person pressed Fix: queue it whatever dry run, monitoring or hardlinks say."""
        m = db.one("SELECT m.*, t.name, t.languages FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", media_id)
        if not m or not m["tracks"]:
            raise ValueError("This file hasn't been read yet. Scan it first.")
        tracks = json.loads(m["tracks"])
        if order is None:
            status, audio = media.plan(tracks, json.loads(m["languages"] or "null") or config.get("preferred_languages"))
            if status != "needs_fix":
                raise ValueError("This file doesn't need fixing.")
            request = {"auto": True}
        else:
            ids = {t["id"] for t in media.audio_of(tracks)}
            if len(order) != len(ids) or set(order) != ids or not set(map(int, languages or {})) <= ids:
                raise ValueError("The audio tracks in this file changed. Scan it again.")
            request = {"order": order, "languages": languages or {}}
        with db.transaction():
            db.run("DELETE FROM jobs WHERE media_id=? AND state='queued'", media_id)
            if not self._enqueue(m, "manual", request):
                raise ValueError("This file is being fixed right now.")
        self.wake.set()

    def cancel(self, job_id):
        """Remove a job. Automatic ones also stop being monitored, or the next scan would queue them again."""
        job = db.one("SELECT * FROM jobs WHERE id=? AND state IN ('queued','running')", job_id)
        if not job:
            return False
        if job["source"] != "manual":
            db.run("UPDATE media SET monitored=0 WHERE id=?", job["media_id"])
        self.cancel_id = job_id
        db.run("DELETE FROM jobs WHERE id=? AND state='queued'", job_id)
        return True

    # ---- scanning ----

    def run_scan(self):
        self.folders_changed.clear()
        self.scan.update(running=True, done=0, total=0, path=None, started=time.time())
        try:
            self.enforce_folders()
            log.debug("scan started")
            paths, complete = [], True
            def unreadable(e):
                nonlocal complete
                complete = False
                log.warning("cannot read folder: %s", e)
            for root in config.roots():
                before = len(paths)
                for folder, subfolders, names in os.walk(root, onerror=unreadable):
                    if self.stop.is_set() or self.folders_changed.is_set():
                        return
                    subfolders.sort()
                    for n in sorted(names):
                        if n.startswith(media.TMP):
                            self._remove_leftover(os.path.join(folder, n))
                        elif n.lower().endswith(config.EXTENSIONS):
                            paths.append(os.path.normpath(os.path.join(folder, n)))
                if len(paths) == before:
                    complete = False  # an empty folder usually means a share that isn't mounted
                    log.warning("no media files found in %s", root)
            paths = list(dict.fromkeys(paths))  # root folders may overlap
            self.scan["total"] = len(paths)
            for p in paths:
                if self.stop.is_set() or self.folders_changed.is_set():
                    return  # a new scan starts right away
                self.scan.update(path=p)
                try:
                    self.look(p)
                except Exception:
                    log.exception("could not process %s", p)
                self.scan["done"] += 1
            if complete:
                self._forget_missing(set(paths))
            counts = {r["status"]: r["n"] for r in db.rows("SELECT status, COUNT(*) n FROM media GROUP BY status")}
            log.info("scan done: %d files %s", len(paths), counts)
        finally:
            self.ran["scan"] = (self.scan["started"], time.time() - self.scan["started"])
            self.scan.update(running=False, path=None, last=time.time())
            self.report_health()
            self.art_now.set()

    def _remove_leftover(self, path):
        cur = self.current
        try:
            if not (cur and media.tmp_path(cur["path"]) == path) and time.time() - os.stat(path).st_mtime > 3600:
                os.remove(path)
                log.info("removed leftover temporary file %s", path)
        except OSError:
            pass

    def _forget_missing(self, present):
        gone = [r["id"] for r in db.rows("SELECT id, path FROM media") if r["path"] not in present and not os.path.exists(r["path"])]
        with db.transaction():
            self._drop(gone)
        if gone:
            log.info("forgot %d files that were deleted", len(gone))

    # ---- fixing ----

    def run_job(self, job):
        path, request = job["path"], json.loads(job["request"] or "{}")
        self.current = dict(id=job["id"], path=path, label=job["label"], title_id=job["title_id"], media_id=job["media_id"],
                            before=job["before"], source=job["source"], done=0, total=job["size"], started=time.time(), phase="Reading")
        finish = lambda state, after=None, error=None: db.run(
            "UPDATE jobs SET state=?, after=?, error=?, finished=? WHERE id=?", state, after, error, time.time(), job["id"])
        try:
            if not config.allowed(path):
                raise media.Cancelled()
            st = os.stat(path)
            info = media.probe(path)
            if self.record(path, st, info) is None:
                raise media.Cancelled()
            m = db.one("SELECT m.*, t.languages, t.monitored AS tm FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", job["media_id"])
            preferred = json.loads(m["languages"] or "null") or config.get("preferred_languages")
            order, languages = request.get("order"), request.get("languages")
            if order is None:
                status, audio = media.plan(info["tracks"], preferred)
                held = job["source"] != "manual" and (
                    config.get("dry_run") or not m["monitored"] or not m["tm"] or (config.get("skip_hardlinked") and st.st_nlink > 1))
                if status != "needs_fix" or held:  # something changed since it was queued
                    db.run("DELETE FROM jobs WHERE id=?", job["id"])
                    self.evaluate([m["id"]])
                    return
                order = [t["id"] for t in audio]
            def progress(n):
                self.current.update(done=n, total=st.st_size, phase="Verifying" if n >= st.st_size * 0.995 else "Remuxing")
            new = media.remux(path, info, order, languages, progress, lambda: self.cancel_id == job["id"] or self.stop.is_set())
            self.record(path, os.stat(path), new)
            manual = int(media.plan(new["tracks"], preferred)[0] == "needs_fix")  # automatic rules would undo this choice
            db.run("UPDATE media SET fixed_at=?, tries=0, manual=? WHERE id=?", time.time(), manual, m["id"])
            finish("done", media.langs_of(new["tracks"]))
            self.evaluate([m["id"]], include_errors=True)
            log.info("fixed %s [%s -> %s]", path, media.langs_of(info["tracks"]), media.langs_of(new["tracks"]))
            self.fixed_names.append(job["label"])
            self.plex_dirs.add(os.path.dirname(path))
        except media.Cancelled:
            if self.stop.is_set():
                db.run("UPDATE jobs SET state='queued' WHERE id=?", job["id"])
            else:
                finish("cancelled")
                log.info("cancelled %s", path)
        except Exception as e:
            log.error("%s: %s", path, e)
            finish("failed", error=str(e)[:500])
            db.run("UPDATE media SET status='error', detail=?, tries=tries+1 WHERE id=?", str(e)[:500], job["media_id"])
            self.failed_names.append(f"{job['label']}: {str(e)[:200]}")
        finally:
            self.current = None

    def work_one(self):
        """Run the next job. Returns False if there was nothing to do."""
        job = None if config.internal("paused") else db.one("SELECT * FROM jobs WHERE state='queued' ORDER BY priority DESC, id LIMIT 1")
        if self.plex_dirs and (not job or os.path.dirname(job["path"]) not in self.plex_dirs):
            self.refresh_plex()
        if not job:
            if not db.value("SELECT 1 FROM jobs WHERE state='queued'"):
                self.report_queue()
            return False
        if db.run("UPDATE jobs SET state='running', started=? WHERE id=? AND state='queued'", time.time(), job["id"]).rowcount:
            self.run_job(job)
        return True

    def report_queue(self):
        for names, event, text in ((self.fixed_names, "fixed", "Fixed"), (self.failed_names, "failed", "Could not fix")):
            if names:
                more = f"\nand {len(names) - 10} more" if len(names) > 10 else ""
                connections.notify(event, f"{text} {len(names)} file{'s' if len(names) > 1 else ''}:\n" + "\n".join(names[:10]) + more)
        self.fixed_names, self.failed_names = [], []

    def report_health(self):
        problems = {h["message"]: h["fix"] for h in health() if h["level"] != "info"}
        if self.reported is not None or problems:
            for message in set(problems) - (self.reported or set()):
                connections.notify("health", f"{message}. {problems[message]}")
        self.reported = set(problems)

    # ---- Plex ----

    def refresh_plex(self):
        dirs, self.plex_dirs = self.plex_dirs, set()
        if not plex_ready():
            return
        try:
            sections = [(s["key"], l["path"]) for s in plex("/library/sections")["MediaContainer"].get("Directory", [])
                        for l in s.get("Location", [])]
            for d in (config.remap(d, config.get("plex_path_map")) for d in dirs):
                for key, loc in sections:
                    if (d + "/").startswith(loc.rstrip("/") + "/"):
                        plex(f"/library/sections/{key}/refresh?path={urllib.parse.quote(d)}")
                        log.info("asked Plex to rescan %s", d)
            self.plex_error = None
        except Exception as e:
            self.plex_error = str(e)
            log.warning("Plex refresh failed: %s", e)

    def sync_art(self):
        """Give titles their Plex posters, matched by file path. The list of posters is kept in memory and read again
        hourly while titles are missing one, otherwise daily, so this is cheap to call often."""
        if not plex_ready():
            return
        wanted = "SELECT m.path, t.id, t.art FROM titles t JOIN media m ON m.title_id=t.id"
        missing = db.rows(wanted + " WHERE COALESCE(t.art, '')=''")
        rebuilt = time.time() > self.art_due
        if rebuilt:
            try:
                started = time.time()
                self.art_index, self.plex_error = self._plex_posters(), None
                self.ran["posters"] = (started, time.time() - started)
                self.art_due = time.time() + (3600 if missing else 86400)
            except (OSError, ValueError, KeyError, http.client.HTTPException) as e:
                self.art_due = time.time() + 300
                if str(e) != self.plex_error:
                    log.warning("could not load posters from Plex: %s", e)
                self.plex_error = str(e)
                return
        found = {}
        for r in db.rows(wanted) if rebuilt else missing:
            art = self.art_index.get(r["path"])
            if art and art != r["art"]:
                found[r["id"]] = art
        if found:
            with db.transaction():
                for tid, art in found.items():
                    db.run("UPDATE titles SET art=? WHERE id=?", art, tid)
            log.info("found %d posters in Plex", len(found))

    @staticmethod
    def _plex_posters():
        """-> {media file path in this container: poster path in Plex}"""
        index, mapping = {}, [":".join(reversed(p.split(":", 1))) for p in config.get("plex_path_map")]
        for s in plex("/library/sections")["MediaContainer"].get("Directory", []):
            kind, start = {"movie": 1, "show": 4}.get(s.get("type")), 0
            while kind:
                page = plex(f"/library/sections/{s['key']}/all?type={kind}&X-Plex-Container-Start={start}&X-Plex-Container-Size=500",
                            timeout=120)["MediaContainer"].get("Metadata", [])
                for item in page:
                    thumb = item.get("grandparentThumb") or item.get("thumb") or ""
                    if thumb.startswith("/library/"):
                        for part in (p for m in item.get("Media", []) for p in m.get("Part", [])):
                            index[config.remap(part.get("file", ""), mapping)] = thumb
                start += 500
                if len(page) < 500:
                    break
        return index

    # ---- threads ----

    def recover(self):
        for j in db.rows("SELECT id, path FROM jobs WHERE state='running'"):  # container stopped mid-remux
            try:
                os.remove(media.tmp_path(j["path"]))
            except OSError:
                pass
        db.run("UPDATE jobs SET state='queued', started=NULL WHERE state='running'")

    def _loop(self, body):
        while not self.stop.is_set():
            try:
                body()
            except Exception:
                log.exception("unexpected error")
                self.stop.wait(5)

    def _scanner(self):
        self.scan_now.clear()
        self.run_scan()
        due = time.time() + config.get("interval_minutes") * 60
        while not self.stop.is_set():
            self.scan["next"] = due = min(due, time.time() + config.get("interval_minutes") * 60)
            if self.scan_now.wait(min(5, max(0.1, due - time.time()))) or time.time() >= due:
                return

    def _intake(self):
        try:
            path, source = self.intake.get(timeout=1)
        except queue.Empty:
            return
        with self.pending_lock:
            self.pending.discard((path, source))
        self.look(path, source, force=source == "manual")

    def _worker(self):
        self.wake.clear()
        if not self.work_one():
            self.wake.wait(5)

    def _posters(self):  # its own thread, so posters appear while a long scan is still running
        self.art_now.clear()
        self.sync_art()
        self.art_now.wait(30)

    def back_up(self, kind):
        started = time.time()
        name = backup.create(kind)
        self.ran["backup"] = (started, time.time() - started)
        return name

    def _housekeeping(self):
        due = backup.due()
        if due is not None and time.time() >= due:
            self.back_up("scheduled")
        backup.clean()
        self.stop.wait(600)

    def tasks(self):
        rows = [("scan", "Scan Library", config.get("interval_minutes") * 60, self.scan["next"], self.scan["running"]),
                ("posters", "Refresh Plex Posters", None, self.art_due if plex_ready() and self.art_due else None, False),
                ("backup", "Backup", config.get("backup_interval_days") * 86400, backup.due(), False)]
        return [dict(id=i, name=n, interval=every, next=due, running=busy, last=self.ran.get(i, (None, None))[0], took=self.ran.get(i, (None, None))[1])
                for i, n, every, due, busy in rows]

    def run_task(self, name):
        if name == "scan" and not self.scan["running"]:
            self.scan_now.set()
        elif name == "posters":
            self.art_due = 0
            self.art_now.set()
        elif name == "backup":
            self.back_up("manual")

    def start(self):
        self.recover()
        self.enforce_folders()
        self.evaluate()  # container variables may have changed since last time
        for body in (self._scanner, self._intake, self._worker, self._posters, self._housekeeping):
            threading.Thread(target=self._loop, args=(body,), name=body.__name__, daemon=True).start()


engine = Engine()
