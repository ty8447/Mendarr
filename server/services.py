"""Other apps this one works with: Jellyfin, Emby, Sonarr, Radarr and Seerr. (Plex is part of the settings.)

What they tell us is only ever matched to titles that are already in the library, so nothing outside the root folders
can come in this way. Keys are never shown again, and only sent to the address they were saved for."""
import json, re, time
from urllib.parse import quote

from . import config, connections, db
from .media import LANGUAGES

# type: label, group, where to find the key, what it does for the user
TYPES = {
    "jellyfin": dict(label="Jellyfin", group="media", port=8096, hint="In Jellyfin: Dashboard > API Keys.", does=["Posters", "Library Refresh"]),
    "emby": dict(label="Emby", group="media", port=8096, hint="In Emby: Settings > API Keys.", does=["Posters", "Library Refresh"]),
    "sonarr": dict(label="Sonarr", group="arr", port=8989, hint="In Sonarr: Settings > General.", does=["Original Language", "Rescan After Fix"]),
    "radarr": dict(label="Radarr", group="arr", port=7878, hint="In Radarr: Settings > General.", does=["Original Language", "Rescan After Fix"]),
    "seerr": dict(label="Seerr", group="requests", port=5055, hint="Also works with Jellyseerr and Overseerr. The key is in Settings > General.",
                  does=["Reported Issues", "Requested Titles First"]),
}
NAMES = {name.lower(): code for code, (name, _) in LANGUAGES.items()} | {"flemish": "dut", "portuguese (brazil)": "por", "spanish (latino)": "spa"}
PAGE = 500


def all():
    return db.rows("SELECT * FROM services ORDER BY name COLLATE NOCASE, id")


def get(sid):
    return db.one("SELECT * FROM services WHERE id=?", sid)


def public(s):
    return dict(id=s["id"], type=s["type"], name=s["name"], url=s["url"], path_map=json.loads(s["path_map"]))


def validate(data, old=None):
    """-> dict with the cleaned values, or ValueError."""
    kind = old["type"] if old else data.get("type")
    if not isinstance(kind, str) or kind not in TYPES:
        raise ValueError("Choose a service.")
    name, key = data.get("name"), data.get("api_key") or ""
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("Enter a name of up to 60 characters.")
    url = config.validate("plex_url", data.get("url"))
    if not url:
        raise ValueError("Enter the address.")
    if not isinstance(key, str) or not re.fullmatch(r"[\x21-\x7e]{0,500}", key.strip()):
        raise ValueError("That doesn't look like an API key.")
    key = key.strip()
    if not key:
        if old and old["url"] != url:
            raise ValueError("Enter the API key again. A saved key is only ever sent to the address it was saved for.")
        key = old["api_key"] if old else ""
    if not key:
        raise ValueError("Enter the API key.")
    return dict(type=kind, name=name.strip(), url=url, api_key=key, path_map=json.dumps(config.validate("plex_path_map", data.get("path_map", []))))


def save(data, sid=None):
    s = validate(data, get(sid) if sid else None)
    if sid:
        db.run("UPDATE services SET name=?, url=?, api_key=?, path_map=? WHERE id=?", s["name"], s["url"], s["api_key"], s["path_map"], sid)
        return sid
    return db.run("INSERT INTO services(type, name, url, api_key, path_map, added) VALUES(?,?,?,?,?,?)",
                  s["type"], s["name"], s["url"], s["api_key"], s["path_map"], time.time()).lastrowid


def delete(sid):
    with db.transaction():
        db.run("DELETE FROM services WHERE id=?", sid)
        db.run("DELETE FROM issues WHERE service=?", sid)
        db.run("UPDATE titles SET art=NULL WHERE art LIKE ?", f"s{int(sid)}:%")
        if not db.value("SELECT 1 FROM services WHERE type='seerr'"):
            db.run("UPDATE titles SET requested_by=NULL")


# ---- talking to them ----

def call(s, path, data=None, raw=False, timeout=60, method=None):
    if s["type"] == "jellyfin":
        headers = {"Authorization": f'MediaBrowser Client="Mendarr", Token="{quote(s["api_key"])}"'}
    else:
        headers = {"X-Emby-Token" if s["type"] == "emby" else "X-Api-Key": s["api_key"]}
    headers["Accept"] = "*/*" if raw else "application/json"
    if data is not None:
        data, headers["Content-Type"] = json.dumps(data).encode(), "application/json"
    answer = connections.http(s["url"] + path, data, headers, timeout, method)
    if raw:
        return answer
    if not answer.strip():
        return {}
    try:
        return json.loads(answer)
    except ValueError:
        raise ValueError(f"something answered, but it doesn't look like {TYPES[s['type']]['label']}") from None


