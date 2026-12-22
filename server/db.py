"""SQLite storage. One connection per thread, autocommit, WAL."""
import contextlib, json, os, sqlite3, threading, time

_local = threading.local()
_path = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, password TEXT NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created REAL, seen REAL, ttl INTEGER, ip TEXT, agent TEXT, confirmed REAL);
CREATE TABLE IF NOT EXISTS titles(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL, year INTEGER, kind TEXT NOT NULL,
  languages TEXT, monitored INTEGER NOT NULL DEFAULT 1, art TEXT, added REAL, tmdb INTEGER, tvdb INTEGER, original TEXT, requested_by TEXT,
  seasons_off TEXT);
CREATE TABLE IF NOT EXISTS media(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, title_id INTEGER REFERENCES titles(id),
  season INTEGER, episode INTEGER, size INTEGER, mtime REAL, nlink INTEGER, duration REAL, tracks TEXT,
  status TEXT NOT NULL DEFAULT 'new', detail TEXT, tries INTEGER NOT NULL DEFAULT 0, monitored INTEGER NOT NULL DEFAULT 1,
  manual INTEGER NOT NULL DEFAULT 0, checked REAL, fixed_at REAL, added REAL, unlabeled INTEGER NOT NULL DEFAULT 0, audio TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS heard(media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE, nth INTEGER NOT NULL,
  result TEXT NOT NULL, time REAL NOT NULL, PRIMARY KEY(media_id, nth));
CREATE INDEX IF NOT EXISTS media_title ON media(title_id);
CREATE INDEX IF NOT EXISTS media_status ON media(status);
CREATE TABLE IF NOT EXISTS connections(id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, events TEXT NOT NULL,
  config TEXT NOT NULL, added REAL);
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, folders TEXT NOT NULL,
  separate INTEGER NOT NULL DEFAULT 0, place INTEGER NOT NULL DEFAULT 0, kind TEXT);
CREATE TABLE IF NOT EXISTS services(id INTEGER PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, url TEXT NOT NULL,
  api_key TEXT NOT NULL, path_map TEXT NOT NULL, added REAL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, media_id INTEGER, path TEXT NOT NULL, label TEXT, title_id INTEGER,
  state TEXT NOT NULL, source TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0, request TEXT, size INTEGER,
  before TEXT, after TEXT, error TEXT, created REAL, started REAL, finished REAL, rank INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_active ON jobs(media_id) WHERE state IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS issues(id INTEGER PRIMARY KEY, service INTEGER NOT NULL, ref INTEGER NOT NULL, type TEXT NOT NULL, kind TEXT NOT NULL,
  tmdb INTEGER, tvdb INTEGER, season INTEGER, episode INTEGER, label TEXT, who TEXT, text TEXT, title_id INTEGER, status TEXT NOT NULL,
  level TEXT, detail TEXT, job TEXT, opened REAL, updated REAL, finished REAL, UNIQUE(service, ref));
CREATE TABLE IF NOT EXISTS issue_log(id INTEGER PRIMARY KEY, issue INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE, time REAL, level TEXT, message TEXT);
CREATE INDEX IF NOT EXISTS issue_log_issue ON issue_log(issue);
CREATE TABLE IF NOT EXISTS hunts(id INTEGER PRIMARY KEY, path TEXT NOT NULL, season INTEGER NOT NULL, label TEXT NOT NULL, lang TEXT NOT NULL,
  status TEXT NOT NULL, level TEXT, detail TEXT, job TEXT, by_hand INTEGER NOT NULL DEFAULT 0, created REAL, updated REAL, finished REAL, UNIQUE(path, season));
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, finished);
"""


def conn():
    c = getattr(_local, "c", None)
    if c is None or _local.path != _path:
        c = _local.c = sqlite3.connect(_path, timeout=30, isolation_level=None)
        _local.path = _path
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA synchronous=NORMAL")
    return c


def rows(sql, *args):
    return [dict(r) for r in conn().execute(sql, args)]


def one(sql, *args):
    r = conn().execute(sql, args).fetchone()
    return dict(r) if r else None


def value(sql, *args):
    r = conn().execute(sql, args).fetchone()
    return r[0] if r else None


def run(sql, *args):
    return conn().execute(sql, args)


@contextlib.contextmanager
def transaction():
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise


def unlabeled(tracks):
    """How many audio tracks don't say which language they are."""
    return sum(t["type"] == "audio" and t["lang"] == "und" for t in tracks)


