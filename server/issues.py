"""Issues people report in Seerr: find what each is about, replace the file, then mark the issue resolved.

Sonarr or Radarr download a *different* release, and an issue only counts as done once a new file has really taken
the place of the old one. Nothing here ever deletes media: the old file stays until its replacement is imported.
Settings decide whether an issue is worked on by itself or waits for approval; see approvals.py.
An audio issue about a file whose tracks are merely in the wrong order is solved by putting them in order.

One background thread does all the work. Webhooks only wake it, and it also checks on its own, so a missed webhook
or a restart delays an issue but never loses it.
"""
import json, logging, queue, re, threading, time, urllib.error
from collections import Counter, defaultdict
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

from . import approvals, config, connections, db, services

log = logging.getLogger("mendarr")
TYPES = {1: "video", 2: "audio", 3: "subtitles", 4: "other"}
WORKING = ("searching", "fixing", "imported")
ATTENTION = ("blocked", "gave_up")
DONE = ("resolved", "closed", "rejected")
SEARCH_TIMEOUT = 300      # an interactive search waits for every indexer
EPISODE_SEARCH_LIMIT = 3  # more episodes than this in one season: search the season once
MAX_REFUSED = 3
REFUSED = "the download client or indexer refused it"
# Only these rejections are overridden: they mean "you already have a file this good", which is exactly the file that
# was reported as broken. Anything else (unwanted quality, blocklisted, wrong show, too big) is always respected.
ALREADY_HAVE_IT = re.compile(r"^(Existing file (on disk|meets|and)\b|Season pack does not meet the upgrade criteria)", re.I)


class Refused(Exception):
    """A service answered, but said no."""


class Unreachable(Exception):
    """No answer, so whether the request was carried out isn't known."""


class NeedsYou(Exception):
    """This can't be handled automatically; the message says why."""


