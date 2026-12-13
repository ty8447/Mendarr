"""Settings. Effective value = saved in the web UI, else the container variable, else the default."""
import json, os, re, secrets
from urllib.parse import urlsplit

from . import db
from .media import LANGUAGES, norm, plan

VERSION = "3.0.0"

ORIGINAL = "original"  # in a ranking: the language the title was made in, as known by Sonarr or Radarr
_csv = lambda s: [x.strip() for x in s.split(",") if x.strip()]
_bool = lambda s: s.strip().lower() in ("1", "true", "yes")

def _by_folder(s):
    """/data/media/anime=jpn,eng; /data/media/kids=spa"""
    pairs = (part.partition("=") for part in s.split(";") if "=" in part)
    return {folder.strip(): [norm_rank(x) for x in _csv(langs)] for folder, _, langs in pairs}


def norm_rank(x):
    return ORIGINAL if x.strip().lower() == ORIGINAL else norm(x)


def _web_address(s):
    s = s.strip().rstrip("/")
    return s if not s or "://" in s else "http://" + s  # people naturally write 192.168.1.10:32400


# key: (container variable, default, parser for the variable)
SETTINGS = {
    "media_dirs": ("MEDIA_DIRS", "/media", _csv),
    "preferred_languages": ("PREFERRED_LANGUAGES", "eng", lambda s: [norm_rank(x) for x in _csv(s)]),
    "folder_languages": ("FOLDER_LANGUAGES", "", _by_folder),
    "same_language": ("SAME_LANGUAGE", "file", lambda s: s.strip().lower()),
    "commentary_last": ("COMMENTARY_LAST", "false", _bool),
    "untagged_language": ("UNTAGGED_LANGUAGE", "", lambda s: norm(s) if s.strip() else ""),
    "monitor_new": ("MONITOR_NEW", "true", _bool),
    "interval_minutes": ("INTERVAL_MINUTES", "60", int),
    "min_file_age_minutes": ("MIN_FILE_AGE_MINUTES", "30", int),
    "dry_run": ("DRY_RUN", "true", _bool),
    "skip_hardlinked": ("SKIP_HARDLINKED", "true", _bool),
    "plex_url": ("PLEX_URL", "", _web_address),
    "plex_token": ("PLEX_TOKEN", "", str.strip),
    "plex_path_map": ("PLEX_PATH_MAP", "", _csv),
    "arr_path_map": ("ARR_PATH_MAP", "", _csv),
    "webhook_require_key": ("WEBHOOK_REQUIRE_KEY", "true", _bool),
    "issues_auto": ("REPAIR_ISSUES", "false", _bool),
    "issue_types": ("ALLOWED_ISSUE_TYPES", "video,audio,subtitles", lambda s: [x.lower() for x in _csv(s)]),
    "issues_close": ("AUTOCLOSE_ISSUES", "true", _bool),
    "issues_whole_show": ("ALLOW_SERIES_SCOPE", "false", _bool),
    "issues_poll_minutes": ("POLL_MINUTES", "10", int),
    "issues_retry_hours": ("RETRY_HOURS", "6", int),
    "issues_max_searches": ("MAX_ATTEMPTS", "3", int),
    "allowed_hosts": ("ALLOWED_HOSTS", "", lambda s: [x.lower() for x in _csv(s)]),
    "check_updates": ("CHECK_UPDATES", "true", _bool),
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
           "backup_interval_days": (0, 365, "days"), "backup_retention_days": (0, 3650, "days"),
           "issues_poll_minutes": (1, 1440, "minutes"), "issues_retry_hours": (1, 720, "hours"), "issues_max_searches": (1, 20, "searches")}
