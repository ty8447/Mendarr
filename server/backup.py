"""Backups of the database: settings, account, library choices and history."""
import contextlib, logging, os, re, sqlite3, threading, time, zipfile

from . import config, db

log = logging.getLogger("mendarr")
NAME = re.compile(r"(?:mendarr|plex-audiofix)_(scheduled|manual)_v[\d.]+_\d{4}\.\d\d\.\d\d_\d\d\.\d\d\.\d\d\.zip")
_lock = threading.Lock()


def folder():
    try:
        return config.backup_folder()
    except (ValueError, OSError) as e:
        default = os.path.join(config.config_dir(), "backups")
        log.warning("backups go to %s instead of the chosen folder: %s", default, e)
        return default


def create(kind="manual"):
    with _lock:
        to = folder()
        os.makedirs(to, mode=0o700, exist_ok=True)
        name = f"mendarr_{kind}_v{config.VERSION}_{time.strftime('%Y.%m.%d_%H.%M.%S')}.zip"
        copy, part = os.path.join(config.config_dir(), ".backup.db"), os.path.join(to, ".mendarr-backup.part")
        for old in (copy, part):  # never write through something that is already there, such as a planted link
            if os.path.lexists(old):
                os.remove(old)
        try:
            with contextlib.closing(sqlite3.connect(copy)) as out:
                db.conn().backup(out)  # consistent even while the app is writing
                out.execute("DELETE FROM sessions")
                out.commit()
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # holds the Plex token and password hash
            with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(copy, "state.db")
            os.replace(part, os.path.join(to, name))
        finally:
            for leftover in (copy, part):
                with contextlib.suppress(OSError):
                    os.remove(leftover)
        log.info("backup created: %s", name)
        return name


def listing():
    at = folder()
    try:
        names = [n for n in os.listdir(at) if NAME.fullmatch(n)]
    except OSError:
        return []
    out = []
    for n in names:
        with contextlib.suppress(OSError):
            st = os.lstat(os.path.join(at, n))
            out.append(dict(name=n, type=NAME.fullmatch(n)[1], size=st.st_size, time=st.st_mtime))
    return sorted(out, key=lambda b: b["time"], reverse=True)


def path_of(name):
    """Full path of an existing backup, or None. Only names that this module creates are accepted."""
    path = os.path.join(folder(), name) if NAME.fullmatch(name) else ""
    return path if os.path.isfile(path) and not os.path.islink(path) else None


def due():
    """When the next scheduled backup should run, or None if they are turned off."""
    days = config.get("backup_interval_days")
    last = max((b["time"] for b in listing() if b["type"] == "scheduled"), default=0)
    return last + days * 86400 if days else None


def clean():
    keep = config.get("backup_retention_days")
    for b in listing():
        if keep and b["type"] == "scheduled" and time.time() - b["time"] > keep * 86400:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder(), b["name"]))
