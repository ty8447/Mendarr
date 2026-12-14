"""Log files in the config folder: mendarr.txt, and older ones as mendarr.1.txt and up. System > Log Files lists them."""
import logging, logging.handlers, os, re, time

from . import config

KEEP = 20  # older files
NAME = re.compile(r"mendarr(\.\d{1,3})?\.txt")


def folder():
    return os.path.join(config.config_dir(), "logs")


class _Lines(logging.Formatter):
    """One line per message, so that a file name with a line break in it can't pretend to be another message."""
    def format(self, r):
        text = r.getMessage().replace("\r", " ").replace("\n", " ")
        if r.exc_info:
            text += "\n" + self.formatException(r.exc_info)
        return f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r.created))}.{int(r.msecs) // 100}|{r.levelname.title()}|{r.threadName.strip('_')}|{text}"


class LogFiles(logging.handlers.RotatingFileHandler):
    def __init__(self):
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        super().__init__(os.path.join(folder(), "mendarr.txt"), maxBytes=1, backupCount=KEEP, encoding="utf-8", delay=True)
        self.namer = lambda name: re.sub(r"\.txt\.(\d+)$", r".\1.txt", name)
        self.setFormatter(_Lines())

    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        return os.fdopen(os.open(self.baseFilename, flags, 0o600), "a", encoding="utf-8")

    def shouldRollover(self, record):
        self.maxBytes = min(max(config.get("log_size_limit"), 1), 10) * 1024 * 1024
        return super().shouldRollover(record)

    def _pause(self):
        if self.stream:
            self.stream.close()
            self.stream = None  # opened again by the next message

    def forget(self, folders):
        """Remove every line about files in these folders, and the details that belong to it."""
        with self.lock:
            self._pause()
            for f in listing():
                path, tmp = os.path.join(folder(), f["name"]), os.path.join(folder(), ".part")
                found = drop = False
                if os.path.lexists(tmp):
                    os.remove(tmp)
                with open(path, encoding="utf-8", errors="replace") as old, \
                        os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as new:
                    for line in old:
                        if re.match(r"\d{4}-\d\d-\d\d .*?\|", line):
                            drop = False
                        if drop or any(d in line for d in folders):
                            drop = found = True
                        else:
                            new.write(line)
                if found:
                    os.utime(tmp, (f["time"], f["time"]))
                    os.replace(tmp, path)
                else:
                    os.remove(tmp)

    def clear(self):
        with self.lock:
            self._pause()
            for f in listing():
                os.remove(os.path.join(folder(), f["name"]))


def listing():
    """Newest first."""
    try:
        names = [n for n in os.listdir(folder()) if path_of(n)]
    except OSError:
        return []
    out = []
    for n in sorted(names, key=lambda n: int((NAME.fullmatch(n)[1] or ".0")[1:])):
        try:
            st = os.stat(os.path.join(folder(), n))
            out.append(dict(name=n, size=st.st_size, time=st.st_mtime))
        except OSError:
            pass  # just rotated away
    return out


def path_of(name):
    """Full path of a log file, or None. Only names that this module creates are accepted."""
    path = os.path.join(folder(), name) if NAME.fullmatch(name) else ""
    return path if os.path.isfile(path) and not os.path.islink(path) else None


handler = None


def start():
    """Write everything the app logs to the files as well."""
    global handler
    try:
        handler = LogFiles()
        logging.getLogger().addHandler(handler)
    except OSError as e:
        logging.getLogger("mendarr").warning("log files can't be written: %s", e)


def forget(paths):
    """Remove what the files say about media that is no longer in a root folder."""
    if not handler or not paths:
        return
    keep, gone = [d.rstrip("/") + "/" for d in config.roots()], set()
    for p in paths:  # the highest folder above it that holds no root folder
        at = ""
        for part in p.strip("/").split("/"):
            at += "/" + part
            if not any(k.startswith(at + "/") for k in keep):
                break
        gone.add(at)
    handler.forget(gone)


def clear():
    if handler:
        handler.clear()
