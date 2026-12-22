"""Talking to other addresses, and notification connections: where to send messages, and for which events."""
import base64, email.message, email.utils, fnmatch, ipaddress, json, logging, os, re, smtplib, socket, ssl, time, urllib.error, urllib.request
from urllib.parse import quote, urlencode, urlsplit

from . import config, db

log = logging.getLogger("mendarr")
EVENTS = {"fixed": "On File Fixed", "failed": "On Fix Failed", "issue": "On Reported Issue", "approval": "On Approval Needed", "language": "On Language Search", "health": "On Health Issue", "restored": "On Health Restored",
          "update": "On Application Update", "security": "On Security Event"}


class Field:
    """address: a saved secret must be entered again when this changes, because it would be sent somewhere new."""
    def __init__(self, label, help="", secret=False, optional=False, default="", choices=None, address=False, pattern=None):
        self.label, self.help, self.secret, self.optional = label, help, secret, optional
        self.default, self.choices, self.address, self.pattern = default, choices, address, pattern

    def json(self):
        return dict(label=self.label, secret=self.secret, help=self.help, optional=self.optional, default=self.default, choices=self.choices)


def _server(example):
    return Field("Server URL", f"For example {example}", address=True)


def _key(label="API Key", help="", **more):
    return Field(label, help, secret=True, **more)


def _priority(choices, default):
    return Field("Priority", choices=choices, default=default)


_TO = "Separated by commas."

# type: (label, {field: Field})
TYPES = {
    "apprise": ("Apprise", {
        "url": _server("http://192.168.1.10:8000"),
        "key": _key("Configuration Key", "The key of a configuration saved in Apprise. Leave empty to use Stateless URLs.", optional=True, pattern=r"[\w-]{1,128}"),
        "urls": _key("Stateless URLs", "Apprise URLs, separated by commas.", optional=True)}),
    "discord": ("Discord", {"url": _key("Webhook URL", "In Discord: Server Settings > Integrations > Webhooks.")}),
    "email": ("Email", {
        "server": Field("Server", "For example smtp.gmail.com", address=True, pattern=r"[A-Za-z0-9._-]{1,253}|[0-9a-fA-F:]{2,39}"),
        "port": Field("Port", default="587", address=True, pattern=r"\d{1,5}"),
        "encryption": Field("Encryption", choices=[["starttls", "STARTTLS (usually port 587)"], ["tls", "TLS (usually port 465)"], ["none", "None"]], default="starttls", address=True),
        "username": Field("Username", optional=True), "password": _key("Password", "Many providers need an app password here.", optional=True),
        "sender": Field("From Address"), "to": Field("Recipient Addresses", _TO)}),
    "gotify": ("Gotify", {
        "url": _server("http://192.168.1.10:8070"), "token": _key("App Token", "In Gotify: Apps > Create Application."),
        "priority": _priority([["0", "Minimum"], ["2", "Low"], ["5", "Normal"], ["8", "High"]], "5")}),
    "join": ("Join", {"key": _key(help="From joinjoaomgcd.appspot.com"), "devices": Field("Device ID", "A device or group.", default="group.all")}),
    "kodi": ("Kodi", {"url": _server("http://192.168.1.20:8080"), "username": Field("Username", optional=True), "password": _key("Password", optional=True)}),
    "mailgun": ("Mailgun", {
        "key": _key(), "domain": Field("Sender Domain", pattern=r"[A-Za-z0-9.-]{3,253}"), "region": Field("Region", choices=[["us", "US"], ["eu", "EU"]], default="us"),
        "sender": Field("From Address"), "to": Field("Recipient Addresses", _TO)}),
    "notifiarr": ("Notifiarr", {
        "key": _key(help="From notifiarr.com > Profile.", pattern=r"[\w-]{10,100}"),
        "channel": Field("Discord Channel ID", "Where the Passthrough integration posts.", pattern=r"\d{5,25}")}),
    "ntfy": ("ntfy", {
        "url": _key("Topic URL", "For example https://ntfy.sh/my-topic", address=True), "token": _key("Access Token", "Only for protected topics.", optional=True, pattern=r"[\x21-\x7e]+")}),
    "prowl": ("Prowl", {"key": _key(), "priority": _priority([["-2", "Very Low"], ["-1", "Low"], ["0", "Normal"], ["1", "High"], ["2", "Emergency"]], "0")}),
    "pushbullet": ("Pushbullet", {
        "token": _key("Access Token", "In Pushbullet: Settings > Account."), "device": Field("Device ID", "Empty sends to all your devices.", optional=True)}),
    "pushcut": ("Pushcut", {"name": Field("Notification Name", "As defined in the Pushcut app."), "key": _key()}),
    "pushover": ("Pushover", {
        "token": _key("API Key", "The token of your application on pushover.net"), "user": _key("User Key"),
        "device": Field("Devices", "Empty sends to all your devices.", optional=True),
        "priority": _priority([["-2", "Silent"], ["-1", "Quiet"], ["0", "Normal"], ["1", "High"]], "0")}),
    "pushsafer": ("Pushsafer", {"key": _key("Private Key"), "device": Field("Devices", "Empty sends to all your devices.", optional=True)}),
    "sendgrid": ("SendGrid", {"key": _key(), "sender": Field("From Address"), "to": Field("Recipient Addresses", _TO)}),
    "signal": ("Signal", {
        "url": _server("http://192.168.1.10:8080"), "number": Field("Sender Number", "The number registered in signal-cli-rest-api.", pattern=r"\+\d{5,20}"),
        "to": Field("Recipients", "Phone numbers or group IDs, separated by commas."),
        "username": Field("Username", optional=True), "password": _key("Password", optional=True)}),
    "simplepush": ("Simplepush", {"key": _key("Key"), "event": Field("Event", "Chooses the sound, in the Simplepush app.", optional=True)}),
    "slack": ("Slack", {"url": _key("Webhook URL", "From an incoming webhook on api.slack.com")}),
    "telegram": ("Telegram", {
        "token": _key("Bot Token", "The token @BotFather gave you.", pattern=r"\d+:[\w-]{20,}"),
        "chat_id": Field("Chat ID", "Your chat, group or @channel. The bot must be allowed to post there.")}),
    "webhook": ("Webhook", {"url": _key("URL", "Receives a POST with JSON: event and message.")}),
}


