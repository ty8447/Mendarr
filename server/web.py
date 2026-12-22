"""Web UI, JSON API and the webhooks."""
import fnmatch, functools, hmac, ipaddress, json, logging, os, platform, re, shutil, sqlite3, subprocess, threading, time, urllib.error, zlib
from urllib.parse import quote, urlsplit

from flask import Flask, Response, abort, g, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import approvals, auth, backup, categories, config, connections, db, finder, hearing, issues, labels, logfiles, media, sandbox, services
from .engine import NEXT, engine, health, log_buffer, plex, plex_ready

log = logging.getLogger("mendarr")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=4 * 1024 * 1024)
app.json.sort_keys = False

PUBLIC = {"index", "static_file", "ping", "session", "setup", "login"}
WEBHOOKS = {"webhook", "legacy_webhook", "seerr_webhook"}  # check the API key themselves
PROTECTED = {"media_dirs", "backup_folder", "allowed_networks", "allowed_hosts", "trusted_proxies", "certificate_validation", "webhook_require_key",
             "proxy_enabled", "proxy_host", "proxy_port", "proxy_ignored", "login_attempts", "session_hours", "session_days"}  # need the password
KEY_ALLOWED = {"summary"}  # reachable with the API key instead of a login (dashboards such as Homepage)
CSP = ("default-src 'none'; media-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


def host_allowed(allowed):
    """An empty list allows every host. This stops other web sites from posing as this app under a name of their own."""
    try:
        host = urlsplit("//" + request.host).hostname or ""
    except ValueError:
        return False
    return not allowed or host in ("localhost", "127.0.0.1", "::1") or any(fnmatch.fnmatchcase(host, a) for a in allowed)


def at_home():
    """Is this someone on the local network who entered a local address? Other web sites can lead a browser to a local address,
    but only under a name of their own."""
    try:
        host = (urlsplit("//" + request.host).hostname or "").rstrip(".")
        local = lambda ip: not (getattr(ip, "ipv4_mapped", None) or ip).is_global
        if not local(ipaddress.ip_address(g.ip.split("%")[0])):
            return False
    except ValueError:
        return False
    try:
        return local(ipaddress.ip_address(host))
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal", ".localhost")) or host in config.get("allowed_hosts")


class ConfirmFirst(HTTPException):
    code, description = 403, "Enter your password to continue."


def need_password():
    """For what a stolen session must not be able to do: the password was typed in the last few minutes."""
    if not g.user["confirmed"]:
        raise ConfirmFirst()


def alert(message):
    """Tell the user through their notifications, without making the request wait."""
    threading.Thread(target=connections.notify, args=("security", message), daemon=True).start()


class UrlBase:
    """Answers under a path such as /mendarr as well, for reverse proxies that pass it on. The plain address keeps working."""
    def __init__(self, wsgi):
        self.wsgi = wsgi

    def __call__(self, environ, start):
        base, path = config.get("url_base"), environ.get("PATH_INFO", "")
        if base and path == base:
            start("302 Found", [("Location", base + "/"), ("Content-Length", "0")])
            return [b""]
        if base and path.startswith(base + "/"):
            environ["SCRIPT_NAME"], environ["PATH_INFO"] = environ.get("SCRIPT_NAME", "") + base, path[len(base):]
        return self.wsgi(environ, start)


app.wsgi_app = UrlBase(app.wsgi_app)


@app.before_request
def guard():
    if not host_allowed(config.get("allowed_hosts")):
        abort(400, "This address isn't in Allowed Hosts.")
    g.ip, g.https = auth.client(request.environ)
    networks = config.get("allowed_networks")
    if networks and not config.within(g.ip, networks) and not (request.endpoint == "ping" and config.within(g.ip, ("127.0.0.0/8", "::1"))):  # the container's health check
        log.warning("refused %s: it isn't in Allowed Networks", g.ip)
        abort(403, "This device isn't in Allowed Networks.")
    g.token, g.user = request.cookies.get(auth.COOKIE), None
    if request.endpoint is None or request.endpoint in WEBHOOKS:
        return
    if request.path.startswith("/api/") and request.headers.get("Sec-Fetch-Site") == "cross-site":
        abort(403, "Other web sites can't use Mendarr.")
    # Browsers can't send this header cross-site without permission, so other pages can't act as the signed-in user.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Requested-With") != "mendarr":
        abort(403, "Missing X-Requested-With header.")
    g.user = auth.session_user(g.token)
    if request.endpoint not in PUBLIC and not g.user and not (request.endpoint in KEY_ALLOWED and has_api_key()):
        abort(401, "Sign in to continue.")


@app.after_request
def harden(r):
    r.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                      "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
                      "Permissions-Policy": "camera=(), geolocation=(), microphone=()"})
    r.headers.setdefault("Cache-Control", "no-store")
    return r


@app.errorhandler(HTTPException)
def http_error(e):
    return jsonify(error=e.description, **({"confirm": True} if isinstance(e, ConfirmFirst) else {})), e.code


@app.errorhandler(Exception)
def crash(e):
    log.exception("request to %s failed", request.path)
    return jsonify(error="Something went wrong. The Logs page has the details."), 500


def has_api_key():
    basic = request.authorization.password if request.authorization and request.authorization.type == "basic" else ""
    given = request.headers.get("X-Api-Key") or request.args.get("apikey") or basic or ""
    return hmac.compare_digest(given.encode(), config.api_key().encode())


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else abort(400, "Expected a JSON object.")


def text(data, key):
    v = data.get(key, "")
    return v if isinstance(v, str) else abort(400, f"{key} must be text.")


