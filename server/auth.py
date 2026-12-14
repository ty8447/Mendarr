"""Accounts, sessions and login throttling."""
import hashlib, hmac, ipaddress, re, secrets, threading, time

from . import config, db

COOKIE = "audiofix_session"  # from the old name, so nobody is signed out by the update
MIN_PASSWORD = 10
OLDEST = 90 * 86400  # however active it is, a session ends after this

_scrypt_slots = threading.BoundedSemaphore(2)  # each hash needs 32 MB; don't let login spam exhaust memory


PASSES = {"scrypt": 1, "scrypt3": 3}  # kind of hash: how often the work is repeated. 3 is what OWASP advises for this much memory
NEWEST = "scrypt3"


def _scrypt(password, salt, kind=NEWEST):
    with _scrypt_slots:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=PASSES[kind], maxmem=2**27)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return f"{NEWEST}${salt.hex()}${_scrypt(password, salt).hex()}"


def check_password(password, stored):
    kind, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), kind).hex(), digest)


_DUMMY = f"{NEWEST}${'00' * 16}${'00' * 64}"  # unknown usernames take as long to reject as wrong passwords


def problem_with_name(username):
    if not 1 <= len(username) <= 64 or any(ord(c) < 32 for c in username):
        return "Enter a username of up to 64 characters."


def problem_with(username, password):
    return problem_with_name(username) or problem_with_password(password, username)


COMMON = {"", "password", "passwort", "passw", "qwerty", "qwertyuiop", "qwertz", "asdfghjkl", "letmein", "welcome", "admin", "administrator", "iloveyou",
          "changeme", "abc", "abcd", "abcdef", "abcdefghij", "monkey", "dragon", "football", "baseball", "sunshine", "princess", "superman", "batman",
          "starwars", "trustno", "master", "login", "secret", "test", "user", "guest", "root", "plex", "mendarr", "sonarr", "radarr", "unraid", "server"}


def problem_with_password(password, username=""):
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters for the password."
    if len(password) > 1024:
        return "That password is too long."
    core = re.sub(r"[\W\d_]+", "", password.lower())  # people add digits and signs to the same few words
    if core in COMMON or core == username.lower() or len(set(password.lower())) < 5:
        return "That password is too easy to guess. Three or four random words work well."


def setup_needed():
    return not db.value("SELECT 1 FROM users")


def create_first_user(username, password):
    """Only ever succeeds once. Returns the user id, or None if an account already exists."""
    hashed = hash_password(password)
    with db.transaction():
        if not setup_needed():
            return None
        return db.run("INSERT INTO users(username, password, created) VALUES(?,?,?)", username, hashed, time.time()).lastrowid


def verify(username, password):
    user = db.one("SELECT * FROM users WHERE username=?", username)
    ok = check_password(password[:1025], user["password"] if user else _DUMMY)
    if ok and user and not user["password"].startswith(NEWEST + "$"):
        db.run("UPDATE users SET password=? WHERE id=? AND password=?", hash_password(password[:1025]), user["id"], user["password"])
    return user if ok and user else None


def set_password(user_id, password, keep_token=None):
    """Change the password and sign out every other session."""
    hashed = hash_password(password)
    with db.transaction():
        db.run("UPDATE users SET password=? WHERE id=?", hashed, user_id)
        db.run("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", user_id, _digest(keep_token or ""))


# ---- sessions: the browser holds a random token, the database only its hash ----

def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def lifetime(remember):
    """How long a session lasts without being used."""
    return config.get("session_days") * 86400 if remember else config.get("session_hours") * 3600


def start_session(user_id, remember, ip, agent):
    token, now = secrets.token_urlsafe(32), time.time()
    db.run("DELETE FROM sessions WHERE seen + ttl < ?", now)
    db.run("INSERT INTO sessions(token_hash, user_id, created, seen, ttl, ip, agent, confirmed) VALUES(?,?,?,?,?,?,?,?)",
           _digest(token), user_id, now, now, lifetime(remember), ip, agent[:200], now)
    return token