# ---- requests ----

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would take the Plex token or a notification to an address nobody entered."""
    def redirect_request(self, *args):
        return None


MAX_ANSWER = 64 * 1024 * 1024


def is_local(host):
    """Is this host on the local network? Names without a dot are other containers."""
    host = (host or "").strip("[]").lower()
    try:
        literal = re.fullmatch(r"[\d.]+|[0-9a-f:]*:[0-9a-f:.]*", host)
        if not literal and ("." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal", ".localhost"))):
            return True
        found = [host] if literal else [a[4][0] for a in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]
        return bool(found) and not any(ipaddress.ip_address(a.split("%")[0]).is_global for a in found)
    except (OSError, ValueError):
        return False


CLOUD = {"100.100.100.200", "fd00:ec2::254"}


def refuse_internal(host):
    """Rented servers hand out their own keys at special addresses that no app or notification ever uses. ValueError for those."""
    try:
        found = {a[4][0].split("%")[0] for a in socket.getaddrinfo((host or "").strip("[]"), None, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        return  # the request itself will say what is wrong
    for a in map(ipaddress.ip_address, found):
        a = getattr(a, "ipv4_mapped", None) or a
        if a.is_link_local or a.is_multicast or str(a) in CLOUD:
            raise ValueError("that address isn't allowed")


def tls(host):
    """How to check a server's certificate. Only local servers can be exempted."""
    context = ssl.create_default_context()
    if config.get("certificate_validation") == "local" and is_local(host):
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    return context


def proxy_for(url):
    """-> address of the proxy for this request, or None. Only https goes through it, as a sealed tunnel, so the proxy never
    sees a key. Local addresses are always reached directly."""
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    if not config.get("proxy_enabled") or not config.get("proxy_host") or u.scheme != "https":
        return None
    if any(fnmatch.fnmatchcase(host, p) for p in config.get("proxy_ignored")) or is_local(host):
        return None
    at, name = config.get("proxy_host"), config.get("proxy_username")
    at = f"[{at}]" if ":" in at else at
    sign_in = f"{quote(name, safe='')}:{quote(config.get('proxy_password'), safe='')}@" if name else ""
    return f"http://{sign_in}{at}:{config.get('proxy_port')}"


