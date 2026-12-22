"""Reported issues, over real HTTP against a small stand-in for Seerr, Sonarr and Radarr that applies their own
"is this an upgrade?" rules. Most of these scenarios come from overseerr-redownload, which this replaced."""
import logging, os, sys, threading
from unittest import mock

from flask import Flask, jsonify, request
from werkzeug.serving import make_server

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_mendarr import Case, langs, make  # noqa: E402
from server import approvals, config, connections, db, services  # noqa: E402
import server.engine as engine_module  # noqa: E402

logging.getLogger("werkzeug").setLevel(logging.ERROR)
HAVE = "Existing file on disk is of equal or higher preference: WEBDL-1080p v1"
Q = {"720": {"id": 5, "name": "WEBDL-720p"}, "1080": {"id": 3, "name": "WEBDL-1080p"}}


def quality(name="1080", v=1):
    return {"quality": Q[name], "revision": {"version": v, "real": 0}}


def release(title, eps=(), rejections=(HAVE,), q="1080", score=0, full=False, v=1):
    return {"guid": title, "indexerId": 1, "title": title, "quality": quality(q, v), "size": 2e9, "customFormatScore": score,
            "rejections": list(rejections), "downloadAllowed": True, "fullSeason": full, "mappedEpisodeInfo": [{"id": e} for e in eps]}


class World:
    def __init__(self):
        self.issues, self.resolved, self.grabs, self.searches, self.methods = {}, [], [], [], set()
        self.queue, self.releases, self.down = [], {}, False
        self.comments, self.refuse = [], False
        self.show_path = self.movie_path = None
        self.original = "Japanese"
        self.webhook = {"enabled": True, "types": 256 + 2048, "options": {"webhookUrl": "http://nas:8787/api/webhook/seerr?apikey=x"}}
        # Season 1 has 5 episodes on disk and a 6th that hasn't aired.
        self.episodes = [{"id": 100 + n, "seasonNumber": 1, "episodeNumber": n, "episodeFileId": 500 + n if n < 6 else 0,
                          "airDateUtc": "2020-01-01T00:00:00Z" if n < 6 else "2099-01-01T00:00:00Z"} for n in range(1, 7)]
        self.files = [{"id": 500 + n, "quality": quality(), "customFormatScore": 0, "sceneName": f"Show.S01E0{n}.1080p-OLD"} for n in range(1, 6)]
        self.history = [{"episodeId": 102, "eventType": "grabbed", "sourceTitle": "Show.S01E02.1080p-TRIED"}]
        self.movie_files = [{"id": 900, "quality": quality(), "customFormatScore": 0, "sceneName": "Film.1080p-OLD"}]

    def issue(self, id, season=0, episode=0, media="tv", type=1, text="broken"):
        self.issues[id] = {"id": id, "status": 1, "issueType": type, "problemSeason": season, "problemEpisode": episode, "comments": [{"message": text}],
                           "createdAt": "2026-12-01T10:00:00.000Z", "createdBy": {"displayName": "Sam"},
                           "media": {"mediaType": media, "tmdbId": 22, "tvdbId": 11 if media == "tv" else None}}

    def imported(self, *ids):
        for e in self.episodes:
            if e["id"] in ids:
                e["episodeFileId"] += 1000


