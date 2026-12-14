"""Listen to audio tracks without a language and work out which one is spoken. All of it happens on this computer.

Sections from all over the file are judged one by one and then averaged, so that a song, a quiet scene or a few lines in
another language don't decide the outcome."""
import json, os, shutil, subprocess, threading
from concurrent.futures import ThreadPoolExecutor

from . import media

HOME = os.environ.get("LISTEN_DIR", "/opt/listen")  # the program and its model, put there by the Dockerfile
SECTIONS, SECONDS = 10, 30
BYTES = SECONDS * 16000 * 2
SILENT = .5        # above this nobody is speaking
WORTH_IT = .08     # languages below this share aren't mentioned
_judging = threading.BoundedSemaphore(2)  # each uses several processor cores
OTHER_NAMES = {"nn": "nor", "jw": "jav"}


def available():
    return os.access(os.path.join(HOME, "listen"), os.X_OK) and os.path.isfile(os.path.join(HOME, "model.bin"))


def places(duration, again=False):
    """Where each section starts: spread over the file without its first and last bit, where the logos and credits are."""
    if not duration or duration <= SECONDS * 2:
        return [] if again else [0]
    n = min(SECTIONS, max(2, int(duration // (SECONDS * 2))))
    first, last = duration * .06, duration * .9 - SECONDS
    if last <= first:
        return [] if again else [0]
    step = (last - first) / n
    return [round(first + step * (i + (.75 if again else .25)), 1) for i in range(n)]


def clip(path, nth, start):
    """One section as the sound the model expects, filled up with silence. Empty if there is nothing at this point."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *media.SAFE_INPUT, "-ss", f"{start:.1f}", "-i", path, "-map", f"0:a:{int(nth)}",
                        "-t", str(SECONDS), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    return r.stdout[:BYTES].ljust(BYTES, b"\0") if len(r.stdout) > 16000 else b""


def judge(sound):
    """-> [{silent, languages: {code: share}}] for each section."""
    threads = str(max(1, min(4, (os.cpu_count() or 2) // 2)))
    command = [os.path.join(HOME, "listen"), os.path.join(HOME, "model.bin"), os.path.join(HOME, "lib"), threads]
    if nice := shutil.which("nice"):
        command = [nice, "-n", "10", *command]  # fixing and playing go first
    with _judging:
        r = subprocess.run(command, input=sound, capture_output=True, timeout=600, env={"LD_LIBRARY_PATH": os.path.join(HOME, "lib")})
    if r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-200:] or f"the listener stopped ({r.returncode})")
    return [json.loads(line) for line in r.stdout.splitlines()]


def average(sections):
    """-> dict(options=[{lang, share}] best first, sections=how many had speech, of=how many there were, sure)"""
    spoken = [s for s in sections if s["silent"] < SILENT]
    total, score = sum(1 - s["silent"] for s in spoken), {}
    for s in spoken:
        for code, share in s["languages"].items():
            lang = media.norm(OTHER_NAMES.get(code, code))
            score[lang] = score.get(lang, 0) + share * (1 - s["silent"]) / total
    return dict(sections=len(spoken), of=len(sections), **ranked(score, len(spoken) >= min(3, len(sections))))


def ranked(score, enough=True):
    best = sorted(((lang, share) for lang, share in score.items() if lang in media.LANGUAGES and share >= WORTH_IT), key=lambda x: -x[1])[:4]
    return dict(options=[dict(lang=lang, share=round(share, 3)) for lang, share in best], sure=bool(enough and best and best[0][1] >= .8))


def listen(path, nth, duration, stopped=lambda: False):
    """Judge one audio track. Listens to more sections when the first ones leave doubt. -> see average(), or None if stopped"""
    sections = []
    for again in (False, True):
        with ThreadPoolExecutor(3) as pool:  # most of the time goes into waiting for the disk
            clips = list(pool.map(lambda start: None if stopped() else clip(path, nth, start), places(duration, again)))
        if stopped() or None in clips:
            return None
        if sound := b"".join(clips):
            sections += judge(sound)
        result = average(sections)
        if result["sure"]:
            break
    return result


def combine(results):
    """One answer for several files that should be in the same language, such as the episodes of a show."""
    results = [r for r in results if r["options"]]
    if not results:
        return None
    score = {}
    for r in results:
        for o in r["options"]:
            score[o["lang"]] = score.get(o["lang"], 0) + o["share"] / len(results)
    same = len({r["options"][0]["lang"] for r in results}) == 1
    out = ranked(score, same and all(r["sure"] for r in results))
    return dict(out, sections=sum(r["sections"] for r in results), of=sum(r["of"] for r in results), differ=not same)
