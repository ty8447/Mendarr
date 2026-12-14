"""Audio tracks that don't say which language they are: find them and suggest the language, with the reason.

A suggestion is "likely" when there is direct evidence, or a "guess" when someone should listen first. Nothing is ever
written without a person choosing it."""
import json, os, re
from collections import Counter, defaultdict

from . import config, db, hearing, media

NAMES = {name: code for code, (name, _) in media.LANGUAGES.items()}
IN_TITLE = re.compile(r"\b(" + "|".join(NAMES) + r")\b", re.I)
IN_FILE = re.compile(r"(?<![A-Za-z])(" + "|".join(n.upper() for n in NAMES) + r")(?![A-Za-z])")  # release names shout it
MUSIC = re.compile(r"\b(?:isolated (?:score|music)|(?:score|music) only|music (?:and|&) effects|m&e|instrumental|karaoke)\b", re.I)
AFTER = re.compile(r"\bs\d{1,3}[ ._-]*e\d{1,4}|\b\d{1,2}x\d{2,3}\b|[(\[. ](?:19|20)\d{2}(?=[)\]. ]|$)", re.I)
ACTIVE = "EXISTS (SELECT 1 FROM jobs j WHERE j.media_id=m.id AND j.state IN ('queued', 'running'))"
_cache = (None, [])


def first_languages(rows):
    """How often each language is the first audio track."""
    found = Counter()
    for r in rows:
        audio = media.audio_of(json.loads(r["tracks"]))
        if audio and audio[0]["lang"] in media.LANGUAGES:
            found[audio[0]["lang"]] += 1
    return found


def agree(counter, least, share):
    """The language nearly all of them have, or None."""
    if not counter:
        return None
    lang, n = counter.most_common(1)[0]
    return lang if n >= least and n >= share * sum(counter.values()) else None


def suggest(track, alone, path, original, siblings, folder):
    """-> (language, "likely" or "guess", why) for one track, or (None, None, None)."""
    name = lambda code: media.LANGUAGES[code][0]
    if named := {NAMES[x.title()] for x in IN_TITLE.findall(track["title"])}:
        if len(named) == 1:
            return named.pop(), "likely", f'The track is named "{track["title"][:60]}"'
    if MUSIC.search(track["title"]) and not track["commentary"]:
        return media.NO_LANGUAGE, "likely", f'The track is named "{track["title"][:60]}"'
    if not alone:
        return None, None, None  # which of several tracks is which can only be heard
    stem = os.path.splitext(os.path.basename(path))[0]
    tail = stem[m.end():] if (m := AFTER.search(stem)) else ""
    said = {NAMES[x.title()] for x in IN_FILE.findall(tail)}
    if len(said) == 1:
        return said.pop(), "likely", "The file name says so"
    if lang := agree(siblings, 3, .9):
        n = siblings[lang]
        if original and original != lang:
            return lang, "guess", f"{n} other files here are {name(lang)}, but it was made in {name(original)}"
        return lang, "likely", f"{n} other files of this title are {name(lang)}"
    if original:
        if original in config.get("preferred_languages"):
            return original, "likely", f"It was made in {name(original)}"
        return original, "guess", f"It was made in {name(original)}, but this could be a dub"
    if lang := agree(folder, 20, .95):
        return lang, "guess", f"Nearly everything in this folder is {name(lang)}"
    return None, None, None


