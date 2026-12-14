"""Runs ffmpeg, mkvmerge and the listener so that a manipulated video can't do harm.

They read files from the internet, and a flaw in one of them could let such a file take it over. So each one gets only what its job
needs: the one file it reads, the one file it writes, the programs themselves, no network, no hold on other programs and none of the
container's variables. It can't reach the database with the keys, nor the rest of the library.

Linux does the enforcing: Landlock for files (5.13 and up) and a seccomp filter for the rest. Both need no special rights, and can't
be undone by the program. They apply to one thread and what it starts, so every program is started from a thread of its own."""
import ctypes, errno, logging, os, platform, shutil, stat, struct, subprocess, threading
from threading import Thread

log = logging.getLogger("mendarr")

PROGRAMS = ("/usr", "/lib", "/lib64", "/bin", "/etc/ld.so.cache", "/etc/localtime", "/etc/ld-musl-x86_64.path", "/etc/ld-musl-aarch64.path",
            "/proc/cpuinfo", "/proc/meminfo", "/sys/devices/system/cpu")
KEPT = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "LD_LIBRARY_PATH")  # no other variable is passed on: they can hold keys
MEMORY = 8 * 2**30

# What Landlock calls each right
EXECUTE, WRITE, READ, LIST, ALL_V1, REFER, TRUNCATE = 1, 2, 4, 8, (1 << 13) - 1, 1 << 13, 1 << 14
RULESET, ADD_RULE, RESTRICT = 444, 445, 446
NO_NEW_PRIVS, SET_SECCOMP, FILTER = 38, 22, 2

# machine: (its name for seccomp, calls that are refused). In order: socket, ptrace, kill, process_vm_readv, process_vm_writev, bpf,
# perf_event_open, userfaultfd, add_key, request_key, keyctl, mount, unshare, setns; then pidfd_send_signal, io_uring_setup, pidfd_getfd.
_NEW = (424, 425, 438)
REFUSED = {"x86_64": (0xC000003E, (41, 101, 62, 310, 311, 321, 298, 323, 248, 249, 250, 165, 272, 308, *_NEW)),
           "aarch64": (0xC00000B7, (198, 117, 129, 270, 271, 280, 241, 282, 217, 218, 219, 40, 97, 268, *_NEW))}

_libc = ctypes.CDLL(None, use_errno=True) if os.name == "posix" else None
_works = {}  # (disk, writing): does Landlock recognize files there? Some network and merged file systems are special.
_lock = threading.Lock()


def _call(number, *args):
    r = _libc.syscall(ctypes.c_long(number), *(a if isinstance(a, (bytes, ctypes.Array)) or a is None else ctypes.c_long(a) for a in args))
    if r < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return r


def _version():
    if REFUSED.get(platform.machine()) is None or _libc is None:
        return 0
    try:
        return _call(RULESET, None, 0, 1)
    except OSError:
        return 0


LANDLOCK = _version()


def _allow(rules, path, rights):
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            rights &= ~LIST
        _call(ADD_RULE, rules, 1, struct.pack("=Qi", rights, fd), 0)
    finally:
        os.close(fd)


def _lock_files(program, read, write):
    handled = ALL_V1 | (REFER if LANDLOCK >= 2 else 0) | (TRUNCATE if LANDLOCK >= 3 else 0)
    given = struct.pack("=QQ", handled, 3) if LANDLOCK >= 4 else struct.pack("=Q", handled)  # 3: opening and accepting connections
    rules = _call(RULESET, given, len(given), 0)
    try:
        own = [p for p in (os.path.dirname(program), *os.environ.get("LD_LIBRARY_PATH", "").split(":")) if os.path.isabs(p) and p.strip("/")]
        own = [p for p in own if not p.startswith(("/usr/", "/bin"))]  # already in PROGRAMS
        for p in (*PROGRAMS, *own):
            _allow(rules, p, EXECUTE | READ | LIST)
        _allow(rules, "/proc", LIST)  # only names: a program closes what it inherited by looking in /proc/self/fd
        _allow(rules, "/dev/null", READ | WRITE)
        _allow(rules, "/dev/urandom", READ)
        for p in read:
            _allow(rules, p, READ | LIST | (EXECUTE if os.path.isdir(p) else 0))
        for p in write:
            _allow(rules, p, READ | WRITE | (TRUNCATE & handled))
        _call(RESTRICT, rules, 0)
    finally:
        os.close(rules)