def test(s):
    """Check address and key. Returns a message or raises."""
    label = TYPES[s["type"]]["label"]
    path = {"media": "/System/Info", "arr": "/api/v3/system/status", "requests": "/api/v1/auth/me"}[TYPES[s["type"]]["group"]]
    r = call(s, path, timeout=10)
    found = r if isinstance(r, dict) else {}
    if s["type"] in ("sonarr", "radarr"):
        if found.get("appName") != label:
            raise ValueError(f"that is {found['appName']}, not {label}" if isinstance(found.get("appName"), str) else f"something answered, but it doesn't look like {label}")
        return f"Connected to {label} {found.get('version', '')}.".replace(" .", ".")
    if s["type"] == "seerr":
        if "id" not in found:
            raise ValueError(f"something answered, but it doesn't look like {label}")
        return "Connected to Seerr."
    product = str(found.get("ProductName") or ("Jellyfin Server" if s["type"] == "jellyfin" else "Emby Server"))
    if not found.get("Version") or ("jellyfin" in product.lower()) != (s["type"] == "jellyfin"):
        raise ValueError(f"something answered, but it doesn't look like {label}")
    return f"Connected to {str(found.get('ServerName') or label)[:60]} ({label} {str(found['Version'])[:20]})."


def _number(v):
    try:
        return int(v) or None
    except (TypeError, ValueError):
        return None


def _here(s):
    """Their path -> the path in this container."""
    mapping = [":".join(reversed(p.split(":", 1))) for p in json.loads(s["path_map"])]
    return lambda path: config.remap(path, mapping).rstrip("/")


def load(s):
    """-> list of facts about titles: {path or key, ...}. Broken entries are skipped."""
    here, out = _here(s), []
    if s["type"] in ("sonarr", "radarr"):
        for r in call(s, "/api/v3/" + ("series" if s["type"] == "sonarr" else "movie"), timeout=120):
            if isinstance(r.get("path"), str):
                original = NAMES.get(str((r.get("originalLanguage") or {}).get("name")).lower())
                out.append(dict(path=here(r["path"]), ref=_number(r.get("id")), slug=str(r.get("titleSlug") or ""), tmdb=_number(r.get("tmdbId")), tvdb=_number(r.get("tvdbId")), original=original))
    elif s["type"] in ("jellyfin", "emby"):
        start = 0
        while True:
            page = call(s, f"/Items?Recursive=true&IncludeItemTypes=Movie,Series&Fields=Path,ProviderIds&EnableUserData=false&StartIndex={start}&Limit={PAGE}", timeout=120)
            items = page.get("Items") or []
            for i in items:
                path, item, tag = i.get("Path"), str(i.get("Id")), str((i.get("ImageTags") or {}).get("Primary") or "")
                if not isinstance(path, str):
                    continue
                ids = {k.lower(): v for k, v in (i.get("ProviderIds") or {}).items()}
                art = f"s{s['id']}:{item}:{tag}" if re.fullmatch(r"[\w-]{1,64}", item) and re.fullmatch(r"[\w-]{1,128}", tag) else None
                fact = dict(path=here(path), tmdb=_number(ids.get("tmdb")), tvdb=_number(ids.get("tvdb")), art=art)
                out.append(fact)
                if i.get("Type") == "Movie":  # titles are folders, movies there are files
                    out.append({**fact, "path": fact["path"].rpartition("/")[0]})
            start += PAGE
            if len(items) < PAGE:
                break
    else:
        start = 0
        while start < 20000:
            page = call(s, f"/api/v1/request?take=100&skip={start}&filter=all&sort=added").get("results") or []
            for r in page:
                m = r.get("media") or {}
                if r.get("status") != 3:  # declined
                    out.append(dict(kind="movie" if (r.get("type") or m.get("mediaType")) == "movie" else "show", tmdb=_number(m.get("tmdbId")),
                                    tvdb=_number(m.get("tvdbId")), who=str((r.get("requestedBy") or {}).get("displayName") or "someone")[:80]))
            start += 100
            if len(page) < 100:
                break
    return out