def call(s, path, data=None, timeout=30, **query):
    if not s:
        raise Refused("the app it belongs to is no longer connected")
    try:
        return services.call(s, path + ("?" + urlencode(query) if query else ""), data, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise Refused(f"{s['name']} " + ("rejected the API key" if e.code in (401, 403) else f"answered with error {e.code}")) from None
    except ValueError as e:
        raise Refused(f"{s['name']}: {e}") from None
    except Exception as e:
        raise Unreachable(f"{s['name']}: {connections.explain(e)}") from None


def number(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def plain(title):
    return re.sub(r"[^a-z0-9]+", ".", str(title or "").lower()).strip(".")


def version(quality):
    rev = quality.get("revision") or {}
    return number(rev.get("real")), number(rev.get("version"))


def counts():
    by = {r["status"]: r["n"] for r in db.rows("SELECT status, COUNT(*) n FROM issues GROUP BY status")}
    total = lambda names: sum(by.get(n, 0) for n in names)
    return dict(open=sum(by.values()) - total(DONE), working=total(WORKING), attention=total(ATTENTION), approval=by.get("approval", 0), done=total(DONE))


class Repairs:
    OTHERS = "would also replace episodes nobody reported"  # why a release that covers more than needed isn't used
    call = staticmethod(call)

    def __init__(self, engine):
        self.engine = engine
        self.events = queue.Queue(maxsize=5000)
        self.wake = threading.Event()
        self.poll_due = self.notes_due = 0
        self.last_check = None
        self.reopened = set()    # issues Seerr said were opened again
        self.stopping = set()    # issues someone pressed Stop or Mark Resolved on, so a running search gives up
        self.progress = {}       # issue id: (part of the download that is done, time left)
        self.notes = {}          # Seerr name: (level, what is wrong with its webhook, fix)
        self.errors = {}         # Seerr name: why its issues can't be read
        self.arrived = False
        self.asked = []          # issues that were just found to need approval
        self.rev = 0             # goes up with every change, so open pages know when to redraw

    # ---- what the web UI and webhooks do; the thread does the rest ----

    def ask(self, what, issue_id, **options):
        if what in ("stop", "resolve"):
            self.stopping.add(issue_id)
        self.events.put_nowait((what, issue_id, options))
        self.wake.set()

    def check_now(self, reopened=None):
        if reopened and len(self.reopened) < 1000:
            self.reopened.add(reopened)
        self.poll_due = 0
        self.wake.set()

    def file_arrived(self):
        self.arrived = True
        self.wake.set()

    # ---- storage ----

    def get(self, issue_id):
        row = db.one("SELECT * FROM issues WHERE id=?", issue_id)
        if row:
            row["job"] = json.loads(row["job"]) if row["job"] else None
        return row

    def store(self, row, status=None):
        if status:
            row["status"] = status
        self.rev += 1
        now = time.time()
        row["finished"] = (row["finished"] or now) if row["status"] in DONE else None
        db.run("UPDATE issues SET status=?, level=?, detail=?, job=?, label=?, updated=?, finished=? WHERE id=?", row["status"], row["level"], row["detail"],
               json.dumps(row["job"]) if row["job"] else None, row["label"], now, row["finished"], row["id"])

    def say(self, row, message, level="info", status=None):
        """Note one line about an issue, unless it would repeat the previous one."""
        changed, news = message != row["detail"], status in ("resolved", *ATTENTION) and status != row["status"]
        row["detail"], row["level"] = message, level
        self.store(row, status)
        if not changed:
            return
        db.run("INSERT INTO issue_log(issue, time, level, message) VALUES(?,?,?,?)", row["id"], time.time(), level, message)
        log.log(dict(info=logging.INFO, warning=logging.WARNING, error=logging.ERROR)[level], "issue %s, %s: %s", row["ref"], row["label"], message)
        if news:
            connections.notify("issue", f"{row['label']}: {message}")

    # ---- reading issues ----

    def open_issues(self, s):
        found, skip = [], 0
        while skip < 20000:
            page = (call(s, "/api/v1/issue", filter="open", take=100, skip=skip) or {}).get("results") or []
            found += page
            skip += 100
            if len(page) < 100:
                break
        return found

    def remember(self, s, d):
        """Add or update the row of an open issue."""
        m, comments = d.get("media") or {}, d.get("comments") or []
        kind = "movie" if m.get("mediaType") == "movie" else "show"
        tmdb, tvdb, season, episode = (number(x) for x in (m.get("tmdbId"), m.get("tvdbId"), d.get("problemSeason"), d.get("problemEpisode")))
        title = db.one("SELECT id, name, year FROM titles WHERE kind=? AND ((tmdb=? AND tmdb>0) OR (tvdb=? AND tvdb>0)) ORDER BY id", kind, tmdb, tvdb) or {}
        where = f" S{season:02}E{episode:02}" if season and episode else f" season {season}" if season else ""
        label = (title.get("name") or f"{'Movie' if kind == 'movie' else 'Show'} {tmdb or tvdb or 'unknown'}") + (where if kind == "show" else "")
        who = str((d.get("createdBy") or {}).get("displayName") or "")[:80]
        text = str(comments[0].get("message") or "")[:2000] if comments else ""
        try:
            opened = datetime.fromisoformat(str(d.get("createdAt")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            opened = time.time()
        old = db.one("SELECT * FROM issues WHERE service=? AND ref=?", s["id"], d["id"])
        values = (TYPES.get(d.get("issueType"), "other"), kind, tmdb, tvdb, season, episode, who, text, title.get("id"), opened)
        if not old:
            db.run("INSERT INTO issues(type, kind, tmdb, tvdb, season, episode, who, text, title_id, opened, service, ref, label, status, updated) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'new',?)", *values, s["id"], d["id"], label, time.time())
            self.rev += 1
            return
        db.run("UPDATE issues SET type=?, kind=?, tmdb=?, tvdb=?, season=?, episode=?, who=?, text=?, title_id=?, opened=? WHERE id=?", *values, old["id"])
        row = self.get(old["id"])
        if not row["job"] and row["label"] != label:
            row["label"] = label
            self.store(row)
        if old["status"] in DONE or (d["id"] in self.reopened and old["status"] not in WORKING):  # done with it, yet it is open
            row["job"] = None
            db.run("UPDATE issues SET approved=0, auto_started=NULL, replied=NULL WHERE id=?", row["id"])
            self.say(row, "Opened again in Seerr", status="new")

    def poll(self):
        seerrs = [s for s in services.all() if s["type"] == "seerr"]
        self.errors = {k: v for k, v in self.errors.items() if k in {s["name"] for s in seerrs}}
        for s in seerrs:
            try:
                found = [d for d in self.open_issues(s) if isinstance(d, dict) and number(d.get("id"))]
            except (Refused, Unreachable) as e:
                if self.errors.get(s["name"]) != str(e):
                    log.warning("could not read issues: %s", e)
                self.errors[s["name"]] = str(e)
                continue
            self.errors.pop(s["name"], None)
            self.last_check = time.time()
            for d in sorted(found, key=lambda d: d["id"]):
                self.guarded(self.remember, s, d)
            ids = {d["id"] for d in found}
            self.reopened -= ids
            for r in db.rows("SELECT id, ref FROM issues WHERE service=? AND status NOT IN ('resolved', 'closed', 'rejected')", s["id"]):
                if r["ref"] not in ids:
                    self.say(self.get(r["id"]), "Closed in Seerr", status="closed")
        self.asked = []
        for r in db.rows("SELECT id FROM issues WHERE status IN ('new', 'blocked') ORDER BY id"):
            self.guarded(self.consider, r["id"])
        if self.asked:
            connections.notify("approval", f"{self.asked[0]} needs your approval" if len(self.asked) == 1 else f"{len(self.asked)} reported issues need your approval")
        self.advance_all()
        db.run("DELETE FROM issues WHERE status IN ('resolved', 'closed', 'rejected') AND finished<?", time.time() - 180 * 86400)

    def advance_all(self):
        for r in db.rows("SELECT id FROM issues WHERE status IN ('searching', 'fixing', 'imported') ORDER BY id"):
            self.guarded(self.advance, r["id"])

    # ---- starting ----

    def consider(self, issue_id):
        """Decide what happens to an issue nobody works on yet. One that waits for approval stays that way until a person
        decides, also when the rules change, so that changing a setting never starts everything that was held back."""
        row = self.get(issue_id)
        if row["approved"]:
            return self.begin(issue_id, how="approve")
        action, rule = approvals.decide(row)
        why = f', because of the rule "{rule["name"]}"' if rule else ""
        if action == "repair" and not row["auto_started"]:
            most = config.get("issues_auto_limit")
            if most and row["status"] == "new" and db.value("SELECT COUNT(*) FROM issues WHERE auto_started>?", time.time() - 86400) >= most:
                action, why = "ask", f". The limit of {most} automatic repair{'s' if most > 1 else ''} a day is reached"
        if action == "repair":
            self.begin(issue_id)
            if not row["auto_started"] and self.get(issue_id)["status"] in WORKING:
                db.run("UPDATE issues SET auto_started=? WHERE id=?", time.time(), issue_id)
        elif row["status"] == "new" and action == "ask":
            self.say(row, f"Waiting for your approval{why}", status="approval")
            self.asked.append(row["label"])
        elif row["status"] == "new" and action == "reject":
            self.reject(row, rule["reason"], f'by the rule "{rule["name"]}"')

    def reject(self, row, reason, by):
        """Close an issue without doing anything about the file. Seerr has no field for a reason, so it is added as a comment."""
        try:
            s = services.get(row["service"])
            if reason and row["replied"] != reason:
                call(s, f"/api/v1/issue/{row['ref']}/comment", {"message": reason})
                db.run("UPDATE issues SET replied=? WHERE id=?", reason, row["id"])  # so that trying again doesn't repeat it
            call(s, f"/api/v1/issue/{row['ref']}/resolved", {})
        except (Refused, Unreachable) as e:
            return self.say(row, f"Could not reject it: {e}", "error")
        self.say(row, f"Rejected {by}" + (f". The reason was added in Seerr: {reason}" if reason else ""), status="rejected")

    def begin(self, issue_id, how=None, whole_show=False):
        """how: "order", "search" or "approve" (whichever fits) when a person chose, None when starting on its own."""
        row = self.get(issue_id)
        if not row or row["status"] in (*WORKING, *DONE):
            return
        self.stopping.discard(issue_id)
        try:
            self.build(row, whole_show)
            if how != "search" and self.reorder(row, how):
                return
        except NeedsYou as e:
            return self.say(row, str(e), "warning", "blocked")
        except (Refused, Unreachable) as e:
            return self.say(row, f"Can't start yet, will try again: {e}", "error", "new" if row["status"] == "approval" else None)
        self.say(row, "Looking for another copy", status="searching")
        self.advance(issue_id)

    def build(self, row, whole_show):
        """Work out which movie or episodes this is about, and which files they have now."""
        arr = "radarr" if row["kind"] == "movie" else "sonarr"
        mine = [s for s in services.all() if s["type"] == arr]
        if not mine:
            raise NeedsYou(f"Connect {arr.title()} first, in Settings > Connect")
        field, ref = ("tmdbId", row["tmdb"]) if arr == "radarr" else ("tvdbId", row["tvdb"])
        s, item = next(((s, i) for s in mine for i in call(s, "/api/v3/" + ("movie" if arr == "radarr" else "series"), timeout=120)
                        if ref and number(i.get(field)) == ref), (None, None))
        if not s:
            raise NeedsYou(f"{' and '.join(x['name'] for x in mine)} {'don' if len(mine) > 1 else 'doesn'}'t have this {row['kind']}")
        job = dict(arr=s["id"], kind=arr, object_id=item["id"], attempts=0, next_try=0)
        if arr == "radarr":
            job.update(scope="movie", remaining=[item["id"]])
            label = f"{item.get('title')} ({item.get('year')})"
        else:
            # What the reporter picked in the form; the description only counts if they picked nothing.
            season, wanted = row["season"], {(row["season"], row["episode"])} if row["season"] and row["episode"] else set()
            if not season:
                wanted = {(int(a), int(b)) for a, b in re.findall(r"\bS(\d{1,3})\s*E(\d{1,3})\b", row["text"] or "", re.I)}
            scope = "episodes" if wanted else "season" if season else "show"
            if scope == "show" and not (whole_show or config.get("issues_whole_show")):
                raise NeedsYou("The whole show was reported. Choose Replace Whole Show if every episode really needs a new copy, or report one season or episode instead")
            episodes = call(s, "/api/v3/episode", seriesId=item["id"])
            if scope == "episodes":
                hits = [e for e in episodes if (e["seasonNumber"], e["episodeNumber"]) in wanted]
                label = ", ".join(f"S{a:02}E{b:02}" for a, b in sorted(wanted))
                if len(hits) != len(wanted):
                    raise NeedsYou(f"{label} doesn't exist in {s['name']}")
            else:
                pool = [e for e in episodes if (e["seasonNumber"] == season if season else e["seasonNumber"] > 0)]
                # Episodes that haven't aired could never be replaced, so the issue would never close.
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                hits = [e for e in pool if e.get("episodeFileId")] or [e for e in pool if e.get("airDateUtc") and e["airDateUtc"] <= now]
                label = f"season {season}" if season else "whole show"
                if not hits:
                    raise NeedsYou(f"There are no episodes to replace in {s['name']}")
                label += f" ({len(hits)} episodes)"
            job.update(scope=scope, remaining=sorted(e["id"] for e in hits))
            label = f"{item.get('title')} {label}"
        files = self.current_files(s, job)
        job["original"] = {str(i): files.get(i, 0) for i in job["remaining"]}
        row["job"], row["label"] = job, label[:300]

    def reorder(self, row, how):
        """An audio issue may only mean the wrong track plays first. Returns True if putting them in order is the answer."""
        job = row["job"]
        if row["type"] != "audio" and how != "order":
            return False
        s = services.get(job["arr"])
        here, reported = services._here(s), set(job["original"].values()) - {0}
        files = call(s, "/api/v3/moviefile", movieId=job["object_id"]) if job["kind"] == "radarr" else call(s, "/api/v3/episodefile", seriesId=job["object_id"])
        paths = [here(f["path"]) for f in files if f["id"] in reported and isinstance(f.get("path"), str)]
        found = [m for m in (db.one("SELECT id FROM media WHERE path=? AND status='needs_fix'", p) for p in paths) if m]
        if not found:
            if how == "order":
                raise NeedsYou("None of the reported files needs its audio order fixed. If that is wrong, check the path map of " + s["name"])
            return False
        if how is None and config.get("dry_run"):
            raise NeedsYou("The audio tracks are only in the wrong order. Choose Fix Audio Order to solve it without a download")
        for m in found:
            try:
                self.engine.request_fix(m["id"])
            except ValueError:
                pass  # being fixed right now, which is just as good
        job["media"] = [m["id"] for m in found]
        self.say(row, f"Putting the audio tracks of {len(found)} file{'s' if len(found) > 1 else ''} in order", status="fixing")
        return True

    # ---- moving along ----

    def current_files(self, s, job):
        """{episode or movie id: id of its current file, 0 if none}"""
        if job["kind"] == "sonarr":
            return {e["id"]: number(e.get("episodeFileId")) for e in call(s, "/api/v3/episode", seriesId=job["object_id"])}
        return {job["object_id"]: max((f["id"] for f in call(s, "/api/v3/moviefile", movieId=job["object_id"])), default=0)}

    def advance(self, issue_id):
        """Move one issue forward: notice finished fixes and imports, watch downloads, or search (again)."""
        row = self.get(issue_id)
        if not row or row["status"] not in WORKING or issue_id in self.stopping:
            return
        job = row["job"]
        if row["status"] == "imported":
            return self.resolve(row)
        if row["status"] == "fixing":
            return self.watch_fix(row)
        try:
            s = services.get(job["arr"])
            files = self.current_files(s, job)
            # A new file id is the proof of replacement; a missing file (0) is not.
            left = [i for i in job["remaining"] if files.get(i, 0) in (0, job["original"].get(str(i), 0))]
            arrived, job["remaining"] = len(job["remaining"]) - len(left), left
            if not left:
                self.progress.pop(issue_id, None)
                self.say(row, "Replaced with a new copy", status="imported")
                return self.resolve(row)
            if arrived:
                self.say(row, f"New files arrived, {len(left)} still to replace")
            if self.watch_queue(s, row) or time.time() < job["next_try"]:
                return
            most, hours = config.get("issues_max_searches"), config.get("issues_retry_hours")
            if job["attempts"] >= most:
                return self.say(row, f"Gave up after {job['attempts']} search{'es' if job['attempts'] > 1 else ''}. Pick a release by hand in {s['name']}, or try again", "warning", "gave_up")
            try:
                grabbed, why = self.search(s, row)
            except (Refused, Unreachable):
                job["next_try"] = time.time() + 1800  # don't hammer the indexers
                self.store(row)
                raise
            if issue_id in self.stopping and not grabbed:
                return
            job["attempts"] += 1
            job["next_try"] = time.time() + hours * 3600
            self.store(row)
            if not grabbed:
                self.say(row, f"Search {job['attempts']} of {most} found nothing to use ({why}). Next search in {hours} hour{'s' if hours > 1 else ''}", "warning")
        except (Refused, Unreachable) as e:
            self.say(row, f"Will try again: {e}", "error")

    def watch_fix(self, row):
        files = [m for m in (db.one("SELECT id, status, detail FROM media WHERE id=?", i) for i in row["job"]["media"]) if m]
        if any(db.value("SELECT 1 FROM jobs WHERE media_id=? AND state IN ('queued', 'running')", m["id"]) for m in files):
            return
        if bad := [m for m in files if m["status"] in ("needs_fix", "error")]:
            return self.say(row, f"The audio order could not be fixed: {bad[0]['detail'] or 'the fix was cancelled or failed'}", "warning", "gave_up")
        self.say(row, "The audio tracks are in order now", status="imported")
        self.resolve(row)

    def watch_queue(self, s, row):
        """True while Sonarr or Radarr is still busy with a download for this issue."""
        job = row["job"]
        rows = [r for r in call(s, "/api/v3/queue/details", **{"seriesId" if job["kind"] == "sonarr" else "movieId": job["object_id"]})
                if (job["kind"] == "radarr" or r.get("episodeId") in job["remaining"])
                and str(r.get("trackedDownloadState")).lower() not in ("imported", "failed", "ignored")]
        if not rows:
            self.progress.pop(row["id"], None)
            return False
        downloads = {r.get("downloadId") or r.get("id"): r for r in rows}.values()  # a season pack has one row per episode
        size = sum(number(r.get("size")) for r in downloads)
        part = 1 - sum(number(r.get("sizeleft")) for r in downloads) / size if size else 0
        if self.progress.get(row["id"], (None,))[0] != part:
            self.rev += 1
        self.progress[row["id"]] = (max(0, min(1, part)), max((str(r.get("timeleft") or "") for r in downloads), default="")[:20])
        problems = set()
        for r in rows:
            if str(r.get("trackedDownloadStatus")).lower() in ("warning", "error"):
                found = [m for x in r.get("statusMessages") or [] for m in x.get("messages") or []]
                problems.update(map(str, found or [r.get("errorMessage") or "no reason given"]))
        titles = sorted({str(r.get("title")) for r in rows})
        what = titles[0] if len(titles) == 1 else f"{len(titles)} downloads"
        if problems:
            self.say(row, f"{s['name']} has a problem with {what}: {'; '.join(sorted(problems))[:500]}. Check its Activity page", "warning")
        else:
            self.say(row, f"Downloading {what}")
        return True

    def resolve(self, row, by_hand=False):
        if not (by_hand or config.get("issues_close")):
            return self.say(row, "Solved. Close it in Seerr when you're happy with it")
        try:
            call(services.get(row["service"]), f"/api/v1/issue/{row['ref']}/resolved", {})
        except (Refused, Unreachable) as e:  # stays as it is, so the next check tries again
            return self.say(row, f"Could not mark it resolved{'' if by_hand else ', will try again'}: {e}", "error")
        self.progress.pop(row["id"], None)
        self.say(row, "Marked resolved by you" if by_hand else "Solved and marked resolved in Seerr", status="resolved")

    # ---- searching ----

    def why_not(self, release, replaced, ctx):
        """Reason this release must not be used, or None. `replaced` = files it would overwrite."""
        hard = [str(r) for r in release.get("rejections") or [] if not ALREADY_HAVE_IT.match(str(r))]
        if hard:
            return hard[0].split(":")[0]
        if release.get("downloadAllowed") is False:
            return "the download isn't allowed"
        if plain(release.get("title")) in ctx["used"]:
            return "same release as before"
        quality = release.get("quality") or {}
        rank = ctx["ranks"].get((quality.get("quality") or {}).get("id"), -1)
        for current in replaced:  # these would download fine and then be refused at import, leaving the issue stuck
            have = current.get("quality") or {}
            have_rank = ctx["ranks"].get((have.get("quality") or {}).get("id"), -1)
            if rank < have_rank:
                return "lower quality than the current file"
            if rank == have_rank:
                if number(release.get("customFormatScore")) < number(current.get("customFormatScore")):
                    return "lower custom format score than the current file"
                if ctx["prefer_propers"] and version(quality) < version(have):
                    return "the current file is a newer proper or repack"
        return None

    def search(self, s, row):
        """Interactive search. -> (how many releases were sent to the download client, why others weren't)"""
        job = row["job"]
        tv, obj = job["kind"] == "sonarr", job["object_id"]
        if tv:
            profile = call(s, f"/api/v3/series/{obj}")["qualityProfileId"]
            files = {f["id"]: f for f in call(s, "/api/v3/episodefile", seriesId=obj)}
            episodes = {e["id"]: e for e in call(s, "/api/v3/episode", seriesId=obj)}
            file_of = {i: number(e.get("episodeFileId")) for i, e in episodes.items()}
            history = [x for x in call(s, "/api/v3/history/series", seriesId=obj) if x.get("episodeId") in job["remaining"]]
        else:
            profile = call(s, f"/api/v3/movie/{obj}")["qualityProfileId"]
            files = {f["id"]: f for f in call(s, "/api/v3/moviefile", movieId=obj)}
            episodes, file_of = {}, {obj: max(files, default=0)}
            history = call(s, "/api/v3/history/movie", movieId=obj)
        reported = {file_of.get(i) for i in job["remaining"]} - {0, None}
        handling = call(s, "/api/v3/config/mediamanagement") or {}
        used = {plain(x.get("sourceTitle")) for x in history if str(x.get("eventType")).lower() == "grabbed"}
        used |= {plain(files[f].get("sceneName")) for f in reported if f in files}
        ranks = {}  # position of each quality in the profile; grouped qualities count as equal, as in Sonarr and Radarr
        for position, item in enumerate(call(s, f"/api/v3/qualityprofile/{profile}")["items"]):
            for entry in item.get("items") or [item]:
                ranks[entry["quality"]["id"]] = position
        ctx = dict(ranks=ranks, used=used - {""}, prefer_propers=str(handling.get("downloadPropersAndRepacks")).lower() != "donotprefer")

        plans = []  # one indexer search each: (query, ids needed from it)
        if not tv:
            plans.append(({"movieId": obj}, {obj}))
        else:
            seasons = defaultdict(set)
            for i in job["remaining"]:
                if i in episodes:
                    seasons[episodes[i]["seasonNumber"]].add(i)
            for season, ids in sorted(seasons.items()):
                if len(ids) > EPISODE_SEARCH_LIMIT:
                    plans.append(({"seriesId": obj, "seasonNumber": season}, ids))
                else:
                    plans += [({"episodeId": i}, {i}) for i in sorted(ids)]

        grabbed, covered, total = 0, set(), Counter()
        job["covered"] = []
        for query, need in plans:
            need = need - covered
            if not need or row["id"] in self.stopping:
                continue
            self.say(row, "Searching the indexers")
            self.before_search()
            releases = call(s, "/api/v3/release", timeout=SEARCH_TIMEOUT, **query)
            if len(need) > EPISODE_SEARCH_LIMIT:
                releases.sort(key=lambda r: not r.get("fullSeason"))  # one season pack beats 20 downloads
            reasons = Counter()
            for rel in releases:  # Sonarr and Radarr already put the best first
                if not need or reasons[REFUSED] >= MAX_REFUSED or row["id"] in self.stopping:
                    break
                covers = {e["id"] for e in rel.get("mappedEpisodeInfo") or []} if tv else {obj}
                overwrites = {file_of.get(i, 0) for i in covers} - {0}
                if not covers & need:
                    reason = self.why_not(rel, [], ctx) or "different episode"
                elif covers & covered:
                    reason = "overlaps another download"
                elif not overwrites <= reported:
                    reason = self.OTHERS
                else:
                    reason = self.why_not(rel, [files[f] for f in overwrites if f in files], ctx) or self.grab(s, row, rel)
                if reason:
                    reasons[reason] += 1
                    continue
                grabbed += 1
                covered |= covers
                job["covered"] = sorted(covered)
                need = need - covers
            total += reasons
        return grabbed, ", ".join(f"{n}x {r}" for r, n in total.most_common(4)) or "the indexers returned nothing"

    def before_search(self):
        """Called before each question to the indexers."""

    def grab(self, s, row, rel):
        """Send a release to the download client. Returns None, or the reason it failed."""
        try:
            call(s, "/api/v3/release", {"guid": rel["guid"], "indexerId": rel["indexerId"]}, timeout=90)
        except Refused as e:  # Unreachable is passed on: it may have worked, so don't download a second copy
            log.warning("issue %s: could not download %s: %s", row["ref"], rel.get("title"), e)
            return REFUSED
        quality = ((rel.get("quality") or {}).get("quality") or {}).get("name")
        self.say(row, f"Sent to the download client: {rel.get('title')} ({quality}, {number(rel.get('size')) / 1e9:.1f} GB)")
        return None

    # ---- background ----

    def look_at_webhooks(self):
        """Does each Seerr send its issues here? Without it they are still found, only later."""
        self.notes_due, notes = time.time() + 6 * 3600, {}
        for s in services.all():
            if s["type"] != "seerr":
                continue
            try:
                hook = call(s, "/api/v1/settings/notifications/webhook") or {}
            except (Refused, Unreachable):
                continue
            path = urlsplit(str((hook.get("options") or {}).get("webhookUrl") or "")).path
            types, later = number(hook.get("types")), f"Issues are still found, up to {config.get('issues_poll_minutes')} minutes later. The address to use is in Settings > Connect > {s['name']}."
            missing = [name for bit, name in ((256, "Issue Reported"), (2048, "Issue Reopened")) if not types & bit]
            if hook.get("enabled") and path.endswith("/overseerr-issue"):
                notes[s["name"]] = ("warning" if config.get("issues_auto") else "info", f"{s['name']} still sends issues to overseerr-redownload",
                                    "Stop that container before turning on automatic repair here, or both download a new copy of the same file.")
            elif not hook.get("enabled") or not path.endswith("/api/webhook/seerr"):
                notes[s["name"]] = ("info", f"{s['name']} doesn't tell this app about new issues", later)
            elif missing:
                notes[s["name"]] = ("info", f"The webhook in {s['name']} doesn't send {' or '.join(missing)}", later)
        self.notes = notes

    def guarded(self, work, *args, **options):
        """A problem with one issue must never hold up the others."""
        try:
            work(*args, **options)
        except Exception:
            log.exception("unexpected error while working on issues")

    def handle(self, what, issue_id, options):
        if what == "begin":
            return self.begin(issue_id, **options)
        row = self.get(issue_id)
        if what in ("approve", "reject"):
            if row and row["status"] not in (*WORKING, *DONE):
                if what == "reject":
                    return self.reject(row, options["reason"], "by you")
                db.run("UPDATE issues SET approved=1 WHERE id=?", issue_id)
                self.begin(issue_id, how="approve", **options)
            return
        if row and what == "stop" and row["status"] in WORKING:
            self.progress.pop(issue_id, None)
            self.say(row, "Stopped by you. What is already in the queue or the download client carries on", status="gave_up")
        elif row and what == "resolve" and row["status"] not in DONE:
            self.resolve(row, by_hand=True)
        self.stopping.discard(issue_id)

    def step(self):
        """One round of work."""
        self.wake.clear()
        while not self.events.empty():
            self.guarded(self.handle, *self.events.get())
        if time.time() >= self.notes_due:
            self.guarded(self.look_at_webhooks)
        if time.time() >= self.poll_due:
            self.poll_due = time.time() + config.get("issues_poll_minutes") * 60
            self.guarded(self.poll)
        elif self.arrived or self.progress or db.value("SELECT 1 FROM issues WHERE status='fixing'"):
            self.arrived = False
            self.advance_all()

    def loop(self):
        self.step()
        busy = 60 if self.progress else 10 if db.value("SELECT 1 FROM issues WHERE status='fixing'") else 600
        self.wake.wait(max(1, min(busy, self.poll_due - time.time())))
