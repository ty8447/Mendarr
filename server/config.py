"""Settings. Effective value = saved in the web UI, else the container variable, else the default."""
import glob, ipaddress, json, logging, os, re, secrets, time
from urllib.parse import urlsplit

from . import db
from .media import LANGUAGES, norm, plan

VERSION = "3.8.1"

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
    "detect_at_once": ("DETECT_AT_ONCE", "3", int),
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
    "issues_approval": ("APPROVE_ISSUES", "false", _bool),
    "issue_rules": ("ISSUE_RULES", "", lambda s: _rules(s)),
    "issues_auto_limit": ("REPAIRS_PER_DAY", "0", int),
    "issues_close": ("AUTOCLOSE_ISSUES", "true", _bool),
    "issues_whole_show": ("ALLOW_SERIES_SCOPE", "false", _bool),
    "issues_poll_minutes": ("POLL_MINUTES", "10", int),
    "issues_retry_hours": ("RETRY_HOURS", "6", int),
    "issues_max_searches": ("MAX_ATTEMPTS", "3", int),
    "find_language": ("FIND_LANGUAGE", "false", _bool),
    "language_searches_per_day": ("LANGUAGE_SEARCHES_PER_DAY", "50", int),
    "language_at_once": ("LANGUAGE_AT_ONCE", "3", int),
    "language_retry_days": ("LANGUAGE_RETRY_DAYS", "30", int),
    "set_permissions": ("SET_PERMISSIONS", "false", _bool),
    "chmod_files": ("CHMOD_FILES", "664", str.strip),
    "chown_group": ("CHOWN_GROUP", "", str.strip),
    "min_free_space_gb": ("MIN_FREE_SPACE_GB", "0", int),
    "url_base": ("URL_BASE", "", lambda s: "/" + s.strip().strip("/") if s.strip().strip("/") else ""),
    "instance_name": ("INSTANCE_NAME", "Mendarr", str.strip),
    "application_url": ("APPLICATION_URL", "", _web_address),
    "trusted_proxies": ("TRUSTED_PROXIES", "", _csv),
    "allowed_networks": ("ALLOWED_NETWORKS", "", _csv),
    "certificate_validation": ("CERTIFICATE_VALIDATION", "enabled", lambda s: s.strip().lower()),
    "session_hours": ("SESSION_HOURS", "12", int),
    "session_days": ("SESSION_DAYS", "30", int),
    "login_attempts": ("LOGIN_ATTEMPTS", "5", int),
    "proxy_enabled": ("PROXY_ENABLED", "false", _bool),
    "proxy_host": ("PROXY_HOST", "", str.strip),
    "proxy_port": ("PROXY_PORT", "8080", int),
    "proxy_username": ("PROXY_USERNAME", "", str.strip),
    "proxy_password": ("PROXY_PASSWORD", "", str),
    "proxy_ignored": ("PROXY_IGNORED", "", lambda s: [x.lower() for x in _csv(s)]),
    "allowed_hosts": ("ALLOWED_HOSTS", "", lambda s: [x.lower() for x in _csv(s)]),
    "check_updates": ("CHECK_UPDATES", "true", _bool),
    "log_level": ("LOG_LEVEL", "info", lambda s: s.strip().lower()),
    "log_size_limit": ("LOG_SIZE_LIMIT", "1", int),
    "backup_folder": ("BACKUP_FOLDER", "backups", str.strip),
    "backup_interval_days": ("BACKUP_INTERVAL_DAYS", "7", int),
    "backup_retention_days": ("BACKUP_RETENTION_DAYS", "28", int),
    "ui_theme": ("UI_THEME", "auto", lambda s: s.strip().lower()),
    "ui_language": ("UI_LANGUAGE", "auto", lambda s: s.strip().lower()),
    "ui_short_date": ("UI_SHORT_DATE", "MMM D YYYY", str.strip),
    "ui_long_date": ("UI_LONG_DATE", "dddd, MMMM D YYYY", str.strip),
    "ui_time_format": ("UI_TIME_FORMAT", "12h", lambda s: s.strip().lower()),
    "ui_relative_dates": ("UI_RELATIVE_DATES", "true", _bool),
    "ui_color_impaired": ("UI_COLOR_IMPAIRED", "false", _bool),
}
SECRET = {"plex_token", "proxy_password"}
BOOLEANS = {k for k, (_, _, parse) in SETTINGS.items() if parse is _bool}
NUMBERS = {"detect_at_once": (1, 8, "files"), "interval_minutes": (1, 10080, "minutes"), "min_file_age_minutes": (0, 10080, "minutes"),
           "backup_interval_days": (0, 365, "days"), "backup_retention_days": (0, 3650, "days"),
           "issues_poll_minutes": (1, 1440, "minutes"), "issues_retry_hours": (1, 720, "hours"), "issues_max_searches": (1, 20, "searches"), "issues_auto_limit": (0, 1000, "repairs"),
           "language_searches_per_day": (1, 500, "searches"), "language_at_once": (1, 20, "downloads"), "language_retry_days": (1, 365, "days"),
           "min_free_space_gb": (0, 100_000, "gigabytes"), "log_size_limit": (1, 10, "megabytes"), "proxy_port": (1, 65535, "a port"),
           "session_hours": (1, 168, "hours"), "session_days": (1, 90, "days"), "login_attempts": (3, 20, "attempts")}
