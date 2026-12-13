"""Settings. Effective value = saved in the web UI, else the container variable, else the default."""
import json, os, re, secrets
from urllib.parse import urlsplit

from . import db
from .media import LANGUAGES, norm

VERSION = "2.1.0"

_csv = lambda s: [x.strip() for x in s.split(",") if x.strip()]
_bool = lambda s: s.strip().lower() in ("1", "true", "yes")

def _web_address(s):
    s = s.strip().rstrip("/")
    return s if not s or "://" in s else "http://" + s  # people naturally write 192.168.1.10:32400


# key: (container variable, default, parser for the variable)
SETTINGS = {
    "media_dirs": ("MEDIA_DIRS", "/media", _csv),
    "preferred_languages": ("PREFERRED_LANGUAGES", "eng", lambda s: [norm(x) for x in _csv(s)]),
    "interval_minutes": ("INTERVAL_MINUTES", "60", int),
    "min_file_age_minutes": ("MIN_FILE_AGE_MINUTES", "30", int),
    "dry_run": ("DRY_RUN", "true", _bool),
    "skip_hardlinked": ("SKIP_HARDLINKED", "true", _bool),
    "plex_url": ("PLEX_URL", "", _web_address),
    "plex_token": ("PLEX_TOKEN", "", str.strip),
    "plex_path_map": ("PLEX_PATH_MAP", "", _csv),
    "arr_path_map": ("ARR_PATH_MAP", "", _csv),
    "webhook_require_key": ("WEBHOOK_REQUIRE_KEY", "true", _bool),
    "log_level": ("LOG_LEVEL", "info", lambda s: s.strip().lower()),
    "backup_interval_days": ("BACKUP_INTERVAL_DAYS", "7", int),
    "backup_retention_days": ("BACKUP_RETENTION_DAYS", "28", int),
    "ui_theme": ("UI_THEME", "auto", lambda s: s.strip().lower()),
    "ui_time_format": ("UI_TIME_FORMAT", "12h", lambda s: s.strip().lower()),
    "ui_relative_dates": ("UI_RELATIVE_DATES", "true", _bool),
    "ui_color_impaired": ("UI_COLOR_IMPAIRED", "false", _bool),
}
SECRET = {"plex_token"}
BOOLEANS = {k for k, (_, _, parse) in SETTINGS.items() if parse is _bool}
NUMBERS = {"interval_minutes": (1, 10080, "minutes"), "min_file_age_minutes": (0, 10080, "minutes"),
           "backup_interval_days": (0, 365, "days"), "backup_retention_days": (0, 3650, "days")}
CHOICES = {"log_level": ("debug", "info", "warning"), "ui_theme": ("auto", "dark", "light"), "ui_time_format": ("12h", "24h")}
EXTENSIONS = tuple("." + x.lower().lstrip(".") for x in _csv(os.environ.get("EXTENSIONS", "mkv,mp4,m4v")))


def from_env(key):
    var, default, parse = SETTINGS[key]
    return parse(os.environ.get(var, default))


def overrides():
    return {r["k"]: json.loads(r["v"]) for r in db.rows("SELECT k, v FROM settings") if r["k"] in SETTINGS}


def get(key):
    saved = db.value("SELECT v FROM settings WHERE k=?", key)
    return json.loads(saved) if saved is not None else from_env(key)


def internal(key, default=None):
    saved = db.value("SELECT v FROM settings WHERE k=?", "_" + key)
    return json.loads(saved) if saved is not None else default


def set_internal(key, val):
    db.run("REPLACE INTO settings VALUES(?, ?)", "_" + key, json.dumps(val))


def api_key(rotate=False):
    key = None if rotate else internal("api_key")
    if not key:
        key = secrets.token_hex(16)
        set_internal("api_key", key)
    return key


def validate(key, val):
    """Return the cleaned value or raise ValueError with a message meant for the settings page."""
    if key in BOOLEANS:
        if not isinstance(val, bool):
            raise ValueError("Must be on or off.")
        return val
    if key in NUMBERS:
        low, high, unit = NUMBERS[key]
        if not isinstance(val, int) or isinstance(val, bool) or not low <= val <= high:
            raise ValueError(f"Enter a whole number of {unit} from {low} to {high}.")
        return val
    if key in CHOICES:
        if val not in CHOICES[key]:
            raise ValueError("Choose one of: " + ", ".join(CHOICES[key]) + ".")
        return val
    if key in ("media_dirs", "preferred_languages", "plex_path_map", "arr_path_map"):
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise ValueError("Must be a list.")
        val = [x.strip() for x in val if x.strip()]
        if key == "preferred_languages":
            val = list(dict.fromkeys(norm(x) for x in val))
            if not val:
                raise ValueError("Choose at least one language.")
            if unknown := [x for x in val if x not in LANGUAGES]:
                raise ValueError(f"Unknown language: {', '.join(unknown)}.")
        elif key == "media_dirs":
            if not val:
                raise ValueError("Add at least one folder.")
            for p in val:
                if not os.path.isabs(p) or not os.path.isdir(p):
                    raise ValueError(f"{p} is not a folder inside the container.")
            val = list(dict.fromkeys(os.path.normpath(p) for p in val))
        elif bad := [p for p in val if not re.fullmatch(r"/[^:]*:/.*", p)]:
            raise ValueError(f"{bad[0]} should look like /from/path:/to/path.")
        return val
    if not isinstance(val, str) or len(val) > 2000:
        raise ValueError("Must be text.")
    val = val.strip()
    if key == "plex_url":
        val = _web_address(val)
    if key == "plex_url" and val:
        u = urlsplit(val)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("Enter a full address starting with http:// or https://.")
    if key == "plex_token" and re.search(r"[^\x21-\x7e]", val):
        raise ValueError("The token contains characters Plex never uses.")
    return val


def save(changes, reset=()):
    clean, errors = {}, {}
    for k, v in changes.items():
        if k not in SETTINGS:
            errors[k] = "Unknown setting."
            continue
        try:
            clean[k] = validate(k, v)
        except ValueError as e:
            errors[k] = str(e)
    if errors:
        return errors
    with db.transaction():
        for k, v in clean.items():
            db.run("REPLACE INTO settings VALUES(?, ?)", k, json.dumps(v))
        for k in reset:
            if k in SETTINGS:
                db.run("DELETE FROM settings WHERE k=?", k)
    return {}


def remap(path, mapping):
    for pair in mapping:
        src, _, dst = pair.partition(":")
        src, dst = src.rstrip("/"), dst.rstrip("/")
        if path == src or path.startswith(src + "/"):
            return dst + path[len(src):]
    return path


def inside(path, roots):
    """True if path is really under one of roots (no ../ tricks, /media2 is not inside /media)."""
    path = os.path.normpath(path)
    return any(path.startswith(os.path.normpath(r).rstrip(os.sep) + os.sep) for r in roots)
