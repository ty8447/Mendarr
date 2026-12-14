#!/usr/bin/env python3
"""Mendarr: puts the audio tracks of movies and shows in the order you want, and repairs files people report in Seerr.

Usage:
  mendarr.py                  run forever: web UI, scheduled scans, webhooks
  mendarr.py --once           one scan (and fixes, unless dry run), then exit
  mendarr.py probe FILE...    show audio/track order of files (proof step)
  mendarr.py fix FILE...      fix specific files now (ignores dry run)
  mendarr.py reset-access     answer every device and address again (clears Allowed Networks, Allowed Hosts and Trusted Proxies)
  mendarr.py reset-password   set a new web UI password and sign everyone out, or create the account
"""
import getpass, logging, os, signal, sys, time

from server import config, connections, db, media

log = logging.getLogger("mendarr")
DB = os.environ.get("STATE_DB", "/config/state.db")


def plan(tracks, path):
    t = db.one("SELECT t.languages, t.original FROM media m JOIN titles t ON t.id=m.title_id WHERE m.path=?", path) or {}
    return config.Rules().plan(tracks, path, t.get("languages"), t.get("original"))


def show(path):
    tracks = media.probe(path)["tracks"]
    print(path)
    for t in tracks:
        print(f"  #{t['id']:<3}{t['type']:<10}{t['lang']:<5}{'DEFAULT' if t['default'] else '':<8}{'commentary' if t['commentary'] else ''}")
    print("  ->", plan(tracks, path)[0])


def fix(path):
    if not config.allowed(path):
        raise RuntimeError("not in one of the root folders")
    info = media.probe(path)
    status, audio = plan(info["tracks"], path)
    if status != "needs_fix":
        return print(path, "->", status)
    new = media.remux(path, info, [t["id"] for t in audio])
    print(path, "-> fixed", media.langs_of(info["tracks"]), "to", media.langs_of(new["tracks"]))


def reset_password():
    from server import auth
    user = db.one("SELECT * FROM users ORDER BY id LIMIT 1")
    name = user["username"] if user else input("Username for the new account: ").strip()
    password = getpass.getpass(f"New password for {name}: ")
    if problem := auth.problem_with(name, password):
        sys.exit(problem)
    if not user:
        auth.create_first_user(name, password)
        return print("Account created.")
    auth.set_password(user["id"], password)
    print("Password changed. Everyone has been signed out.")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = sys.argv[1:]
    if db.init(DB) and "WEBHOOK_REQUIRE_KEY" not in os.environ:
        config.save({"webhook_require_key": False})
        log.warning("upgraded from the version without a web UI: existing Sonarr/Radarr webhooks keep working without a key for now")
    if args and args[0] in ("probe", "fix"):
        failed = 0
        for p in map(os.path.abspath, args[1:]):
            try:
                (show if args[0] == "probe" else fix)(p)
            except Exception as e:
                failed = 1
                print(p, "-> error:", e)
        sys.exit(failed)
    if args == ["reset-password"]:
        return reset_password()
    if args == ["reset-access"]:
        config.save({"allowed_networks": [], "allowed_hosts": [], "trusted_proxies": []})
        return print("Every device and address is answered again. Sign-in is still needed.")
    if args and args != ["--once"]:
        sys.exit(__doc__)

    from server import logfiles
    from server.engine import engine, log_buffer
    logfiles.start()
    log.addHandler(log_buffer)
    log.setLevel(config.get("log_level").upper() if config.get("log_level") in config.CHOICES["log_level"] else "INFO")
    connections.import_notify_url()
    log.info("Mendarr %s | watching %s | preferred=%s | dry_run=%s", config.VERSION, config.get("media_dirs"),
             config.get("preferred_languages"), config.get("dry_run"))

    def stop(*_):
        engine.stop.set()
        raise SystemExit
    signal.signal(signal.SIGTERM, stop)

    if args == ["--once"]:
        engine.recover()
        engine.enforce_folders()
        engine.run_scan()
        while engine.work_one():
            pass
        return
    engine.start()
    port = int(os.environ.get("WEBHOOK_PORT", "8787"))
    try:
        if not port:
            while True:
                time.sleep(3600)
        from waitress import serve
        from server.web import app
        log.info("web UI on port %s", port)
        # Forwarded headers are checked against the trusted proxies in server/auth.py
        serve(app, host=os.environ.get("BIND_ADDRESS", "0.0.0.0"), port=port, threads=8, ident=None,
              max_request_body_size=4 * 1024 * 1024, clear_untrusted_proxy_headers=False)
    finally:
        engine.stop.set()
        while engine.current:  # let an interrupted remux delete its temporary file
            time.sleep(0.1)


if __name__ == "__main__":
    main()