UI_LANGUAGES = {"en": "English"}  # every file in static/lang adds one: {"_name": "Español", "English text": "its translation"}
for _file in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "lang", "*.json"))):
    with open(_file, encoding="utf-8") as _f:
        UI_LANGUAGES[os.path.basename(_file)[:-5]] = json.load(_f)["_name"]
ISSUE_TYPES = ("video", "audio", "subtitles", "other")
CHOICES = {"same_language": ("file", "most", "fewest"), "untagged_language": ("", *LANGUAGES), "log_level": ("debug", "info", "warning"), "ui_theme": ("auto", "dark", "light"), "ui_time_format": ("12h", "24h"),
           "chmod_files": ("664", "644", "666", "660", "640", "600"), "certificate_validation": ("enabled", "local"), "ui_language": ("auto", *UI_LANGUAGES),
           "ui_short_date": ("MMM D YYYY", "D MMM YYYY", "MM/DD/YYYY", "DD/MM/YYYY", "DD.MM.YYYY", "YYYY-MM-DD"), "ui_long_date": ("dddd, MMMM D YYYY", "dddd, D MMMM YYYY")}
# Parts of the container that are never media, whatever MEDIA_DIRS or the settings page say.
SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/root", "/run", "/sbin", "/sys", "/usr")
EXTENSIONS = tuple("." + x.lower().lstrip(".") for x in _csv(os.environ.get("EXTENSIONS", "mkv,mp4,m4v")))


