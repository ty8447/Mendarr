"""Everything that touches a media file: reading tracks, deciding the order, and the lossless remux."""
import io, json, os, re, shutil, subprocess, tempfile, time, wave

from . import sandbox

TMP = ".audiofix-"  # from the old name, so that leftovers of earlier versions are still recognized

# ISO 639-2/B code: (name, other spellings that mean the same language)
LANGUAGES = {
    "eng": ("English", "en"), "spa": ("Spanish", "es"), "fre": ("French", "fr fra"), "ger": ("German", "de deu"),
    "ita": ("Italian", "it"), "por": ("Portuguese", "pt"), "jpn": ("Japanese", "ja"), "kor": ("Korean", "ko"),
    "chi": ("Chinese", "zh zho cmn yue"), "rus": ("Russian", "ru"), "dut": ("Dutch", "nl nld"), "hin": ("Hindi", "hi"),
    "ara": ("Arabic", "ar"), "bul": ("Bulgarian", "bg"), "cat": ("Catalan", "ca"), "cze": ("Czech", "cs ces"),
    "dan": ("Danish", "da"), "ell": ("Greek", "el gre"), "est": ("Estonian", "et"), "per": ("Persian", "fa fas"),
    "fin": ("Finnish", "fi"), "heb": ("Hebrew", "he iw"), "hrv": ("Croatian", "hr"), "hun": ("Hungarian", "hu"),
    "ind": ("Indonesian", "id"), "ice": ("Icelandic", "is isl"), "lav": ("Latvian", "lv"), "lit": ("Lithuanian", "lt"),
    "may": ("Malay", "ms msa"), "nor": ("Norwegian", "no nb nob nn nno"), "pol": ("Polish", "pl"),
    "rum": ("Romanian", "ro ron"), "slo": ("Slovak", "sk slk"), "slv": ("Slovenian", "sl"), "srp": ("Serbian", "sr"),
    "swe": ("Swedish", "sv"), "tam": ("Tamil", "ta"), "tel": ("Telugu", "te"), "tha": ("Thai", "th"),
    "tgl": ("Tagalog", "tl fil"), "tur": ("Turkish", "tr"), "ukr": ("Ukrainian", "uk"), "vie": ("Vietnamese", "vi"),
}
NO_LANGUAGE = "zxx"  # the standard code for a track nobody speaks in, such as an isolated score
TAGS = {*LANGUAGES, NO_LANGUAGE}  # what can be written into a track
ALIASES = {a: code for code, (name, other) in LANGUAGES.items() for a in (*other.split(), name.lower())}
CODECS = {"aac": "AAC", "ac3": "AC-3", "eac3": "E-AC-3", "dts": "DTS", "truehd": "TrueHD", "flac": "FLAC", "opus": "Opus",
          "mp3": "MP3", "alac": "ALAC", "h264": "H.264", "hevc": "HEVC", "av1": "AV1", "mov_text": "Timed text"}


class Cancelled(Exception):
    pass


def norm(lang):
    code = re.split("[-_]", (lang or "und").strip().lower())[0]
    return ALIASES.get(code, code or "und")


# A file can call itself .mp4 and really be a playlist that points at other files or at the network. ffmpeg would follow it,
# so only real media containers are opened, and only from disk.
SAFE_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,avi,mpegts,mpeg,asf,flv,ogg"]


