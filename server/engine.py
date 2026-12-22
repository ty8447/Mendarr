"""Finds files, decides what needs fixing, and works through the queue one remux at a time."""
import collections, glob, http.client, json, logging, os, queue, re, shutil, stat, subprocess, threading, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import backup, categories, config, connections, db, hearing, logfiles, media, services
from .finder import Finder
from .issues import Repairs

log = logging.getLogger("mendarr")
MAX_TRIES = 3
CHANGELOG = "https://raw.githubusercontent.com/ty8447/mendarr/main/server/changelog.json"
PRIORITY = {"scan": 0, "webhook": 1, "manual": 2}
NEXT = "priority DESC, COALESCE(rank, 1000000000), id"  # order of the queue; rank is set once someone has moved things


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


LOCKED = ("--read-only --tmpfs /tmp --security-opt=no-new-privileges:true --cap-drop=ALL --cap-add=CHOWN --cap-add=SETUID --cap-add=SETGID "
          "--cap-add=DAC_OVERRIDE --pids-limit=200")


def _unlocked():
    """Was the container started without the limits in the template? Asks the main thread, as the others may have given up rights."""
    try:
        with open("/proc/self/status") as f:
            return "NoNewPrivs:\t0" in f.read()
    except OSError:
        return False


def health():
    """Things that need the user's attention: [{level, message, fix}]."""
    out = []
    add = lambda level, message, fix: out.append(dict(level=level, message=message, fix=fix))
    for tool in ("mkvmerge", "mkvpropedit", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            add("error", f"{tool} is not installed", "Use the published container image, which includes it.")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        add("info", "The app runs as root", "Remove PUID=0 from the container, or set PUID and PGID to the owner of your media.")
    if os.path.exists("/.dockerenv") and _unlocked():
        add("info", "The container has more rights than it needs", "Add this to Extra Parameters in Unraid (Advanced View): " + LOCKED)
    for d in config.get("media_dirs"):
        if config.system_folder(d):
            add("error", f"Root folder {d} belongs to the container itself and is ignored", "Choose the folder that holds your media in Settings > Media Management.")
        elif not os.path.isdir(d):
            add("error", f"Root folder {d} doesn't exist in the container", "Check the volume mapping, or remove the folder in Settings > Media Management.")
        elif not os.access(d, os.W_OK):
            add("error", f"Root folder {d} is read-only", "Map it read/write and check PUID and PGID.")
    if engine.plex_error:
        add("warning", f"Plex: {engine.plex_error}", "Test the connection in Settings > Connect.")
    for name, problem in engine.service_errors.copy().items():
        add("warning", f"{name}: {problem}", "Test the connection in Settings > Connect.")
    for problem in list(engine.repairs.errors.values()):
        add("warning", f"Reported issues can't be read. {problem}", "Test the connection in Settings > Connect.")
    for level, message, fix in list(engine.repairs.notes.values()):
        add(level, message, fix)
    if engine.newer:
        add("info", f"Version {engine.newer} is available", "In Unraid, choose force update for this container. The normal update check can miss new versions.")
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
        self.started, self.newer, self.update_due = time.time(), None, 0
        self.ran = {}                # task name: (started, seconds it took)
        self.reported = None         # health problems already notified about
        self.checks, self.to_check = {}, queue.Queue(maxsize=5000)  # media id: what a check of a broken file found
        self.ears, self.to_hear, self.hearing = threading.Condition(), [], set()  # files to listen to, and the ones being heard
        self.heard_done, self.deaf_error = 0, None
        self.changed = set()         # fixed files that the other apps haven't been told about
        self.service_data, self.service_errors, self.service_due = {}, {}, 0
        self.eval_lock = threading.RLock()
        self.repairs = Repairs(self)
        self.finder = Finder(self)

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
            self.checks.pop(i, None)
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
            for r in outside("hunts"):
                db.run("DELETE FROM hunts WHERE id=?", r["id"])
            titles = [r["id"] for r in outside("titles") if not db.value("SELECT 1 FROM media WHERE title_id=?", r["id"])]
            for i in titles:
                db.run("DELETE FROM titles WHERE id=?", i)
            categories.enforce()
            merged = self._join_chapters()
        for i in (*titles, *merged):
            for poster in glob.glob(os.path.join(glob.escape(os.path.dirname(os.path.abspath(db._path))), "posters", f"{i}-*.jpg")):
                os.remove(poster)
        if gone:
            log_buffer.forget([r["path"] for r in gone])
            logfiles.forget([r["path"] for r in gone])
            log.info("removed %d files outside the root folders from the library", len(gone))

    @staticmethod
    def _join_chapters():
        """Before 3.3 each chapter folder of a course was a title of its own. Put those together, inside a transaction, and
        keep what was chosen for them. -> ids of the titles that are gone"""
        roots, courses = config.roots(), {}
        for m in db.rows("SELECT m.id, m.path, t.id title, t.path at, t.name, t.monitored, t.languages, t.original, t.art, t.added, t.requested_by "
                         "FROM media m JOIN titles t ON t.id=m.title_id"):
            if media.CHAPTER.match(os.path.basename(m["at"])):
                d = media.describe(m["path"], roots)
                if d["chapter"] and d["title_path"] != m["at"]:
                    courses.setdefault(d["title_path"], []).append((d["season"], m, d))
        gone = []
        for path, found in courses.items():
            found.sort(key=lambda f: (f[0], f[1]["path"]))
            old, d = {m["title"]: m for _, m, _ in found}, found[0][2]
            choices = [m["languages"] for m in old.values()]
            on = any(m["monitored"] for m in old.values())
            first = lambda k: next((m[k] for m in old.values() if m[k]), None)
            db.run("INSERT INTO titles(path, name, year, kind, added, monitored, languages, original, art, requested_by) VALUES(?,?,?,'show',?,?,?,?,?,?) "
                   "ON CONFLICT(path) DO UPDATE SET kind='show'", path, d["name"], d["year"], min(m["added"] or time.time() for m in old.values()), int(on),
                   max(choices, key=choices.count), first("original"), first("art"), first("requested_by"))
            title = db.one("SELECT id, seasons_off FROM titles WHERE path=?", path)
            for season, m, _ in found:
                db.run("UPDATE media SET title_id=?, season=?, episode=NULL, monitored=monitored*? WHERE id=?", title["id"], season, int(bool(m["monitored"] or not on)), m["id"])
            off = {s for s, _, _ in found} - {s for s, m, _ in found if m["monitored"] or not on}
            db.run("UPDATE titles SET seasons_off=? WHERE id=?", json.dumps(sorted({*json.loads(title["seasons_off"] or "[]"), *off}, key=lambda s: (s is None, s))), title["id"])
            for i in old:
                if not db.value("SELECT 1 FROM media WHERE title_id=?", i):
                    db.run("UPDATE jobs SET title_id=? WHERE title_id=?", title["id"], i)
                    db.run("UPDATE issues SET title_id=? WHERE title_id=?", title["id"], i)
                    db.run("DELETE FROM titles WHERE id=?", i)
                    gone.append(i)
            log.info("%s: %d chapters are now one title", d["name"], len({s for s, _, _ in found}))
        return gone

    def record(self, path, st, info, error=None):
        """Store what we know about a file and return its id, or None if its folder isn't watched (any more)."""
        d = media.describe(path, config.roots())
        now = time.time()
        with db.transaction():
            if not config.inside(path, config.roots()):  # checked in the transaction: the folders may have just changed
                return None
            db.run("INSERT INTO titles(path, name, year, kind, added, monitored) VALUES(?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                   "name=excluded.name, year=excluded.year, kind=CASE WHEN EXISTS(SELECT 1 FROM media m WHERE m.title_id=titles.id AND m.path!=? "
                   "AND m.season IS NOT NULL) THEN 'show' ELSE excluded.kind END", d["title_path"], d["name"], d["year"], d["kind"], now, int(config.get("monitor_new")), path)
            title = db.value("SELECT id FROM titles WHERE path=?", d["title_path"])
            if not db.value("SELECT 1 FROM media WHERE path=?", path):
                # An upgrade of an episode keeps its choice; otherwise new files follow their season.
                before = db.value("SELECT monitored FROM media WHERE title_id=? AND season=? AND episode=? ORDER BY id DESC LIMIT 1", title, d["season"], d["episode"])
                off = d["season"] in json.loads(db.value("SELECT seasons_off FROM titles WHERE id=?", title) or "[]") and d["kind"] == "show"
                db.run("INSERT INTO media(path, added, monitored) VALUES(?,?,?)", path, now, before if before is not None else int(not off))
            db.run("UPDATE media SET title_id=?, season=?, episode=?, size=?, mtime=?, nlink=?, checked=? WHERE path=?",
                   title, d["season"], d["episode"], st.st_size, st.st_mtime, st.st_nlink, now, path)
            if error:
                db.run("UPDATE media SET status='error', detail=?, tries=tries+1 WHERE path=?", error[:500], path)
            else:
                db.run("UPDATE media SET tracks=?, duration=?, unlabeled=?, audio=? WHERE path=?", json.dumps(info["tracks"]), info["duration"], db.unlabeled(info["tracks"]),
                       db.audio(info["tracks"]), path)
            return db.value("SELECT id FROM media WHERE path=?", path)

    def read_ahead(self, path, known):
        """Read a new or changed file before its turn in a scan. -> (what it was like, its tracks) or None. Changes nothing.
        known: {path: (size, time)} of the files that were read before."""
        if self.stop.is_set() or self.folders_changed.is_set():
            return None
        try:
            st = os.stat(path)
            if known.get(path) == (st.st_size, st.st_mtime) or not stat.S_ISREG(st.st_mode) or not config.allowed(path) \
                    or time.time() - st.st_mtime < config.get("min_file_age_minutes") * 60:
                return None
            return (st.st_size, st.st_mtime_ns), media.probe(path)
        except Exception:
            return None  # look() finds out again, and says what is wrong

    def look(self, path, source="scan", force=False, ahead=None):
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
            self.checks.pop(row["id"], None)
            db.run("DELETE FROM heard WHERE media_id=?", row["id"])
            db.run("UPDATE media SET manual=0, tries=0 WHERE id=?", row["id"])
        elif row and force:
            db.run("UPDATE media SET tries=0 WHERE id=?", row["id"])
        retry = row and row["status"] == "error" and row["tries"] < MAX_TRIES
        if changed or force or retry or not row["tracks"]:
            if row and row["status"] == "error" and not (changed or force or retry):
                return  # unreadable file that already used up its retries
            try:
                info = ahead[1] if ahead and ahead[0] == (st.st_size, st.st_mtime_ns) else media.probe(path)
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
            rules, dry, skip = config.Rules(), config.get("dry_run"), config.get("skip_hardlinked")
            sql = ("SELECT m.*, t.languages, t.original, t.requested_by, t.monitored AS title_monitored, t.name FROM media m JOIN titles t ON t.id=m.title_id "
                   "WHERE m.tracks IS NOT NULL")
            found = ([db.one(sql + " AND m.id=?", i) for i in ids] if ids is not None else
                     db.rows(sql + " AND m.title_id=?", title) if title is not None else db.rows(sql))
            queued = 0
            with db.transaction():
                for m in filter(None, found):
                    if m["status"] == "error" and not include_errors:
                        continue
                    status, order = rules.plan(json.loads(m["tracks"]), m["path"], m["languages"], m["original"])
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
                      "VALUES(?,?,?,?,'queued',?,?,?,?,?,?)", m["id"], m["path"], label, m["title_id"], source, max(PRIORITY[source], 1 if m["requested_by"] else 0),
                      json.dumps(request) if request else None, m["size"], media.langs_of(json.loads(m["tracks"])), time.time()).rowcount

    def request_fix(self, media_id, order=None, languages=None):
        """A person pressed Fix: queue it whatever dry run, monitoring or hardlinks say."""
        m = db.one("SELECT m.*, t.name, t.languages, t.original, t.requested_by FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", media_id)
        if not m or not m["tracks"]:
            raise ValueError("This file hasn't been read yet. Scan it first.")
        tracks = json.loads(m["tracks"])
        if order is None:
            status, audio = config.Rules().plan(tracks, m["path"], m["languages"], m["original"])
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

    def order_with(self, media_id, languages):
        """The order the ranking gives a file once some of its tracks have been given these languages ({track id: code})."""
        m = db.one("SELECT m.path, m.tracks, t.languages, t.original FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", media_id)
        languages = {int(k): v for k, v in languages.items()}
        tracks = [{**t, "lang": languages.get(t["id"], t["lang"])} for t in json.loads(m["tracks"] or "[]")]
        return [t["id"] for t in config.Rules().plan(tracks, m["path"], m["languages"], m["original"])[1] or media.audio_of(tracks)]

    def tag_unknown(self, media_ids, given):
        """Queue files to write languages into their audio tracks without one: the first gets given[0], the second given[1]
        and so on ("" leaves a track alone). Files with another number of such tracks are skipped."""
        n, rules, media_ids = 0, config.Rules(), list(media_ids)
        for start in range(0, len(media_ids), 300):  # often thousands, so not one transaction each, nor one that blocks the rest
            with db.transaction():
                for i in media_ids[start:start + 300]:
                    m = db.one("SELECT m.*, t.name, t.languages, t.original, t.requested_by FROM media m JOIN titles t ON t.id=m.title_id "
                               "WHERE m.id=? AND m.status!='error' AND m.tracks IS NOT NULL", i)
                    tracks = json.loads(m["tracks"]) if m else []
                    unknown = [t["id"] for t in media.audio_of(tracks) if t["lang"] == "und"]
                    if len(unknown) != len(given) or not any(given):
                        continue
                    languages = {i: code for i, code in zip(unknown, given) if code}
                    tracks = [{**t, "lang": languages.get(t["id"], t["lang"])} for t in tracks]
                    order = [t["id"] for t in rules.plan(tracks, m["path"], m["languages"], m["original"])[1] or media.audio_of(tracks)]
                    db.run("DELETE FROM jobs WHERE media_id=? AND state='queued'", m["id"])
                    n += self._enqueue(m, "manual", {"order": order, "languages": languages})  # 0 if it is being fixed right now
            self.wake.set()
        return n

    def monitor_season(self, title_id, season, on):
        with db.transaction():
            off = set(json.loads(db.value("SELECT seasons_off FROM titles WHERE id=?", title_id) or "[]"))
            off = off - {season} if on else off | {season}
            db.run("UPDATE titles SET seasons_off=? WHERE id=?", json.dumps(sorted(off, key=lambda s: (s is None, s))), title_id)
            db.run("UPDATE media SET monitored=? WHERE title_id=? AND season IS ?", int(on), title_id, season)

    def monitor_episodes(self, title_id, which):
        """all: everything; none: nothing, nor new episodes in these seasons; future: only what arrives from now on."""
        seasons = [r["season"] for r in db.rows("SELECT DISTINCT season FROM media WHERE title_id=? ORDER BY season IS NULL, season", title_id)]
        with db.transaction():
            db.run("UPDATE titles SET monitored=1, seasons_off=? WHERE id=?", json.dumps(seasons if which == "none" else []), title_id)
            db.run("UPDATE media SET monitored=? WHERE title_id=?", int(which == "all"), title_id)

    def move(self, ids, to=None, after=None):
        """Put queued jobs at the "top" or "bottom", or right after another one. They keep the order they have among each other."""
        with db.transaction():
            rows = db.rows(f"SELECT id, priority, rank FROM jobs WHERE state='queued' ORDER BY {NEXT}")
            ids = set(ids)
            moving, rest = [r for r in rows if r["id"] in ids], [r for r in rows if r["id"] not in ids]
            at = len(rest) if to == "bottom" else 0 if to == "top" else next((i + 1 for i, r in enumerate(rest) if r["id"] == after), 0)
            # What someone puts first stays ahead of files that are added automatically; elsewhere it counts as much as its neighbours.
            priority = PRIORITY["manual"] if not at else rest[at]["priority"] if at < len(rest) else rest[at - 1]["priority"]
            for i, r in enumerate([*rest[:at], *moving, *rest[at:]]):
                new = priority if r["id"] in ids else r["priority"]
                if (r["rank"], r["priority"]) != (i, new):
                    db.run("UPDATE jobs SET rank=?, priority=? WHERE id=?", i, new, r["id"])
        return len(moving)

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

    # ---- broken files ----

    def check(self, media_id):
        if not (self.checks.get(media_id) or {}).get("running"):
            self.checks[media_id] = dict(running=True)
            self.to_check.put(media_id)

    def _inspect(self, path, deep, cancelled=lambda: False):
        root = next(r for r in config.roots() if config.inside(path, [r]))
        kind, message = media.check(path, root, deep, cancelled)
        return dict(running=False, kind=kind, message=message, replaceable=media.PROBLEMS.get(kind, False), deep=deep, time=time.time())

    def run_check(self, media_id):
        """Try to open a file that failed before. If it works now, its error is cleared and it is judged again."""
        m = db.one("SELECT id, path FROM media WHERE id=?", media_id)
        if not m or not config.allowed(m["path"]):
            self.checks.pop(media_id, None)
            return
        path = m["path"]
        try:
            found = self._inspect(path, False)
            if not found["kind"]:
                found = self._inspect(path, True, lambda: self.stop.is_set() or not config.allowed(path))
        except media.Cancelled:
            self.checks.pop(media_id, None)
            return
        except Exception as e:
            found = dict(running=False, kind="unknown", message=f"The check itself failed: {e}", replaceable=False, deep=False, time=time.time())
        if found["kind"]:
            log.warning("checked %s: %s", path, found["message"])
            db.run("UPDATE media SET status='error', detail=? WHERE id=?", found["message"][:500], media_id)
        else:
            log.info("checked %s: %s", path, found["message"])
            self.look(path, "manual", force=True)
        self.checks[media_id] = found

    def redownload(self, media_id):
        """Ask Sonarr or Radarr for a new copy. Only for files that are broken right now, whatever the browser says."""
        m = db.one("SELECT m.*, t.name FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", media_id)
        if not config.allowed(m["path"]):
            raise ValueError("This file is outside the root folders.")
        if db.value("SELECT 1 FROM jobs WHERE media_id=? AND state='running'", media_id):
            raise ValueError("This file is being fixed right now.")
        known, now = self.checks.get(media_id) or {}, self._inspect(m["path"], False)
        if not now["kind"] and known.get("deep") and known.get("kind") == "damaged":
            now = known
        if not now["replaceable"]:
            raise ValueError("This file can be read, so it isn't replaced. Check it first." if not now["kind"] else now["message"])
        name = services.redownload(m["path"])
        log.info("%s removed %s and is looking for a new copy", name, m["path"])
        label = m["name"] + (f" S{m['season'] or 0:02d}E{m['episode']:02d}" if m["episode"] is not None else "")
        with db.transaction():
            self._drop([media_id])
            db.run("INSERT INTO jobs(media_id, path, label, title_id, state, source, size, error, created, finished) VALUES(?,?,?,?,'replaced','manual',?,?,?,?)",
                   media_id, m["path"], label, m["title_id"], m["size"], f"{name} is looking for a new copy", time.time(), time.time())
        self.checks.pop(media_id, None)
        return name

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
            # Reading a new file is mostly waiting for its disk, so four are read at once. They are handled in order, as the queue shows.
            known = {r["path"]: (r["size"], r["mtime"]) for r in db.rows("SELECT path, size, mtime FROM media")}
            with ThreadPoolExecutor(4, "scan") as pool:
                for p, ahead in zip(paths, pool.map(lambda p: self.read_ahead(p, known), paths)):
                    if self.stop.is_set() or self.folders_changed.is_set():
                        return  # a new scan starts right away
                    self.scan.update(path=p)
                    try:
                        self.look(p, ahead=ahead)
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
            m = db.one("SELECT m.*, t.languages, t.original, t.monitored AS tm FROM media m JOIN titles t ON t.id=m.title_id WHERE m.id=?", job["media_id"])
            wanted = lambda tracks: config.Rules().plan(tracks, path, m["languages"], m["original"])
            order, languages = request.get("order"), request.get("languages")
            if order is None:
                status, audio = wanted(info["tracks"])
                held = job["source"] != "manual" and (
                    config.get("dry_run") or not m["monitored"] or not m["tm"] or (config.get("skip_hardlinked") and st.st_nlink > 1))
                if status != "needs_fix" or held:  # something changed since it was queued
                    db.run("DELETE FROM jobs WHERE id=?", job["id"])
                    self.evaluate([m["id"]])
                    return
                order = [t["id"] for t in audio]
            def progress(n):
                self.current.update(done=n, total=st.st_size, phase="Verifying" if n >= st.st_size * 0.995 else "Remuxing")
            audio, new = media.audio_of(info["tracks"]), None
            tidy = len(audio) == 1 or [t["default"] for t in audio] == [True] + [False] * (len(audio) - 1)
            if languages and tidy and order == [t["id"] for t in audio] and st.st_nlink == 1:  # a torrent's data must never change in place
                new = media.relabel(path, info, {int(k): v for k, v in languages.items()})
            if not new:
                new = media.remux(path, info, order, languages, progress, lambda: self.cancel_id == job["id"] or self.stop.is_set(),
                                  config.get("min_free_space_gb") * 1024 ** 3)
            self.give_permissions(path)
            self.record(path, os.stat(path), new)
            manual = int(wanted(new["tracks"])[0] == "needs_fix")  # automatic rules would undo this choice
            db.run("UPDATE media SET fixed_at=?, tries=0, manual=? WHERE id=?", time.time(), manual, m["id"])
            finish("done", media.langs_of(new["tracks"]))
            self.evaluate([m["id"]], include_errors=True)
            log.info("fixed %s [%s -> %s]", path, media.langs_of(info["tracks"]), media.langs_of(new["tracks"]))
            self.fixed_names.append(job["label"])
            self.changed.add(path)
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

    def give_permissions(self, path):
        if not config.get("set_permissions"):
            return
        try:
            group = config.get("chown_group")
            media.set_permissions(path, int(config.validate("chmod_files", config.get("chmod_files")), 8), config.group_id(group) if group else None)
        except (OSError, ValueError) as e:  # the file itself is fine
            log.warning("could not set the permissions of %s: %s", path, getattr(e, "strerror", None) or e)

    def work_one(self):
        """Run the next job. Returns False if there was nothing to do."""
        job = None if config.internal("paused") else db.one("SELECT * FROM jobs WHERE state='queued' ORDER BY " + NEXT + " LIMIT 1")
        if self.changed and (not job or os.path.dirname(job["path"]) not in {os.path.dirname(p) for p in self.changed}):
            changed, self.changed = self.changed, set()
            self.refresh_plex({os.path.dirname(p) for p in changed})
            self.refresh_services(changed)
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
            for message in (self.reported or set()) - set(problems):
                connections.notify("restored", f"Solved: {message}.")
        self.reported = set(problems)

    # ---- Plex ----

    def refresh_plex(self, dirs):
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
        arts, found = {}, {}
        for r in db.rows(wanted + " ORDER BY m.season, m.path") if rebuilt else missing:
            if art := self.art_index.get(r["path"]):
                arts.setdefault((r["id"], r["art"]), []).append(art)
        for (tid, now), options in arts.items():  # files of one title can have different pictures: keep the one it has
            if now not in options:
                found[tid] = options[0]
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

    # ---- the other apps ----

    def _with_service(self, s, work):
        """Run something that talks to a service; problems end up on the Status page instead of stopping anything."""
        try:
            result = work()
            self.service_errors.pop(s["name"], None)
            return result
        except Exception as e:
            problem = str(e) if type(e) is ValueError else connections.explain(e)
            if self.service_errors.get(s["name"]) != problem:
                log.warning("%s: %s", s["name"], problem)
            self.service_errors[s["name"]] = problem

    def refresh_services(self, paths):
        for s in services.all():
            if services.TYPES[s["type"]]["group"] == "arr" and s["id"] not in self.service_data:
                facts = self._with_service(s, lambda: services.load(s))
                if facts is None:
                    continue
                self.service_data[s["id"]] = facts
            if self._with_service(s, lambda: services.announce(s, paths, self.service_data.get(s["id"], []))):
                log.info("asked %s to look at %d changed files", s["name"], len(paths))

    def sync_services(self):
        """Fetch what the services know once an hour, and match it to the library every time, as new titles may have appeared."""
        current = services.all()
        ids = {s["id"] for s in current}
        self.service_data = {k: v for k, v in self.service_data.items() if k in ids}
        self.service_errors = {k: v for k, v in self.service_errors.items() if k in {s["name"] for s in current}}
        if time.time() > self.service_due:
            self.service_due = time.time() + 3600
            for s in current:
                facts = self._with_service(s, lambda: services.load(s))
                if facts is not None:
                    self.service_data[s["id"]] = facts
        if not current:
            return
        known, wanted = {}, {}
        for s in current:
            for f in self.service_data.get(s["id"], []):
                if s["type"] != "seerr":
                    entry = known.setdefault(f["path"], {})
                    for k in ("tmdb", "tvdb", "original", "art"):
                        if f.get(k) and not entry.get(k):
                            entry[k] = f[k]
                    continue
                for key in (("tmdb", f["kind"], f["tmdb"]), ("tvdb", "show", f["tvdb"] if f["kind"] == "show" else None)):
                    if key[2]:
                        wanted.setdefault(key, f["who"])
        seerrs = [s["id"] for s in current if s["type"] == "seerr"]
        requests_known = bool(seerrs) and all(i in self.service_data for i in seerrs)
        judge = []
        with db.transaction():
            for t in db.rows("SELECT id, path, kind, art, tmdb, tvdb, original, requested_by FROM titles"):
                new, found = dict(t), known.get(t["path"], {})
                for k, v in re.findall(r"[\[{](tmdb|tvdb)(?:id)?[-=](\d{1,9})[\]}]", os.path.basename(t["path"]), re.I):
                    new[k.lower()] = int(v)
                new.update({k: found[k] for k in ("tmdb", "tvdb", "original") if k in found})
                if "art" in found and not (plex_ready() and (t["art"] or "").startswith("/")):
                    new["art"] = found["art"]
                if requests_known:
                    new["requested_by"] = wanted.get(("tmdb", t["kind"], new["tmdb"])) or wanted.get(("tvdb", t["kind"], new["tvdb"]))
                if new != t:
                    db.run("UPDATE titles SET art=?, tmdb=?, tvdb=?, original=?, requested_by=? WHERE id=?",
                           new["art"], new["tmdb"], new["tvdb"], new["original"], new["requested_by"], t["id"])
                    if new["original"] != t["original"]:
                        judge.append(t["id"])
        if len(judge) > 50:
            self.evaluate()
        else:
            for i in judge:
                self.evaluate(title=i)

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

    def _checker(self):
        try:
            self.run_check(self.to_check.get(timeout=1))
        except queue.Empty:
            pass

    def detect(self, media_ids):
        """Listen to files soon, to find out which language their unlabeled tracks are in."""
        with self.ears:
            if not self.to_hear and not self.hearing:
                self.heard_done, self.deaf_error = 0, None
            waiting = {*self.to_hear, *self.hearing}
            new = [i for i in dict.fromkeys(media_ids) if i not in waiting][:5000 - len(self.to_hear)]
            self.to_hear += new
            self.ears.notify_all()
        return len(new)

    def stop_detecting(self):
        with self.ears:
            self.to_hear, self.hearing = [], set()

    def run_detect(self, media_id):
        """Listen to the tracks without a language, or to every track when no label in the file is in the ranking: one may be wrong."""
        m = db.one("SELECT path, tracks, duration, status FROM media WHERE id=? AND status!='error'", media_id)
        if not m or not config.allowed(m["path"]):
            return
        for nth, t in enumerate(media.audio_of(json.loads(m["tracks"] or "[]"))):
            if t["lang"] != "und" and m["status"] != "no_preferred":
                continue
            found = hearing.listen(m["path"], nth, m["duration"], lambda: media_id not in self.hearing)
            if found is None:
                return
            with db.transaction():
                if db.value("SELECT 1 FROM media WHERE id=? AND path=?", media_id, m["path"]):  # it may have just left the library
                    db.run("INSERT OR REPLACE INTO heard(media_id, nth, result, time) VALUES(?,?,?,?)", media_id, nth, json.dumps(found), time.time())
            log.debug("listened to %s, track %d: %s", m["path"], nth + 1, ", ".join(f"{o['lang']} {o['share']:.0%}" for o in found["options"]) or "no clear speech")

    def _listener(self):  # several of these run next to each other
        with self.ears:
            if not self.to_hear or len(self.hearing) >= config.get("detect_at_once"):
                self.ears.wait(1)
            if not self.to_hear or len(self.hearing) >= config.get("detect_at_once"):
                return
            now = self.to_hear.pop(0)
            self.hearing.add(now)
        try:
            self.run_detect(now)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            self.deaf_error = str(e)[:200]
            log.warning("could not listen to a file: %s", e)
        finally:
            with self.ears:
                if now in self.hearing:
                    self.hearing.discard(now)
                    self.heard_done += 1
                self.ears.notify()

    def _posters(self):  # its own thread, so posters appear while a long scan is still running
        self.art_now.clear()
        self.sync_art()
        self.sync_services()
        self.art_now.wait(30)

    def back_up(self, kind):
        started = time.time()
        name = backup.create(kind)
        self.ran["backup"] = (started, time.time() - started)
        return name

    def look_for_update(self):
        self.update_due = time.time() + 86400
        try:
            latest = json.loads(connections.http(CHANGELOG, timeout=15))[0]["version"]
            number = lambda v: tuple(int(x) for x in v.split("."))
            self.newer = latest if number(latest) > number(config.VERSION) else None
        except Exception as e:
            log.debug("could not look for updates: %s", connections.explain(e))
            return connections.explain(e)
        if self.newer and self.newer != config.internal("told_about_update"):
            config.set_internal("told_about_update", self.newer)
            connections.notify("update", f"Version {self.newer} is available.")

    def _housekeeping(self):
        if not config.get("check_updates"):
            self.newer, self.update_due = None, 0
        elif time.time() >= self.update_due:
            self.look_for_update()
        due = backup.due()
        if due is not None and time.time() >= due:
            self.back_up("scheduled")
        backup.clean()
        self.stop.wait(600)

    def tasks(self):
        rows = [("scan", "Scan Library", config.get("interval_minutes") * 60, self.scan["next"], self.scan["running"]),
                ("posters", "Refresh Posters and Details", None, min([d for d in (self.art_due if plex_ready() else 0, self.service_due if services.all() else 0) if d], default=None), False),
                ("backup", "Backup", config.get("backup_interval_days") * 86400, backup.due(), False)]
        return [dict(id=i, name=n, interval=every, next=due, running=busy, last=self.ran.get(i, (None, None))[0], took=self.ran.get(i, (None, None))[1])
                for i, n, every, due, busy in rows]

    def run_task(self, name):
        if name == "scan" and not self.scan["running"]:
            self.scan_now.set()
        elif name == "posters":
            self.art_due = self.service_due = 0
            self.art_now.set()
        elif name == "backup":
            self.back_up("manual")

    def start(self):
        self.recover()
        self.enforce_folders()
        self.evaluate()  # container variables may have changed since last time
        for body in (self._scanner, self._intake, self._worker, self._checker, *[self._listener] * config.NUMBERS["detect_at_once"][1], self._posters, self._housekeeping, self.repairs.loop, self.finder.loop):
            threading.Thread(target=self._loop, args=(body,), name=body.__name__, daemon=True).start()


engine = Engine()