ISSUE_TYPES = ("video", "audio", "subtitles", "other")
CHOICES = {"same_language": ("file", "most", "fewest"), "untagged_language": ("", *LANGUAGES), "log_level": ("debug", "info", "warning"), "ui_theme": ("auto", "dark", "light"), "ui_time_format": ("12h", "24h")}
# Parts of the container that are never media, whatever MEDIA_DIRS or the settings page say.
SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/root", "/run", "/sbin", "/sys", "/usr")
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
            raise ValueError("Choose one from the list.")
        return val
    if key == "folder_languages":
        if not isinstance(val, dict):
            raise ValueError("Must be a ranking for each folder.")
        return {os.path.normpath(folder): validate("preferred_languages", langs) for folder, langs in val.items() if langs}
    if key in ("media_dirs", "preferred_languages", "plex_path_map", "arr_path_map", "allowed_hosts", "issue_types"):
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise ValueError("Must be a list.")
        val = [x.strip() for x in val if x.strip()]
        if key == "issue_types":
            if not set(val) <= set(ISSUE_TYPES):
                raise ValueError("Choose from the list.")
            return [x for x in ISSUE_TYPES if x in val]
        if key == "allowed_hosts":
            val = list(dict.fromkeys(x.lower() for x in val))
            if bad := [x for x in val if not re.fullmatch(r"[a-z0-9.*_-]{1,253}", x)]:
                raise ValueError(f"{bad[0]} isn't a host name or IP address. Leave out http:// and the port.")
            return val
        if key == "preferred_languages":
            val = list(dict.fromkeys(norm_rank(x) for x in val))
            if not val:
                raise ValueError("Choose at least one language.")
            if unknown := [x for x in val if x not in LANGUAGES and x != ORIGINAL]:
                raise ValueError(f"Unknown language: {', '.join(unknown)}.")
        elif key == "media_dirs":
            if not val:
                raise ValueError("Add at least one folder.")
            for p in val:
                if not os.path.isabs(p) or not os.path.isdir(p):
                    raise ValueError(f"{p} is not a folder inside the container.")
                if system_folder(p):
                    raise ValueError(f"{p} belongs to the container itself and can't hold media.")
            val = list(dict.fromkeys("/" + os.path.normpath(p).lstrip("/") for p in val))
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
    if not errors and _misdirects_token(clean, reset):
        errors["plex_url"] = "Enter the Plex token again. A saved token is only ever sent to the address it was saved for."
    if errors:
        return errors
    with db.transaction():
        for k, v in clean.items():
            db.run("REPLACE INTO settings VALUES(?, ?)", k, json.dumps(v))
        for k in reset:
            if k in SETTINGS:
                db.run("DELETE FROM settings WHERE k=?", k)
    return {}


def _misdirects_token(clean, reset):
    """Would this save pair an already stored token with another address? That would let a hijacked session steal it."""
    after = lambda k: from_env(k) if k in reset else clean.get(k, get(k))
    url, token = after("plex_url"), after("plex_token")
    typed = clean.get("plex_token") and "plex_token" not in reset
    same = (url, token) == (get("plex_url"), get("plex_token"))
    container = (url, token) == (from_env("plex_url"), from_env("plex_token"))
    return bool(url and token and not (typed or same or container))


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


def system_folder(path):
    """True for the container's own folders, including this app's code and its database."""
    real = os.path.realpath(path)
    app = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    own = (*SYSTEM, app, os.path.dirname(os.path.realpath(db._path)))
    return real == "/" or any(real == d or real.startswith(d + "/") for d in own)


def roots():
    """The only folders this app may look in."""
    return [d for d in get("media_dirs") if not system_folder(d)]


def allowed(path):
    """The one rule for touching a file: it is in a root folder, and still is after following every symbolic link."""
    dirs = roots()
    return inside(path, dirs) and inside(os.path.realpath(path), [os.path.realpath(d) for d in dirs])


class Rules:
    """How to order audio tracks, read from the settings once so that thousands of files can be judged quickly."""
    def __init__(self):
        self.default = get("preferred_languages")
        self.folders = sorted(get("folder_languages").items(), key=lambda f: -len(f[0]))
        self.options = dict(same=get("same_language"), commentary_last=get("commentary_last"), untagged=get("untagged_language"))

    def inherited(self, path):
        """-> (ranking, folder it was set for or None) for titles without a ranking of their own."""
        return next(((langs, folder) for folder, langs in self.folders if path == folder or inside(path, [folder])), (self.default, None))

    def ranking(self, path, own=None, original=None):
        """The languages that apply to a file: its title's, else its folder's, else the default, with "original" filled in."""
        ranked = json.loads(own) if own else self.inherited(path)[0]
        return list(dict.fromkeys(original if x == ORIGINAL else x for x in ranked if x != ORIGINAL or original))

    def plan(self, tracks, path, own=None, original=None):
        return plan(tracks, self.ranking(path, own, original), **self.options)