def _open(request, timeout):
    url, handlers = request.full_url, [_NoRedirects]
    if not proxy_for(url):
        refuse_internal(urlsplit(url).hostname)
    if config.get("proxy_enabled"):  # otherwise the container's own https_proxy variable counts
        proxy = proxy_for(url)
        handlers.append(urllib.request.ProxyHandler({"https": proxy} if proxy else {}))
    if url.startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=tls(urlsplit(url).hostname)))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def http(url, data=None, headers=None, timeout=30, method=None):
    if not url.startswith(("http://", "https://")):
        raise ValueError("address must start with http:// or https://")
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": f"Mendarr/{config.VERSION}", **(headers or {})})
    with _open(req, timeout=timeout) as r:
        answer = r.read(MAX_ANSWER + 1)
    if len(answer) > MAX_ANSWER:
        raise ValueError("the answer is too large")
    return answer


# ---- sending a message ----

class Refused(Exception):
    """The service answered, but says it didn't work. Its text is safe to show."""


def _people(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def _basic(name, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()} if name else {}


def _expect(answer, ok, why):
    """Some services always answer "200 OK" and only say in the text that it didn't work."""
    try:
        found = json.loads(answer)
    except ValueError:
        return
    if isinstance(found, dict) and not ok(found):
        raise Refused(f"it said: {str(why(found))[:200]}")


def _mail(cfg, title, message):
    m = email.message.EmailMessage()
    m["Subject"], m["From"], m["To"] = title, cfg["sender"], ", ".join(_people(cfg["to"]))
    m["Date"], m["Message-ID"] = email.utils.formatdate(localtime=True), email.utils.make_msgid(domain="mendarr.local")
    m.set_content(message)
    refuse_internal(cfg["server"])
    args = dict(host=cfg["server"], port=int(cfg["port"]), timeout=20)
    with smtplib.SMTP_SSL(**args, context=tls(cfg["server"])) if cfg["encryption"] == "tls" else smtplib.SMTP(**args) as s:
        if cfg["encryption"] == "starttls":
            s.starttls(context=tls(cfg["server"]))  # fails rather than carrying on without encryption
        if cfg["username"]:
            s.login(cfg["username"], cfg["password"])
        s.send_message(m)


def deliver(kind, cfg, event, message):
    title, link, what = config.get("instance_name") or "Mendarr", config.get("application_url"), EVENTS.get(event, "On Test")[3:]
    plain, message = message, f"{message}\n{link}" if link else message
    at = cfg.get("url", "").rstrip("/")

    def as_json(url, data, headers=None):
        return http(url, json.dumps(data).encode(), {"Content-Type": "application/json", **(headers or {})}, 15)

    def as_form(url, data, headers=None):
        return http(url, urlencode({k: v for k, v in data.items() if v != ""}).encode(), {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})}, 15)

    if kind == "discord":
        as_json(cfg["url"], {"content": message[:2000], "allowed_mentions": {"parse": []}})
    elif kind == "telegram":
        as_json(f"https://api.telegram.org/bot{cfg['token']}/sendMessage", {"chat_id": cfg["chat_id"], "text": message[:4000]})
    elif kind == "ntfy":
        sign_in = {"Authorization": f"Bearer {cfg['token']}"} if cfg.get("token") else {}
        http(cfg["url"], message.encode(), {"Title": title.encode("ascii", "replace").decode(), **sign_in}, 15)
    elif kind == "slack":
        safe = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # file names can't mention people or hide links
        as_json(cfg["url"], {"text": safe[:4000], "unfurl_links": False})
    elif kind == "email":
        _mail(cfg, f"{title}: {what}", message)
    elif kind == "gotify":
        as_json(f"{at}/message", {"title": title, "message": message, "priority": int(cfg["priority"])}, {"X-Gotify-Key": cfg["token"]})
    elif kind == "apprise":
        to = {} if cfg["key"] else {"urls": cfg["urls"]}
        as_json(f"{at}/notify" + (f"/{cfg['key']}" if cfg["key"] else ""), {"title": title, "body": message, "type": "warning" if event in ("failed", "health", "security") else "info", **to})
    elif kind == "pushover":
        as_form("https://api.pushover.net/1/messages.json", {"token": cfg["token"], "user": cfg["user"], "title": title, "message": message[:1024], "priority": cfg["priority"], "device": cfg["device"]})
    elif kind == "pushbullet":
        to = {"device_iden": cfg["device"]} if cfg["device"] else {}
        as_json("https://api.pushbullet.com/v2/pushes", {"type": "note", "title": title, "body": message, **to}, {"Access-Token": cfg["token"]})
    elif kind == "pushcut":
        as_json(f"https://api.pushcut.io/v1/notifications/{quote(cfg['name'], safe='')}", {"title": title, "text": message}, {"API-Key": cfg["key"]})
    elif kind == "pushsafer":
        _expect(as_form("https://www.pushsafer.com/api", {"k": cfg["key"], "t": title, "m": message[:5000], "d": cfg["device"] or "a"}),
                lambda a: a.get("status") == 1, lambda a: a.get("error"))
    elif kind == "prowl":
        as_form("https://api.prowlapp.com/publicapi/add", {"apikey": cfg["key"], "application": title, "event": what, "description": message[:10000], "priority": cfg["priority"]})
    elif kind == "simplepush":
        as_form("https://api.simplepush.io/send", {"key": cfg["key"], "title": title, "msg": message, "event": cfg["event"]})
    elif kind == "join":
        query = urlencode({"apikey": cfg["key"], "deviceId": cfg["devices"], "title": title, "text": message[:2000]})
        _expect(http("https://joinjoaomgcd.appspot.com/_ah/api/messaging/v1/sendPush?" + query, timeout=15), lambda a: a.get("success") is not False, lambda a: a.get("errorMessage"))
    elif kind == "kodi":
        call = {"jsonrpc": "2.0", "id": 1, "method": "GUI.ShowNotification", "params": {"title": title, "message": plain[:500], "displaytime": 8000}}
        _expect(as_json(f"{at}/jsonrpc", call, _basic(cfg["username"], cfg["password"])), lambda a: "error" not in a, lambda a: a["error"])
    elif kind == "mailgun":
        as_form(f"https://api{'.eu' if cfg['region'] == 'eu' else ''}.mailgun.net/v3/{cfg['domain']}/messages",
                {"from": cfg["sender"], "to": ", ".join(_people(cfg["to"])), "subject": f"{title}: {what}", "text": message}, _basic("api", cfg["key"]))
    elif kind == "sendgrid":
        as_json("https://api.sendgrid.com/v3/mail/send",
                {"personalizations": [{"to": [{"email": x} for x in _people(cfg["to"])]}], "from": {"email": cfg["sender"]}, "subject": f"{title}: {what}",
                 "content": [{"type": "text/plain", "value": message}]}, {"Authorization": f"Bearer {cfg['key']}"})
    elif kind == "signal":
        as_json(f"{at}/v2/send", {"message": f"{title}: {message}", "number": cfg["number"], "recipients": _people(cfg["to"])}, _basic(cfg["username"], cfg["password"]))
    elif kind == "notifiarr":
        as_json(f"https://notifiarr.com/api/v1/notification/passthrough/{cfg['key']}",
                {"notification": {"update": False, "name": title, "event": ""}, "discord": {"text": {"title": what, "description": message[:4000]}, "ids": {"channel": int(cfg["channel"])}}})
    else:
        as_json(cfg["url"], {"event": event, "message": plain, "instance": title, **({"url": link} if link else {})})


