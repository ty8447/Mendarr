"""Accounts, sessions and login throttling."""
import hashlib, hmac, ipaddress, os, secrets, threading, time

from . import db

COOKIE = "audiofix_session"  # from the old name, so nobody is signed out by the update
SHORT, LONG = 12 * 3600, 30 * 86400   # idle lifetime without / with "keep me signed in"
MIN_PASSWORD = 10
OLDEST = 90 * 86400  # however active it is, a session ends after this
TRUSTED = [ipaddress.ip_network(x.strip(), strict=False) for x in os.environ.get("TRUSTED_PROXIES", "").split(",") if x.strip()]

_scrypt_slots = threading.BoundedSemaphore(2)  # each hash needs 32 MB; don't let login spam exhaust memory


def _scrypt(password, salt):
    with _scrypt_slots:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def check_password(password, stored):
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), digest)


_DUMMY = f"scrypt${'00' * 16}${'00' * 64}"  # unknown usernames take as long to reject as wrong passwords


def problem_with(username, password):
    if not 1 <= len(username) <= 64 or any(ord(c) < 32 for c in username):
        return "Enter a username of up to 64 characters."
    return problem_with_password(password)


def problem_with_password(password):
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters for the password."
    if len(password) > 1024:
        return "That password is too long."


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


def start_session(user_id, remember, ip, agent):
    token, now = secrets.token_urlsafe(32), time.time()
    db.run("DELETE FROM sessions WHERE seen + ttl < ?", now)
    db.run("INSERT INTO sessions VALUES(?,?,?,?,?,?,?)", _digest(token), user_id, now, now, LONG if remember else SHORT, ip, agent[:200])
    return token


def session_user(token):
    if not token:
        return None
    s = db.one("SELECT s.seen, s.ttl, s.created, u.id, u.username FROM sessions s JOIN users u ON u.id=s.user_id WHERE token_hash=?", _digest(token))
    now = time.time()
    if not s or s["seen"] + s["ttl"] < now or s["created"] + OLDEST < now:
        return None
    if now - s["seen"] > 60:
        db.run("UPDATE sessions SET seen=? WHERE token_hash=?", now, _digest(token))
    return {"id": s["id"], "username": s["username"]}


def end_session(token):
    db.run("DELETE FROM sessions WHERE token_hash=?", _digest(token or ""))


def list_sessions(user_id, token):
    current = _digest(token or "")
    return [dict(current=s["token_hash"] == current, created=s["created"], seen=s["seen"], ip=s["ip"], agent=s["agent"])
            for s in db.rows("SELECT * FROM sessions WHERE user_id=? AND seen + ttl > ? ORDER BY seen DESC", user_id, time.time())]


def end_other_sessions(user_id, token):
    return db.run("DELETE FROM sessions WHERE user_id=? AND token_hash!=?", user_id, _digest(token or "")).rowcount


# ---- throttling: 5 free attempts per address, then a wait that doubles up to 15 minutes ----

class Throttle:
    def __init__(self):
        self.fails, self.lock = {}, threading.Lock()

    def attempt(self, ip):
        """Count an attempt before checking it, so parallel guesses can't slip through. Returns seconds to wait, 0 = go ahead."""
        now = time.time()
        with self.lock:
            if len(self.fails) > 5000:
                self.fails = {k: v for k, v in self.fails.items() if now - v[1] < 3600}
            n, last = self.fails.get(ip, (0, 0))
            if now - last > 3600:
                n = 0
            wait = last + min(15 * 2 ** (n - 5), 900) - now if n >= 5 else 0
            if wait > 0:
                return int(wait) + 1
            self.fails[ip] = (n + 1, now)
            return 0

    def clear(self, ip):
        with self.lock:
            self.fails.pop(ip, None)


throttle = Throttle()


def _trusted(ip):
    try:
        return any(ipaddress.ip_address(ip) in net for net in TRUSTED)
    except ValueError:
        return False


def client(environ):
    """-> (client ip, is https). Forwarded headers count only when the direct peer is in TRUSTED_PROXIES."""
    ip, https = environ.get("REMOTE_ADDR", ""), environ.get("wsgi.url_scheme") == "https"
    if _trusted(ip):
        https = environ.get("HTTP_X_FORWARDED_PROTO", "").split(",")[-1].strip() == "https"
        for hop in reversed([x.strip() for x in environ.get("HTTP_X_FORWARDED_FOR", "").split(",") if x.strip()]):
            ip = hop
            if not _trusted(hop):
                break
    return ip, https