def links(title, data):
    """-> [(name, address)] of pages about a title elsewhere."""
    out = []
    for s in all():
        if TYPES[s["type"]]["group"] == "arr":
            slug = next((f["slug"] for f in data.get(s["id"], []) if f["path"] == title["path"] and re.fullmatch(r"[\w-]+", f["slug"])), None)
            if slug:
                out.append((s["name"], f"{s['url']}/{'series' if s['type'] == 'sonarr' else 'movie'}/{slug}"))
    if title["tmdb"]:
        out.append(("TMDb", f"https://www.themoviedb.org/{'tv' if title['kind'] == 'show' else 'movie'}/{title['tmdb']}"))
    if title["tvdb"] and title["kind"] == "show":
        out.append(("TheTVDB", f"https://thetvdb.com/dereferrer/series/{title['tvdb']}"))
    return out


def poster(art):
    """The image behind a poster reference made by load()."""
    sid, item, tag = re.fullmatch(r"s(\d+):([\w-]+):([\w-]+)", art).groups()
    s = get(int(sid))
    return call(s, f"/Items/{item}/Images/Primary?maxWidth=320&maxHeight=480&quality=90&format=Jpg&tag={tag}", raw=True, timeout=10) if s else None


def announce(s, paths, facts):
    """Tell a service that these files changed. Returns how many things it was asked to look at."""
    if s["type"] in ("jellyfin", "emby"):
        updates = [{"Path": config.remap(p, json.loads(s["path_map"])), "UpdateType": "Modified"} for p in sorted(paths)]
        call(s, "/Library/Media/Updated", {"Updates": updates})
        return len(updates)
    if s["type"] not in ("sonarr", "radarr"):
        return 0
    refs = sorted({f["ref"] for p in paths for f in facts if f["ref"] and p.startswith(f["path"] + "/")})
    for ref in refs:
        call(s, "/api/v3/command", {"name": "RescanSeries", "seriesId": ref} if s["type"] == "sonarr" else {"name": "RescanMovie", "movieId": ref})
    return len(refs)


# ---- replacing a broken file ----

def find_file(path):
    """-> (service, its id for the title, its id for the file) from whichever Sonarr or Radarr manages this exact file."""
    tried = []
    for s in all():
        if TYPES[s["type"]]["group"] != "arr":
            continue
        tried.append(s["name"])
        here, owner = _here(s), ("episodefile?seriesId=" if s["type"] == "sonarr" else "moviefile?movieId=")
        for title in load(s):
            if title["ref"] and path.startswith(title["path"] + "/"):
                for f in call(s, f"/api/v3/{owner}{title['ref']}"):
                    if isinstance(f.get("path"), str) and here(f["path"]) == path and _number(f.get("id")):
                        return s, title["ref"], int(f["id"])
    if not tried:
        raise ValueError("Connect Sonarr or Radarr first, in Settings > Connect.")
    raise ValueError(f"{' and '.join(tried)} {'do' if len(tried) > 1 else 'does'}n't manage this file, so it has to be replaced by hand.")


def redownload(path):
    """Have Sonarr or Radarr remove a broken file, block the release it came from and search for another one."""
    s, ref, file_id = find_file(path)
    tv = s["type"] == "sonarr"
    parts = {int(e["id"]) for e in call(s, f"/api/v3/episode?episodeFileId={file_id}")} if tv else {ref}
    if not parts:
        raise ValueError(f"{s['name']} doesn't know which episode this file is.")
    part = "episodeId" if tv else "movieId"
    history = call(s, f"/api/v3/history/series?seriesId={ref}" if tv else f"/api/v3/history/movie?movieId={ref}")
    imported = next((h for h in history if h.get("eventType") == "downloadFolderImported" and h.get("downloadId")
                     and str({k.lower(): v for k, v in (h.get("data") or {}).items()}.get("fileid")) == str(file_id)), None)
    grabs = [h for h in history if imported and h.get("eventType") == "grabbed" and h.get("downloadId") == imported["downloadId"]]
    call(s, f"/api/v3/{'episodefile' if tv else 'moviefile'}/{file_id}", method="DELETE")  # first, or a new copy wouldn't count as an upgrade
    searching = False
    if grabs and {h.get(part) for h in grabs} == parts:  # not for season packs: that would fail every other episode as well
        try:
            call(s, f"/api/v3/history/failed/{int(grabs[0]['id'])}", {})
            options = call(s, "/api/v3/config/downloadclient")
            searching = bool(options.get("autoRedownloadFailed") and options.get("autoRedownloadFailedFromInteractiveSearch"))
        except Exception:  # the file is already gone, so the search below matters more than the blocklist
            pass
    if not searching:
        try:
            call(s, "/api/v3/command", {"name": "EpisodeSearch", "episodeIds": sorted(parts)} if tv else {"name": "MoviesSearch", "movieIds": [ref]})
        except Exception:
            raise ValueError(f"{s['name']} removed the broken file, but the search didn't start. Start it there by hand.") from None
    return s["name"]