def explain(e):
    """A readable reason that can't contain the secret address."""
    if isinstance(e, Refused):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        if 300 <= e.code < 400:
            return "it redirects to another address; enter that one instead"
        return {401: "the token was rejected", 403: "access was refused", 404: "the address or token is wrong"}.get(e.code, f"it answered with error {e.code}")
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "the username or password was rejected"
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return "the server doesn't support this encryption or sign-in"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "the recipient was refused"
    if isinstance(e, smtplib.SMTPResponseException):
        return f"the server answered with error {e.smtp_code}"
    if isinstance(e, smtplib.SMTPException):
        return "the server refused the message"
    e = getattr(e, "reason", None) or e
    if isinstance(e, ssl.SSLCertVerificationError):
        return "its certificate can't be trusted"
    if isinstance(e, ssl.SSLError):
        return "a secure connection isn't possible; check the address, port and encryption"
    if isinstance(e, TimeoutError):
        return "it took too long to answer"
    if isinstance(e, socket.gaierror):
        return "that name can't be found"
    if isinstance(e, ConnectionRefusedError):
        return "nothing answers at that address and port"
    if isinstance(e, OSError) and "Tunnel connection failed" in str(e):
        return "the proxy rejected the username or password" if "407" in str(e) else "the proxy refused the connection"
    if isinstance(e, OSError) and e.strerror:
        return e.strerror
    return e if isinstance(e, str) else type(e).__name__