def audio(tracks):
    """The languages of the audio tracks, with a space around each, to filter by: ' eng jpn '."""
    found = sorted({t["lang"] for t in tracks if t["type"] == "audio"})
    return f" {' '.join(found)} " if found else ""


def init(path):
    """Open (or create) the database. Returns True if it was used by the pre-GUI version and has just been upgraded."""
    global _path
    _path = path
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    for name in (path, path + "-wal", path + "-shm"):  # they hold keys, so nobody else on the server may read them, not even for a moment
        try:
            os.close(os.open(name, os.O_RDONLY | (os.O_CREAT if name == path else 0), 0o600))
            os.chmod(name, 0o600)
        except OSError:
            pass
    c = conn()
    c.execute("PRAGMA journal_mode=WAL")
    tables = {r["name"] for r in rows("SELECT name FROM sqlite_master WHERE type='table'")}
    upgraded = "files" in tables and "media" not in tables
    c.executescript(SCHEMA)
    have = {r["name"] for r in rows("PRAGMA table_info(titles)")}
    for column, kind in (("tmdb", "INTEGER"), ("tvdb", "INTEGER"), ("original", "TEXT"), ("requested_by", "TEXT"), ("seasons_off", "TEXT")):  # new in 2.3
        if column not in have:
            run(f"ALTER TABLE titles ADD COLUMN {column} {kind}")
    if "rank" not in {r["name"] for r in rows("PRAGMA table_info(jobs)")}:  # new in 3.1
        run("ALTER TABLE jobs ADD COLUMN rank INTEGER")
    if "unlabeled" not in {r["name"] for r in rows("PRAGMA table_info(media)")}:  # new in 3.1
        with transaction():
            run("ALTER TABLE media ADD COLUMN unlabeled INTEGER NOT NULL DEFAULT 0")
            for m in rows("SELECT id, tracks FROM media WHERE tracks LIKE '%\"und\"%'"):
                run("UPDATE media SET unlabeled=? WHERE id=?", unlabeled(json.loads(m["tracks"])), m["id"])
    if "confirmed" not in {r["name"] for r in rows("PRAGMA table_info(sessions)")}:  # new in 3.7
        run("ALTER TABLE sessions ADD COLUMN confirmed REAL")
    if "audio" not in {r["name"] for r in rows("PRAGMA table_info(media)")}:  # new in 3.7
        with transaction():
            run("ALTER TABLE media ADD COLUMN audio TEXT NOT NULL DEFAULT ''")
            for m in rows("SELECT id, tracks FROM media WHERE tracks IS NOT NULL"):
                run("UPDATE media SET audio=? WHERE id=?", audio(json.loads(m["tracks"])), m["id"])
    have = {r["name"] for r in rows("PRAGMA table_info(issues)")}
    for column, kind in (("approved", "INTEGER NOT NULL DEFAULT 0"), ("auto_started", "REAL"), ("replied", "TEXT")):  # new in 3.5
        if column not in have:
            run(f"ALTER TABLE issues ADD COLUMN {column} {kind}")
    if "kind" not in {r["name"] for r in rows("PRAGMA table_info(categories)")}:  # new in 3.3
        run("ALTER TABLE categories ADD COLUMN kind TEXT")
    for place, kind in ((-2, "movie"), (-1, "show")):  # the tabs Movies and TV Shows; without folders they go by kind
        if not value("SELECT 1 FROM categories WHERE kind=?", kind):
            run("INSERT INTO categories(name, folders, place, kind) VALUES(?,'[]',?,?)", f":{kind}", place, kind)
    # A video without video is damaged, which older versions didn't notice. The next scan reads it again.
    run("UPDATE media SET mtime=0, tries=0 WHERE path LIKE '%.mkv' AND tracks IS NOT NULL AND tracks NOT LIKE '%\"type\": \"video\"%'")
    run("CREATE INDEX IF NOT EXISTS media_unlabeled ON media(unlabeled) WHERE unlabeled>0")
    if upgraded:  # old rows have no track details, so the next scan re-reads each file; "fixed" history is kept
        run("INSERT OR IGNORE INTO media(path, size, mtime, status, checked, fixed_at, added) "
            "SELECT path, size, mtime, 'new', checked, CASE status WHEN 'fixed' THEN checked END, ? FROM files", time.time())
    return upgraded