def run(cmd, ok=(0,), read=(), write=()):
    r = sandbox.run(cmd, read, write, text=True, encoding="utf-8", errors="replace", timeout=300)
    if r.returncode not in ok:
        raise RuntimeError(f"{cmd[0]} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def track(id, type, lang, default, commentary, title="", codec="", channels=0):
    return dict(id=id, type=type, lang=norm(lang), default=bool(default), title=title or "", codec=codec or "",
                channels=channels or 0, commentary=bool(commentary) or "comment" in (title or "").lower())


def probe(path):
    """-> {"tracks": [...], "duration": seconds}"""
    if path.lower().endswith(".mkv"):
        data = json.loads(run(["mkvmerge", "-J", path], ok=(0, 1), read=[path]))
        tracks = [track(t["id"], t["type"], p.get("language_ietf") or p.get("language"), p.get("default_track"),
                        p.get("flag_commentary"), p.get("track_name"), t.get("codec"), p.get("audio_channels"))
                  for t in data.get("tracks", []) for p in [t.get("properties", {})]]
        duration = (data.get("container", {}).get("properties", {}).get("duration") or 0) / 1e9
        if (data.get("container") or {}).get("type") != "Matroska" and tracks:
            # Without its start, a file looks like whatever piece of sound mkvmerge recognizes first. A copy would keep only that.
            if not any(t["type"] == "video" for t in tracks):
                raise RuntimeError("the start of the file is missing or damaged, so players can't open it")
            duration = duration or _duration(path)  # another kind of video with the wrong name
    else:
        kinds = {"video": "video", "audio": "audio", "subtitle": "subtitles"}
        data = json.loads(run(["ffprobe", "-v", "error", *SAFE_INPUT, "-show_streams", "-show_format", "-of", "json", path], read=[path]))
        tracks = [track(s["index"], kinds.get(s.get("codec_type"), "other"), g.get("language"), d.get("default"),
                        d.get("comment"), g.get("title"), CODECS.get(s.get("codec_name"), s.get("codec_name")), s.get("channels"))
                  for s in data.get("streams", []) for g, d in [(s.get("tags", {}), s.get("disposition", {}))]]
        duration = float(data.get("format", {}).get("duration") or 0)
    if not tracks:
        raise RuntimeError("no tracks found; the file may be damaged")
    return {"tracks": tracks, "duration": duration}


def _duration(path):
    try:
        return float(run(["ffprobe", "-v", "error", *SAFE_INPUT, "-show_entries", "format=duration", "-of", "csv=p=0", path], read=[path]))
    except (RuntimeError, ValueError):
        return 0


# kind: can a new copy help?
PROBLEMS = {"missing": True, "empty": True, "damaged": True, "disk": True, "permission": False, "unavailable": False}
DAMAGE = re.compile(r"ended prematurely|invalid data|corrupt|truncat|error reading|input/output error|partial file|invalid nal|error while decoding", re.I)


def check(path, root, deep=False, cancelled=lambda: False):
    """Find out why a file can't be used. -> (kind or None if it is fine, explanation). `deep` reads the whole file."""
    try:
        if not os.listdir(root):
            return "unavailable", f"The folder {root} is empty right now. Its share or disk may not be mounted."
    except OSError as e:
        return "unavailable", f"The folder {root} can't be opened: {e.strerror}."
    try:
        size = os.stat(path).st_size
        if not size:
            return "empty", "The file is empty (0 bytes). The download or copy never finished."
        with open(path, "rb") as f:
            f.read(65536)
            f.seek(max(0, size - 65536))
            f.read(65536)
    except FileNotFoundError:
        return "missing", "The file is no longer there."
    except PermissionError:
        return "permission", "The app isn't allowed to read this file. Fix its owner or permissions (on Unraid: Tools > New Permissions)."
    except OSError as e:
        return "disk", f"The disk reported an error while reading this file: {e.strerror}. Check the health of that drive first."
    try:
        probe(path)
    except subprocess.TimeoutExpired:
        return "disk", "Reading the file took far too long. Check the health of that drive first."
    except Exception as e:
        return "damaged", f"The file can be opened, but it isn't a working video: {e}"
    if deep:
        with tempfile.TemporaryFile() as out:
            proc = sandbox.popen(["ffmpeg", "-nostdin", "-v", "error", *SAFE_INPUT, "-i", path, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "null", "-"], [path],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=out)
            try:
                while proc.poll() is None:
                    if cancelled():
                        raise Cancelled()
                    time.sleep(0.2)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            out.seek(0)
            lines = out.read(1 << 20).decode("utf-8", "replace").splitlines()
        bad = next((l for l in lines if DAMAGE.search(l)), None)
        if bad or proc.returncode:
            return "damaged", f"Part of the file is damaged: {(bad or (lines or ['unknown error'])[-1]).strip()[:200]}"
    return None, "The whole file can be read." if deep else "The file can be read."


def audio_of(tracks):
    return [t for t in tracks if t["type"] == "audio"]


def langs_of(tracks):
    return "/".join(t["lang"] for t in audio_of(tracks))


def plan(tracks, ranking, same="file", commentary_last=False, untagged=""):
    """-> (status, audio tracks in desired order or None)

    The best track of each ranked language comes first, in ranking order; everything else keeps its place after them.
    `same` picks between tracks in the same language: the first in the file, or the one with the most or fewest channels.
    `untagged` is the language to assume for tracks without one."""
    audio = audio_of(tracks)
    if not audio:
        return "no_audio", None
    if len(audio) < 2:
        return "single_audio", None
    lang = lambda t: untagged if untagged and t["lang"] == "und" else t["lang"]
    size = {"most": lambda t: -t["channels"], "fewest": lambda t: t["channels"] or 99}.get(same, lambda t: 0)
    best = [min((t for t in audio if lang(t) == l), key=lambda t: (t["commentary"], t["lang"] == "und", size(t)), default=None) for l in ranking]
    best = [t for t in best if t]
    if not best:  # with only music in it, there is no language to look for
        return "ok" if all(t["lang"] == NO_LANGUAGE for t in audio) else "no_preferred", None
    front = [t for t in best if not t["commentary"]] or best  # commentary only leads when there is nothing else
    rest = [t for t in audio if not any(t is f for f in front)]
    if commentary_last:
        rest.sort(key=lambda t: t["commentary"])
    order = front + rest
    if all(a is b for a, b in zip(order, audio)) and [t["default"] for t in audio] == [True] + [False] * (len(audio) - 1):
        return "ok", None
    return "needs_fix", order


def tmp_path(path):
    return os.path.join(os.path.dirname(path), TMP + os.path.basename(path))


def _stamp(st):
    return st.st_size, st.st_mtime_ns, st.st_ino


def _execute(cmd, path, tmp, total, progress, cancelled, ok):
    """Run the muxer, reporting how much of the output exists so far."""
    with tempfile.TemporaryFile() as out:
        proc = sandbox.popen(cmd, [path], [tmp], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        try:
            while proc.poll() is None:
                if cancelled():
                    raise Cancelled()
                try:
                    progress(min(os.path.getsize(tmp), total))
                except OSError:
                    pass  # output not created yet
                time.sleep(0.25)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode not in ok:
            out.seek(0)
            raise RuntimeError(f"{cmd[0]} failed: {out.read().decode('utf-8', 'replace').strip()[-300:]}")


def remux(path, info, order, languages=None, progress=lambda n: None, cancelled=lambda: False, keep_free=0):
    """Rewrite `path` with its audio tracks in `order` (list of track ids); the first becomes the only default.
    `languages` optionally retags tracks ({id: code}). The original is replaced only after the copy is verified.
    `keep_free`: bytes that must stay free on the disk while both copies exist."""
    languages = {int(k): norm(v) for k, v in (languages or {}).items()}
    tracks, st, tmp = info["tracks"], os.stat(path), tmp_path(path)
    by_id = {t["id"]: t for t in audio_of(tracks)}
    if sorted(order) != sorted(by_id) or not set(languages) <= set(by_id):
        raise RuntimeError("the audio tracks in this file changed; scan it again")
    audio = [{**by_id[i], "lang": languages.get(i, by_id[i]["lang"])} for i in order]
    if shutil.disk_usage(os.path.dirname(path)).free < st.st_size * 1.1 + keep_free:
        raise RuntimeError("not enough free space to remux")

    full = [t for t in tracks if t["type"] == "video"] + audio + [t for t in tracks if t["type"] not in ("video", "audio")]
    if path.lower().endswith(".mkv"):
        cmd = ["mkvmerge", "-q", "-o", tmp, "--track-order", ",".join(f"0:{t['id']}" for t in full)]
        for i, t in enumerate(audio):
            cmd += ["--default-track-flag", f"{t['id']}:{int(i == 0)}"]
            if t["id"] in languages:
                cmd += ["--language", f"{t['id']}:{t['lang']}"]
        cmd, ok = cmd + [path], (0, 1)  # mkvmerge exit 1 = finished with warnings
    else:
        # Data/timecode streams can't always be copied. "-f mp4" because ffmpeg's .m4v muxer rejects HEVC and E-AC-3;
        # "-strict unofficial" keeps Dolby Vision metadata.
        full = [t for t in full if t["type"] != "other"]
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", *SAFE_INPUT, "-i", path, *[x for t in full for x in ("-map", f"0:{t['id']}")],
               "-map_metadata", "0", "-map_chapters", "0", "-c", "copy", "-strict", "unofficial", "-movflags", "+faststart"]
        for i, t in enumerate(audio):
            cmd += [f"-disposition:a:{i}", "+default" if i == 0 else "-default"]
            if t["id"] in languages:
                cmd += [f"-metadata:s:a:{i}", f"language={t['lang']}"]
        cmd, ok = cmd + ["-f", "mp4", tmp], (0,)

    if os.path.lexists(tmp):  # never write through something that is already there, such as a planted link
        os.remove(tmp)
    try:
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        _execute(cmd, path, tmp, st.st_size, progress, cancelled, ok)
        new = probe(tmp)
        _verify(info, full, audio, new, os.path.getsize(tmp), st.st_size)
        if cancelled():
            raise Cancelled()
        if _stamp(os.stat(path)) != _stamp(st):
            raise RuntimeError("the file was replaced while it was being remuxed; the newer file was kept")
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except (PermissionError, AttributeError):
            pass
        os.replace(tmp, path)
        return new
    finally:
        if os.path.lexists(tmp):
            os.remove(tmp)


def set_permissions(path, mode, group=None):
    """Give a file that was just written the access rights from the settings."""
    with open(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as f:
        if group is not None:
            os.fchown(f.fileno(), -1, group)  # first, because it clears some of the rights
        os.fchmod(f.fileno(), mode)


def relabel(path, info, languages):
    """Write languages into the audio tracks of `path` without rewriting the file. Only a few bytes in its header change, so
    this takes a moment whatever its size. -> the new probe(), or None if this file needs a full remux instead."""
    audio = audio_of(info["tracks"])
    nth = {i: languages[t["id"]] for i, t in enumerate(audio) if t["id"] in languages}
    if os.path.islink(path) or len(nth) != len(languages):
        return None
    expected = [{**t, "lang": languages.get(t["id"], t["lang"])} for t in info["tracks"]]
    if path.lower().endswith(".mkv"):
        edit = lambda langs: run(["mkvpropedit", path, *[x for i, code in langs.items() for x in ("--edit", f"track:a{i + 1}", "--set", f"language={code}")]], ok=(0, 1), write=[path])
        undo = lambda: edit({i: audio[i]["lang"] for i in nth})
        try:
            edit(nth)
        except RuntimeError:  # mkvpropedit only knows real Matroska files; an MP4 that is called .mkv needs a full copy
            if probe(path) != info:
                raise
            return None
    else:
        with open(os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)), "r+b", buffering=0) as f:
            places = _mp4_languages(f)
            if len(places) != len(audio) or any(places[i] is None for i in nth):
                return None
            before = {}
            for i in nth:
                f.seek(places[i])
                before[i] = f.read(2)

            def put(values):
                for i, value in values.items():
                    f.seek(places[i])
                    f.write(value)
                os.fsync(f.fileno())
            put({i: sum((ord(c) - 0x60) << s for c, s in zip(code, (10, 5, 0))).to_bytes(2, "big") for i, code in nth.items()})
            try:
                new = probe(path)
            except Exception:
                new = None
            if not new or new["tracks"] != expected:
                put(before)
                raise RuntimeError("the language could not be written; the file is as it was")
            return new
    new = probe(path)
    if new["tracks"] != expected:
        undo()
        raise RuntimeError("the language could not be written; the old label was put back")
    return new


