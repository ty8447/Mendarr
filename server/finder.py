"""Files without the primary language: find a release that has it, and let Sonarr or Radarr replace the file.

Works like the repair of a reported issue (see issues.py) and shares its search, so the same promises hold: nothing here
deletes media, and the old file stays until Sonarr or Radarr has imported the new one. On top of that a release must say
that it has the language, and the new file is read after it arrived, because names of releases are often wrong.

One movie or one season is one piece of work. It is done in small steps with a daily limit, as every search asks all
indexers, and too many of those get an account blocked.
"""
import json, logging, re, time

from . import config, connections, db, media, services
from .issues import Refused, Repairs, Unreachable, number
from .media import LANGUAGES, NO_LANGUAGE

log = logging.getLogger("mendarr")
ACTIVE = ("queued", "searching")
FAILED = ("not_found", "problem")
QUIET = 3 * 3600         # a download that neither runs nor arrived for this long isn't coming
BETWEEN = 30             # seconds between two searches
LIBRARY = 600            # seconds to remember what Sonarr and Radarr manage
NO_SEASON = -1           # movies, and files that belong to no season
DUAL = re.compile(r"\bdual([ ._-]?audio)?\b", re.I)


def missing(only=None):
    """-> {(title id, season): dict(lang, files, unsure)}: monitored files without a track in the language that comes first
    in their ranking. Commentary doesn't count. unsure: they have unlabeled tracks, which may be the language."""
    rules, found = config.Rules(), {}
    untagged = rules.options["untagged"]
    titles = {t["id"]: t for t in db.rows("SELECT id, name, year, kind, path, languages, original, art FROM titles WHERE monitored=1" + (" AND id=?" if only else ""), *([only] if only else []))}
    for m in db.rows("SELECT id, title_id, season, path, audio, unlabeled, size, CASE WHEN tracks LIKE '%\"commentary\": true%' THEN tracks END commented "
                     "FROM media WHERE monitored=1 AND audio!='' AND status!='error'" + (" AND title_id=?" if only else ""), *([only] if only else [])):
        t = titles.get(m["title_id"])
        lang = t and rules.primary(m["path"], t["languages"], t["original"])
        if not lang:
            continue
        has = spoken(json.loads(m["commented"])) if m["commented"] else set(m["audio"].split())
        if lang in has or has == {NO_LANGUAGE} or (m["unlabeled"] and untagged == lang):
            continue
        season = NO_SEASON if m["season"] is None or t["kind"] == "movie" else m["season"]
        unit = found.setdefault((t["id"], season), dict(title=t, season=season, lang=lang, files=[], unsure=0, has=set(), size=0))
        if lang != unit["lang"]:
            continue  # folders inside one title with rankings of their own; the first one goes first
        if m["unlabeled"]:
            unit["unsure"] += 1
        else:
            unit["files"].append(m["path"])
        unit["has"] |= has
        unit["size"] += m["size"] or 0
    return found


def spoken(tracks):
    """Languages of the tracks that are more than commentary. If all of them are called that, it is what the file is about."""
    audio = media.audio_of(tracks)
    return {t["lang"] for t in [t for t in audio if not t["commentary"]] or audio}


def language(code):
    return LANGUAGES.get(code, (code,))[0]


def speaks(release, lang, original):
    """Does a release say that it has this language? Sonarr and Radarr work that out from its name and the indexer."""
    names = release.get("languages") or [release.get("language") or {}]
    names = {str(x.get("name")).lower() for x in names if isinstance(x, dict)}
    codes = {original if n == "original" else services.NAMES.get(n) for n in names}
    title = str(release.get("title") or "")
    if lang in codes:
        # "Eng.Subs" makes a release look English, although only its subtitles are.
        words = "|".join(re.escape(w) for w in (language(lang).lower(), lang, *LANGUAGES[lang][1].split()) if len(w) > 2) if lang in LANGUAGES else re.escape(lang)
        subs = re.search(rf"\b(?:{words})[ ._-]*(?:hard|soft|hc)?[ ._-]*sub(?:s|bed|titles?|titled)?\b", title, re.I)
        return not (subs and lang != original and not re.search(r"\b(dub(bed)?|dual|multi|audio)\b", title, re.I))
    return bool(lang == "eng" and original not in (None, lang) and DUAL.search(title))  # what "dual audio" means everywhere