def _lock_calls():
    arch, refused = REFUSED[platform.machine()]
    step = lambda code, yes, no, value: struct.pack("=HBBI", code, yes, no, value)
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06
    no = step(answer, 0, 0, 0x00050000 | errno.EPERM)
    program = [step(load, 0, 0, 4), step(equal, 1, 0, arch), no, step(load, 0, 0, 0)]
    if arch == 0xC000003E:
        program += [step(at_least, 0, 1, 0x40000000), no]  # the other way to number the same calls
    for number in refused:
        program += [step(equal, 0, 1, number), no]
    code = ctypes.create_string_buffer(b"".join([*program, step(answer, 0, 0, 0x7FFF0000)]))

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("code", ctypes.c_void_p)]
    whole = Program((len(code) - 1) // 8, ctypes.cast(code, ctypes.c_void_p))
    _prctl(SET_SECCOMP, FILTER, ctypes.addressof(whole))


def _prctl(*args):
    if _libc.prctl(*(ctypes.c_ulong(a) for a in (*args, *[0] * (5 - len(args))))):
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))


def _start(cmd, read, write, files, kw):
    """Start it from a thread that gave up its own rights first."""
    out = {}

    def body():
        try:
            if platform.machine() in REFUSED and _libc:
                _prctl(NO_NEW_PRIVS, 1)
                if files and LANDLOCK:
                    _lock_files(cmd[0], read, write)
                try:
                    _lock_calls()
                except OSError as e:
                    if e.errno != errno.EINVAL:  # a kernel without seccomp filters
                        raise
            out["proc"] = subprocess.Popen(cmd, **kw)
        except BaseException as e:
            out["error"] = e
    t = Thread(target=body, name="sandbox")
    t.start()
    t.join()
    if "error" in out:
        raise out["error"]
    try:
        import resource
        for limit, value in ((resource.RLIMIT_AS, MEMORY), (resource.RLIMIT_CORE, 0)):
            resource.prlimit(out["proc"].pid, limit, (value, value))
    except (ImportError, AttributeError, OSError, ValueError):
        pass  # it may have finished already
    return out["proc"]


def _knows(path, writing):
    """Whether Landlock recognizes files on this disk. Found out once for each, with our own harmless command and never because a
    media tool failed: otherwise a manipulated file could get the protection turned off."""
    try:
        key = os.stat(path).st_dev, writing
    except OSError:
        return True
    with _lock:
        if key not in _works:
            dd = shutil.which("dd") or "/bin/dd"
            cmd = [dd, "if=/dev/null", f"of={path}", "conv=notrunc"] if writing else [dd, f"if={path}", "of=/dev/null", "bs=1", "count=1"]
            quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_variables())
            ask = lambda files: _start(cmd, () if writing else (path,), (path,) if writing else (), files, quiet).wait(60) == 0
            try:
                if ask(True):
                    _works[key] = True
                elif ask(False):
                    _works[key] = False
                    log.warning("media tools can't be limited to single files on the disk of %s", path)
            except (OSError, subprocess.SubprocessError):
                pass
        return _works.get(key, True)


def _variables():
    return {k: os.environ[k] for k in KEPT if k in os.environ} | {"HOME": "/nonexistent"}


def popen(cmd, read=(), write=(), **kw):
    """Like subprocess.Popen, for a program that may read and write only these files. Files to write must exist already."""
    program = shutil.which(cmd[0])
    if not program:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), cmd[0])
    files = bool(LANDLOCK) and all(_knows(p, False) for p in read) and all(_knows(p, True) for p in write)
    return _start([program, *cmd[1:]], read, write, files, {"env": _variables(), **kw})


def run(cmd, read=(), write=(), input=None, timeout=None, **kw):
    """Like subprocess.run(capture_output=True)."""
    with popen(cmd, read, write, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw) as p:
        try:
            out, err = p.communicate(input, timeout)
        except BaseException:
            p.kill()
            raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def state():
    """For System > Status."""
    if platform.machine() not in REFUSED or not _libc:
        return "Off"
    return "On" if LANDLOCK and all(_works.values()) else "Partly"