def _mp4_languages(f):
    """Where the two bytes with the language of each audio track are in an MP4, in track order. None for a track that also
    has the newer extended language box, which players may prefer."""
    size = os.fstat(f.fileno()).st_size

    def boxes(start, end):
        while start + 8 <= end:
            f.seek(start)
            head = f.read(16)
            length, kind, begin = int.from_bytes(head[:4], "big"), head[4:8], start + 8
            if length == 1:
                length, begin = int.from_bytes(head[8:16], "big"), start + 16
            elif length == 0:
                length = end - start
            if length < begin - start or start + length > end:
                return  # not a structure we understand
            yield kind, begin, start + length
            start += length

    def inside(kind, start, end):
        return [(a, b) for k, a, b in boxes(start, end) if k == kind]
    found = []
    for moov in inside(b"moov", 0, size):
        for trak in inside(b"trak", *moov):
            for mdia in inside(b"mdia", *trak):
                parts = {k: a for k, a, _ in boxes(*mdia)}
                if b"hdlr" not in parts or b"mdhd" not in parts:
                    continue
                f.seek(parts[b"hdlr"] + 8)
                if f.read(4) != b"soun":
                    continue
                f.seek(parts[b"mdhd"])
                found.append(None if b"elng" in parts else parts[b"mdhd"] + (32 if f.read(1) == b"\x01" else 20))
    return found