class Finder(Repairs):
    OTHERS = "would also replace other episodes"

    def __init__(self, engine):
        super().__init__(engine)
        self.library, self.wanted = {}, (None, None)
        self.auto_due = self.follow_due = self.searched_at = self.failures = 0

    # ---- storage: like that of issues, in a table of its own ----

    def get(self, hunt_id):
        row = db.one("SELECT h.*, t.id title_id FROM hunts h LEFT JOIN titles t ON t.path=h.path WHERE h.id=?", hunt_id)
        if row:
            row["job"], row["ref"] = json.loads(row["job"] or "{}"), row["label"]
        return row

    def store(self, row, status=None):
        if status:
            row["status"] = status
        self.rev += 1
        row["finished"] = None if row["status"] in ACTIVE else row["finished"] or time.time()
        db.run("UPDATE hunts SET status=?, level=?, detail=?, job=?, updated=?, finished=? WHERE id=?", row["status"], row["level"], row["detail"],
               json.dumps(row["job"]), time.time(), row["finished"], row["id"])

    def say(self, row, message, level="info", status=None):
        news = status in ("done", "problem") and status != row["status"]
        if message != row["detail"]:
            row["job"]["log"] = [*row["job"].get("log", []), [time.time(), level, message]][-40:]
            log.log(dict(info=logging.INFO, warning=logging.WARNING, error=logging.ERROR)[level], "language, %s: %s", row["label"], message)
        row["detail"], row["level"] = message, level
        self.store(row, status)
        if status and status not in ACTIVE:
            self.progress.pop(row["id"], None)
        if news:
            connections.notify("language", f"{row['label']}: {message}")

    # ---- what the web UI does ----

    def add(self, keys, by_hand=True):
        """Queue movies and seasons that lack their language. keys: [(title id, season)]. -> how many"""
        units, n = missing(), 0
        for key in dict.fromkeys(keys):
            unit = units.get(key)
            if not unit or not unit["files"]:
                continue
            t = unit["title"]
            place = "" if key[1] == NO_SEASON else " specials" if key[1] == 0 else f" season {key[1]}"
            label = t["name"] + (f" ({t['year']})" if t["year"] and not place else place)
            n += db.run("INSERT INTO hunts(path, season, label, lang, status, by_hand, created, updated, job) VALUES(?,?,?,?,'queued',?,?,?,'{}') "
                        "ON CONFLICT(path, season) DO UPDATE SET status='queued', label=excluded.label, lang=excluded.lang, by_hand=excluded.by_hand, created=excluded.created, "
                        "updated=excluded.updated, finished=NULL, detail=NULL, level=NULL, job=json_object('log', json(COALESCE(json_extract(job, '$.log'), '[]'))) WHERE status NOT IN ('queued', 'searching')",
                        t["path"], key[1], label[:300], unit["lang"], int(by_hand), time.time(), time.time()).rowcount
        self.rev += 1
        self.wake.set()
        return n

    def halt(self, ids):
        """Stop looking. What is already downloading carries on in Sonarr or Radarr."""
        for i in ids:
            if db.run("UPDATE hunts SET status='stopped', level='info', detail='Stopped by you', finished=? WHERE id=? AND status='queued'", time.time(), i).rowcount:
                self.rev += 1
            else:
                self.ask("stop", i)

    def searches_left(self):
        recent = [t for t in config.internal("language_searches", []) if t > time.time() - 86400]
        return config.get("language_searches_per_day") - len(recent)

    # ---- finding ----

    def before_search(self):
        """Called before each question to the indexers."""
        self.searched_at = now = time.time()
        config.set_internal("language_searches", [*(t for t in config.internal("language_searches", []) if t > now - 86400), now])

    def why_not(self, release, replaced, ctx):
        lang, original = self.wanted
        return super().why_not(release, replaced, ctx) if speaks(release, lang, original) else f"not in {language(lang)}"

    def managed(self, s):
        """What a Sonarr or Radarr manages, remembered for a while: the list of a large library takes them seconds to make."""
        known = self.library.get(s["id"])
        if not known or known[0] < time.time() - LIBRARY or known[1] != s["url"]:
            try:
                known = time.time(), s["url"], services.load(s)
            except Exception as e:  # remembered as well, so that a long queue doesn't wait for it again and again
                known = time.time(), s["url"], Unreachable(f"{s['name']}: {connections.explain(e)}")
            self.library[s["id"]] = known
        if isinstance(known[2], Unreachable):
            raise known[2]
        return known[2]

    def prepare(self, row, unit):
        """Find the movie or season in Sonarr or Radarr, by the exact files. -> its service, or None after saying why not"""
        mine = [s for s in services.all() if s["type"] in ("sonarr", "radarr")]
        if not mine:
            return self.say(row, "Connect Sonarr or Radarr first, in Settings > Connect", "warning", "problem")
        found, silent = [], None
        for s in mine:
            try:
                found += [(s, f["ref"]) for f in self.managed(s) if f["ref"] and f["path"] == row["path"]]
            except Unreachable as e:  # the other one may still know it
                silent = e
        for s, ref in found:
            tv, here, wanted = s["type"] == "sonarr", services._here(s), set(unit["files"])
            files = self.from_arr(s, ref)
            ids = {f["id"] for f in files if isinstance(f.get("path"), str) and here(f["path"]) in wanted}
            parts = [(e["id"], e["episodeFileId"]) for e in self.call(s, "/api/v3/episode", seriesId=ref) if e.get("episodeFileId") in ids] if tv else [(ref, i) for i in ids]
            if parts:
                row["job"].update(arr=s["id"], kind=s["type"], object_id=ref, remaining=sorted(i for i, _ in parts), original={str(i): f for i, f in parts}, good=0, wrong=[], unfound=0)
                return s
        if silent:
            raise silent
        names = " and ".join(s["name"] for s in mine)
        self.say(row, f"{names} {'don' if len(mine) > 1 else 'doesn'}'t manage {'these files' if len(unit['files']) > 1 else 'this file'}, so {'they have' if len(unit['files']) > 1 else 'it has'} to be replaced by hand", "warning", "problem")

    def from_arr(self, s, ref):
        return self.call(s, "/api/v3/episodefile", seriesId=ref) if s["type"] == "sonarr" else self.call(s, "/api/v3/moviefile", movieId=ref)

    def start_next(self):
        """Search for the next one in the queue. -> True if it was dealt with without asking the indexers"""
        left = self.searches_left()
        if left <= 0 or time.time() - self.searched_at < BETWEEN:
            return
        busy = db.value("SELECT COUNT(*) FROM hunts WHERE status='searching' AND COALESCE(level, '')!='warning'")
        if busy >= config.get("language_at_once"):
            return
        for r in db.rows("SELECT id FROM hunts WHERE status='queued' ORDER BY by_hand DESC, created, id"):
            row = self.get(r["id"])
            if row["job"].get("next_try", 0) > time.time():
                continue
            if row["title_id"] and db.value("SELECT 1 FROM issues WHERE title_id=? AND status IN ('searching', 'fixing', 'imported')", row["title_id"]):
                continue  # someone reported it, so it is being replaced already
            before = self.searched_at
            self.guarded(self.begin, r["id"])
            return self.searched_at == before

    def begin(self, hunt_id):
        row = self.get(hunt_id)
        unit = missing(row["title_id"]).get((row["title_id"], row["season"])) if row["title_id"] else None
        if not unit or not unit["files"]:  # solved in the meantime, or gone
            db.run("DELETE FROM hunts WHERE id=?", hunt_id)
            self.rev += 1
            return
        self.stopping.discard(hunt_id)
        if not db.run("UPDATE hunts SET status='searching', lang=? WHERE id=? AND status='queued'", unit["lang"], hunt_id).rowcount:
            return  # stopped a moment ago
        row.update(status="searching", lang=unit["lang"], level=None)
        job, before = row["job"], self.searched_at
        job.pop("covered", None)
        job["seen"] = 0
        job["tries"] = job.get("tries", 0) + 1
        self.store(row)  # now, so that a crash counts as well
        try:
            s = self.prepare(row, unit)
            if not s:
                return
            if not self.watch_queue(s, row):
                self.wanted = unit["lang"], unit["title"]["original"]
                grabbed, why = self.search(s, row)
                if hunt_id in self.stopping and not grabbed:
                    return
                if not grabbed:
                    return self.say(row, f"No release with {language(unit['lang'])} audio to use ({why})", "warning", "not_found")
                job["unfound"] = len(set(job["remaining"]) - set(job["covered"]))
                job["remaining"] = [i for i in job["remaining"] if i in job["covered"]]
            job["seen"] = time.time()
            self.store(row, "searching")
        except (Refused, Unreachable) as e:
            job["next_try"] = time.time() + 1800
            if job.get("covered"):  # something was sent, or may have been: wait for it rather than download it twice
                job["seen"] = time.time()
                return self.say(row, f"Not sure whether the download started: {e}", "warning")
            if isinstance(e, Unreachable):
                self.failures += 1
                job["tries"] -= self.searched_at == before
            if job["tries"] >= 3:
                return self.say(row, f"Could not search: {e}", "error", "problem")
            self.say(row, f"Will try again: {e}", "error", "queued")

    # ---- following downloads ----

    def advance(self, hunt_id):
        row = self.get(hunt_id)
        if not row or row["status"] != "searching" or hunt_id in self.stopping:
            return
        job = row["job"]
        if not job.get("seen"):  # the app stopped while it was searching
            return self.say(row, "The search was interrupted", "warning", "problem" if job.get("tries", 0) >= 3 else "queued")
        s = services.get(job["arr"])
        if not s:
            return self.say(row, "The app that was downloading it is no longer connected", "warning", "problem")
        try:
            files = self.current_files(s, job)
            fresh = {i: files[i] for i in job["remaining"] if files.get(i, 0) not in (0, job["original"].get(str(i), 0))}
            if fresh:
                self.inspect(s, row, fresh)
            if not job["remaining"]:
                return self.finish(row)
            if self.watch_queue(s, row):
                job["seen"] = time.time()
                return self.store(row) if fresh else db.run("UPDATE hunts SET job=? WHERE id=?", json.dumps(job), hunt_id)
            if time.time() - job["seen"] > QUIET:
                job["unfound"] += len(job["remaining"])
                job["remaining"] = []
                if job["good"] or job["wrong"]:
                    return self.finish(row)
                return self.say(row, f"The download didn't arrive. The Activity page of {s['name']} may say why", "warning", "problem")
            self.store(row)
        except (Refused, Unreachable) as e:
            self.say(row, f"Will check again: {e}", "error")

    def inspect(self, s, row, fresh):
        """Read the files that arrived: do they really have the language?"""
        job, here = row["job"], services._here(s)
        paths = {f["id"]: here(f["path"]) for f in self.from_arr(s, job["object_id"]) if isinstance(f.get("path"), str)}
        verdicts = {}
        for part, file_id in fresh.items():
            if file_id not in verdicts:
                verdicts[file_id] = self.listen_to(paths.get(file_id), row["lang"])
                if paths.get(file_id):
                    self.engine.submit(paths[file_id], "webhook")
            if verdicts[file_id] is None:
                job["good"] += 1
            else:
                job["wrong"] = [*job["wrong"], verdicts[file_id]][-50:]
            job["remaining"].remove(part)

    @staticmethod
    def listen_to(path, lang):
        """None if a new file has the language, else what is wrong with it."""
        if not path or not config.allowed(path):  # the one rule about which files may be opened
            return "it is outside the root folders, so it can't be checked"
        try:
            has = spoken(media.probe(path)["tracks"])
        except Exception as e:
            log.warning("could not check %s: %s", path, e)
            return "it can't be read"
        if lang in has:
            return None
        if "und" in has:
            return "it has audio without a language label, so listen to it under Unlabeled Audio"
        return f"it only has {', '.join(sorted(map(language, has)))}" if has else "it has no audio"

    def finish(self, row):
        job, name = row["job"], language(row["lang"])
        total = job["good"] + len(job["wrong"]) + job["unfound"]
        if not job["good"]:
            return self.say(row, f"The new file doesn't have {name} audio, although its release said so: {job['wrong'][0]}", "warning", "problem")
        if job["good"] == total:
            return self.say(row, f"Replaced with a file that has {name} audio" if total == 1 else f"All {total} episodes have {name} audio now", status="done")
        rest = [f"{len(job['wrong'])} new files turned out not to have it"] if job["wrong"] else []
        rest += [f"no release was found for {job['unfound']}"] if job["unfound"] else []
        self.say(row, f"{job['good']} of {total} episodes have {name} audio now; {', and '.join(rest)}", "warning", "problem" if job["wrong"] else "not_found")

    # ---- background ----

    def find_by_itself(self):
        """Queue everything that lacks its language, and what wasn't found long enough ago. Never what a person stopped,
        and never again what arrived without the language, as that could go on forever."""
        self.auto_due = time.time() + 3600
        if not config.get("find_language") or config.get("dry_run") or not any(s["type"] in ("sonarr", "radarr") for s in services.all()):
            return
        known = {(r["path"], r["season"]): r for r in db.rows("SELECT path, season, status, finished FROM hunts")}
        again = time.time() - config.get("language_retry_days") * 86400
        fits = lambda r: not r or (r["status"] in ("not_found", "done") and (r["finished"] or 0) < again)
        keys = [k for k, u in missing().items() if u["files"] and fits(known.get((u["title"]["path"], u["season"])))]
        if keys and (n := self.add(keys, by_hand=False)):
            log.info("language: %d movies and seasons to look for", n)

    def handle(self, what, hunt_id, options):
        row = self.get(hunt_id)
        if row and what == "stop" and row["status"] in ACTIVE:
            self.say(row, "Stopped by you" + (". What is already downloading carries on" if row["status"] == "searching" else ""), status="stopped")
        self.stopping.discard(hunt_id)

    def step(self):
        self.wake.clear()
        while not self.events.empty():
            self.guarded(self.handle, *self.events.get())
        if time.time() >= self.auto_due:
            db.run("DELETE FROM hunts WHERE status='done' AND finished<?", time.time() - 180 * 86400)
            self.guarded(self.find_by_itself)
        if self.arrived or time.time() >= self.follow_due:
            self.arrived, self.follow_due = False, time.time() + 60
            for r in db.rows("SELECT id FROM hunts WHERE status='searching' ORDER BY id"):
                self.guarded(self.advance, r["id"])
        self.failures = 0
        for _ in range(50):  # what needs no search, such as a file Radarr doesn't know, doesn't have to wait its turn
            if not self.start_next() or self.failures >= 3:
                break

    def loop(self):
        self.step()
        busy = db.value("SELECT 1 FROM hunts WHERE status IN ('queued', 'searching')")
        self.wake.wait(BETWEEN if busy else max(1, min(600, self.auto_due - time.time())))


def overview():
    """Everything the page shows: what lacks its language, with what is being done about it, and what was replaced."""
    hunts = {(r["path"], r["season"]): r for r in db.rows("SELECT * FROM hunts")}
    items = []
    for (tid, season), u in missing().items():
        t = u["title"]
        items.append(dict(title_id=tid, season=None if season == NO_SEASON else season, name=t["name"], year=t["year"], kind=t["kind"], art=t["art"], lang=u["lang"],
                          has=sorted(u["has"]), files=len(u["files"]), unsure=u["unsure"], size=u["size"], hunt=hunts.pop((t["path"], season), None)))
    ids = {t["path"]: t for t in db.rows("SELECT id, path, name, year, kind, art FROM titles")}
    for (path, season), r in hunts.items():
        t = ids.get(path)
        if t and r["status"] in ("done", "searching"):
            items.append(dict(title_id=t["id"], season=None if season == NO_SEASON else season, name=t["name"], year=t["year"], kind=t["kind"], art=t["art"], lang=r["lang"],
                              has=[], files=0, unsure=0, size=0, hunt=r))
    return items