def _rules(text):
    from . import approvals
    try:
        return approvals.clean(json.loads(text or "[]"))
    except ValueError as e:
        logging.getLogger("mendarr").warning("ISSUE_RULES was not used: %s", e)
        return []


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
            raise ValueError(f"Enter {'a port' if key == 'proxy_port' else f'a whole number of {unit}'} from {low} to {high}.")
        return val
    if key in CHOICES:
        if val not in CHOICES[key]:
            raise ValueError("Choose one from the list.")
        return val
    if key == "issue_rules":
        from . import approvals
        return approvals.clean(val)
    if key == "folder_languages":
        if not isinstance(val, dict):
            raise ValueError("Must be a ranking for each folder.")
        return {os.path.normpath(folder): validate("preferred_languages", langs) for folder, langs in val.items() if langs}
    if key in ("media_dirs", "preferred_languages", "plex_path_map", "arr_path_map", "allowed_hosts", "issue_types", "trusted_proxies", "allowed_networks", "proxy_ignored"):
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise ValueError("Must be a list.")
        val = [x.strip() for x in val if x.strip()]
        if key == "issue_types":
            if not set(val) <= set(ISSUE_TYPES):
                raise ValueError("Choose from the list.")
            return [x for x in ISSUE_TYPES if x in val]
        if key in ("trusted_proxies", "allowed_networks"):
            return list(dict.fromkeys(_network(x, key == "trusted_proxies") for x in val))
        if key in ("allowed_hosts", "proxy_ignored"):
            val = list(dict.fromkeys(x.lower() for x in val))
            if bad := [x for x in val if not re.fullmatch(r"[a-z0-9.*:_-]{1,253}" if key == "proxy_ignored" else r"[a-z0-9.*_-]{1,253}", x)]:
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
    if key == "proxy_password":  # may start or end with a space
        if re.search(r"[\x00-\x1f\x7f]", val):
            raise ValueError("The password contains characters that can't be sent.")
        return val
    val = val.strip()
    if key in ("plex_url", "application_url"):
        val = _web_address(val)
    if key in ("plex_url", "application_url") and val:
        u = urlsplit(val)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("Enter a full address starting with http:// or https://.")
    if key == "plex_token" and re.search(r"[^\x21-\x7e]", val):
        raise ValueError("The token contains characters Plex never uses.")
    if key == "url_base":
        val = "/" + val.strip("/") if val.strip("/") else ""
        if val and (not re.fullmatch(r"(/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+", val) or val.split("/")[1] in ("api", "static")):
            raise ValueError("Enter a path such as /mendarr.")
    if key == "instance_name" and (not 1 <= len(val) <= 40 or not val.isprintable()):
        raise ValueError("Enter a name of up to 40 characters.")
    if key == "proxy_host" and not re.fullmatch(r"[A-Za-z0-9._-]{0,253}|[0-9a-fA-F:]{2,39}", val):
        raise ValueError("Enter only the host name or IP address. The port has its own field.")
    if key == "proxy_username" and re.search(r"[\x00-\x1f\x7f:]", val):
        raise ValueError("The username contains characters that can't be sent.")
    if key == "chown_group" and val:
        group_id(val, strict=True)
    if key == "backup_folder":
        val = val or "backups"
        backup_folder(val, create=True)
    return val


def _network(text, proxy):
    try:
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise ValueError(f"{text} isn't an IP address or a range such as 192.168.1.0/24.") from None
    if proxy and net.prefixlen < 7:  # believing everyone would let anyone pretend to come from anywhere
        raise ValueError(f"{text} covers too many addresses to trust. Enter only your proxy's own address.")
    return str(net.network_address) if net.num_addresses == 1 else str(net)


def within(ip, networks):
    """True if an address is in one of the networks. Anything unreadable is not."""
    try:
        address = ipaddress.ip_address(ip)
        address = getattr(address, "ipv4_mapped", None) or address
    except ValueError:
        return False
    for n in networks:
        try:
            if address in ipaddress.ip_network(n, strict=False):
                return True
        except ValueError:
            pass  # a typing error in a container variable
    return False


def group_id(name, strict=False):
    """Number of a group given by name or number. strict: refuse one that this app can't hand files to."""
    try:
        import grp
        gid = int(name) if name.isdecimal() else grp.getgrnam(name).gr_gid
    except (ImportError, KeyError, OverflowError):
        raise ValueError(f"There is no group {name} in the container. Enter its number instead.") from None
    if strict and os.geteuid() != 0 and gid not in (os.getegid(), *os.getgroups()):
        mine = ", ".join(map(str, sorted({os.getegid(), *os.getgroups()})))
        raise ValueError(f"The container isn't in group {gid}, so it can't give files to it. It is in: {mine}. Set PGID to change that.")
    return gid


def config_dir():
    return os.path.dirname(os.path.realpath(db._path))