def notify(event, message):
    for c in db.rows("SELECT * FROM connections"):
        if event in json.loads(c["events"]):
            try:
                deliver(c["type"], filled(c), event, message)
            except Exception as e:
                log.warning("notification through %s failed: %s", c["name"], explain(e))


# ---- saved connections ----

def filled(c):
    """The saved values, with the defaults of fields that didn't exist yet when it was saved."""
    return {**{k: f.default for k, f in TYPES[c["type"]][1].items()}, **json.loads(c["config"])}


def validate(data, old=None):
    """-> (name, type, events, config) or ValueError. Empty secret fields keep their saved value."""
    kind = old["type"] if old else data.get("type")
    if not isinstance(kind, str) or kind not in TYPES:
        raise ValueError("Choose a connection type.")
    name, events, given = data.get("name"), data.get("events"), data.get("config")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("Enter a name of up to 60 characters.")
    if not isinstance(events, list) or not set(map(str, events)) <= set(EVENTS):
        raise ValueError("Choose triggers from the list.")
    label, fields = TYPES[kind]
    given, saved, cfg, kept = given if isinstance(given, dict) else {}, filled(old) if old else {}, {}, None
    for field, f in fields.items():
        value = given.get(field, "")
        value = value.strip() if isinstance(value, str) else ""
        if f.secret and not value and saved.get(field):
            value, kept = saved[field], f.label
        if not value and (f.choices or not f.optional):
            value = f.default
        if not value and not f.optional:
            raise ValueError(f"Enter the {f.label}.")
        if len(value) > 2000 or re.search(r"[\x00-\x1f\x7f]", value):
            raise ValueError(f"{f.label} is too long or contains characters that can't be used.")
        if f.choices and value not in [c[0] for c in f.choices]:
            raise ValueError("Choose one from the list.")
        if field == "url":
            u = urlsplit(value)
            if u.scheme not in ("http", "https") or not u.hostname:
                raise ValueError(f"{f.label} must start with http:// or https://.")
        if kind in ("email", "mailgun", "sendgrid") and field in ("sender", "to"):
            if not all(re.fullmatch(r"[^\s@<>,;\"]{1,64}@[^\s@<>,;\"]{1,253}", x) for x in _people(value)) or (field == "sender" and "," in value):
                raise ValueError(f"{f.label} must be an email address such as name@example.com.")
        if value and f.pattern and not re.fullmatch(f.pattern, value):
            raise ValueError(f"That doesn't look like a {label} {f.label.lower()}.")
        cfg[field] = value
    if kept and any(f.address and cfg[k] != saved.get(k) for k, f in fields.items()):
        raise ValueError(f"Enter the {kept} again. It is only ever sent to the address it was saved for.")
    if kind == "apprise" and not cfg["key"] and not cfg["urls"]:
        raise ValueError("Enter a Configuration Key or Stateless URLs.")
    if cfg.get("username") == "":
        cfg["password"] = ""
    if kind == "email":
        if not 1 <= int(cfg["port"]) <= 65535:
            raise ValueError("Enter a port from 1 to 65535.")
        if cfg["encryption"] == "none" and cfg["password"]:
            raise ValueError("A password is never sent without encryption. Choose STARTTLS or TLS.")
    return name.strip(), kind, list(dict.fromkeys(events)), cfg


def public(c):
    cfg = filled(c)
    return dict(id=c["id"], name=c["name"], type=c["type"], events=json.loads(c["events"]),
                config={k: "" if f.secret else cfg.get(k, "") for k, f in TYPES[c["type"]][1].items()})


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