def serve(w):
    web = Flask("stand-in")

    @web.before_request
    def gate():
        w.methods.add(request.method)
        if w.down:
            return "down", 503
        if request.headers.get("X-Api-Key") != "k":
            return "no", 401

    def get(path, answer):
        web.get(path, endpoint=path)(lambda **_: jsonify(answer()))
    get("/api/v1/issue", lambda: {"results": [i for i in w.issues.values() if i["status"] == 1]})
    get("/api/v1/settings/notifications/webhook", lambda: w.webhook)
    get("/api/v3/series", lambda: [{"id": 7, "tvdbId": 11, "title": "Show", "path": w.show_path, "originalLanguage": {"name": w.original}}])
    get("/api/v3/movie", lambda: [{"id": 8, "tmdbId": 22, "title": "Film", "year": 1999, "path": w.movie_path, "originalLanguage": {"name": w.original}}])
    get("/api/v3/series/7", lambda: {"id": 7, "qualityProfileId": 1})
    get("/api/v3/movie/8", lambda: {"id": 8, "qualityProfileId": 1})
    get("/api/v3/episode", lambda: w.episodes)
    get("/api/v3/episodefile", lambda: w.files)
    get("/api/v3/moviefile", lambda: w.movie_files)
    get("/api/v3/history/series", lambda: w.history)
    get("/api/v3/history/movie", lambda: [])
    get("/api/v3/queue/details", lambda: w.queue)
    get("/api/v3/config/mediamanagement", lambda: {"downloadPropersAndRepacks": "preferAndUpgrade"})
    get("/api/v3/qualityprofile/1", lambda: {"items": [{"quality": Q["720"]}, {"items": [{"quality": Q["1080"]}]}]})

    @web.post("/api/v1/issue/<int:i>/resolved")
    def resolved(i):
        w.resolved.append(i)
        w.issues[i]["status"] = 2
        return jsonify({})

    @web.post("/api/v1/issue/<int:i>/comment")
    def comment(i):
        w.comments.append((i, request.json["message"]))
        return ("no", 500) if w.refuse else jsonify({})

    @web.get("/api/v3/release")
    def find():
        a = request.args
        w.searches.append(dict(a))
        return jsonify(w.releases.get("movie" if "movieId" in a else int(a["episodeId"]) if "episodeId" in a else "season", []))

    @web.post("/api/v3/release")
    def grab():
        if request.json["guid"].endswith("DEAD"):
            return jsonify(message="Getting release from indexer failed"), 409
        w.grabs.append(request.json["guid"])
        return jsonify({})

    server = make_server("127.0.0.1", 0, web, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Issues(Case):
    auto = True

    def setUp(self):
        super().setUp()
        self.w = World()
        server = serve(self.w)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        for kind in ("seerr", "sonarr", "radarr"):
            services.save(dict(type=kind, name=kind.title(), url=self.url, api_key="k"))
        self.assertEqual(config.save({"issues_auto": self.auto}), {})
        self.r = self.engine.repairs

    def poll(self):
        self.r.check_now()
        self.r.step()

    def row(self, ref):
        return db.one("SELECT * FROM issues WHERE ref=?", ref)

    def expect(self, ref, status, text=""):
        row = self.row(ref)
        self.assertEqual(row["status"], status, row["detail"])
        self.assertIn(text, row["detail"] or "")

    def later(self):
        """Pretend the wait between searches is over."""
        for r in db.rows("SELECT id FROM issues"):
            row = self.r.get(r["id"])
            if row["job"]:
                row["job"]["next_try"] = 0
                self.r.store(row)
        self.poll()

    def tearDown(self):
        self.assertLessEqual(self.w.methods, {"GET", "POST"})  # nothing may ever be deleted
        super().tearDown()


class Automatic(Issues):
    def test_episode_replaced_with_a_different_release_then_resolved(self):
        self.w.issue(1, 1, 2)
        self.w.releases[102] = [release("Show.S01E02.1080p-OLD", [102]), release("Show.S01E02.1080p-TRIED", [102]), release("Show.S01E02.720p-LOW", [102], q="720"),
                                release("Show.S01E02.1080p-BLOCKED", [102], ["Release is blocklisted"]), release("Show.S01E02.1080p-DEAD", [102]),
                                release("Show.S01E02.1080p-NEW", [102]), release("Show.S01E02.1080p-SPARE", [102])]
        self.poll()
        self.assertEqual(self.w.grabs, ["Show.S01E02.1080p-NEW"])
        self.expect(1, "searching", "Show.S01E02.1080p-NEW")
        self.assertEqual((self.row(1)["label"], self.row(1)["who"], self.w.resolved), ("Show S01E02", "Sam", []))
        self.w.imported(102)
        self.r.file_arrived()
        self.r.step()
        self.expect(1, "resolved")
        self.assertEqual((self.w.resolved, len(self.w.grabs)), ([1], 1))

    def test_season_prefers_a_pack_ignores_unaired_and_waits_for_every_episode(self):
        self.w.issue(1, 1)
        eps = [101, 102, 103, 104, 105]
        self.w.releases["season"] = [release("Show.S01E01-NEW", [101]), release("Show.S01-PACK", eps, [HAVE, "Season pack does not meet the upgrade criteria"], full=True)]
        self.poll()
        self.assertEqual(self.w.grabs, ["Show.S01-PACK"])
        self.w.imported(101, 102)
        self.poll()
        self.expect(1, "searching", "3 still to replace")
        self.w.imported(103, 104, 105)
        self.poll()
        self.expect(1, "resolved")

    def test_season_without_a_pack_uses_single_episodes(self):
        self.w.issue(1, 1)
        self.w.releases["season"] = [release(f"Show.S01E0{n}-NEW", [100 + n]) for n in range(1, 6)]
        self.poll()
        self.assertEqual(len(self.w.grabs), 5)

    def test_release_touching_unreported_episodes_is_refused(self):
        self.w.issue(1, 1, 2)
        self.w.releases[102] = [release("Show.S01E02E03-NEW", [102, 103]), release("Show.S01-PACK", [101, 102, 103], full=True)]
        self.poll()
        self.assertEqual(self.w.grabs, [])
        self.expect(1, "searching", "would also replace episodes nobody reported")

    def test_whole_show_needs_permission(self):
        self.w.issue(1)
        self.poll()
        self.expect(1, "blocked", "whole show")
        self.assertEqual(self.w.searches, [])
        self.assertEqual(config.save({"issues_whole_show": True}), {})
        self.poll()
        self.assertEqual(self.w.searches, [{"seriesId": "7", "seasonNumber": "1"}])

    def test_episode_named_in_the_description(self):
        self.w.issue(1, text="sound is off in s1e3")
        self.poll()
        self.assertEqual(self.w.searches, [{"episodeId": "103"}])

    def test_movie(self):
        self.w.issue(1, media="movie")
        self.w.releases["movie"] = [release("Film.1080p-OLD"), release("Film.1080p-NEW")]
        self.poll()
        self.assertEqual(self.w.grabs, ["Film.1080p-NEW"])
        self.w.movie_files = []  # gone is not replaced
        self.poll()
        self.expect(1, "searching")
        self.w.movie_files = [{"id": 901}]
        self.poll()
        self.expect(1, "resolved")

    def test_retries_then_gives_up_and_reopening_starts_again(self):
        self.w.issue(1, 1, 2)
        self.poll()
        self.poll()
        self.assertEqual(len(self.w.searches), 1)  # waits between searches
        for _ in range(4):
            self.later()
        self.assertEqual(len(self.w.searches), 3)
        self.expect(1, "gave_up", "Gave up after 3 searches")
        c = self.client(signed_in=False)
        hook = lambda kind, key=config.api_key(): c.post(f"/api/webhook/seerr?apikey={key}", json=dict(notification_type=kind, issue=dict(issue_id="1"))).status_code
        self.assertEqual(hook("ISSUE_REOPENED", "wrong"), 401)
        self.assertEqual(hook("TEST_NOTIFICATION"), 200)
        self.r.step()
        self.expect(1, "gave_up")
        self.assertEqual(hook("ISSUE_REOPENED"), 200)
        self.r.step()
        self.expect(1, "searching")

    def test_resolved_issue_opened_again_without_a_webhook(self):
        self.w.issue(1, 1, 2)
        self.poll()
        self.w.imported(102)
        self.poll()
        self.expect(1, "resolved")
        self.w.issues[1]["status"] = 1
        self.poll()
        self.expect(1, "searching")
        self.assertEqual(len(self.w.searches), 2)

    def test_running_download_is_shown_and_not_duplicated(self):
        self.w.issue(1, 1, 2)
        self.w.queue = [dict(id=1, downloadId="d", episodeId=102, title="Show.S01E02-X", trackedDownloadState="downloading", trackedDownloadStatus="ok", size=100, sizeleft=25, timeleft="00:05:00")]
        self.poll()
        self.assertEqual(self.w.searches, [])
        item = self.client().get("/api/issues").json["items"][0]
        self.assertEqual(item["progress"], {"part": .75, "left": "00:05:00"})
        self.w.queue[0].update(trackedDownloadStatus="warning", statusMessages=[{"messages": ["Not enough space"]}])
        self.poll()
        self.expect(1, "searching", "Not enough space")

    def test_outage_recovers_and_a_restart_continues(self):
        self.w.issue(1, 1, 2)
        self.w.down = True
        self.poll()
        self.assertIn("Seerr answered with error 503", self.client().get("/api/issues").json["errors"][0])
        self.w.down = False
        self.w.releases[102] = [release("Show.S01E02-NEW", [102])]
        self.poll()
        self.r = engine_module.Engine().repairs
        self.w.imported(102)
        self.poll()
        self.expect(1, "resolved")
        self.assertEqual(len(self.w.grabs), 1)

    def test_closed_by_hand_is_dropped(self):
        self.w.issue(1, 1, 2)
        self.poll()
        self.w.issues[1]["status"] = 2
        self.poll()
        self.expect(1, "closed")
        self.assertEqual(self.w.resolved, [])

    def test_types_missing_titles_and_leaving_it_open(self):
        self.w.issue(1, 1, 2, type=4)
        self.w.issue(2, 9, 1)
        self.w.issue(3, 1, 3)
        config.save({"issues_close": False})
        self.poll()
        self.expect(1, "new")
        self.expect(2, "blocked", "S09E01 doesn't exist")
        self.w.imported(103)
        self.poll()
        self.poll()
        self.expect(3, "imported", "Close it in Seerr")
        self.assertEqual(self.w.resolved, [])

    def test_notifications_only_for_news(self):
        connections.save(dict(type="webhook", name="x", events=["issue"], config={"url": "http://x/"}))
        sent = []
        with mock.patch.object(connections, "deliver", side_effect=lambda *a: sent.append(a[3])):
            self.w.issue(1)
            self.poll()
            self.poll()
        self.assertEqual(len(sent), 1, sent)

    def test_webhook_notes(self):
        def note():
            self.r.notes_due = 0
            self.r.step()
            return [(h["level"], h["message"]) for h in engine_module.health() if "Seerr" in h["message"]]
        self.assertEqual(note(), [])
        self.w.webhook["types"] = 256
        self.assertIn("Issue Reopened", note()[0][1])
        self.w.webhook["options"]["webhookUrl"] = "http://nas:5000/overseerr-issue"
        self.assertEqual((note()[0][0], "overseerr-redownload" in note()[0][1]), ("warning", True))


class AudioOrder(Issues):
    def setUp(self):
        super().setUp()
        self.path = make(self.file("movies", "Film (1999) {tmdb-22}", "f.mkv"), ["jpn", "eng"])
        self.w.movie_files = [{"id": 900, "path": self.path, "quality": quality(), "sceneName": "Film-OLD"}]
        self.scan()
        self.engine.sync_services()

    def test_wrong_order_is_fixed_instead_of_downloaded(self):
        config.save({"dry_run": False})
        self.w.issue(1, media="movie", type=2)
        self.poll()
        self.expect(1, "fixing")
        self.drain()
        self.r.step()
        self.expect(1, "resolved")
        self.assertEqual((langs(self.path), self.w.searches, self.w.resolved), ("eng/jpn", [], [1]))

    def test_dry_run_leaves_files_alone_until_someone_says_so(self):
        self.w.issue(1, media="movie", type=2)
        self.poll()
        self.poll()
        self.expect(1, "blocked", "wrong order")
        self.assertEqual((db.value("SELECT COUNT(*) FROM jobs"), self.w.searches), (0, []))
        c = self.client()
        iid = self.row(1)["id"]
        self.assertTrue(c.get(f"/api/issues/{iid}").json["reorder"])
        self.assertEqual(c.post(f"/api/issues/{iid}/start", json=dict(how="order")).status_code, 200)
        self.r.step()
        self.drain()
        self.r.step()
        self.expect(1, "resolved")
        self.assertEqual(langs(self.path), "eng/jpn")

    def test_asking_for_the_order_when_there_is_nothing_to_fix(self):
        self.w.movie_files[0]["path"] = "/elsewhere/f.mkv"
        config.save({"issues_auto": False})
        self.w.issue(1, media="movie", type=2)
        self.poll()
        self.assertEqual(self.client().post(f"/api/issues/{self.row(1)['id']}/start", json=dict(how="order")).status_code, 200)
        self.r.step()
        self.expect(1, "blocked", "path map of Radarr")
        self.assertEqual(db.value("SELECT COUNT(*) FROM jobs"), 0)

    def test_cancelled_fix_goes_back_to_the_person(self):
        config.save({"dry_run": False})
        self.w.issue(1, media="movie", type=2)
        self.poll()
        self.engine.cancel(db.value("SELECT id FROM jobs"))
        self.r.step()
        self.expect(1, "gave_up", "cancelled")


class ByHand(Issues):
    auto = False

    def test_nothing_happens_until_someone_decides(self):
        self.w.issue(1)
        self.w.releases["season"] = [release("Show.S01-PACK", [101, 102, 103, 104, 105], full=True)]
        self.poll()
        self.expect(1, "new")
        self.assertEqual(self.w.searches, [])
        c = self.client()
        iid = self.row(1)["id"]
        start = lambda **kw: c.post(f"/api/issues/{iid}/start", json=kw).status_code
        self.assertEqual((start(how="delete"), start(how="search")), (400, 200))
        self.r.step()
        self.expect(1, "blocked", "whole show")
        self.assertEqual(start(how="search", whole_show=True), 200)
        self.r.step()
        self.expect(1, "searching")
        self.assertEqual((self.w.grabs, start(how="search")), (["Show.S01-PACK"], 409))
        self.assertEqual(c.post(f"/api/issues/{iid}/stop").status_code, 200)
        self.r.step()
        self.expect(1, "gave_up", "Stopped by you")
        self.assertEqual(c.post(f"/api/issues/{iid}/resolve").status_code, 200)
        self.r.step()
        self.expect(1, "resolved")
        self.assertEqual(self.w.resolved, [1])
        self.assertEqual(c.get("/api/issues").json["counts"], dict(open=0, working=0, attention=0, approval=0, done=1))
        self.assertEqual(c.get("/api/issues?filter=done").json["total"], 1)

    def test_only_for_signed_in_people_and_gone_with_the_service(self):
        self.w.issue(1, 1, 2)
        self.poll()
        c = self.client(signed_in=False)
        for method, path in (("get", ""), ("get", "/1"), ("post", "/check"), ("post", "/1/start"), ("post", "/1/stop"), ("post", "/1/resolve"), ("post", "/decide"), ("post", "/preview")):
            self.assertEqual(getattr(c, method)("/api/issues" + path).status_code, 401, path)
        services.delete(db.value("SELECT id FROM services WHERE type='seerr'"))
        self.assertEqual((db.value("SELECT COUNT(*) FROM issues"), db.value("SELECT COUNT(*) FROM issue_log")), (0, 0))
        self.assertFalse(self.client().get("/api/issues").json["connected"])

    def test_settings(self):
        for key, bad in (("issue_types", ["nope"]), ("issues_poll_minutes", 0), ("issues_max_searches", 21)):
            self.assertIn(key, config.save({key: bad}))
        with mock.patch.dict(os.environ, ALLOWED_ISSUE_TYPES="VIDEO,AUDIO", POLL_MINUTES="5"):  # names overseerr-redownload used
            self.assertEqual((config.get("issue_types"), config.get("issues_poll_minutes")), (["video", "audio"], 5))


def rule(action, *conditions, **more):
    return dict(dict(on=True), name=more.pop("name", action), action=action, conditions=[dict(zip(("field", "op", "value"), c)) for c in conditions], **more)


class Approvals(Issues):
    auto = False

    def setUp(self):
        super().setUp()
        self.paths = [make(self.file("tv", "Showtime", "Season 01", f"Showtime S01E0{n}.mkv"), ["eng"]) for n in range(1, 6)]
        self.film = make(self.file("movies", "Film (1999)", "Film.mkv"), ["eng"])
        self.scan()
        db.run("UPDATE titles SET tvdb=11 WHERE kind='show'")
        db.run("UPDATE titles SET tmdb=22 WHERE kind='movie'")
        self.w.releases.update({102: [release("Show.S01E02-NEW", [102])], "movie": [release("Film-NEW")], "season": [release("Show.S01-PACK", [101, 102, 103, 104, 105], full=True)]})
        self.c = self.client()

    def set(self, *rules, **more):
        self.assertEqual(config.save({"issue_rules": list(rules), **more}), {})

    def decide(self, what, *refs, **more):
        r = self.c.post("/api/issues/decide", json=dict(ids=[self.row(i)["id"] for i in refs], what=what, **more))
        self.assertEqual(r.status_code, 200, r.json)
        self.r.step()
        return r.json["count"]

    def test_waits_until_approved(self):
        self.set(issues_approval=True, issues_auto=True)
        self.w.issue(1, 1, 2)
        self.w.issue(2, media="movie", type=4)
        with mock.patch.object(connections, "notify") as told:
            self.poll()
            self.poll()
        self.assertEqual([c.args for c in told.call_args_list], [("approval", "2 reported issues need your approval")])
        self.expect(1, "approval", "Waiting for your approval")
        self.assertEqual((self.w.searches, self.c.get("/api/issues").json["counts"]["approval"], self.c.get("/api/issues?filter=approval").json["total"]), ([], 2, 2))
        self.set(issues_approval=False)  # what was held back stays held back
        self.poll()
        self.expect(1, "approval")
        self.assertEqual(self.decide("approve", 1), 1)
        self.expect(1, "searching")
        self.expect(2, "approval")
        self.assertEqual(self.w.grabs, ["Show.S01E02-NEW"])
        self.assertEqual(self.decide("approve", 1), 0)  # being worked on already

    def test_rejected_with_a_reason(self):
        self.set(issues_approval=True)
        self.w.issue(1, 1, 2)
        self.w.issue(2, 1, 3)
        self.poll()
        self.assertEqual(self.decide("reject", 1, reason=" Plays fine here "), 1)
        self.expect(1, "rejected", "Plays fine here")
        self.decide("reject", 2)
        self.expect(2, "rejected", "Rejected by you")
        self.assertEqual((self.w.comments, self.w.resolved, self.w.searches), ([(1, "Plays fine here")], [1, 2], []))
        self.poll()
        self.expect(1, "rejected")
        self.assertEqual(self.c.get("/api/issues").json["counts"], dict(open=0, working=0, attention=0, approval=0, done=2))
        self.w.issues[1]["status"] = 1  # the reporter disagrees
        self.poll()
        self.expect(1, "approval")

    def test_failed_reject_stays_open_and_never_repeats_the_comment(self):
        self.set(issues_approval=True)
        self.w.issue(1, 1, 2)
        self.poll()
        self.w.refuse = True
        self.decide("reject", 1, reason="No")
        self.expect(1, "approval", "Could not reject it")
        self.w.refuse = False
        with mock.patch.dict(self.w.issues, clear=True):  # the comment works, closing it doesn't
            self.decide("reject", 1, reason="No")
        self.expect(1, "approval", "Could not reject it")
        self.decide("reject", 1, reason="No")
        self.expect(1, "rejected")
        self.assertEqual(self.w.comments, [(1, "No"), (1, "No")])  # the first was refused

    def test_approval_survives_an_outage(self):
        self.set(issues_approval=True)
        self.w.issue(1, 1, 2)
        self.poll()
        self.w.down = True
        self.decide("approve", 1)
        self.expect(1, "new", "will try again")
        self.w.down = False
        self.poll()
        self.expect(1, "searching")

    def test_whole_show_only_when_said_for_that_one(self):
        self.set(issues_approval=True)
        self.w.issue(1)
        self.w.issue(2, 1, 2)
        self.poll()
        self.decide("approve", 1, 2, whole_show=True)
        self.expect(1, "blocked", "whole show")
        self.decide("approve", 1, whole_show=True)
        self.expect(1, "searching")

    def test_first_fitting_rule_decides(self):
        show = [("scope", "is", ["season", "show"])]
        self.set(rule("ask", *show), rule("repair", ("kind", "is", ["show"])), rule("reject", ("text", "has", "TEST"), reason="Just a test"), rule("repair", on=False))
        self.w.issue(1, 1, 2)
        self.w.issue(2, 1)
        self.w.issue(3, media="movie", text="a test, please ignore")
        self.w.issue(4, media="movie")
        self.poll()
        for ref, status in ((1, "searching"), (2, "approval"), (3, "rejected"), (4, "new")):
            self.expect(ref, status)
        self.expect(2, "approval", 'because of the rule "ask"')
        self.assertEqual(self.w.comments, [(3, "Just a test")])

    def test_every_condition(self):
        self.w.issue(1, 1, 2, text="Bild ruckelt")
        self.w.issue(2, 1)
        self.w.issue(3, media="movie")
        self.poll()
        db.run("UPDATE media SET size=3000000000")
        self.assertEqual(config.save({"media_dirs": [self.file("tv"), self.file("movies")]}), {})
        tv, movies = self.file("tv"), self.file("movies")
        fits = lambda ref, *c: approvals.decide(self.row(ref), [rule("ask", *c)], False, False, [])[0] == "ask"
        for ref, c in ((1, ("folder", "is", [tv])), (3, ("folder", "is", [movies])), (3, ("folder", "not", [tv])), (1, ("text", "has", "RUCKELT")), (1, ("text", "lacks", "ton")), (1, ("who", "has", "sam")),
                       (2, ("files", "over", 4)), (1, ("files", "under", 2)), (2, ("size", "over", 14)), (1, ("size", "under", 4)), (1, ("title", "has", "sho")), (1, ("type", "is", ["video"])), (2, ("scope", "is", ["season"]))):
            self.assertTrue(fits(ref, c), (ref, c))
        for ref, c in ((1, ("folder", "not", [tv])), (3, ("folder", "is", [tv])), (2, ("files", "over", 5)), (1, ("size", "over", 4)), (1, ("type", "not", ["video"])), (1, ("title", "lacks", "SHOW")), (3, ("scope", "not", ["movie"]))):
            self.assertFalse(fits(ref, c), (ref, c))
        self.assertFalse(fits(1, ("folder", "is", [tv]), ("who", "has", "alex")))
        self.assertTrue(fits(1))
        db.run("UPDATE issues SET title_id=NULL")  # not in the library: nothing is known, so nothing fits
        for c in (("folder", "is", [tv]), ("folder", "not", [tv]), ("size", "under", 4), ("files", "under", 9), ("title", "lacks", "x")):
            self.assertFalse(fits(1, c), c)

    def test_daily_limit(self):
        self.set(issues_auto=True, issues_auto_limit=1)
        self.w.issue(1, 1, 2)
        self.w.issue(2, media="movie")
        self.poll()
        self.expect(1, "searching")
        self.expect(2, "approval", "limit of 1 automatic repair a day")
        self.decide("approve", 2)
        self.expect(2, "searching")

    def test_preview_changes_nothing(self):
        self.w.issue(1, 1, 2)
        self.w.issue(2, media="movie")
        self.poll()
        r = self.c.post("/api/issues/preview", json=dict(issue_rules=[rule("reject", ("kind", "is", ["movie"]), name="No films")], issues_auto=True))
        self.assertEqual({i["label"]: (i["action"], i["rule"]) for i in r.json["items"]}, {"Showtime S01E02": ("repair", None), "Film": ("reject", "No films")})
        self.expect(2, "new")
        self.assertEqual((config.get("issue_rules"), self.w.resolved), ([], []))
        self.assertEqual(self.c.post("/api/issues/preview", json=dict(issue_rules="x")).status_code, 400)

    def test_bad_rules_and_requests(self):
        for bad in ("x", [5], [rule("delete")], [rule("ask", ("path", "is", ["/"]))], [rule("ask", ("folder", "is", ["/etc"]))], [rule("ask", ("folder", "has", "tv"))], [rule("ask", ("scope", "is", []))], [rule("ask", ("scope", "is", [["movie"]]))],
                    [rule("ask", ("text", "has", " "))], [rule("ask", ("text", "has", "x" * 201))], [rule("ask", ("size", "over", True))], [rule("ask", ("size", "over", float("nan")))], [rule("ask", ([], "is", 1))],
                    [rule("ask", name="x" * 61)], [rule("reject", reason="x" * 1001)], [rule("ask")] * 101, [dict(rule("ask"), conditions="x")]):
            self.assertIn("issue_rules", config.save({"issue_rules": bad}), str(bad)[:80])
        self.set(rule("ask", ("size", "over", 1.5), junk=1, reason="not for this"))
        self.assertEqual(config.get("issue_rules"), [dict(name="ask", on=True, action="ask", conditions=[dict(field="size", op="over", value=1.5)], reason="")])
        for bad in ({}, dict(ids=[]), dict(ids=["1"], what="approve"), dict(ids=[1], what="delete"), dict(ids=[1], what="reject", reason=5), dict(ids=[1], what="reject", reason="x" * 1001)):
            self.assertEqual(self.c.post("/api/issues/decide", json=bad).status_code, 400, bad)
        self.assertEqual(self.c.post("/api/issues/decide", json=dict(ids=[999], what="approve")).json["count"], 0)
        with mock.patch.dict(os.environ, ISSUE_RULES="{broken"), self.assertLogs("mendarr", "WARNING"):
            db.run("DELETE FROM settings WHERE k='issue_rules'")
            self.assertEqual(config.get("issue_rules"), [])