def sample(path, nth, start, seconds=20):
    """A short clip of one audio track as a WAV file, to hear which language it is."""
    r = sandbox.run(["ffmpeg", "-nostdin", "-v", "error", *SAFE_INPUT, "-ss", f"{start:.1f}", "-i", path, "-map", f"0:a:{int(nth)}", "-t", str(seconds),
                        "-ac", "1", "-ar", "22050", "-f", "s16le", "-"], [path], timeout=60)
    if not r.stdout:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-200:] or "there is no sound at this point")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(r.stdout)
    return out.getvalue()


def _verify(old, full, audio, new, new_size, old_size):
    def bad(why):
        raise RuntimeError(f"verification failed ({why}); original left untouched")
    count = lambda tracks, kind: sum(t["type"] == kind for t in tracks)
    for kind in ("video", "audio", "subtitles"):
        if count(full, kind) != count(new["tracks"], kind):
            bad(f"{kind} track count differs")
    out = audio_of(new["tracks"])
    if [(t["lang"], t["codec"], t["channels"]) for t in out] != [(t["lang"], t["codec"], t["channels"]) for t in audio]:
        bad("audio tracks are not in the expected order")
    if [t["default"] for t in out] != [True] + [False] * (len(out) - 1):
        bad("default flag is wrong")
    if old["duration"] and abs(new["duration"] - old["duration"]) > max(2, old["duration"] * 0.01):
        bad("duration differs")
    if new_size < old_size * 0.9:
        bad("output is much smaller than the original")