def backup_folder(val=None, create=False):
    """Where backups go, or ValueError. They hold keys, so never in a folder that media servers read. Outside the config folder it has to exist already."""
    home = config_dir()
    val = val or get("backup_folder")
    path = os.path.realpath(os.path.join(home, val))
    if inside(path, [home]):
        if os.path.relpath(path, home).split(os.sep)[0] in ("logs", "posters") or os.path.isfile(path):
            raise ValueError("That folder is used for something else.")
        if create:
            os.makedirs(path, mode=0o700, exist_ok=True)
    elif not os.path.isabs(val):
        raise ValueError(f"That leads out of {home}. Enter a full path starting with / instead.")
    else:
        media_dirs = [os.path.realpath(d) for d in get("media_dirs")]
        if path in media_dirs or inside(path, media_dirs):
            raise ValueError("Choose a folder outside your media folders. Backups hold keys, and other apps read those folders.")
        if system_folder(path):
            raise ValueError(f"{path} belongs to the container itself.")
        if not os.path.isdir(path):
            raise ValueError(f"{path} is not a folder inside the container.")
    if create and not os.access(path, os.W_OK):
        raise ValueError(f"{path} is read-only.")
    return path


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
    if clean.get("proxy_username") == "":
        clean["proxy_password"] = ""
    after = lambda k: from_env(k) if k in reset else clean.get(k, get(k))
    if not errors and after("proxy_enabled") and not after("proxy_host") and {"proxy_enabled", "proxy_host"} & {*clean, *reset}:
        errors["proxy_host"] = "Enter the address of the proxy."
    if not errors and _misdirects(("plex_url",), "plex_token", clean, reset):
        errors["plex_url"] = "Enter the Plex token again. A saved token is only ever sent to the address it was saved for."
    if not errors and _misdirects(("proxy_host", "proxy_port"), "proxy_password", clean, reset):
        errors["proxy_host"] = "Enter the proxy password again. A saved password is only ever sent to the address it was saved for."
    if errors:
        return errors
    with db.transaction():
        for k, v in clean.items():
            db.run("REPLACE INTO settings VALUES(?, ?)", k, json.dumps(v))
        for k in reset:
            if k in SETTINGS:
                db.run("DELETE FROM settings WHERE k=?", k)
    return {}


def _misdirects(address, secret, clean, reset):
    """Would this save pair an already stored secret with another address? That would let a hijacked session steal it."""
    after = lambda k: from_env(k) if k in reset else clean.get(k, get(k))
    keys = (*address, secret)
    now = tuple(map(after, keys))
    typed = clean.get(secret) and secret not in reset
    return bool(all(now) and not (typed or now == tuple(map(get, keys)) or now == tuple(map(from_env, keys))))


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


_known = {"key": None}  # where the root folders lead, for two seconds: asking the disk again for each of 20,000 files takes minutes


def _roots():
    global _known
    dirs = get("media_dirs")
    key, now = (db._path, *dirs), time.monotonic()
    known = _known
    if known["key"] != key or now > known["until"]:
        good = [d for d in dirs if not system_folder(d)]
        known = dict(key=key, until=now + 2, roots=good, real=[os.path.realpath(d) for d in good])
        _known = known
    return known


def roots():
    """The only folders this app may look in."""
    return list(_roots()["roots"])


def allowed(path):
    """The one rule for touching a file: it is in a root folder, and still is after following every symbolic link."""
    known = _roots()  # the links in the path itself are always followed anew
    return inside(path, known["roots"]) and inside(os.path.realpath(path), known["real"])


class Rules:
    """How to order audio tracks, read from the settings once so that thousands of files can be judged quickly."""
    def __init__(self):
        self.default = get("preferred_languages")
        self.folders = sorted(get("folder_languages").items(), key=lambda f: -len(f[0]))
        self.options = dict(same=get("same_language"), commentary_last=get("commentary_last"), untagged=get("untagged_language"))

    def inherited(self, path):
        """-> (ranking, folder it was set for or None) for titles without a ranking of their own."""
        return next(((langs, folder) for folder, langs in self.folders if path == folder or inside(path, [folder])), (self.default, None))

    def primary(self, path, own=None, original=None):
        """The language that should come first, or None if that is the original language and nobody knows which one that is."""
        first = (json.loads(own) if own else self.inherited(path)[0])[0]
        return original if first == ORIGINAL else first

    def ranking(self, path, own=None, original=None):
        """The languages that apply to a file: its title's, else its folder's, else the default, with "original" filled in."""
        ranked = json.loads(own) if own else self.inherited(path)[0]
        return list(dict.fromkeys(original if x == ORIGINAL else x for x in ranked if x != ORIGINAL or original))

    def plan(self, tracks, path, own=None, original=None):
        return plan(tracks, self.ranking(path, own, original), **self.options)
