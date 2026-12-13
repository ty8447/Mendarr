"""Web UI, JSON API and the Sonarr/Radarr webhook."""
import hmac, json, logging, os, shutil, time, urllib.error, zlib
from urllib.parse import quote

from flask import Flask, Response, abort, g, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import auth, backup, config, connections, db, media, services
from .engine import engine, health, log_buffer, plex, plex_ready

log = logging.getLogger("audiofix")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=4 * 1024 * 1024)
app.json.sort_keys = False

PUBLIC = {"index", "static_file", "ping", "session", "setup", "login"}
WEBHOOKS = {"webhook", "legacy_webhook"}  # check the API key themselves
KEY_ALLOWED = {"summary"}  # reachable with the API key instead of a login (dashboards such as Homepage)
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


@app.before_request
def guard():
    g.ip, g.https = auth.client(request.environ)
    g.token, g.user = request.cookies.get(auth.COOKIE), None
    if request.endpoint is None or request.endpoint in WEBHOOKS:
        return
    # Browsers can't send this header cross-site without permission, so other pages can't act as the signed-in user.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Requested-With") != "audiofix":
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
    return jsonify(error=e.description), e.code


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
                 max_age=auth.LONG if remember else None, httponly=True, samesite="Strict", secure=g.https, path="/")
    return r


@app.get("/api/session")
def session():
    return jsonify(setup_needed=auth.setup_needed(), user=g.user and g.user["username"],
                   version=config.VERSION if g.user else None, min_password=auth.MIN_PASSWORD)


@app.post("/api/setup")
def setup():
    data = body()
    username, password = text(data, "username").strip(), text(data, "password")
    if problem := auth.problem_with(username, password):
        abort(400, problem)
    user_id = auth.create_first_user(username, password) if auth.setup_needed() else None
    if not user_id:
        abort(409, "An account already exists. Sign in instead.")
    log.info("created account %r from %s", username, g.ip)
    return signed_in(user_id, username, False)


@app.post("/api/login")
def login():
    data = body()
    username, password = text(data, "username").strip(), text(data, "password")
    if wait := auth.throttle.attempt(g.ip):
        r = jsonify(error=f"Too many attempts. Try again in {wait} seconds.")
        r.status_code, r.headers["Retry-After"] = 429, str(wait)
        return r
    user = auth.verify(username, password)
    if not user:
        log.warning("failed sign-in for %r from %s", username[:64], g.ip)
        abort(401, "That username and password don't match.")
    auth.throttle.clear(g.ip)
    log.info("%r signed in from %s", user["username"], g.ip)
    return signed_in(user["id"], user["username"], data.get("remember") is True)


@app.post("/api/logout")
def logout():
    auth.end_session(g.token)
    r = jsonify(ok=True)
    r.delete_cookie(auth.COOKIE, path="/")
    return r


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
    if problem := auth.problem_with(username, new or "x" * auth.MIN_PASSWORD):
        abort(400, problem)
    db.run("UPDATE users SET username=? WHERE id=?", username, g.user["id"])
    if new:
        auth.set_password(g.user["id"], new, g.token)
    log.info("sign-in details changed from %s", g.ip)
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
    "unmonitored": "(m.monitored=0 OR t.monitored=0)",
}
SORTS = {"name": "t.name COLLATE NOCASE, t.year", "added": "t.added DESC, t.id DESC",
         "attention": "errors DESC, todo DESC, untagged DESC, t.name COLLATE NOCASE"}
JOB = "(SELECT state FROM jobs j WHERE j.media_id=m.id AND j.state IN ('queued','running')) job"


