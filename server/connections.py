"""Notification connections: where to send messages, and for which events."""
import json, logging, os, re, socket, time, urllib.error, urllib.request
from urllib.parse import urlsplit

from . import config, db

log = logging.getLogger("mendarr")
EVENTS = {"fixed": "On File Fixed", "failed": "On Fix Failed", "health": "On Health Issue", "issue": "On Reported Issue"}

# type: (label, {field: (label, secret, help)})
TYPES = {
    "discord": ("Discord", {"url": ("Webhook URL", True, "In Discord: Server Settings > Integrations > Webhooks.")}),
    "telegram": ("Telegram", {"token": ("Bot Token", True, "The token @BotFather gave you."),
                              "chat_id": ("Chat ID", False, "Your chat, group or @channel. The bot must be allowed to post there.")}),
    "ntfy": ("ntfy", {"url": ("Topic URL", True, "For example https://ntfy.sh/my-topic.")}),
    "webhook": ("Webhook", {"url": ("URL", True, "Receives a POST with JSON: event and message.")}),
}


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would take the Plex token or a notification to an address nobody entered."""
    def redirect_request(self, *args):
        return None


_open = urllib.request.build_opener(_NoRedirects).open
MAX_ANSWER = 64 * 1024 * 1024


def http(url, data=None, headers=None, timeout=30, method=None):
    if not url.startswith(("http://", "https://")):
        raise ValueError("address must start with http:// or https://")
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": f"Mendarr/{config.VERSION}", **(headers or {})})
    with _open(req, timeout=timeout) as r:
        answer = r.read(MAX_ANSWER + 1)
    if len(answer) > MAX_ANSWER:
        raise ValueError("the answer is too large")
    return answer


def deliver(kind, cfg, event, message):
    as_json = lambda url, data: http(url, json.dumps(data).encode(), {"Content-Type": "application/json"}, 15)
    if kind == "discord":
        as_json(cfg["url"], {"content": message[:2000], "allowed_mentions": {"parse": []}})
    elif kind == "telegram":
        as_json(f"https://api.telegram.org/bot{cfg['token']}/sendMessage", {"chat_id": cfg["chat_id"], "text": message[:4000]})
    elif kind == "ntfy":
        http(cfg["url"], message.encode(), {"Title": "Mendarr"}, 15)
    else:
        as_json(cfg["url"], {"event": event, "message": message})


def explain(e):
    """A readable reason that can't contain the secret address."""
    if isinstance(e, urllib.error.HTTPError):
        if 300 <= e.code < 400:
            return "it redirects to another address; enter that one instead"
        return {401: "the token was rejected", 403: "access was refused", 404: "the address or token is wrong"}.get(e.code, f"it answered with error {e.code}")
    e = getattr(e, "reason", None) or e
    if isinstance(e, TimeoutError):
        return "it took too long to answer"
    if isinstance(e, socket.gaierror):
        return "that name can't be found"
    if isinstance(e, ConnectionRefusedError):
        return "nothing answers at that address and port"
    if isinstance(e, OSError) and e.strerror:
        return e.strerror
    return e if isinstance(e, str) else type(e).__name__


def notify(event, message):
    for c in db.rows("SELECT * FROM connections"):
        if event in json.loads(c["events"]):
            try:
                deliver(c["type"], json.loads(c["config"]), event, message)
            except Exception as e:
                log.warning("notification through %s failed: %s", c["name"], explain(e))


def validate(data, old=None):
    """-> (name, type, events, config) or ValueError. Empty secret fields keep their saved value."""
    kind = old["type"] if old else data.get("type")
    if kind not in TYPES:
        raise ValueError("Choose a connection type.")
    name, events, given = data.get("name"), data.get("events"), data.get("config")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("Enter a name of up to 60 characters.")
    if not isinstance(events, list) or not set(map(str, events)) <= set(EVENTS):
        raise ValueError("Choose triggers from the list.")
    saved, cfg = json.loads(old["config"]) if old else {}, {}
    for field, (label, secret, _) in TYPES[kind][1].items():
        value = given.get(field, "") if isinstance(given, dict) else ""
        value = value.strip() if isinstance(value, str) else ""
        value = value or (saved.get(field, "") if secret else "")
        if not value:
            raise ValueError(f"Enter the {label}.")
        if field == "url":
            u = urlsplit(value)
            if u.scheme not in ("http", "https") or not u.hostname or len(value) > 2000:
                raise ValueError(f"{label} must start with http:// or https://.")
        if field == "token" and not re.fullmatch(r"\d+:[\w-]{20,}", value):
            raise ValueError("That doesn't look like a Telegram bot token.")
        cfg[field] = value[:2000]
    return name.strip(), kind, list(dict.fromkeys(events)), cfg


def public(c):
    cfg, fields = json.loads(c["config"]), TYPES[c["type"]][1]
    return dict(id=c["id"], name=c["name"], type=c["type"], events=json.loads(c["events"]),
                config={k: "" if secret else cfg.get(k, "") for k, (_, secret, _) in fields.items()})


def get(cid):
    return db.one("SELECT * FROM connections WHERE id=?", cid)


def save(data, cid=None):
    name, kind, events, cfg = validate(data, get(cid) if cid else None)
    if cid:
        db.run("UPDATE connections SET name=?, events=?, config=? WHERE id=?", name, json.dumps(events), json.dumps(cfg), cid)
    else:
        db.run("INSERT INTO connections(name, type, events, config, added) VALUES(?,?,?,?,?)", name, kind, json.dumps(events), json.dumps(cfg), time.time())


def import_notify_url():
    """The single NOTIFY_URL setting of earlier versions becomes a normal connection, once per address."""
    saved = db.value("SELECT v FROM settings WHERE k='notify_url'")
    url = json.loads(saved) if saved else os.environ.get("NOTIFY_URL", "").strip()
    if url and url != config.internal("imported_notify_url"):
        kind = "discord" if "discord" in url else "ntfy"
        try:
            save(dict(type=kind, name=TYPES[kind][0], events=["fixed", "failed"], config={"url": url}))
        except ValueError as e:
            log.warning("NOTIFY_URL was ignored: %s", e)
        config.set_internal("imported_notify_url", url)
    db.run("DELETE FROM settings WHERE k='notify_url'")