def paged(total, size, page, items):
    return jsonify(items=items, total=total, page=page, pages=max(1, -(-total // size)))


def page_number():
    return min(max(request.args.get("page", 1, int), 1), 1_000_000)


def page_size():
    return min(max(request.args.get("size", 60, int), 1), 20_000)  # large when a long list that is scrolled down gets redrawn


# ---- pages ----

def static(name):
    r = send_from_directory(STATIC, name)
    r.headers["Cache-Control"] = "no-cache"  # revalidated with an ETag, so updates show up at once
    return r


@app.get("/")
def index():
    return static("index.html")


@app.get("/static/<path:name>")
def static_file(name):
    return static(name)


@app.get("/api/ping")
def ping():
    return jsonify(status="ok")


# ---- signing in ----

def signed_in(user_id, username, remember):
    r = jsonify(user=username)
    r.set_cookie(auth.COOKIE, auth.start_session(user_id, remember, g.ip, request.headers.get("User-Agent", "")),
                 max_age=auth.lifetime(True) if remember else None, httponly=True, samesite="Strict", secure=g.https, path="/")
    return r


@app.get("/api/session")
def session():
    return jsonify(setup_needed=auth.setup_needed(), user=g.user and g.user["username"],
                   version=config.VERSION if g.user else None, min_password=auth.MIN_PASSWORD)


@app.post("/api/setup")
def setup():
    data = body()
    if auth.setup_needed() and not at_home():
        log.warning("refused to create the account for %s: not from the local network", g.ip)
        abort(403, "The account can only be created from your own network, at an address such as http://192.168.1.10:8787.")
    username, password = text(data, "username").strip(), text(data, "password")
    if problem := auth.problem_with(username, password):
        abort(400, problem)
    user_id = auth.create_first_user(username, password) if auth.setup_needed() else None
    if not user_id:
        abort(409, "An account already exists. Sign in instead.")
    log.info("created account %r from %s", username, g.ip)
    auth.new_place(g.ip)
    return signed_in(user_id, username, False)


@app.post("/api/login")
def login():
    data = body()
    username, password = text(data, "username").strip(), text(data, "password")
    if wait := auth.throttle.attempt(g.ip):
        if auth.throttle.tell():
            alert(f"Someone at {g.ip} keeps trying to sign in with a wrong password. That address has to wait longer each time.")
        r = jsonify(error=f"Too many attempts. Try again in {wait} seconds.")
        r.status_code, r.headers["Retry-After"] = 429, str(wait)
        return r
    user = auth.verify(username, password)
    if not user:
        log.warning("failed sign-in for %r from %s", username[:64], g.ip)
        abort(401, "That username and password don't match.")
    auth.throttle.clear(g.ip)
    log.info("%r signed in from %s", user["username"], g.ip)
    if auth.new_place(g.ip):
        alert(f"New sign-in from {g.ip}. If this wasn't you, change your password in Settings > General: that signs everyone else out.")
    return signed_in(user["id"], user["username"], data.get("remember") is True)


@app.post("/api/logout")
def logout():
    auth.end_session(g.token)
    r = jsonify(ok=True)
    r.delete_cookie(auth.COOKIE, path="/")
    return r


@app.post("/api/confirm")
def confirm():
    """Type the password again, for changes that need it."""
    if wait := auth.throttle.attempt(g.ip):
        abort(429, f"Too many attempts. Try again in {wait} seconds.")
    if not auth.verify(g.user["username"], text(body(), "password")):
        log.warning("wrong password from %s to confirm a change", g.ip)
        abort(400, "Your current password is wrong.")
    auth.throttle.clear(g.ip)
    auth.confirm(g.token)
    return jsonify(ok=True)


@app.get("/api/confirm")
def confirmed():
    need_password()
    return jsonify(ok=True)


@app.post("/api/account")
def change_account():
    """Change the username, the password or both. Always needs the current password."""
    data = body()
    if wait := auth.throttle.attempt(g.ip):
        abort(429, f"Too many attempts. Try again in {wait} seconds.")
    if not auth.verify(g.user["username"], text(data, "current")):
        abort(400, "Your current password is wrong.")
    auth.throttle.clear(g.ip)
    username, new = text(data, "username").strip() or g.user["username"], text(data, "new")
    if problem := (auth.problem_with(username, new) if new else auth.problem_with_name(username)):
        abort(400, problem)
    db.run("UPDATE users SET username=? WHERE id=?", username, g.user["id"])
    if new:
        auth.set_password(g.user["id"], new, g.token)
    log.info("sign-in details changed from %s", g.ip)
    alert(f"The username or password was changed from {g.ip}.")
    return jsonify(user=username)


@app.get("/api/sessions")
def sessions():
    return jsonify(auth.list_sessions(g.user["id"], g.token))


@app.delete("/api/sessions/others")
def end_sessions():
    return jsonify(ended=auth.end_other_sessions(g.user["id"], g.token))


# ---- library ----

FILTERS = {
    "needs_fix": "m.status='needs_fix'", "error": "m.status='error'", "no_preferred": "m.status='no_preferred'",
    "hardlinked": "m.status='hardlinked'", "fixed": "m.fixed_at IS NOT NULL", "manual": "m.status='manual'",
    "unmonitored": "(m.monitored=0 OR t.monitored=0)", "unlabeled": "m.unlabeled>0",
}
SORTS = {"name": "t.name COLLATE NOCASE {0}, t.year {0}", "year": "t.year {0}", "added": "t.added {0}, t.id {0}", "size": "size {0}", "files": "files {0}",
         "attention": "errors {0}, todo {0}, untagged {0}", "monitored": "t.monitored {0}", "kind": "t.kind {0}", "path": "t.path COLLATE NOCASE {0}",
         "original": "t.original IS NULL, CASE t.original " + " ".join(f"WHEN '{c}' THEN '{n[0]}'" for c, n in media.LANGUAGES.items()) + " ELSE t.original END {0}",
         "requested": "t.requested_by IS NULL, t.requested_by COLLATE NOCASE {0}", "fixed": "MAX(m.fixed_at) IS NULL, MAX(m.fixed_at) {0}",
         "changed": "MAX(m.mtime) {0}", "runtime": "SUM(m.duration) {0}", "bitrate": "SUM(m.size) / MAX(SUM(m.duration), 1) {0}", "unlabeled": "SUM(m.unlabeled) {0}"}
JOB = "(SELECT state FROM jobs j WHERE j.media_id=m.id AND j.state IN ('queued','running')) job"


@app.get("/api/titles")
def titles():
    page, size = page_number(), page_size()
    where, args = ["1"], []
    if q := request.args.get("q", "").strip():
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(t.name LIKE ? ESCAPE '\\' OR m.path LIKE ? ESCAPE '\\')")
        args += [like, like]
    more, values = categories.condition(request.args.get("category", None, int), request.args.get("kind"))
    where, args = where + more, args + values
    chosen = FILTERS.get(request.args.get("filter", ""))
    audio = {}  # how many titles have a file with each language
    if page == 1:
        for r in db.rows(f"SELECT DISTINCT t.id, m.audio FROM titles t JOIN media m ON m.title_id=t.id WHERE {' AND '.join(where + [chosen or '1'])}", *args):
            for lang in r["audio"].split():
                audio.setdefault(lang, set()).add(r["id"])
    if wanted := request.args.get("audio", "").split(",")[:200] if request.args.get("audio") else []:
        where.append(f"({' OR '.join(['instr(m.audio, ?)'] * len(wanted))})")
        args += [f" {lang} " for lang in wanted]
    # How many titles and files each filter would show, for the same search.
    each = ", ".join(f"COUNT(DISTINCT CASE WHEN {f} THEN t.id END) t_{k}, COUNT(CASE WHEN {f} THEN 1 END) f_{k}" for k, f in {"all": "1", **FILTERS}.items())
    found = db.one(f"SELECT {each} FROM titles t JOIN media m ON m.title_id=t.id WHERE {' AND '.join(where)}", *args)
    total_size = db.value(f"SELECT SUM(m.size) FROM titles t JOIN media m ON m.title_id=t.id WHERE {' AND '.join(where)}", *args)
    filters = {k: dict(titles=found[f"t_{k}"], files=found[f"f_{k}"]) for k in ("all", *FILTERS)}
    if chosen:
        where.append(chosen)
    sql = (f"FROM titles t JOIN media m ON m.title_id=t.id WHERE t.id IN (SELECT t.id FROM titles t JOIN media m ON m.title_id=t.id "
           f"WHERE {' AND '.join(where)}) GROUP BY t.id")
    total = db.value(f"SELECT COUNT(*) FROM (SELECT t.id {sql})", *args)
    sort = request.args.get("sort") if request.args.get("sort") in SORTS else "name"
    down = request.args.get("dir") == "desc"
    order = SORTS[sort].format("DESC" if down else "ASC")
    letters = {}  # first place of each letter, for the A-Z bar
    if sort == "name" and page == 1:
        for i, r in enumerate(db.rows(f"SELECT t.name {sql} ORDER BY {order}, t.id", *args)):
            first = r["name"][:1].upper()
            letters.setdefault(first if "A" <= first <= "Z" else "#", i)
    found = db.rows(
        "SELECT t.id, t.name, t.year, t.kind, t.path, t.monitored, t.languages, t.original, t.art, t.requested_by, t.added, COUNT(*) files, SUM(m.size) size, "
        "SUM(m.duration) runtime, MAX(m.fixed_at) fixed, MAX(m.mtime) changed, SUM(m.unlabeled) unlabeled, "
        "SUM(m.status IN ('ok','single_audio','manual')) good, SUM(m.status IN ('needs_fix','hardlinked')) todo, "
        f"SUM(m.status='error') errors, SUM(m.status='no_preferred') untagged {sql} "
        f"ORDER BY {order}, t.name COLLATE NOCASE, t.id LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    for t in found:
        t["languages"] = json.loads(t["languages"] or "null")
    return jsonify(items=found, total=total, page=page, pages=max(1, -(-total // size)), filters=filters, size=total_size or 0, letters=letters,
                   audio={lang: len(ids) for lang, ids in audio.items()})


@app.get("/api/categories")
def list_categories():
    return jsonify(categories.all())


@app.get("/api/categories/folders")
def category_folders():
    return jsonify(categories.folders())


@app.post("/api/categories")
@app.put("/api/categories/<int:cid>")
def save_category(cid=None):
    if cid and not categories.get(cid):
        abort(404, "That tab no longer exists.")
    try:
        return jsonify(id=categories.save(body(), cid))
    except ValueError as e:
        abort(400, str(e))


@app.delete("/api/categories/<int:cid>")
def delete_category(cid):
    db.run("DELETE FROM categories WHERE id=? AND kind IS NULL", cid)
    return jsonify(ok=True)


@app.post("/api/categories/order")
def order_categories():
    ids = body().get("ids")
    if not isinstance(ids, list) or len(ids) > 60 or not all(type(i) is int for i in ids):
        abort(400, "Expected ids.")
    categories.arrange(ids)
    return jsonify(ok=True)


def file_json(m):
    return dict(id=m["id"], title_id=m["title_id"], path=m["path"], name=os.path.basename(m["path"]), season=m["season"],
                episode=m["episode"], size=m["size"], duration=m["duration"], status=m["status"], detail=m["detail"],
                monitored=m["monitored"], manual=m["manual"], fixed_at=m["fixed_at"], checked=m["checked"],
                hardlinked=(m["nlink"] or 1) > 1, job=m["job"], tracks=json.loads(m["tracks"] or "[]"))


def with_heard(files):
    """Add what listening to their tracks found: {number of the audio track: result}."""
    for f in files:
        f["heard"] = {r["nth"]: json.loads(r["result"]) for r in db.rows("SELECT nth, result FROM heard WHERE media_id=?", f["id"])}
    return files


def detecting():
    return dict(available=hearing.available(), files=list(engine.hearing), waiting=list(engine.to_hear), done=engine.heard_done, error=engine.deaf_error)


def need_hearing():
    if not hearing.available():
        abort(409, "Language detection is not installed. Use the published container image, which includes it.")


def title_or_404(tid):
    return db.one("SELECT * FROM titles WHERE id=?", tid) or abort(404, "That title is no longer in the library.")


def file_or_404(fid):
    return db.one(f"SELECT m.*, {JOB} FROM media m WHERE m.id=?", fid) or abort(404, "That file is no longer in the library.")


@app.get("/api/titles/<int:tid>")
def title(tid):
    t = title_or_404(tid)
    files = [file_json(m) for m in db.rows(f"SELECT m.*, {JOB} FROM media m WHERE title_id=? ORDER BY season, episode, path", tid)]
    chapters, roots = {}, config.roots()
    for f in files:
        if chapter := media.describe(f["path"], roots)["chapter"]:
            chapters.setdefault(f["season"], chapter)
    if chapters:  # lessons have no episode number: 2 comes before 10
        files.sort(key=lambda f: (f["season"] is None, f["season"] or 0, [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", f["path"])]))
    rules = config.Rules()
    inherited, folder = rules.inherited(t["path"])
    beside = db.one("SELECT * FROM (SELECT id, LAG(id) OVER w previous, LEAD(id) OVER w next FROM titles t WHERE EXISTS (SELECT 1 FROM media WHERE title_id=t.id) "
                    "WINDOW w AS (ORDER BY name COLLATE NOCASE, year, id)) WHERE id=?", tid) or {}
    return jsonify({**{k: t[k] for k in ("id", "name", "year", "kind", "path", "monitored", "added", "art", "original", "requested_by")},
                    "languages": json.loads(t["languages"] or "null"), "default_languages": inherited, "default_from": folder,
                    "ranking": rules.ranking(t["path"], t["languages"], t["original"]), "previous": beside.get("previous"), "next": beside.get("next"),
                    "links": services.links(t, engine.service_data),
                    "lacks_language": next((u["lang"] for u in finder.missing(tid).values()), None),
                    "chapters": chapters, "files": files})


@app.patch("/api/titles")
def edit_titles():
    """Monitor many titles, or stop doing so."""
    data = body()
    ids = data.get("ids")
    if not isinstance(ids, list) or len(ids) > 20_000 or not all(type(i) is int for i in ids) or not isinstance(data.get("monitored"), bool):
        abort(400, "Expected ids and monitored.")
    with db.transaction():
        for i in ids:
            db.run("UPDATE titles SET monitored=? WHERE id=?", int(data["monitored"]), i)
    return jsonify(queued=engine.evaluate())


@app.patch("/api/titles/<int:tid>")
def edit_title(tid):
    title_or_404(tid)
    data = body()
    if "languages" in data:
        langs = data["languages"]
        if langs is not None:
            try:
                langs = json.dumps(config.validate("preferred_languages", langs))
            except ValueError as e:
                abort(400, str(e))
        db.run("UPDATE titles SET languages=? WHERE id=?", langs, tid)
    if "monitored" in data:
        db.run("UPDATE titles SET monitored=? WHERE id=?", int(data["monitored"] is True), tid)
    if "season" in data:
        if data["season"] is not None and type(data["season"]) is not int:
            abort(400, "season must be a number.")
        engine.monitor_season(tid, data["season"], data.get("season_monitored") is True)
    if "episodes" in data:
        if data["episodes"] not in ("all", "none", "future"):
            abort(400, "Choose all, none or future.")
        engine.monitor_episodes(tid, data["episodes"])
    return jsonify(queued=engine.evaluate(title=tid))


@app.post("/api/titles/<int:tid>/fix")
def fix_title(tid):
    title_or_404(tid)
    n = 0
    for m in db.rows("SELECT id FROM media WHERE title_id=? AND status='needs_fix'", tid):
        try:
            engine.request_fix(m["id"])
            n += 1
        except ValueError:
            pass  # already running
    return jsonify(queued=n)


@app.post("/api/titles/<int:tid>/scan")
def scan_title(tid):
    title_or_404(tid)
    paths = db.rows("SELECT path FROM media WHERE title_id=?", tid)
    for m in paths:
        engine.submit(m["path"], "manual")
    return jsonify(checking=len(paths))


def image_type(data):
    return "image/jpeg" if data[:3] == b"\xff\xd8\xff" else "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else None


def read_image(path):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > 10 * 1024 * 1024:
            return None
        with open(path, "rb") as f:
            data = f.read()
        return data if image_type(data) else None
    except OSError:
        return None


def server_poster(t):
    """From Plex, Jellyfin or Emby, kept for a month."""
    cache = os.path.join(os.path.dirname(os.path.abspath(db._path)), "posters", f"{t['id']}-{zlib.crc32(t['art'].encode()):08x}.jpg")
    if os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 30 * 86400:
        return read_image(cache)
    try:
        image = (plex(f"/photo/:/transcode?width=320&height=480&minSize=1&url={quote(t['art'], safe='')}", raw=True, timeout=10)
                 if t["art"].startswith("/") else services.poster(t["art"]))
    except Exception as e:
        log.warning("could not load the poster for %s: %s", t["name"], connections.explain(e))
        return read_image(cache)
    if not image or not image_type(image):
        return None
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "wb") as f:
        f.write(image)
    return image


@app.get("/api/titles/<int:tid>/poster")
def poster(tid):
    t = title_or_404(tid)
    image = server_poster(t) if t["art"] and (plex_ready() or not t["art"].startswith("/")) else None  # first, because cached posters don't wake the media disks
    if not image and os.path.isdir(t["path"]):
        candidates = (os.path.join(t["path"], n) for n in ("poster.jpg", "folder.jpg", "cover.jpg"))
        image = next(filter(None, (read_image(p) for p in candidates if config.allowed(p))), None)
    if not image:
        abort(404, "No poster.")
    return Response(image, mimetype=image_type(image), headers={"Cache-Control": "private, max-age=86400"})


# ---- audio without a language ----

_clips = {}  # the last few, because a browser asks for the same one again when someone skips to another place in it
_listening = threading.BoundedSemaphore(2)  # each clip keeps a processor core busy for a moment


@app.get("/api/files/<int:fid>/listen")
def listen(fid):
    m = file_or_404(fid)
    nth, part = request.args.get("track", 0, int), request.args.get("part", .3, float)
    if not 0 <= nth < len(media.audio_of(json.loads(m["tracks"] or "[]"))) or not 0 <= part < 1:
        abort(404, "That track doesn't exist.")
    if not config.allowed(m["path"]):
        abort(403, "That file is outside the root folders.")
    key = (m["path"], m["size"], m["mtime"], nth, round(part, 4))
    clip = _clips.get(key)
    if clip is None and not _listening.acquire(timeout=20):
        abort(429, "Too many clips at once. Try again in a moment.")
    try:
        if clip is None:
            try:
                clip = media.sample(m["path"], nth, (m["duration"] or 0) * part)
            finally:
                _listening.release()
            _clips[key] = clip
            for old in list(_clips)[:-6]:
                _clips.pop(old, None)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        log.warning("could not make a clip of %s: %s", m["path"], e)
        abort(422, "This part can't be played. Try another one.")
    return Response(clip, mimetype="audio/wav").make_conditional(request, accept_ranges=True, complete_length=len(clip))


@app.get("/api/unlabeled")
def unlabeled():
    page, size, level = page_number(), page_size(), request.args.get("filter", "")
    if level not in ("", "likely", "guess", "none"):
        abort(400, "Unknown filter.")
    found = labels.groups()
    shown = [g for g in found if not level or g["level"] == level]
    return jsonify(items=shown[(page - 1) * size:page * size], total=len(shown), page=page, counts=labels.counts(found), files=sum(len(g["ids"]) for g in shown),
                   detect=dict(detecting(), left=sum(labels.undecided(g) for g in found)))


@app.post("/api/unlabeled/detect")
def detect():
    """Listen to some rows of the list, or to every row that has no sure suggestion and wasn't listened to."""
    need_hearing()
    wanted = body().get("groups")
    if wanted is not None and (not isinstance(wanted, list) or len(wanted) > 5000 or not all(isinstance(x, str) for x in wanted)):
        abort(400, "Expected groups.")
    wanted = wanted if wanted is None else set(wanted)
    found = [g for g in labels.groups() if (g["id"] in wanted if wanted is not None else labels.undecided(g))]
    return jsonify(count=engine.detect([i for g in found for i in labels.to_hear(g)]))


@app.post("/api/unlabeled/detect/stop")
def stop_detecting():
    engine.stop_detecting()
    return jsonify(ok=True)


@app.post("/api/unlabeled/apply")
def apply_likely():
    """Queue every likely suggestion."""
    by = {}
    for g in labels.groups():
        if g["level"] == "likely":
            by.setdefault(tuple(g["suggest"]), []).extend(g["ids"])
    return jsonify(count=sum(engine.tag_unknown(ids, list(given)) for given, ids in by.items()))


@app.get("/api/files")
def files():
    """Single files with one status, for the Wanted pages."""
    page, size, f = page_number(), page_size(), FILTERS.get(request.args.get("filter", "")) or abort(400, "Choose a filter.")
    sql = f"FROM media m JOIN titles t ON t.id=m.title_id WHERE {f}"
    order = "ORDER BY t.name COLLATE NOCASE, t.id, m.season, m.episode, m.path"
    rules = config.Rules()
    items = [{**file_json(m), "title": m["title"], "year": m["year"], "title_monitored": m["title_monitored"], "ranking": rules.ranking(m["path"], m["languages"], m["original"])}
             for m in db.rows(f"SELECT m.*, {JOB}, t.name title, t.year, t.languages, t.original, t.monitored title_monitored {sql} {order} LIMIT ? OFFSET ?", size, (page - 1) * size)]
    ids = [r["id"] for r in db.rows(f"SELECT m.id {sql} {order}")]
    return jsonify(items=with_heard(items), total=len(ids), page=page, ids=ids if page == 1 else None, detect=detecting())


@app.post("/api/files/bulk")
def bulk():
    """Do one thing to many files."""
    data = body()
    ids, action = data.get("ids"), data.get("action")
    if not isinstance(ids, list) or not 0 < len(ids) <= 50_000 or not all(type(i) is int for i in ids):
        abort(400, "Select some files first.")
    if action == "fix":
        n = 0
        for i in ids:
            try:
                engine.request_fix(i)
                n += 1
            except ValueError:
                pass  # changed, or being fixed right now
        return jsonify(count=n)
    if action == "check":
        known = [i for i in ids if db.value("SELECT 1 FROM media WHERE id=?", i)]
        for i in known[:5000]:
            engine.check(i)
        return jsonify(count=len(known))
    if action == "detect":
        need_hearing()
        return jsonify(count=engine.detect([i for i in ids if db.value("SELECT 1 FROM media WHERE id=? AND (status='no_preferred' OR status!='error' AND unlabeled>0)", i)]))
    if action in ("monitor", "unmonitor"):
        with db.transaction():
            n = sum(db.run("UPDATE media SET monitored=? WHERE id=?", int(action == "monitor"), i).rowcount for i in ids)
        engine.evaluate()
        return jsonify(count=n)
    if action == "language":
        given = data.get("languages")
        if not isinstance(given, list) or not any(given) or not all(isinstance(x, str) and (not x or x in media.TAGS) for x in given):
            abort(400, "Choose a language from the list.")
        return jsonify(count=engine.tag_unknown(ids, given))
    abort(400, "Unknown action.")


@app.get("/api/files/<int:fid>")
def file(fid):
    m = file_or_404(fid)
    t = title_or_404(m["title_id"])
    f = with_heard([file_json(m)])[0]
    audio = config.Rules().plan(f["tracks"], m["path"], t["languages"], t["original"])[1]
    f.update(check=engine.checks.get(fid), has_arr=any(services.TYPES[s["type"]]["group"] == "arr" for s in services.all()),
             title=t["name"], title_monitored=t["monitored"], proposed=[a["id"] for a in audio] if audio else None,
             history=db.rows("SELECT state, source, before, after, error, finished FROM jobs WHERE media_id=? AND finished IS NOT NULL "
                             "ORDER BY id DESC LIMIT 20", fid))
    return jsonify(f)


@app.patch("/api/files/<int:fid>")
def edit_file(fid):
    file_or_404(fid)
    data = body()
    if "monitored" in data:
        db.run("UPDATE media SET monitored=? WHERE id=?", int(data["monitored"] is True), fid)
    if data.get("manual") is False:
        db.run("UPDATE media SET manual=0 WHERE id=?", fid)
    return jsonify(queued=engine.evaluate([fid]))


def given_languages(data):
    langs = data.get("languages") or {}
    if not isinstance(langs, dict) or not all(k.isdecimal() and isinstance(v, str) and v in media.TAGS for k, v in langs.items()):
        abort(400, "Choose a language from the list.")
    return langs


@app.post("/api/files/<int:fid>/plan")
def plan_file(fid):
    """What order would this file get if these tracks had these languages? Changes nothing."""
    file_or_404(fid)
    return jsonify(order=engine.order_with(fid, given_languages(body())))


@app.post("/api/files/<int:fid>/fix")
def fix_file(fid):
    file_or_404(fid)
    data = body()
    order, langs = data.get("order"), given_languages(data)
    if order is not None and not (isinstance(order, list) and all(type(i) is int for i in order)):
        abort(400, "order must be a list of track numbers.")
    try:
        engine.request_fix(fid, order, langs)
    except ValueError as e:
        abort(409, str(e))
    return jsonify(ok=True)


@app.post("/api/files/<int:fid>/scan")
def scan_file(fid):
    engine.look(file_or_404(fid)["path"], "manual", force=True)
    return jsonify(ok=True)


@app.post("/api/files/<int:fid>/check")
def check_file(fid):
    file_or_404(fid)
    engine.check(fid)
    return jsonify(ok=True)


@app.post("/api/errors/check")
def check_errors():
    found = db.rows("SELECT id FROM media WHERE status='error' LIMIT 1000")
    for m in found:
        engine.check(m["id"])
    return jsonify(checking=len(found))


@app.post("/api/files/<int:fid>/redownload")
def redownload(fid):
    file_or_404(fid)
    try:
        return jsonify(message=f"{engine.redownload(fid)} is looking for a new copy.")
    except ValueError as e:
        abort(409, str(e))
    except Exception as e:
        log.warning("could not ask for a new copy: %s", connections.explain(e))
        abort(502, f"Sonarr or Radarr didn't cooperate: {connections.explain(e)}.")


# ---- activity ----

STATUSES = ("ok", "single_audio", "no_audio", "needs_fix", "hardlinked", "no_preferred", "manual", "error", "new")


def counts():
    c = {r["status"]: r["n"] for r in db.rows("SELECT status, COUNT(*) n FROM media GROUP BY status")}
    return {**{k: c.get(k, 0) for k in STATUSES}, "total": sum(c.values()),
            "fixed": db.value("SELECT COUNT(*) FROM media WHERE fixed_at IS NOT NULL"),
            "titles": db.value("SELECT COUNT(DISTINCT title_id) FROM media")}


def queued():
    return db.value("SELECT COUNT(*) FROM jobs WHERE state='queued'")


@app.get("/api/status")
def status():
    cur = engine.current
    if cur:
        rate = cur["done"] / max(time.time() - cur["started"], 0.1)
        cur = {**cur, "rate": rate, "eta": (cur["total"] - cur["done"]) / rate if cur["done"] > (cur["total"] or 0) * 0.01 else None}
    return jsonify(current=cur, queued=queued(), paused=bool(config.internal("paused")), scan=engine.scan,
                   checking=engine.intake.qsize() + engine.to_check.qsize(), dry_run=config.get("dry_run"), counts=counts(),
                   hearing=dict(busy=bool(engine.hearing), waiting=len(engine.to_hear), done=engine.heard_done),
                   unlabeled=db.value(f"SELECT COUNT(*) || ' ' || COALESCE(SUM(m.id), 0) FROM media m WHERE m.unlabeled>0 AND NOT {labels.ACTIVE}"),
                   posters=db.value("SELECT COUNT(*) FROM titles WHERE art!=''"),
                   issues={**issues.counts(), "rev": engine.repairs.rev}, language=engine.finder.rev,
                   health=len([h for h in health() if h["level"] != "info"]))


@app.get("/api/summary")
def summary():
    return jsonify(**counts(), queued=queued(), running=bool(engine.current), issues=issues.counts())


@app.get("/api/queue")
def queue():
    page, size = page_number(), page_size()
    items = db.rows("SELECT id, media_id, title_id, label, path, source, size, before, created, request FROM jobs WHERE state='queued' "
                    f"ORDER BY {NEXT} LIMIT ? OFFSET ?", size, (page - 1) * size)
    for j in items:  # languages that will be written into the file
        j["languages"] = list(dict.fromkeys((json.loads(j.pop("request") or "{}").get("languages") or {}).values()))
    ids = [r["id"] for r in db.rows(f"SELECT id FROM jobs WHERE state='queued' ORDER BY {NEXT}")]
    return jsonify(items=items, total=len(ids), page=page, ids=ids if page == 1 else None)


@app.post("/api/queue/move")
def move_jobs():
    data = body()
    ids, to, after = data.get("ids"), data.get("to"), data.get("after")
    if not isinstance(ids, list) or not 0 < len(ids) <= 50_000 or not all(type(i) is int for i in ids):
        abort(400, "Select some files first.")
    if to not in ("top", "bottom") and type(after) is not int:
        abort(400, "Say where to move them.")
    return jsonify(count=engine.move(ids, to, after))


@app.delete("/api/queue/<int:job_id>")
def cancel(job_id):
    return jsonify(ok=True) if engine.cancel(job_id) else abort(404, "That job already finished.")


@app.post("/api/queue/remove")
def cancel_many():
    ids = body().get("ids")
    if not isinstance(ids, list) or not all(type(i) is int for i in ids):
        abort(400, "Select some files first.")
    return jsonify(count=sum(engine.cancel(i) for i in ids[:50_000]))


@app.post("/api/queue/pause")
def pause():
    config.set_internal("paused", body().get("paused") is True)
    engine.wake.set()
    return jsonify(ok=True)


@app.get("/api/history")
def history():
    page, size = page_number(), page_size()
    where, args = "finished IS NOT NULL", []
    if (state := request.args.get("filter")) in ("done", "failed", "cancelled", "replaced"):
        where, args = where + " AND state=?", [state]
    if title := request.args.get("title", 0, int):
        where, args = where + " AND title_id=?", [*args, title]
    items = db.rows("SELECT id, media_id, title_id, label, path, state, source, size, before, after, error, started, finished "
                    f"FROM jobs WHERE {where} ORDER BY finished DESC, id DESC LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    return paged(db.value(f"SELECT COUNT(*) FROM jobs WHERE {where}", *args), size, page, items)


# ---- settings ----

@app.get("/api/settings")
def settings():
    saved, out = config.overrides(), {}
    for k, (var, _, _) in config.SETTINGS.items():
        value, container = config.get(k), config.from_env(k)
        item = dict(variable=var, differs=k in saved and var in os.environ and saved[k] != container)
        out[k] = {**item, "set": bool(value)} if k in config.SECRET else {**item, "value": value, "container": container}
    return jsonify(settings=out, api_key=config.api_key(), languages={k: v[0] for k, v in media.LANGUAGES.items()},
                   ui_languages=config.UI_LANGUAGES, config_folder=config.config_dir(), you=g.ip,
                   bind=dict(address=os.environ.get("BIND_ADDRESS", "0.0.0.0"), port=os.environ.get("WEBHOOK_PORT", "8787")),
                   original_known=bool(db.value("SELECT 1 FROM titles WHERE original IS NOT NULL")))


@app.put("/api/settings")
def save_settings():
    data = body()
    changes, reset = data.get("changes", {}), data.get("reset", [])
    if not isinstance(changes, dict) or not isinstance(reset, list) or not all(isinstance(k, str) for k in reset):
        abort(400, "Expected changes and reset.")
    if any(k in reset or (k in changes and changes[k] != config.get(k)) for k in PROTECTED):
        need_password()
    hosts = changes.get("allowed_hosts")
    if isinstance(hosts, list) and any(hosts) and all(isinstance(x, str) for x in hosts) and not host_allowed([x.strip().lower() for x in hosts]):
        return jsonify(error="Some settings need another look.", fields=dict(allowed_hosts="Add the address you are using right now as well, or you would lock yourself out.")), 400
    if {"allowed_networks", "trusted_proxies"} & {*changes, *reset}:
        try:
            after = lambda k: config.validate(k, changes[k]) if k in changes else config.from_env(k) if k in reset else config.get(k)
            networks, you = after("allowed_networks"), auth.client(request.environ, after("trusted_proxies"))[0]
        except ValueError:
            networks = None  # config.save says what is wrong
        if networks and not config.within(you, networks):
            return jsonify(error="Some settings need another look.", fields={k: f"Add your own address ({you}) to Allowed Networks as well, or you would lock yourself out."
                                                                             for k in ("allowed_networks", "trusted_proxies") if k in {*changes, *reset}}), 400
    if errors := config.save(changes, reset):
        return jsonify(error="Some settings need another look.", fields=errors), 400
    log.info("settings changed: %s", ", ".join([*changes, *(f"{k} (back to container value)" for k in reset)]) or "nothing")
    logging.getLogger("mendarr").setLevel(config.get("log_level").upper())
    if "media_dirs" in {*changes, *reset}:
        engine.folders_changed.set()  # before scan_now, so the scan that is running stops and a new one follows
        engine.enforce_folders()
    n = engine.evaluate()
    if {"media_dirs", "min_file_age_minutes"} & {*changes, *reset}:
        engine.scan_now.set()
    if any(k.startswith("issue") for k in (*changes, *reset)):
        engine.repairs.check_now()
    if {"find_language", "language_searches_per_day", "language_at_once", "language_retry_days", "dry_run", "preferred_languages", "folder_languages"} & {*changes, *reset}:
        engine.finder.auto_due = 0
        engine.finder.wake.set()
    if {"plex_url", "plex_token", "plex_path_map"} & {*changes, *reset}:
        engine.art_due = 0
        engine.art_now.set()
    return jsonify(ok=True, queued=n, needs_fix=counts()["needs_fix"])


@app.post("/api/settings/test/plex")
def test_plex():
    data = body()
    url, token = text(data, "url").strip().rstrip("/"), text(data, "token").strip()
    saved_url = config.get("plex_url")
    if not token and url != saved_url:  # never send the saved token to an address it wasn't saved for
        abort(400, "Enter the token as well to test a different address.")
    try:
        url, token = config.validate("plex_url", url), config.validate("plex_token", token) or config.get("plex_token")
        if not url or not token:
            raise ValueError("Enter the address and token first.")
        found = plex("/library/sections", url, token, timeout=10)
        names = [s.get("title", "?") for s in found["MediaContainer"].get("Directory", [])]
    except urllib.error.HTTPError as e:
        abort(400, "Plex rejected the token." if e.code == 401 else f"Plex: {connections.explain(e)}.")
    except (KeyError, TypeError, json.JSONDecodeError):
        abort(400, "Something answered, but it doesn't look like Plex.")
    except ValueError as e:
        abort(400, str(e))
    except Exception as e:
        abort(400, f"Could not reach Plex: {getattr(e, 'reason', None) or e}")
    engine.plex_error = None
    return jsonify(message=f"Connected. Libraries: {', '.join(names) or 'none'}.")


def connection_or_404(cid):
    return connections.get(cid) or abort(404, "That connection no longer exists.")


@app.get("/api/connections")
def list_connections():
    types = {k: dict(label=label, fields={name: f.json() for name, f in fields.items()})
             for k, (label, fields) in connections.TYPES.items()}
    return jsonify(items=[connections.public(c) for c in db.rows("SELECT * FROM connections ORDER BY name COLLATE NOCASE")],
                   types=types, events=connections.EVENTS)


@app.post("/api/connections")
@app.put("/api/connections/<int:cid>")
def save_connection(cid=None):
    if cid and "security" in json.loads(connection_or_404(cid)["events"]):
        need_password()  # or someone could silence the warnings about themselves
    try:
        connections.save(body(), cid)
    except ValueError as e:
        abort(400, str(e))
    return jsonify(ok=True)


@app.delete("/api/connections/<int:cid>")
def delete_connection(cid):
    if "security" in json.loads(connection_or_404(cid)["events"]):
        need_password()
    db.run("DELETE FROM connections WHERE id=?", cid)
    return jsonify(ok=True)


@app.post("/api/connections/test")
@app.post("/api/connections/<int:cid>/test")
def test_connection(cid=None):
    try:
        _, kind, _, cfg = connections.validate(body(), connection_or_404(cid) if cid else None)
    except ValueError as e:
        abort(400, str(e))
    try:
        connections.deliver(kind, cfg, "test", "Mendarr: this is a test message.")
    except Exception as e:
        abort(400, f"Sending failed: {connections.explain(e)}.")
    return jsonify(message="Sent. Check that it arrived.")


# ---- other apps ----

def service_or_404(sid):
    return services.get(sid) or abort(404, "That service no longer exists.")


def services_changed():
    engine.service_due = 0
    engine.art_now.set()
    engine.repairs.notes_due = 0
    engine.repairs.check_now()


@app.get("/api/services")
def list_services():
    return jsonify(items=[{**services.public(s), "error": engine.service_errors.get(s["name"])} for s in services.all()], types=services.TYPES)


@app.post("/api/services")
@app.put("/api/services/<int:sid>")
def save_service(sid=None):
    old = service_or_404(sid) if sid else None
    try:
        services.save(body(), sid)
    except ValueError as e:
        abort(400, str(e))
    if old:
        engine.service_errors.pop(old["name"], None)
    log.info("service saved: %s", body().get("name"))
    services_changed()
    return jsonify(ok=True)


@app.delete("/api/services/<int:sid>")
def delete_service(sid):
    service_or_404(sid)
    services.delete(sid)
    services_changed()
    return jsonify(ok=True)


@app.post("/api/services/test")
@app.post("/api/services/<int:sid>/test")
def test_service(sid=None):
    try:
        return jsonify(message=services.test(services.validate(body(), service_or_404(sid) if sid else None)))
    except HTTPException:
        raise
    except ValueError as e:
        why = str(e).rstrip(".")
        abort(400, why[:1].upper() + why[1:] + ".")
    except urllib.error.HTTPError as e:
        abort(400, "The API key was rejected." if e.code in (401, 403) else f"That didn't work: {connections.explain(e)}.")
    except Exception as e:
        abort(400, f"Could not connect: {connections.explain(e)}.")


# ---- root folders ----

@app.get("/api/rootfolders")
def root_folders():
    out = []
    for d in config.get("media_dirs"):
        try:
            free = shutil.disk_usage(d).free
        except OSError:
            free = None
        prefix = d.rstrip("/") + "/"
        out.append(dict(path=d, free=free, writable=os.access(d, os.W_OK),
                        files=db.value("SELECT COUNT(*) FROM media WHERE substr(path, 1, ?)=?", len(prefix), prefix)))
    return jsonify(out)


@app.get("/api/folders")
def folders():
    """Folder names only, for the folder picker. The container's own folders are left out."""
    need_password()
    path = os.path.normpath(request.args.get("path") or "/")
    if not os.path.isabs(path):
        abort(400, "Enter a full path starting with /.")
    if os.path.realpath(path) != "/" and config.system_folder(path):
        abort(400, f"{path} belongs to the container itself and can't hold media.")
    try:
        with os.scandir(path) as it:
            names = sorted((e.name for e in it if e.is_dir() and not e.name.startswith(".") and not config.system_folder(e.path)), key=str.lower)
    except OSError as e:
        abort(400, f"Can't open {path}: {e.strerror}.")
    return jsonify(path=path, parent=os.path.dirname(path) if path != "/" else None, folders=names[:2000])


@app.post("/api/apikey")
def rotate_key():
    need_password()
    log.info("API key replaced")
    alert(f"The API key was replaced from {g.ip}.")
    return jsonify(api_key=config.api_key(rotate=True))


# ---- system ----

@app.get("/api/tasks")
def tasks():
    return jsonify(engine.tasks())


@app.post("/api/tasks/<name>")
def run_task(name):
    if name not in {t["id"] for t in engine.tasks()}:
        abort(404, "Unknown task.")
    engine.run_task(name)
    return jsonify(ok=True)


@app.get("/api/backups")
def backups():
    return jsonify(backup.listing())


@app.get("/api/backups/<name>")
def download_backup(name):
    need_password()
    if not request.headers.get("Range"):
        log.info("backup %s downloaded by %r from %s", name[:100], g.user["username"], g.ip)
        alert(f"A backup was downloaded from {g.ip}. It holds your keys.")
    return send_file(backup.path_of(name) or abort(404, "That backup no longer exists."), as_attachment=True, download_name=name, max_age=0)


@app.delete("/api/backups/<name>")
def delete_backup(name):
    need_password()
    os.remove(backup.path_of(name) or abort(404, "That backup no longer exists."))
    return jsonify(ok=True)


@functools.lru_cache
def tool_version(*cmd):
    try:
        return sandbox.run(cmd, text=True, timeout=10).stdout.splitlines()[0][:80]
    except (OSError, IndexError, subprocess.SubprocessError):
        return "not installed"


@app.get("/api/updates")
def updates():
    with open(os.path.join(os.path.dirname(STATIC), "changelog.json"), encoding="utf-8") as f:
        return jsonify(version=config.VERSION, newer=engine.newer, checking=config.get("check_updates"), changes=json.load(f))


@app.post("/api/updates/check")
def check_updates():
    if problem := engine.look_for_update():
        abort(502, f"Could not reach GitHub: {problem}.")
    return jsonify(newer=engine.newer)


@app.get("/api/system")
def system():
    disks = []
    for d in dict.fromkeys([*config.get("media_dirs"), os.path.dirname(os.path.abspath(db._path))]):
        try:
            u = shutil.disk_usage(d)
            disks.append(dict(path=d, free=u.free, total=u.total))
        except OSError:
            pass
    about = {"Version": config.VERSION, "Uptime": int(time.time() - engine.started), "Python": platform.python_version(), "SQLite": sqlite3.sqlite_version,
             "mkvmerge": tool_version("mkvmerge", "--version"), "FFmpeg": tool_version("ffmpeg", "-version").partition(" Copyright")[0],
             "Runs As": f"{os.geteuid()}:{os.getegid()}" if hasattr(os, "geteuid") else "", "Media Tools Isolated": sandbox.state(), "Config Folder": config.config_dir(), "Time Zone": time.strftime("%Z"), "Database": db._path, "Database Size": os.path.getsize(db._path)}
    return jsonify(version=config.VERSION, health=health(), disks=disks, scan=engine.scan, about=about)


@app.delete("/api/logs")
def clear_logs():
    log_buffer.lines.clear()
    return jsonify(ok=True)


@app.get("/api/logs")
def logs():
    return jsonify(list(log_buffer.lines)[-500:][::-1])


@app.get("/api/logfiles")
def log_files():
    return jsonify(items=logfiles.listing(), folder=logfiles.folder(), level=config.get("log_level"))


@app.get("/api/logfiles/<name>")
def download_log(name):
    return send_file(logfiles.path_of(name) or abort(404, "That log file no longer exists."), mimetype="text/plain", as_attachment=True, download_name=name, max_age=0)


@app.delete("/api/logfiles")
def clear_log_files():
    logfiles.clear()
    log.info("log files deleted by %r", g.user["username"])
    return jsonify(ok=True)


# ---- files without the primary language ----

LANGUAGE_FILTERS = {
    "": lambda i: i["files"] or i["unsure"], "working": lambda i: i["hunt"] and i["hunt"]["status"] in finder.ACTIVE,
    "failed": lambda i: i["hunt"] and i["hunt"]["status"] in finder.FAILED, "done": lambda i: i["hunt"] and i["hunt"]["status"] == "done",
}
LANGUAGE_ORDER = {"searching": 0, "queued": 1, "problem": 2, "not_found": 3, "stopped": 4}


def hunt_json(r):
    if not r:
        return None
    progress = engine.finder.progress.get(r["id"]) if r["status"] == "searching" else None
    job = json.loads(r["job"] or "{}")
    return dict(id=r["id"], status=r["status"], level=r["level"], detail=r["detail"], updated=r["updated"], log=[dict(time=t, level=l, message=m) for t, l, m in reversed(job.get("log", []))],
                progress=dict(part=progress[0], left=progress[1]) if progress else None)


@app.get("/api/language")
def lacking_language():
    """Movies and seasons without the language that comes first in their ranking."""
    page, size = page_number(), page_size()
    everything, chosen = finder.overview(), request.args.get("filter", "")
    if tid := request.args.get("title", None, int):
        everything = [i for i in everything if i["title_id"] == tid]
    items = sorted(filter(LANGUAGE_FILTERS.get(chosen, LANGUAGE_FILTERS[""]), everything), key=(lambda i: -(i["hunt"]["finished"] or 0)) if chosen == "done" else lambda i: (
        LANGUAGE_ORDER.get(i["hunt"] and i["hunt"]["status"], 5), not i["files"], i["name"].lower(), i["season"] or 0))
    open_ones = [i for i in items if i["files"] and not (i["hunt"] and i["hunt"]["status"] in finder.ACTIVE)]
    shown = [{**i, "hunt": hunt_json(i["hunt"])} for i in items[(page - 1) * size:page * size]]
    return jsonify(items=shown, total=len(items), page=page, pages=max(1, -(-len(items) // size)), counts={k: sum(bool(f(i)) for i in everything) for k, f in LANGUAGE_FILTERS.items()},
                   keys=[[i["title_id"], i["season"]] for i in open_ones] if page == 1 else None, unsure=sum(i["unsure"] for i in everything),
                   connected=sorted({s["type"] for s in services.all()} & {"sonarr", "radarr"}), auto=config.get("find_language"), dry_run=config.get("dry_run"),
                   per_day=config.get("language_searches_per_day"), left=max(0, engine.finder.searches_left()))


def language_keys():
    keys = body().get("items")
    if not isinstance(keys, list) or not 1 <= len(keys) <= 50000 or not all(isinstance(k, list) and len(k) == 2 and type(k[0]) is int and (k[1] is None or type(k[1]) is int) for k in keys):
        abort(400, "Select some titles first.")
    return [(t, finder.NO_SEASON if s is None else s) for t, s in keys]


@app.post("/api/language/find")
def find_language():
    keys = language_keys()
    if not {s["type"] for s in services.all()} & {"sonarr", "radarr"}:
        abort(409, "Connect Sonarr or Radarr first, in Settings > Connect.")
    n = engine.finder.add(keys)
    log.info("language: %d movies and seasons queued by %r", n, g.user["username"] if g.user else "API key")
    return jsonify(count=n)


@app.post("/api/language/stop")
def stop_language():
    """Without items: everything that is waiting or being worked on."""
    keys = set(language_keys()) if body().get("items") else None
    ids = [r["id"] for r in db.rows("SELECT h.id, h.season, t.id title FROM hunts h LEFT JOIN titles t ON t.path=h.path WHERE h.status IN ('queued', 'searching')") if keys is None or (r["title"], r["season"]) in keys]
    engine.finder.halt(ids)
    return jsonify(count=len(ids))


# ---- reported issues ----

ISSUE_FILTERS = {"": "i.status NOT IN ('resolved', 'closed', 'rejected')", "approval": "i.status='approval'", "working": "i.status IN ('searching', 'fixing', 'imported')",
                 "attention": "i.status IN ('blocked', 'gave_up')", "done": "i.status IN ('resolved', 'closed', 'rejected')"}


def issue_json(i):
    progress = engine.repairs.progress.get(i["id"]) if i["status"] == "searching" else None
    if i["status"] == "fixing" and engine.current and engine.current.get("title_id") == i["title_id"] and engine.current.get("total"):
        progress = (min(1, engine.current["done"] / engine.current["total"]), "")
    return {**{k: i[k] for k in ("id", "type", "kind", "label", "who", "text", "title_id", "art", "status", "level", "detail", "opened", "finished")},
            "whole_show": i["kind"] == "show" and not i["season"] and not approvals.EPISODE.search(i["text"] or ""),
            "progress": dict(part=progress[0], left=progress[1]) if progress else None}


@app.get("/api/issues")
def list_issues():
    page, size, where = page_number(), page_size(), ISSUE_FILTERS.get(request.args.get("filter", "")) or abort(400, "Unknown filter.")
    items = db.rows(f"SELECT i.*, t.art FROM issues i LEFT JOIN titles t ON t.id=i.title_id WHERE {where} ORDER BY i.finished DESC, "
                    "CASE WHEN i.status IN ('searching', 'fixing', 'imported') THEN 0 WHEN i.status='approval' THEN 1 WHEN i.status IN ('blocked', 'gave_up') THEN 2 ELSE 3 END, i.opened DESC, i.id "
                    "LIMIT ? OFFSET ?", size, (page - 1) * size)
    ids = [r["id"] for r in db.rows(f"SELECT i.id FROM issues i WHERE {where}")]
    return jsonify(items=[issue_json(i) for i in items], total=len(ids), ids=ids if page == 1 else None, page=page, counts=issues.counts(),
                   connected=any(s["type"] == "seerr" for s in services.all()), auto=config.get("issues_auto"), approval=config.get("issues_approval") or any(r["on"] for r in config.get("issue_rules")),
                   last_check=engine.repairs.last_check, errors=list(engine.repairs.errors.values()))


def issue_or_404(iid):
    return db.one("SELECT i.*, t.art FROM issues i LEFT JOIN titles t ON t.id=i.title_id WHERE i.id=?", iid) or abort(404, "That issue no longer exists.")


@app.get("/api/issues/<int:iid>")
def one_issue(iid):
    i = issue_or_404(iid)
    s = services.get(i["service"])
    reorder = i["title_id"] and db.value("SELECT 1 FROM media WHERE title_id=? AND status='needs_fix' AND (?=0 OR season=?) AND (?=0 OR episode=?)",
                                         i["title_id"], i["season"] or 0, i["season"], i["episode"] or 0, i["episode"])
    return jsonify(**issue_json(i), reorder=bool(reorder), url=f"{s['url']}/issues/{i['ref']}" if s else None,
                   log=db.rows("SELECT time, level, message FROM issue_log WHERE issue=? ORDER BY id DESC LIMIT 200", iid))


@app.post("/api/issues/check")
def check_issues():
    engine.repairs.check_now()
    return jsonify(ok=True)


@app.post("/api/issues/decide")
def decide_issues():
    """Approve or reject issues. A whole show is only replaced when that was said for this one issue."""
    data = body()
    ids, what, reason = data.get("ids"), data.get("what"), data.get("reason") or ""
    if not isinstance(ids, list) or not 0 < len(ids) <= 1000 or not all(type(i) is int for i in ids):
        abort(400, "Select some issues first.")
    if what not in ("approve", "reject") or not isinstance(reason, str) or len(reason) > 1000:
        abort(400, "The reason can have up to 1000 characters." if what == "reject" else "Choose what to do.")
    ids = [i for i in dict.fromkeys(ids) if db.value("SELECT status FROM issues WHERE id=?", i) not in (None, *issues.WORKING, *issues.DONE)]
    for i in ids:
        engine.repairs.ask(what, i, **({"reason": reason.strip()} if what == "reject" else {"whole_show": len(ids) == 1 and data.get("whole_show") is True}))
    log.info("%d issues: %s by %r", len(ids), what, g.user["username"] if g.user else "API key")
    return jsonify(count=len(ids))


@app.post("/api/issues/preview")
def preview_rules():
    """What these settings would do with the issues that are open now. Changes nothing."""
    data, given = body(), {}
    for key in ("issue_rules", "issues_approval", "issues_auto", "issue_types"):
        try:
            given[key] = config.validate(key, data[key]) if key in data else config.get(key)
        except ValueError as e:
            abort(400, str(e))
    found = []
    for i in db.rows("SELECT * FROM issues WHERE status NOT IN ('resolved', 'closed', 'rejected', 'searching', 'fixing', 'imported') ORDER BY opened DESC LIMIT 500"):
        action, rule = approvals.decide(i, given["issue_rules"], given["issues_approval"], given["issues_auto"], given["issue_types"])
        found.append(dict(label=i["label"], who=i["who"], type=i["type"], status=i["status"], action=action, rule=rule and rule["name"]))
    return jsonify(items=found)


@app.post("/api/issues/<int:iid>/start")
def start_issue(iid):
    data = body()
    if issue_or_404(iid)["status"] in (*issues.WORKING, *issues.DONE):
        abort(409, "This issue is already being worked on, or done.")
    if data.get("how") not in ("order", "search"):
        abort(400, "Choose what to do.")
    engine.repairs.ask("begin", iid, how=data["how"], whole_show=data.get("whole_show") is True)
    return jsonify(ok=True)


@app.post("/api/issues/<int:iid>/stop")
@app.post("/api/issues/<int:iid>/resolve")
def end_issue(iid):
    issue_or_404(iid)
    engine.repairs.ask(request.path.rpartition("/")[2], iid)
    return jsonify(ok=True)


# ---- Sonarr/Radarr ----

def find_paths(o):
    if isinstance(o, list):
        return [p for v in o for p in find_paths(v)]
    if isinstance(o, dict):
        return [p for k, v in o.items() for p in (
            [v] if k == "path" and isinstance(v, str) and v.lower().endswith(config.EXTENSIONS) else find_paths(v))]
    return []


@app.post("/api/webhook")
def webhook():
    if config.get("webhook_require_key") and not has_api_key():
        log.warning("webhook from %s rejected: missing or wrong API key", g.ip)
        abort(401, "Missing or wrong API key. Copy the webhook address from Mendarr > Settings > Connect.")
    data = request.get_json(force=True, silent=True)
    roots, mapping = config.roots(), config.get("arr_path_map")
    paths = [os.path.normpath(p) for p in (config.remap(p, mapping) for p in find_paths(data)) if config.inside(p, roots)]
    for p in dict.fromkeys(paths):
        engine.submit(p, "webhook")
    if isinstance(data, dict) and str(data.get("eventType")).lower() not in ("grab", "test"):
        engine.repairs.file_arrived()
        engine.finder.file_arrived()
    log.info("webhook %r: checking %s", str(data.get("eventType"))[:40] if isinstance(data, dict) else None, paths[:20] or "nothing")
    return jsonify(checking=len(paths))


@app.post("/api/webhook/seerr")
def seerr_webhook():
    """Only says that something happened. The issue itself is read from Seerr, so nothing in here needs to be trusted."""
    if not has_api_key():
        log.warning("Seerr webhook from %s rejected: missing or wrong API key", g.ip)
        abort(401, "Missing or wrong API key. Copy the address from Mendarr > Settings > Connect > Seerr.")
    data = request.get_json(force=True, silent=True)
    data = data if isinstance(data, dict) else {}
    kind = str(data.get("notification_type") or "").upper()
    if kind in ("ISSUE_CREATED", "ISSUE_REPORTED", "ISSUE_REOPENED", "ISSUE_RESOLVED"):
        issue = data.get("issue") if isinstance(data.get("issue"), dict) else {}
        engine.repairs.check_now(reopened=issues.number(issue.get("issue_id")) if kind == "ISSUE_REOPENED" else None)
    log.info("Seerr webhook: %s", kind[:40] or "no notification type")
    return jsonify(ok=True)


@app.post("/")
def legacy_webhook():
    """Address used before the web UI existed; kept so existing Sonarr/Radarr connections carry on."""
    return webhook()