@app.get("/api/titles")
def titles():
    page, size = page_number(), page_size()
    where, args = ["1"], []
    if q := request.args.get("q", "").strip():
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(t.name LIKE ? ESCAPE '\\' OR m.path LIKE ? ESCAPE '\\')")
        args += [like, like]
    if (kind := request.args.get("kind")) in ("movie", "show"):
        where.append("t.kind=?")
        args.append(kind)
    # How many titles and files each filter would show, for the same search.
    each = ", ".join(f"COUNT(DISTINCT CASE WHEN {f} THEN t.id END) t_{k}, COUNT(CASE WHEN {f} THEN 1 END) f_{k}" for k, f in {"all": "1", **FILTERS}.items())
    found = db.one(f"SELECT {each} FROM titles t JOIN media m ON m.title_id=t.id WHERE {' AND '.join(where)}", *args)
    filters = {k: dict(titles=found[f"t_{k}"], files=found[f"f_{k}"]) for k in ("all", *FILTERS)}
    if f := FILTERS.get(request.args.get("filter", "")):
        where.append(f)
    sql = (f"FROM titles t JOIN media m ON m.title_id=t.id WHERE t.id IN (SELECT t.id FROM titles t JOIN media m ON m.title_id=t.id "
           f"WHERE {' AND '.join(where)}) GROUP BY t.id")
    total = db.value(f"SELECT COUNT(*) FROM (SELECT t.id {sql})", *args)
    found = db.rows(
        "SELECT t.id, t.name, t.year, t.kind, t.monitored, t.languages, t.art, t.requested_by, COUNT(*) files, "
        "SUM(m.status IN ('ok','single_audio','manual')) good, SUM(m.status IN ('needs_fix','hardlinked')) todo, "
        f"SUM(m.status='error') errors, SUM(m.status='no_preferred') untagged {sql} "
        f"ORDER BY {SORTS.get(request.args.get('sort'), SORTS['name'])} LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    for t in found:
        t["languages"] = json.loads(t["languages"] or "null")
    return jsonify(items=found, total=total, page=page, pages=max(1, -(-total // size)), filters=filters)


def file_json(m):
    return dict(id=m["id"], title_id=m["title_id"], path=m["path"], name=os.path.basename(m["path"]), season=m["season"],
                episode=m["episode"], size=m["size"], duration=m["duration"], status=m["status"], detail=m["detail"],
                monitored=m["monitored"], manual=m["manual"], fixed_at=m["fixed_at"], checked=m["checked"],
                hardlinked=(m["nlink"] or 1) > 1, job=m["job"], tracks=json.loads(m["tracks"] or "[]"))


def title_or_404(tid):
    return db.one("SELECT * FROM titles WHERE id=?", tid) or abort(404, "That title is no longer in the library.")


def file_or_404(fid):
    return db.one(f"SELECT m.*, {JOB} FROM media m WHERE m.id=?", fid) or abort(404, "That file is no longer in the library.")


@app.get("/api/titles/<int:tid>")
def title(tid):
    t = title_or_404(tid)
    files = [file_json(m) for m in db.rows(f"SELECT m.*, {JOB} FROM media m WHERE title_id=? ORDER BY season, episode, path", tid)]
    rules = config.Rules()
    inherited, folder = rules.inherited(t["path"])
    return jsonify({**{k: t[k] for k in ("id", "name", "year", "kind", "path", "monitored", "added", "art", "original", "requested_by")},
                    "languages": json.loads(t["languages"] or "null"), "default_languages": inherited, "default_from": folder,
                    "ranking": rules.ranking(t["path"], t["languages"], t["original"]),
                    "files": files})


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


@app.post("/api/titles/<int:tid>/language")
def tag_title(tid):
    title_or_404(tid)
    language = body().get("language")
    if not isinstance(language, str) or language not in media.LANGUAGES:
        abort(400, "Choose a language from the list.")
    return jsonify(queued=engine.tag_unknown(tid, language))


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


@app.get("/api/files/<int:fid>")
def file(fid):
    m = file_or_404(fid)
    t = title_or_404(m["title_id"])
    f = file_json(m)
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
    if not isinstance(langs, dict) or not all(k.isdecimal() and isinstance(v, str) and v in media.LANGUAGES for k, v in langs.items()):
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
                   posters=db.value("SELECT COUNT(*) FROM titles WHERE art!=''"),
                   health=len([h for h in health() if h["level"] != "info"]))


@app.get("/api/summary")
def summary():
    return jsonify(**counts(), queued=queued(), running=bool(engine.current))


@app.get("/api/queue")
def queue():
    page, size = page_number(), page_size()
    items = db.rows("SELECT id, media_id, title_id, label, path, source, size, before, created FROM jobs WHERE state='queued' "
                    "ORDER BY priority DESC, id LIMIT ? OFFSET ?", size, (page - 1) * size)
    return paged(queued(), size, page, items)


@app.delete("/api/queue/<int:job_id>")
def cancel(job_id):
    return jsonify(ok=True) if engine.cancel(job_id) else abort(404, "That job already finished.")


@app.post("/api/queue/pause")
def pause():
    config.set_internal("paused", body().get("paused") is True)
    engine.wake.set()
    return jsonify(ok=True)


@app.get("/api/history")
def history():
    page, size = page_number(), page_size()
    where = "finished IS NOT NULL" + (" AND state='failed'" if request.args.get("filter") == "failed" else "")
    items = db.rows("SELECT id, media_id, title_id, label, path, state, source, size, before, after, error, started, finished "
                    f"FROM jobs WHERE {where} ORDER BY finished DESC LIMIT ? OFFSET ?", size, (page - 1) * size)
    return paged(db.value(f"SELECT COUNT(*) FROM jobs WHERE {where}"), size, page, items)


# ---- settings ----

@app.get("/api/settings")
def settings():
    saved, out = config.overrides(), {}
    for k, (var, _, _) in config.SETTINGS.items():
        value, container = config.get(k), config.from_env(k)
        item = dict(variable=var, differs=k in saved and var in os.environ and saved[k] != container)
        out[k] = {**item, "set": bool(value)} if k in config.SECRET else {**item, "value": value, "container": container}
    return jsonify(settings=out, api_key=config.api_key(), languages={k: v[0] for k, v in media.LANGUAGES.items()},
                   original_known=bool(db.value("SELECT 1 FROM titles WHERE original IS NOT NULL")))


@app.put("/api/settings")
def save_settings():
    data = body()
    changes, reset = data.get("changes", {}), data.get("reset", [])
    if not isinstance(changes, dict) or not isinstance(reset, list) or not all(isinstance(k, str) for k in reset):
        abort(400, "Expected changes and reset.")
    if errors := config.save(changes, reset):
        return jsonify(error="Some settings need another look.", fields=errors), 400
    log.info("settings changed: %s", ", ".join([*changes, *(f"{k} (back to container value)" for k in reset)]) or "nothing")
    logging.getLogger("audiofix").setLevel(config.get("log_level").upper())
    if "media_dirs" in {*changes, *reset}:
        engine.folders_changed.set()  # before scan_now, so the scan that is running stops and a new one follows
        engine.enforce_folders()
    n = engine.evaluate()
    if {"media_dirs", "min_file_age_minutes"} & {*changes, *reset}:
        engine.scan_now.set()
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
    types = {k: dict(label=label, fields={f: dict(label=l, secret=s, help=hint) for f, (l, s, hint) in fields.items()})
             for k, (label, fields) in connections.TYPES.items()}
    return jsonify(items=[connections.public(c) for c in db.rows("SELECT * FROM connections ORDER BY name COLLATE NOCASE")],
                   types=types, events=connections.EVENTS)


@app.post("/api/connections")
@app.put("/api/connections/<int:cid>")
def save_connection(cid=None):
    if cid:
        connection_or_404(cid)
    try:
        connections.save(body(), cid)
    except ValueError as e:
        abort(400, str(e))
    return jsonify(ok=True)


@app.delete("/api/connections/<int:cid>")
def delete_connection(cid):
    connection_or_404(cid)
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
        connections.deliver(kind, cfg, "test", "plex-audiofix: this is a test message.")
    except Exception as e:
        abort(400, f"Sending failed: {connections.explain(e)}.")
    return jsonify(message="Sent. Check that it arrived.")


# ---- other apps ----

def service_or_404(sid):
    return services.get(sid) or abort(404, "That service no longer exists.")


def services_changed():
    engine.service_due = 0
    engine.art_now.set()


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
    log.info("API key replaced")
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
    return send_file(backup.path_of(name) or abort(404, "That backup no longer exists."), as_attachment=True, download_name=name, max_age=0)


@app.delete("/api/backups/<name>")
def delete_backup(name):
    os.remove(backup.path_of(name) or abort(404, "That backup no longer exists."))
    return jsonify(ok=True)


@app.get("/api/system")
def system():
    disks = []
    for d in dict.fromkeys([*config.get("media_dirs"), os.path.dirname(os.path.abspath(db._path))]):
        try:
            u = shutil.disk_usage(d)
            disks.append(dict(path=d, free=u.free, total=u.total))
        except OSError:
            pass
    return jsonify(version=config.VERSION, health=health(), disks=disks, scan=engine.scan)


@app.get("/api/logs")
def logs():
    return jsonify(list(log_buffer.lines)[-500:][::-1])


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
        abort(401, "Missing or wrong API key. Copy the webhook address from plex-audiofix > Settings > Connect.")
    data = request.get_json(force=True, silent=True)
    roots, mapping = config.roots(), config.get("arr_path_map")
    paths = [os.path.normpath(p) for p in (config.remap(p, mapping) for p in find_paths(data)) if config.inside(p, roots)]
    for p in dict.fromkeys(paths):
        engine.submit(p, "webhook")
    log.info("webhook %r: checking %s", str(data.get("eventType"))[:40] if isinstance(data, dict) else None, paths[:20] or "nothing")
    return jsonify(checking=len(paths))


@app.post("/")
def legacy_webhook():
    """Address used before the web UI existed; kept so existing Sonarr/Radarr connections carry on."""
    return webhook()