CONFIRMED = 15 * 60  # how long a typed password counts for changes that a stolen session must not be able to make


def confirm(token):
    db.run("UPDATE sessions SET confirmed=? WHERE token_hash=?", time.time(), _digest(token or ""))


def new_place(ip):
    """True if nobody signed in from this address before. Remembers it."""
    known, at = config.internal("known_places", []), place(ip)
    config.set_internal("known_places", [x for x in known if x != at][-99:] + [at])
    return at not in known


def place(ip):
    """An IPv6 connection has billions of addresses, so its whole network counts as one."""
    try:
        address = ipaddress.ip_address(ip.split("%")[0])
        address = getattr(address, "ipv4_mapped", None) or address
        return str(address if address.version == 4 else ipaddress.ip_network((address, 64), strict=False))
    except ValueError:
        return ip


def session_user(token):
    if not token:
        return None
    s = db.one("SELECT s.seen, s.ttl, s.created, s.confirmed, u.id, u.username FROM sessions s JOIN users u ON u.id=s.user_id WHERE token_hash=?", _digest(token))
    now = time.time()
    if not s or s["seen"] + s["ttl"] < now or s["created"] + OLDEST < now:
        return None
    if now - s["seen"] > 60:
        db.run("UPDATE sessions SET seen=? WHERE token_hash=?", now, _digest(token))
    return {"id": s["id"], "username": s["username"], "confirmed": 0 <= now - (s["confirmed"] or 0) < CONFIRMED}


def end_session(token):
    db.run("DELETE FROM sessions WHERE token_hash=?", _digest(token or ""))


def list_sessions(user_id, token):
    current = _digest(token or "")
    return [dict(current=s["token_hash"] == current, created=s["created"], seen=s["seen"], ip=s["ip"], agent=s["agent"])
            for s in db.rows("SELECT * FROM sessions WHERE user_id=? AND seen + ttl > ? ORDER BY seen DESC", user_id, time.time())]


def end_other_sessions(user_id, token):
    return db.run("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", user_id, _digest(token or "")).rowcount


# ---- throttling: a few free attempts per address, then a wait that doubles up to 15 minutes ----

class Throttle:
    def __init__(self):
        self.fails, self.lock, self.told = {}, threading.Lock(), 0

    def attempt(self, ip):
        """Count an attempt before checking it, so parallel guesses can't slip through. Returns seconds to wait, 0 = go ahead."""
        now, free, ip = time.time(), config.get("login_attempts"), place(ip)
        with self.lock:
            if len(self.fails) > 5000:
                self.fails = {k: v for k, v in self.fails.items() if now - v[1] < 3600}
            n, last = self.fails.get(ip, (0, 0))
            if now - last > 3600:
                n = 0
            wait = last + min(15 * 2 ** min(n - free, 10), 900) - now if n >= free else 0
            if wait > 0:
                return int(wait) + 1
            self.fails[ip] = (n + 1, now)
            return 0

    def clear(self, ip):
        with self.lock:
            self.fails.pop(place(ip), None)

    def tell(self):
        """True once in a while, so that an attack leads to one message and not to hundreds."""
        with self.lock:
            due = time.time() - self.told > 1800
            if due:
                self.told = time.time()
            return due


throttle = Throttle()


def client(environ, trusted=None):
    """-> (client ip, is https). Forwarded headers count only when the direct peer is one of the trusted proxies."""
    trusted = config.get("trusted_proxies") if trusted is None else trusted
    ip, https = environ.get("REMOTE_ADDR", ""), environ.get("wsgi.url_scheme") == "https"
    if trusted and config.within(ip, trusted):
        https = environ.get("HTTP_X_FORWARDED_PROTO", "").split(",")[-1].strip() == "https"
        for hop in reversed([x.strip() for x in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if x.strip()]):
            ip = hop
            if not config.within(hop, trusted):
                break
    return ip, https