def groups():
    """Files with unlabeled audio, together when they belong to one title and have the same suggestion."""
    global _cache
    state = (db._path, json.dumps([db.value(f"SELECT COUNT(*) || ' ' || COALESCE(SUM(m.id), 0) FROM media m WHERE m.unlabeled>0 AND NOT {ACTIVE}"),
             db.value("SELECT GROUP_CONCAT(id || COALESCE(original, '')) FROM titles"), db.value("SELECT COUNT(*) || ' ' || COALESCE(MAX(checked), 0) || ' ' || COALESCE(SUM(unlabeled), 0) FROM media"), db.value("SELECT COUNT(*) || ' ' || COALESCE(MAX(time), 0) FROM heard"), config.get("preferred_languages"), config.roots()]))
    if _cache[0] == state:
        return _cache[1]
    siblings = defaultdict(list)
    for r in db.rows("SELECT title_id, tracks FROM media WHERE unlabeled=0 AND tracks IS NOT NULL AND title_id IN (SELECT title_id FROM media WHERE unlabeled>0)"):
        siblings[r["title_id"]].append(r)
    siblings = {k: first_languages(v) for k, v in siblings.items()}
    folders, out, roots = {}, {}, config.roots()

    def folder_of(path):
        root = next((r for r in roots if config.inside(path, [r])), None)
        if root not in folders:
            folders[root] = first_languages(db.rows("SELECT tracks FROM media WHERE unlabeled=0 AND tracks IS NOT NULL AND substr(path, 1, ?)=?", len(root) + 1, root + "/")) if root else Counter()
        return folders[root]

    for m in db.rows(f"SELECT m.id, m.path, m.tracks, m.title_id, t.name, t.year, t.kind, t.art, t.original FROM media m JOIN titles t ON t.id=m.title_id "
                     f"WHERE m.unlabeled>0 AND m.status!='error' AND NOT {ACTIVE} ORDER BY t.name COLLATE NOCASE, t.id, m.season, m.episode, m.path"):
        audio = media.audio_of(json.loads(m["tracks"]))
        unknown = [t for t in audio if t["lang"] == "und"]
        original = m["original"] if m["original"] in media.LANGUAGES else None
        known = siblings.get(m["title_id"], Counter())
        needs_folder = len(audio) == 1 and not original and not known
        found = [suggest(t, len(audio) == 1, m["path"], original, known, folder_of(m["path"]) if needs_folder else Counter()) for t in unknown]
        level = "none" if not all(f[0] for f in found) else "guess" if any(f[1] == "guess" for f in found) else "likely"
        places = tuple(audio.index(t) for t in unknown)
        key = (m["title_id"], places, tuple(f[0] for f in found), level)
        g = out.setdefault(key, dict(id="-".join(map(str, (m["title_id"], *places, *(f[0] or "x" for f in found), level))), title_id=m["title_id"], title=m["name"], year=m["year"], kind=m["kind"], art=m["art"],
                                     level=level, suggest=[f[0] or "" for f in found], why=next((f[2] for f in found if f[2]), None), ids=[], sample=m["id"],
                                     tracks=[dict(nth=audio.index(t), codec=t["codec"], channels=t["channels"], title=t["title"]) for t in unknown]))
        g["ids"].append(m["id"])
    result = list(out.values())
    heard = defaultdict(dict)
    for r in db.rows("SELECT media_id, nth, result FROM heard"):
        heard[r["media_id"]][r["nth"]] = json.loads(r["result"])
    for g in result:
        add_heard(g, [heard[i] for i in g["ids"] if i in heard])
    _cache = (state, result)
    return result


def add_heard(g, files):
    """What listening found goes before what was worked out from names. It is only "likely" when it was clear in every file
    that was listened to, and nothing that is written down says otherwise."""
    g["listened"], g["heard"] = len(files), [None] * len(g["tracks"])
    for i, t in enumerate(g["tracks"]):
        g["heard"][i] = hearing.combine([f[t["nth"]] for f in files if t["nth"] in f])
    if not files:
        return
    before, said = list(g["suggest"]), g["level"]
    quiet = [not h and any(t["nth"] in f for f in files) for h, t in zip(g["heard"], g["tracks"])]
    for i, h in enumerate(g["heard"]):
        if h:
            g["suggest"][i] = h["options"][0]["lang"]
        elif quiet[i] and not before[i]:
            g["suggest"][i] = media.NO_LANGUAGE  # nobody talks in any part, so most likely music; someone should check
    clear = all(h["sure"] if h else q and b == media.NO_LANGUAGE for h, q, b in zip(g["heard"], quiet, before))
    against = said == "likely" and g["suggest"] != before
    if clear and not against:
        g["level"] = "likely"
    elif (any(g["heard"]) or any(quiet)) and not (said == "likely" and not against):
        g["level"] = "guess" if all(g["suggest"]) else "none"


def undecided(g):
    return g["level"] != "likely" and not g["listened"]


def to_hear(g):
    """The files to listen to for a group: up to three, spread over it."""
    ids = g["ids"]
    return sorted({ids[0], ids[len(ids) // 2], ids[-1]}, key=ids.index)


def counts(found):
    n = Counter()
    for g in found:
        n[g["level"]] += len(g["ids"])
    return dict(all=sum(n.values()), likely=n["likely"], guess=n["guess"], none=n["none"])