# ---- turning a path into something a person recognises ----

SEASON = re.compile(r"^(?:season|series|staffel|saison)[ ._-]*(\d+)\b|^s(\d{1,3})$|^(specials?)$", re.I)
EPISODE = re.compile(r"\bs(\d{1,3})[ ._-]*e(\d{1,4})|\b(\d{1,2})x(\d{2,3})\b", re.I)
CHAPTER = re.compile(r"^(\d{1,3})\s*[.)_-]\s+\S")  # "10. Rotoscoping", "03 - Lighting"
YEAR = re.compile(r"[(\[. ]((?:19|20)\d{2})(?:[)\]. ]|$)")
EXTRAS = {"extras", "featurettes", "behind the scenes", "deleted scenes", "interviews", "trailers", "scenes", "shorts", "other"}
LIBRARY = re.compile(r"(?:(?:4k|uhd|hd|kids|anime)[ _-]*)?(?:movies?|films?|tv(?:[ _-]?shows?)?|shows?|series|anime|media|videos?|library)"
                     r"(?:[ _-]*(?:4k|uhd|hd|kids))?", re.I)


def describe(path, roots):
    """-> dict(title_path, name, year, kind, season, episode, chapter) worked out from folder and file names.
    chapter is the folder name when the file is a lesson in a chapter of a course; season is then the chapter number."""
    roots = {os.path.normpath(r) for r in roots}
    folder, stem = os.path.dirname(path), os.path.splitext(os.path.basename(path))[0]
    ep, season, chapter = EPISODE.search(stem), None, None
    if os.path.basename(folder).lower() in EXTRAS and folder not in roots:
        folder = os.path.dirname(folder)
    m = SEASON.match(os.path.basename(folder)) if folder not in roots else None
    if m and os.path.dirname(folder) not in roots and not LIBRARY.fullmatch(os.path.basename(os.path.dirname(folder))):
        season = int(m[1] or m[2] or 0)
        folder = os.path.dirname(folder)
    # Course/10. Chapter/1 Lesson.mp4. Both have to be numbered, and a year like a film's, (1962) or .1962., rules it out.
    # A lesson can mention one: "4 CC 2019 Update.mp4".
    inner, outer = os.path.basename(folder), os.path.dirname(folder)
    number = CHAPTER.match(inner) if not ep and not m and folder not in roots else None
    if number and re.match(r"\d{1,3}[\s.)_-]", stem) and not YEAR.search(inner) and not re.search(r"[(\[.](?:19|20)\d{2}[)\].]", stem) \
            and any(outer.startswith(r.rstrip("/") + "/") for r in roots) and not LIBRARY.fullmatch(os.path.basename(outer)):
        season, chapter, folder = int(number[1]), inner, outer
    kind = "show" if ep or season is not None else "movie"
    episode = None
    if ep:
        season = int(ep[1] or ep[3])
        episode = int(ep[2] or ep[4])
    loose = folder in roots or LIBRARY.fullmatch(os.path.basename(folder))
    if loose and kind == "show" and ep:  # episodes dumped straight in the library folder: group by the name before SxxExx
        raw = stem[:ep.start()].strip(" ._-") or os.path.basename(folder)
        title_path = os.path.join(folder, raw)
    elif loose:
        raw, title_path = stem, path
    else:
        raw, title_path = os.path.basename(folder), folder
    year = YEAR.search(raw)
    name = re.sub(r"[\[{].*?[\]}]", "", raw)
    if year and year.start() > 0:
        name = raw[:year.start()]
    if " " not in name.strip():
        name = re.sub(r"[._]+", " ", name)
    return dict(title_path=title_path, name=name.strip(" -") or raw, year=int(year[1]) if year else None, kind=kind,
                season=season, episode=episode, chapter=chapter)
