#!/usr/bin/env python3
"""ilctop - at-a-glance GPU/CPU/job view for the ILC SLURM cluster.

Three vertically-compact sections:

  1. GPU MAP   Every GPU on the cluster shown as a single character:
                  .   free          x   node unavailable (drain/down)
                  <c> in use; <c> is a letter identifying the owning user
               The glyph COLOUR encodes the holding job's QoS:
                  red = il-interactive   cyan = il   green = il-lo
               Italic glyphs are exclusive (whole-node) allocations. Your own
               glyph is upper-case and bold. Nodes are packed into columns to
               keep the map short.

  2. MY JOBS   One cell per running job (GPU and CPU-only alike): name
               (italic if it holds its nodes exclusively), node,
               unified per-job CPU usage (used/allocated cores) and memory,
               then live utilisation / memory / power for each GPU it holds.
               CPU cells and single-gpu jobs are packed into as many columns
               as the terminal fits; a multi-gpu job keeps a grid of its own.

  3. PENDING   Queued jobs grouped by (gpu type, qos) with the count and
               SLURM's estimated start time (ETA).

`--json` prints the same data as records instead: job ids, full names, qos as
text. That is the mode for scripts and agents; the screen is for people.

Live numbers are read with a short `srun --overlap` into each of your jobs
(nvidia-smi + cgroup-v2). The kernel only exposes your own GPUs to you, so
everyone else is shown from the SLURM allocation view.

Colours use fixed xterm-256 indices selected from the terminal's background
luminance (OSC 11 / COLORFGBG, with a dual-mode fallback) and default
foreground for primary text, so output stays legible across light/dark modes,
arbitrary terminal colour schemes, and `watch -c ilctop`.
"""

import os
import sys
import time

ME = os.environ.get("USER") or "?"
SAMPLE_SECS = 0.25
CACHE_TTL = 25.0
CG_PREV_MAX = 60.0
DAEMON_FAST_INTERVAL = 4.0
DAEMON_SLOW_INTERVAL = 15.0
DAEMON_IDLE_EXIT = 600.0
THEME_TTL = 300.0


def _under_watch():
    pid = os.getppid()
    for _ in range(4):
        try:
            with open("/proc/%d/comm" % pid) as f:
                comm = f.read().strip()
            with open("/proc/%d/stat" % pid) as f:
                stat = f.read()
        except OSError:
            return False
        if comm == "watch":
            return True
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            return False
        if pid <= 1:
            return False
    return False


def _term_cols():
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 120


def term_width():
    if os.environ.get("COLUMNS", "").isdigit():
        return int(os.environ["COLUMNS"])
    if sys.stdout.isatty():
        return _term_cols()
    try:
        with open("/dev/tty") as t:
            return os.get_terminal_size(t.fileno()).columns
    except Exception:
        return _term_cols()


def _cache_dir():
    if os.environ.get("ILCTOP_NO_CACHE"):
        return None
    safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in ME)
    return os.path.join("/tmp", "ilctop-%d-%s" % (os.getuid(), safe))


def _theme_key():
    tty = ""
    try:
        tty = os.ttyname(sys.stdout.fileno())
    except OSError:
        pass
    return "|".join((
        tty,
        os.environ.get("TERM", ""),
        os.environ.get("COLORFGBG", ""),
        os.environ.get("TMUX_PANE", ""),
    ))


def _colorfgbg_theme():
    parts = os.environ.get("COLORFGBG", "").split(";")
    if len(parts) < 2 or not parts[-1].isdigit():
        return None
    bg = int(parts[-1])
    if bg == 7 or 9 <= bg <= 15:
        return "light"
    if 0 <= bg <= 8:
        return "dark"
    return None


def _load_theme_cache(key):
    d = _cache_dir()
    if not d:
        return None
    try:
        with open(os.path.join(d, "theme")) as f:
            parts = f.read().strip().split("\t")
        if len(parts) == 3 and parts[1] == key and parts[2] in ("light", "dark", "auto"):
            if time.time() - float(parts[0]) < THEME_TTL:
                return parts[2]
    except (OSError, ValueError):
        pass
    return None


def _script_stamp():
    try:
        if os.path.isfile(__file__):
            return str(int(os.path.getmtime(__file__)))
    except OSError:
        pass
    return "0"


def _try_fast_screen(argv):
    if argv not in ([], ["-n"], ["--no-live"]):
        return False
    d = _cache_dir()
    if not d or not os.path.isdir("/dfs/user"):
        return False
    no_live = bool(argv)
    watch_mode = _under_watch()
    use_color = 1 if ((sys.stdout.isatty() or "FORCE_COLOR" in os.environ or watch_mode)
                      and "NO_COLOR" not in os.environ) else 0
    if use_color:
        env_t = os.environ.get("TOP_THEME", "").lower()
        if env_t in ("light", "dark", "auto"):
            theme = env_t
        elif watch_mode or not (sys.stdin.isatty() and sys.stdout.isatty()):
            theme = _colorfgbg_theme() or "auto"
        else:
            theme = _load_theme_cache(_theme_key())
            if theme is None:
                return False
    else:
        theme = "auto"
    try:
        with open(os.path.join(d, "daemon.pid")) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    fname = ("screen-n%d" if no_live else "screen-%d") % use_color
    try:
        with open(os.path.join(d, fname), "rb") as f:
            raw = f.read()
    except OSError:
        return False
    hdr, sep, body = raw.partition(b"\n")
    if not sep:
        return False
    parts = hdr.decode("ascii", "ignore").split("\t")
    if len(parts) != 5:
        return False
    try:
        ts = float(parts[0])
        hw = int(parts[1])
        huc = int(parts[2])
    except ValueError:
        return False
    now = time.time()
    width = max(20, term_width() - 1)
    if (now - ts) > CACHE_TTL or hw != width or huc != use_color:
        return False
    if use_color and parts[3] != theme:
        return False
    stamp = _script_stamp()
    if stamp != "0" and parts[4] != stamp:
        return False
    tp = os.path.join(d, "touch")
    try:
        os.utime(tp, None)
    except OSError:
        pass
    if (now - ts) > 1.5:
        try:
            import signal
            os.kill(pid, signal.SIGUSR1)
        except OSError:
            pass
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
    return True


if __name__ == "__main__":
    if _try_fast_screen(sys.argv[1:]):
        os._exit(0)

import datetime
import re
import resource
import socket
import subprocess
import threading

ENV = {k: v for k, v in os.environ.items() if not k.startswith("SLURM")}
LOCAL_HOST = socket.gethostname().split(".", 1)[0]

WATCH_MODE = _under_watch()
USE_COLOR = ((sys.stdout.isatty() or "FORCE_COLOR" in os.environ or WATCH_MODE)
             and "NO_COLOR" not in os.environ)
ANSI_RE = re.compile(r"\033\[[0-9;]*m")

PALETTES = {
    "light": dict(RED="38;5;160", GREEN="38;5;28", AMBER="38;5;130",
                  CYAN="38;5;24", PURPLE="38;5;91", GRAY="38;5;242"),
    "dark":  dict(RED="38;5;203", GREEN="38;5;114", AMBER="38;5;221",
                  CYAN="38;5;81", PURPLE="38;5;141", GRAY="38;5;245"),
    "auto":  dict(RED="38;5;167", GREEN="38;5;28", AMBER="38;5;166",
                  CYAN="38;5;31", PURPLE="38;5;134", GRAY="38;5;244"),
}
ITALIC = 3
DIM = 2
NAME_MAX = 16
COL_GAP_MIN = 5
QOS_DEFAULT_FG = ()
THEME = "auto"


def _query_bg_luminance():
    if WATCH_MODE or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    if os.environ.get("TERM", "") in ("", "dumb"):
        return None
    try:
        import select
        import termios
    except ImportError:
        return None
    fd = sys.stdin.fileno()
    try:
        old = termios.tcgetattr(fd)
    except termios.error:
        return None
    buf = b""
    try:
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ECHO | termios.ICANON)
        new[6][termios.VMIN] = 0
        new[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, new)
        os.write(sys.stdout.fileno(), b"\033]11;?\033\\\033[c")
        deadline = time.monotonic() + 0.15
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            r, _, _ = select.select([fd], [], [], rem)
            if not r:
                break
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            buf += chunk
            if re.search(rb"\033\[[?>=]?[0-9;]*c", buf):
                break
    except OSError:
        return None
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, old)
        except termios.error:
            pass
    m = re.search(rb"rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", buf)
    if not m:
        return None
    r, g, b = (int(x, 16) / ((1 << (4 * len(x))) - 1) for x in m.groups())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ensure_cache_dir():
    d = _cache_dir()
    if not d:
        return None
    try:
        os.makedirs(d, mode=0o700, exist_ok=True)
        st = os.lstat(d)
        if st.st_uid != os.getuid() or not os.path.isdir(d) or os.path.islink(d):
            return None
        return d
    except OSError:
        return None


def _save_theme_cache(key, theme):
    d = _ensure_cache_dir()
    if not d:
        return
    tmp = os.path.join(d, "theme.%d" % os.getpid())
    dst = os.path.join(d, "theme")
    try:
        with open(tmp, "w") as f:
            f.write("%.3f\t%s\t%s\n" % (time.time(), key, theme))
        os.replace(tmp, dst)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def detect_theme():
    env = os.environ.get("TOP_THEME", "").lower()
    if env in PALETTES:
        return env
    if WATCH_MODE or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return _colorfgbg_theme() or "auto"
    key = _theme_key()
    cached = _load_theme_cache(key)
    if cached is not None:
        return cached
    lum = _query_bg_luminance()
    theme = ("light" if lum >= 0.5 else "dark") if lum is not None else (_colorfgbg_theme() or "auto")
    _save_theme_cache(key, theme)
    return theme


def init_palette(theme="auto"):
    global THEME, RED, GREEN, AMBER, CYAN, PURPLE, GRAY, QOS_FG
    THEME = theme if theme in PALETTES else "auto"
    p = PALETTES[THEME]
    RED, GREEN, AMBER = p["RED"], p["GREEN"], p["AMBER"]
    CYAN, PURPLE, GRAY = p["CYAN"], p["PURPLE"], p["GRAY"]
    QOS_FG = {
        "il-interactive": (RED,),
        "il": (CYAN,),
        "il-lo": (GREEN,),
        "il-cpu-long": (AMBER,),
        "normal": (AMBER,),
        "dev": (PURPLE,),
    }


init_palette("auto")
GPU_TYPE_ORDER = ["b200", "a100", "rtx8000", "2080ti", "titanxp"]
NODE_ABBREV = {"ampere": "a", "turing": "t", "hyperturing": "ht",
               "hyperion": "h", "blackwell": "bw"}
# SLURM gres names are lower-case identifiers; display them the way NVIDIA
# spells them (same string lengths, so column widths are unaffected).
GPU_TYPE_DISP = {"a100": "A100", "b200": "B200", "rtx8000": "RTX8000",
                 "2080ti": "2080Ti", "titanxp": "TitanXp"}


def disp_type(t):
    return GPU_TYPE_DISP.get(t, t)


def _find_bin(name):
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _has_bin(name):
    return _find_bin(name) is not None


def paint(s, *codes):
    if not USE_COLOR or not codes:
        return s
    return "\033[" + ";".join(str(c) for c in codes) + "m" + s + "\033[0m"


def vlen(s):
    return len(ANSI_RE.sub("", s))


def pad(s, n, right=False):
    """Pad to visible width n, ignoring ANSI sequences."""
    fill = " " * max(0, n - vlen(s))
    return (fill + s) if right else (s + fill)


def unit(s, u):
    """A number with its unit; the unit is grey so the digits stand out."""
    return s + paint(u, GRAY)


def qos_codes(q):
    return QOS_FG.get(q, QOS_DEFAULT_FG)


QOS_ORDER = ["il-interactive", "il", "il-lo", "il-cpu-long"]


def qos_split(pairs):
    """`(qos, n)` pairs -> "8 il-interactive, 4 il", inked per qos."""
    tot = {}
    for q, n in pairs:
        if n:
            tot[q] = tot.get(q, 0) + n
    if not tot:
        return ""
    qs = sorted(tot, key=lambda q: (QOS_ORDER.index(q) if q in QOS_ORDER
                                    else len(QOS_ORDER), q))
    return paint(", ", GRAY).join(
        "%d %s" % (tot[q], paint(q, *qos_codes(q))) for q in qs)


def run(cmd, timeout=20, inp=None):
    try:
        p = subprocess.run(cmd, input=inp, capture_output=True, text=True,
                           timeout=timeout, env=ENV)
        return p.returncode, p.stdout
    except Exception:
        return 1, ""


def pmap(fn, items, max_workers=16):
    if not items:
        return []
    if len(items) == 1:
        return [fn(items[0])]
    res = [None] * len(items)
    sem = threading.Semaphore(max_workers)

    def worker(i, x):
        try:
            res[i] = fn(x)
        finally:
            sem.release()

    threads = []
    for i, x in enumerate(items):
        sem.acquire()
        t = threading.Thread(target=worker, args=(i, x))
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    return res


def parse_mem(s):
    """SLURM TRES mem field ('140G', '100M', '2050000') -> bytes (base 1024)."""
    m = re.match(r"(\d+(?:\.\d+)?)\s*([KMGT]?)", s.strip())
    if not m:
        return None
    mult = {"": 2 ** 20, "K": 1024, "M": 2 ** 20, "G": 2 ** 30, "T": 2 ** 40}
    # bare number from tres-alloc mem is MB
    return float(m.group(1)) * mult[m.group(2)]


def parse_time(s):
    try:
        return datetime.datetime.strptime(s.strip(), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def natkey(name):
    m = re.match(r"([a-zA-Z]+)(\d*)", name)
    return (m.group(1), int(m.group(2) or 0)) if m else (name, 0)


def shorten(s, n):
    """Truncate in the middle, keeping both the prefix and the suffix."""
    if len(s) <= n:
        return s
    if n <= 1:
        return s[:n]
    keep = n - 1                       # room left once the ellipsis is placed
    tail = keep // 2                   # suffix is the more distinctive side
    head = keep - tail
    return s[:head] + "…" + (s[-tail:] if tail else "")


def short_node(n):
    m = re.match(r"([a-zA-Z]+)(\d*)", n)
    if not m:
        return n
    a, num = m.group(1), m.group(2)
    ab = NODE_ABBREV.get(a, a[:2])
    return ab + num


# --- data collection ---------------------------------------------------------
def available(state):
    return not any(x in state for x in
                   ("down", "drain", "drng", "resv", "maint", "fail", "boot", "unk"))


_TRES_GPU = re.compile(r"gres/gpu=(\d+)")
_TRES_CPU = re.compile(r"cpu=(\d+)")
_TRES_MEM = re.compile(r"mem=([0-9.]+[KMGT]?)")
_GRES_GPU = re.compile(r"gpu:([^:]+):(\d+)")
_SC_JOBID = re.compile(r"^JobId=(\S+)")
_SC_ARRID = re.compile(r"(?:^| )ArrayJobId=(\S+)")
_SC_FIELD = re.compile(
    r"(?:^| )(UserId|QOS|JobState|NodeList|NumNodes|AllocTRES|ReqTRES|OverSubscribe)=(\S*)"
)
_CG_JOB = re.compile(r"/job_(\d+)(?:/|$)")


def get_cluster_info():
    _, out = run(["sinfo", "-N", "-h", "-o", "%N|%G|%t|%C"])
    nodes, cpus = {}, {}
    for line in out.splitlines():
        p = line.split("|")
        if len(p) < 4:
            continue
        name, gres, state, cstr = p[0], p[1], p[2], p[3]
        if name not in cpus:
            f = cstr.split("/")
            if len(f) >= 4:
                try:
                    cpus[name] = dict(alloc=int(f[0]), idle=int(f[1]), total=int(f[3]))
                except ValueError:
                    pass
        if name not in nodes:
            gtype, gcnt = None, 0
            for g in gres.split(","):
                m = _GRES_GPU.match(g)
                if m:
                    gtype, gcnt = m.group(1), int(m.group(2))
                    break
            if gcnt:
                nodes[name] = dict(type=gtype, cap=gcnt, state=state)
    return nodes, cpus


def get_nodes():
    return get_cluster_info()[0]


def get_cpus():
    return get_cluster_info()[1]


_NLCACHE = {}


def _expand_hostlist(nl):
    parts, buf, depth = [], [], 0
    for ch in nl:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth < 0:
                return None
        if ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if depth != 0:
        return None
    parts.append("".join(buf))
    res = []
    for part in parts:
        if "[" not in part:
            if part:
                res.append(part)
            continue
        m = re.fullmatch(r"([^\[\]]*)\[([^\[\]]+)\]([^\[\]]*)", part)
        if not m:
            return None
        pre, body, suf = m.groups()
        for item in body.split(","):
            if "-" in item:
                a, b = item.split("-", 1)
                if not (a.isdigit() and b.isdigit()):
                    return None
                lo, hi = int(a), int(b)
                if lo > hi:
                    return None
                w = len(a) if a.startswith("0") and len(a) > 1 else 0
                for n in range(lo, hi + 1):
                    s = ("%0*d" % (w, n)) if w else str(n)
                    res.append(pre + s + suf)
            else:
                if not item.isdigit():
                    return None
                res.append(pre + item + suf)
    return res


def expand_nodes(nl):
    if nl in _NLCACHE:
        return _NLCACHE[nl]
    if not nl:
        r = []
    elif "[" in nl or "," in nl:
        r = _expand_hostlist(nl)
        if r is None:
            _, out = run(["scontrol", "show", "hostnames", nl])
            r = out.split()
    else:
        r = [nl]
    _NLCACHE[nl] = r
    return r


def _scontrol_batch(ids, max_workers=8):
    if not ids:
        return [], True
    nproc = min(max_workers, max(1, (len(ids) + 3) // 4))
    chunks = [ids[i::nproc] for i in range(nproc) if ids[i::nproc]]
    res = pmap(lambda ch: run(["scontrol", "-o"],
                              inp="\n".join("show job " + j for j in ch) + "\n",
                              timeout=15),
               chunks, max_workers=nproc)
    return [out for _, out in res], all(rc == 0 for rc, _ in res)


def _parse_scontrol_fields(line):
    i_uid = line.find(" UserId=")
    if i_uid < 0:
        return None
    i_cmd = line.find(" Command=", i_uid)
    mid = line[i_uid + 1:i_cmd if i_cmd >= 0 else len(line)]
    d = {}
    for k, v in _SC_FIELD.findall(mid):
        d.setdefault(k, v)
    return d


def _parse_scontrol_running(outs):
    parsed = {}
    for out in outs:
        for line in out.splitlines():
            if not line.startswith("JobId="):
                continue
            m_id = _SC_JOBID.match(line)
            if not m_id:
                continue
            jid = m_id.group(1)
            if jid in parsed:
                continue
            d = _parse_scontrol_fields(line)
            if not d or d.get("JobState") != "RUNNING":
                continue
            tres = d.get("AllocTRES", "")
            mg = _TRES_GPU.search(tres)
            mc = _TRES_CPU.search(tres)
            nn_s = d.get("NumNodes", "1").split("-", 1)[0]
            nl = d.get("NodeList", "")
            parsed[jid] = dict(
                user=d.get("UserId", "").split("(", 1)[0],
                qos=d.get("QOS", ""),
                nn=int(nn_s) if nn_s.isdigit() else 1,
                nodelist="" if nl == "(null)" else nl,
                gpu=int(mg.group(1)) if mg else 0,
                cpu=int(mc.group(1)) if mc else 0,
                excl=d.get("OverSubscribe", "OK").upper() not in ("OK", "YES", ""),
            )
    return parsed


def _get_running_squeue():
    _, out = run(["squeue", "-h", "-t", "R", "-O",
                  "UserName:|,QOS:|,NumNodes:|,NodeList:|,tres-alloc:|,OverSubscribe:|"])
    jobs = []
    for line in out.splitlines():
        f = line.split("|")
        if len(f) < 6:
            continue
        m = _TRES_GPU.search(f[4])
        c = _TRES_CPU.search(f[4])
        jobs.append(dict(user=f[0].strip(), qos=f[1].strip(),
                         nn=int(f[2].strip() or 1), nodelist=f[3].strip(),
                         gpu=int(m.group(1)) if m else 0,
                         cpu=int(c.group(1)) if c else 0,
                         excl=f[5].strip().upper() not in ("OK", "YES", "")))
    return jobs


def get_running(my_ready=None, shared=None):
    rc, out = run(["squeue", "-h", "-t", "R", "--only-job-state", "-O", "JobArrayID:64"])
    if rc != 0:
        return _get_running_squeue()
    ids = out.split()
    if len(ids) > 1000:
        return _get_running_squeue()
    seen = {}
    my_ids = set()
    if my_ready is not None:
        my_ready.wait()
        for j in shared.get("my_run", ()):
            seen[j["jobid"]] = j
        my_ids = shared.get("my_ids", set())
    rem = [j for j in ids if j not in my_ids]
    if rem:
        outs, all_ok = _scontrol_batch(rem)
        parsed = _parse_scontrol_running(outs)
        if not parsed and not all_ok:
            return _get_running_squeue()
        for jid, rec in parsed.items():
            seen.setdefault(jid, rec)
    return list(seen.values())


def _fill_pending_details(recs):
    want = {r["jobid"] for r in recs if r["jobid"]}
    outs, _ = _scontrol_batch(sorted(want))
    details = {}
    for out in outs:
        for line in out.splitlines():
            if not line.startswith("JobId="):
                continue
            m_id = _SC_JOBID.match(line)
            d = _parse_scontrol_fields(line)
            if not m_id or not d:
                continue
            tres = dict(kv.split("=", 1) for kv in d.get("ReqTRES", "").split(",") if "=" in kv)
            det = dict(
                mem=parse_mem(tres["mem"]) if "mem" in tres else None,
                cpu=int(tres.get("cpu", 0) or 0),
                gpu=int(tres.get("gres/gpu", 0) or 0),
                excl=d.get("OverSubscribe", "OK").upper() not in ("OK", "YES"),
            )
            m_arr = _SC_ARRID.search(line[:line.find(" UserId=")])
            for k in (m_id.group(1), m_arr.group(1) if m_arr else None):
                if k and k in want:
                    details[k] = det
    for r in recs:
        det = details.get(r["jobid"])
        if det:
            r["excl"] = det["excl"]
            r["cpu"] = det["cpu"] or r["cpu"]
            r["mem"] = det["mem"]
            r["gpu"] = det["gpu"] or r["cnt"]


def get_my_and_pending():
    _, out = run(["squeue", "-h", "-u", ME, "-t", "R,PD", "-O",
                  "StateCompact:|,JobID:|,JobArrayID:|,UserName:|,QOS:|,"
                  "NodeList:|,tres-alloc:|,OverSubscribe:|,StartTime:|,"
                  "tres-per-node:|,NumCPUs:|,NumNodes:|,Reason:|,Name:|"])
    my, my_running, my_ids, pend, need_detail = [], [], set(), [], []
    for line in out.splitlines():
        f = line.split("|")
        if len(f) < 14:
            continue
        state = f[0].strip()
        jid = f[1].strip()
        jaid = f[2].strip()
        user = f[3].strip()
        qos = f[4].strip()
        nl = f[5].strip()
        tres_s = f[6].strip()
        os_s = f[7].strip()
        st = f[8].strip()
        tpn = f[9].strip()
        ncpus = f[10].strip()
        nnodes = f[11].strip()
        reason = f[12].strip().strip("()")
        name = "|".join(f[13:]).strip().rstrip("|")
        excl = os_s.upper() not in ("OK", "YES", "")
        if state == "R":
            g = _TRES_GPU.search(tres_s)
            c = _TRES_CPU.search(tres_s)
            mem = _TRES_MEM.search(tres_s)
            nds = expand_nodes(nl) if nl else []
            gpu_n = int(g.group(1)) if g else 0
            cpu_n = int(c.group(1)) if c else 0
            my.append(dict(
                jobid=jid, qos=qos,
                nodes=nds, node=nds[0] if nds else "",
                gpu=gpu_n, cpu=cpu_n,
                mem=parse_mem(mem.group(1)) if mem else None,
                excl=excl, start=parse_time(st), name=name,
            ))
            my_running.append(dict(
                jobid=jid, user=user, qos=qos, nn=int(nnodes or 1), nodelist=nl,
                gpu=gpu_n, cpu=cpu_n, excl=excl,
            ))
            if jid:
                my_ids.add(jid)
            if jaid:
                my_ids.add(jaid)
        elif state == "PD":
            rest = tpn[len("gres/gpu:"):] if tpn.startswith("gres/gpu:") else ""
            if rest == "" or rest == "0":
                gtype, cnt = "cpu", 0
            elif rest.isdigit():
                gtype, cnt = "any", int(rest)
            else:
                t, _, c = rest.rpartition(":")
                gtype, cnt = t, int(c) if c.isdigit() else 1
            tres = dict(kv.split("=", 1) for kv in tres_s.split(",") if "=" in kv)
            rec = dict(
                user=user, qos=qos, type=gtype, cnt=cnt,
                excl=excl,
                eta=parse_time(st),
                cpu=int(tres.get("cpu", 0) or 0) or int(ncpus or 0),
                mem=parse_mem(tres["mem"]) if "mem" in tres else None,
                gpu=int(tres.get("gres/gpu", 0) or 0) or cnt,
                nn=int(nnodes or 1),
                jobid=jid, reason=reason, name=name,
            )
            if not tres and jid:
                need_detail.append(rec)
            pend.append(rec)
    if need_detail:
        _fill_pending_details(need_detail)
    return my, my_running, my_ids, pend


def get_my_jobs():
    return get_my_and_pending()[0]


def get_pending():
    return get_my_and_pending()[3]


def _self_cgroup_jobid():
    try:
        with open("/proc/self/cgroup") as f:
            m = _CG_JOB.search(f.read())
            return m.group(1) if m else None
    except OSError:
        return None


def _ru_usec():
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    r2 = resource.getrusage(resource.RUSAGE_CHILDREN)
    return int((r1.ru_utime + r1.ru_stime + r2.ru_utime + r2.ru_stime) * 1e6)


def _read_cg_usec(path):
    with open(path) as f:
        for ln in f:
            if ln.startswith("usage_usec "):
                return int(ln.split()[1])
    return None


def _read_local_mem(cg_dir):
    anon = mmax = None
    try:
        with open(cg_dir + "/memory.stat") as f:
            for ln in f:
                if ln.startswith("anon "):
                    anon = int(ln.split()[1])
                    break
    except OSError:
        pass
    try:
        with open(cg_dir + "/memory.max") as f:
            s = f.read().strip()
            if s.isdigit():
                mmax = int(s)
    except OSError:
        pass
    return anon, mmax


def _probe_srun(jid, node, want_gpu, extra_jids=(), prev_map=None):
    all_jids = [jid] + list(extra_jids)
    use_prev = bool(prev_map) and all(j in prev_map for j in all_jids)
    if use_prev:
        gpu_cmd = (
            'nvidia-smi --query-gpu=index,utilization.gpu,memory.used,'
            'memory.total,power.draw --format=csv,noheader,nounits 2>/dev/null\n'
        ) if want_gpu else ""
        snippet = (
            'C=/sys/fs/cgroup/system.slice/slurmstepd.scope\n'
            'S="$C/job_%s/step_${SLURM_STEP_ID}"\n'
            'JIDS="%s"\n'
            '%s'
            'T2=${EPOCHREALTIME:-$(date +%%s.%%N)}\n'
            'read -r _ S2 < "$S/cpu.stat" 2>/dev/null\n'
            'echo @CG\n'
            'echo "T2 $T2"\n'
            'echo "S2 $S2"\n'
            'for j in $JIDS; do\n'
            '  read -r _ u < "$C/job_$j/cpu.stat" 2>/dev/null && echo "U2 $j $u"\n'
            '  while read -r k v; do [ "$k" = anon ] && { echo "AN $j $v"; break; }; done < "$C/job_$j/memory.stat" 2>/dev/null\n'
            '  read -r mx < "$C/job_$j/memory.max" 2>/dev/null && echo "MX $j $mx"\n'
            'done\n'
        ) % (jid, " ".join(all_jids), gpu_cmd)
    else:
        gpu_block = (
            'sleep %.2f & sp=$!\n'
            'nvidia-smi --query-gpu=index,utilization.gpu,memory.used,'
            'memory.total,power.draw --format=csv,noheader,nounits 2>/dev/null\n'
            'wait $sp\n'
        ) % SAMPLE_SECS if want_gpu else 'sleep %.2f\n' % SAMPLE_SECS
        snippet = (
            'C=/sys/fs/cgroup/system.slice/slurmstepd.scope\n'
            'S="$C/job_%s/step_${SLURM_STEP_ID}"\n'
            'JIDS="%s"\n'
            'T1=${EPOCHREALTIME:-$(date +%%s.%%N)}\n'
            'read -r _ S1 < "$S/cpu.stat" 2>/dev/null\n'
            'U1=""\n'
            'for j in $JIDS; do read -r _ u < "$C/job_$j/cpu.stat" 2>/dev/null && U1="$U1 $j:$u"; done\n'
            '%s'
            'T2=${EPOCHREALTIME:-$(date +%%s.%%N)}\n'
            'read -r _ S2 < "$S/cpu.stat" 2>/dev/null\n'
            'echo @CG\n'
            'echo "T1 $T1"\n'
            'echo "T2 $T2"\n'
            'echo "S1 $S1"\n'
            'echo "S2 $S2"\n'
            'echo "U1$U1"\n'
            'for j in $JIDS; do\n'
            '  read -r _ u < "$C/job_$j/cpu.stat" 2>/dev/null && echo "U2 $j $u"\n'
            '  while read -r k v; do [ "$k" = anon ] && { echo "AN $j $v"; break; }; done < "$C/job_$j/memory.stat" 2>/dev/null\n'
            '  read -r mx < "$C/job_$j/memory.max" 2>/dev/null && echo "MX $j $mx"\n'
            'done\n'
        ) % (jid, " ".join(all_jids), gpu_block)
    _, out = run(["srun", "--jobid", jid, "--overlap", "--mem=0", "-D", "/tmp",
                  "-w", node, "--ntasks=1", "bash", "-c", snippet], timeout=30)
    if "@CG" not in out:
        if extra_jids:
            return _probe_srun(extra_jids[0], node, False, extra_jids[1:], prev_map)
        return {}, {}
    head, tail = out.split("@CG", 1)
    gpus = []
    for ln in head.splitlines():
        p = [x.strip() for x in ln.split(",")]
        if len(p) >= 5 and p[0].isdigit():
            try:
                gpus.append(dict(idx=int(p[0]), util=float(p[1]),
                                 mu=float(p[2]), mt=float(p[3]), pw=float(p[4])))
            except ValueError:
                pass
    t1 = t2 = s1 = s2 = None
    u1, u2, an, mx = {}, {}, {}, {}
    for ln in tail.splitlines():
        p = ln.split()
        if not p:
            continue
        tag = p[0]
        if tag == "T1" and len(p) >= 2:
            try:
                t1 = float(p[1])
            except ValueError:
                pass
        elif tag == "T2" and len(p) >= 2:
            try:
                t2 = float(p[1])
            except ValueError:
                pass
        elif tag == "S1" and len(p) >= 2 and p[1].isdigit():
            s1 = int(p[1])
        elif tag == "S2" and len(p) >= 2 and p[1].isdigit():
            s2 = int(p[1])
        elif tag == "U1":
            for tok in p[1:]:
                k, _, v = tok.partition(":")
                if v.isdigit():
                    u1[k] = int(v)
        elif tag == "U2" and len(p) >= 3 and p[2].isdigit():
            u2[p[1]] = int(p[2])
        elif tag == "AN" and len(p) >= 3 and p[2].isdigit():
            an[p[1]] = int(p[2])
        elif tag == "MX" and len(p) >= 3 and p[2].isdigit():
            mx[p[1]] = int(p[2])
    results = {}
    cg_next = {}
    for j in all_jids:
        cores = None
        if use_prev:
            if t2 is not None and j in u2:
                tp, up = prev_map[j]
                dt = t2 - tp
                if 0.05 <= dt <= CG_PREV_MAX and u2[j] >= up:
                    du = u2[j] - up
                    if j == jid and s2 is not None:
                        du = max(0, du - s2)
                    cores = du / 1e6 / dt
        else:
            dt = (t2 - t1) if (t1 is not None and t2 is not None and t2 > t1) else None
            step_du = (s2 - s1) if (s1 is not None and s2 is not None) else 0
            if dt is not None and j in u1 and j in u2:
                du = u2[j] - u1[j]
                if j == jid:
                    du = max(0, du - step_du)
                cores = du / 1e6 / dt
        if t2 is not None and j in u2:
            cg_next[j] = [t2, u2[j]]
        if j == jid or cores is not None or j in an or j in mx:
            results[j] = dict(
                node=node,
                gpus=gpus if (want_gpu and j == jid) else [],
                anon=an.get(j),
                mmax=mx.get(j),
                cores=cores,
            )
    return results, cg_next


def collect_node(task):
    job, node = task
    jid = job["jobid"]
    if not node:
        return None
    if job["gpu"] == 0 and node == LOCAL_HOST:
        cg = "/sys/fs/cgroup/system.slice/slurmstepd.scope/job_" + jid
        try:
            u1 = _read_cg_usec(cg + "/cpu.stat")
            t1 = time.monotonic_ns()
            if u1 is not None:
                time.sleep(SAMPLE_SECS)
                u2 = _read_cg_usec(cg + "/cpu.stat")
                t2 = time.monotonic_ns()
                anon, mmax = _read_local_mem(cg)
                cores = ((u2 - u1) / 1e6 / ((t2 - t1) / 1e9)) if (u2 is not None and t2 > t1) else None
                return dict(node=node, gpus=[], anon=anon, mmax=mmax, cores=cores)
        except OSError:
            pass
    return _probe_srun(jid, node, job["gpu"] > 0)[0].get(jid)


# --- user -> single character ------------------------------------------------
def assign_chars(users):
    order = ([ME] if ME in users else []) + sorted(u for u in users if u != ME)
    chars, used = {}, set()
    for u in order:
        if u == ME:  # my own glyph is upper-case, everyone else stays lower-case
            cand = [c.upper() for c in u] + list("@#$%&+=")
        else:
            cand = [c.lower() for c in u] + list("0123456789@#$%&+=")
        for ch in cand:
            if ch not in used:
                chars[u], _ = ch, used.add(ch)
                break
        else:
            chars[u] = "?"
    return chars, order


# --- rendering ---------------------------------------------------------------
def hum_gib(b):
    return b / 2 ** 30 if b is not None else None


def fmt_g(gib):
    return "%.1fT" % (gib / 1024) if gib >= 1024 else "%.0fG" % gib


def gutil_codes(u):
    return (GREEN,) if u >= 70 else (AMBER,) if u >= 30 else (RED,)


def vtrunc(s, n):
    """Truncate to visible width n, keeping ANSI sequences balanced."""
    if vlen(s) <= n:
        return s
    out, seen = [], 0
    for tok in re.split(r"(\033\[[0-9;]*m)", s):
        if tok.startswith("\033"):
            out.append(tok)
        elif seen < n:
            out.append(tok[:n - seen])
            seen += min(len(tok), n - seen)
    return "".join(out) + ("\033[0m" if USE_COLOR else "")


def wrap_items(L, prefix, items, width, gap=2):
    """Emit `prefix` + items, wrapping to continuation lines aligned under it."""
    ind = " " * vlen(prefix)
    line, first = prefix, True
    for it in items:
        add = ("" if first else " " * gap) + it
        if not first and vlen(line) + vlen(add) > width:
            L.append(line.rstrip())
            line, add = ind, it
        line += add
        first = False
    if line.strip():
        L.append(line.rstrip())


def pack_cells(L, cells, width, gap=3, indent=""):
    """Lay out equal-width cells in as many columns as fit, never wrapping.

    Leftover space is spread evenly over the inter-column gaps so the rows are
    justified to the full terminal width; every row uses the same gaps, so the
    columns stay aligned even on a short final row.
    """
    if not cells:
        return
    avail = max(1, width - len(indent))
    cw = min(max(vlen(c) for c in cells), avail)
    cells = [pad(vtrunc(c, cw), cw) for c in cells]
    ncols = min(max(1, (avail + gap) // (cw + gap)), len(cells))
    slack = avail - ncols * cw - gap * (ncols - 1)
    gaps = [gap + slack // (ncols - 1) + (1 if i < slack % (ncols - 1) else 0)
            for i in range(ncols - 1)] if ncols > 1 else []
    for i in range(0, len(cells), ncols):
        row = cells[i:i + ncols]
        line = indent + "".join(c + " " * (gaps[k] if k < len(gaps) else 0)
                                for k, c in enumerate(row))
        L.append(line.rstrip())


def fit_cell_width(cells, width, indent=0, gap=3, sep=COL_GAP_MIN):
    """Widest a cell may grow to without disturbing the column layout.

    The number of outer columns is taken from `cells` as they are now; the
    answer is how wide each of those columns may become while still leaving
    `sep` blanks between them (or filling the line, with a single column).
    """
    avail = max(1, width - indent)
    cw = max(vlen(c) for c in cells)
    ncols = min(max(1, (avail + gap) // (cw + gap)), len(cells))
    return avail if ncols == 1 else (avail - sep * (ncols - 1)) // ncols


def grid_lines(L, head, cells, width, indent="    ", gap=3, lead_w=None):
    """A label on the left, its cells tiled in a fixed grid to the right.

    Columns are never justified, so the rows stay aligned however few cells the
    last one holds; the label takes as few leading columns as it needs, and the
    grid wraps underneath it.

    `lead_w` overrides that with a fixed left column, so the grid can be lined
    up with a neighbouring section that puts the same label there.
    """
    if not cells:
        L.append(indent + head)
        return
    cw = max(vlen(c) for c in cells)
    step = cw + gap
    if lead_w is not None and lead_w + cw <= width:
        k = max(1, (width - lead_w + gap) // step)
        first = True
        while cells:
            row, cells = cells[:k], cells[k:]
            line = (pad(head, lead_w) if first else " " * lead_w)
            L.append((line + (" " * gap).join(pad(c, cw) for c in row)).rstrip())
            first = False
        return
    k = max(1, (width - len(indent) + gap) // step)
    if k == 1:                       # no room beside the label at all
        L.append("  " + head)
        lead = 0
    else:
        lead = max(1, min(k - 1, -(-(vlen(head) + 2 - len(indent)) // step)))
    first = lead > 0
    while cells:
        start = lead if first else 0
        row, cells = cells[:k - start], cells[k - start:]
        line = ("  " + pad(head, start * step + len(indent) - 2) if first
                else indent)
        line += (" " * gap).join(pad(c, cw) for c in row)
        L.append(line.rstrip())
        first = False


def render(nodes, running, my, pending, cpus, width):
    L = []

    # attribute running GPUs to (node, user, qos)
    counts = {}          # node -> {(user, qos, exclusive): n}
    used_type = {}       # gpu type -> n used
    for j in running:
        if j["gpu"] <= 0:
            continue
        nds = expand_nodes(j["nodelist"])
        if not nds:
            continue
        per = max(1, j["gpu"] // max(1, len(nds)))
        for nd in nds:
            if nd not in nodes:
                continue
            counts.setdefault(nd, {})
            key = (j["user"], j["qos"], j["excl"])
            counts[nd][key] = counts[nd].get(key, 0) + per
            used_type[nodes[nd]["type"]] = used_type.get(nodes[nd]["type"], 0) + per

    # cpus are counted for every running job, so cpu-only users show up too
    user_cpu = {}
    for j in running:
        user_cpu[j["user"]] = user_cpu.get(j["user"], 0) + j["cpu"]
    users = {k[0] for nd in counts for k in counts[nd]} | set(user_cpu)
    chars, order = assign_chars(users)

    # ---- qos colour key: shown on the gpus section header. The cluster-wide
    # split of the gpus in use doubles as the key, since each count is inked
    # with its own qos; the italic marker still needs spelling out.
    now = datetime.datetime.now()
    split = qos_split([(k[1], n) for nd in counts for k, n in counts[nd].items()])
    swatches = paint(", ", GRAY).join(
        ([split] if split else [paint(q, *qos_codes(q)) for q in QOS_ORDER])
        + [paint("exclusive", ITALIC)]     # the marker shown in its own style
    )

    # ---- totals per gpu type ----
    total_type = {}
    for n in nodes:
        total_type[nodes[n]["type"]] = total_type.get(nodes[n]["type"], 0) + nodes[n]["cap"]
    tt = sorted(total_type, key=lambda t: (GPU_TYPE_ORDER.index(t)
                if t in GPU_TYPE_ORDER else len(GPU_TYPE_ORDER), t))
    def free_cells(rows):
        """rows: [(label, free, total)] -> cells with columns aligned in-section."""
        # key right-aligned; both sides of the slash right-aligned, as in the
        # "my cpus"/"my gpus" sections
        if not rows:
            return []
        lw = max(len(r[0]) for r in rows)
        nw = max(len(str(r[1])) for r in rows)
        dw = max(len(str(r[2])) for r in rows)
        return [pad(paint("%*s" % (lw, r[0]), GRAY), lw, right=True) + " "
                + pad(str(r[1]) if r[1] > 0 else paint(str(r[1]), RED), nw, right=True)
                + "/" + pad(paint(str(r[2]), GRAY), dw, right=True) for r in rows]

    rows = []
    tot_all = used_all = 0
    for t in tt:
        u = used_type.get(t, 0)
        tot_all += total_type[t]
        used_all += u
        rows.append((disp_type(t), total_type[t] - u, total_type[t]))
    sec_gpus_free = L = []
    L.append(paint("free gpus", 1) + " " + paint("(", GRAY)
             + "%d" % (tot_all - used_all)
             + paint("/%d)" % tot_all, GRAY))
    pack_cells(L, free_cells(rows), width, gap=2, indent="  ")

    # ---- free cpus, broken down by node family ----
    fam_idle, fam_tot = {}, {}
    for n, c in cpus.items():
        fam = natkey(n)[0]
        fam_idle[fam] = fam_idle.get(fam, 0) + c["idle"]
        fam_tot[fam] = fam_tot.get(fam, 0) + c["total"]
    sec_cpus_free = L = []
    if fam_tot:
        crows = [(f, fam_idle[f], fam_tot[f])
                 for f in sorted(fam_tot, key=lambda f: (-fam_tot[f], f))]
        L.append(paint("free cpus", 1) + " " + paint("(", GRAY)
                 + "%d" % sum(fam_idle.values())
                 + paint("/%d)" % sum(fam_tot.values()), GRAY))
        pack_cells(L, free_cells(crows), width, gap=2, indent="  ")

    # ---- user legend with per-user GPU breakdown (me first, then most-used) ----
    user_gpu, user_type = {}, {}
    for nd in counts:
        t = nodes[nd]["type"]
        for (u, _q, _x), n in counts[nd].items():
            user_gpu[u] = user_gpu.get(u, 0) + n
            ut = user_type.setdefault(u, {})
            ut[t] = ut.get(t, 0) + n
    # ordered by resource usage: gpus first, then cpus (me included, no special case)
    leg_order = sorted(order, key=lambda u: (-user_gpu.get(u, 0), -user_cpu.get(u, 0), u))
    name_w = max([len(u) for u in leg_order] or [0])
    splits = {}
    for u in leg_order:
        bd = user_type.get(u, {})
        # always the per-type breakdown, never a bare total
        splits[u] = " ".join(unit("%d" % bd[t], "×" + disp_type(t)) for t in sorted(
            bd, key=lambda t: (GPU_TYPE_ORDER.index(t) if t in GPU_TYPE_ORDER
                               else len(GPU_TYPE_ORDER), t)))
    leg = []
    for u in leg_order:
        # only the glyph is bold for me; the name stays dim like everyone else's
        leg.append(paint(chars[u], 1) if u == ME else chars[u])
        # cpus run inline with the gpu breakdown, not in a column of their own
        leg[-1] += (paint("=%-*s" % (name_w, u), GRAY) + " "
                    + " ".join(filter(None, [splits[u], unit("%d" % user_cpu.get(u, 0), "c")])))
    sec_users = L = []
    if leg:
        L.append(paint("users", 1))
        pack_cells(L, leg, width, indent="  ")

    # ---- gpu map, packed into columns ----
    label_w = max([len(short_node(n)) for n in nodes] or [1])
    type_w = max([len(disp_type(nodes[n]["type"])) for n in nodes] or [1])
    glyph_w = max([nodes[n]["cap"] for n in nodes] or [0])
    nlist = sorted(nodes, key=lambda n: ((GPU_TYPE_ORDER.index(nodes[n]["type"])
              if nodes[n]["type"] in GPU_TYPE_ORDER else len(GPU_TYPE_ORDER),) + natkey(n)))

    def node_cell(n):
        nd = nodes[n]
        cap = nd["cap"]
        avail = available(nd["state"])
        g, drawn = "", 0
        items = sorted(counts.get(n, {}).items(),
                       key=lambda kv: (kv[0][0] != ME, kv[0][0], kv[0][1]))
        for (u, q, x), c in items:
            for _ in range(c):
                if drawn >= cap:
                    break
                g += paint(chars.get(u, "?"),
                           *(qos_codes(q) + ((1,) if u == ME else ())
                             + ((ITALIC,) if x else ())))
                drawn += 1
        free_ch, free_codes = (".", (GRAY,)) if avail else ("x", (RED,))
        g += "".join(paint(free_ch, *free_codes) for _ in range(cap - drawn))
        g += " " * (glyph_w - cap)
        return "%*s %s %s" % (label_w, short_node(n),
                              paint("%-*s" % (type_w, disp_type(nd["type"])), GRAY), g)

    sec_gpus = L = []
    ghead = paint("gpus", 1)                 # the key rides on this header line
    key = " " + paint("(", GRAY) + swatches + paint(")", GRAY)
    L.append(ghead + (key if vlen(ghead) + vlen(key) <= width else ""))
    pack_cells(L, [node_cell(n) for n in nlist], width, indent="  ")

    # ---- my jobs -------------------------------------------------------------
    # One cell per job, same layout for CPU-only and GPU jobs: name, node,
    # unified per-job CPU usage/memory, then one block per GPU it holds.
    sec_cpus_mine, sec_gpus_mine, sec_pending = [], [], []
    if my or pending:
        # running jobs oldest-first, then the queue
        jobs = sorted(my, key=lambda j: (j["start"] or now, j["name"]))
        labels, nodelbl = [], []
        for j in jobs:
            # kept whole here: the width they are shortened to is decided
            # once the rest of the cell is known (see "adaptive name column")
            labels.append(j["name"].rstrip("|"))
            nodelbl.append(",".join(short_node(n) for n in (j["nodes"] or [])))
        node_w = max([len(x) for x in nodelbl] or [1])
        # width of a single node name, used to prefix each GPU below its job
        gnode_w = max([len(short_node(n)) for j in jobs for n in (j["nodes"] or [])]
                      or [1])
        triples = list(zip(jobs, labels, nodelbl))
        # each section sizes its own name column: they are read one at a time,
        # and a cramped section has no business trimming a roomy one
        nw_run = nw_gpu = nw_pend = NAME_MAX
        run_w = max([vlen(fmt_dur((now - j["start"]).total_seconds()))
                     for j in jobs if j["start"]] or [1])
        want_w = max([len("%d×%s %dc %.0fG" % (p["gpu"], disp_type(p["type"]),
                                                 p["cpu"], hum_gib(p["mem"] or 0)))
                      for p in pending] or [0])
        # the reason sits in a column of its own, so the etas are padded
        eta_w = max([vlen(fmt_eta(p["eta"], now)) for p in pending] or [0])

        def num(s, hot=False):
            return paint(s, RED) if hot else s

        def job_alloc(j):
            live = j.get("live") or {}
            mx = live.get("mmax")
            return mx if (mx and mx < 2 ** 62) else j["mem"]

        # widths from the values that actually occur (same rule as the gpu rows)
        cu_nw = max([len("%.1f" % ((j.get("live") or {}).get("cores") or 0))
                     for j in jobs] or [1])
        cu_dw = max([len("%dc" % j["cpu"]) for j in jobs] or [1])
        cg_w = max([len("%dg" % j["gpu"]) for j in jobs] or [1])
        cm_nw = max([len("%.0f" % hum_gib((j.get("live") or {}).get("anon") or 0))
                     for j in jobs] or [1])
        cm_dw = max([len("%.0fG" % hum_gib(job_alloc(j) or 0)) for j in jobs] or [1])

        def cpu_block(j):
            live = j.get("live") or {}
            cores = live.get("cores")
            # denominators right-aligned, so the unit hugs its number
            cu = pad("%.1f" % cores if cores is not None else paint("?", GRAY), cu_nw,
                     right=True) + "/" + pad(paint("%dc" % j["cpu"], GRAY), cu_dw, right=True)
            alloc = job_alloc(j)
            if live.get("anon") is not None and alloc:
                hot = live["anon"] / alloc > 0.9
                mstr = "%.0f" % hum_gib(live["anon"])
                num = paint(mstr, RED) if hot else mstr
            else:
                num = paint("?", GRAY)
            den = (paint("%.0fG" % hum_gib(alloc), GRAY) if alloc
                   else paint("?", GRAY))
            cm = pad(num, cm_nw, right=True) + "/" + pad(den, cm_dw, right=True)
            # the gpu count is an allocation, not a live number: no numerator
            cg = pad(paint("%dg" % j["gpu"], GRAY), cg_w, right=True)
            return cg + " " + cu + " " + cm

        # column widths from the values that actually occur, no reserved slack
        allgp = [gp for j in jobs for _n, gp in ((j.get("live") or {}).get("gpus") or [])
                 if gp]
        gm_nw = max([len("%.0f" % (g["mu"] / 1024)) for g in allgp] or [1])
        gm_dw = max([len("%.0fG" % (g["mt"] / 1024)) for g in allgp] or [2])
        gp_w = max([len("%.0fW" % g["pw"]) for g in allgp] or [2])
        gu_w = max([len("%.0f%%" % g["util"]) for g in allgp] or [2])

        def gpu_block(nl, gp):
            # the node name prefixes every GPU, which also visually separates them
            head = paint("%*s " % (gnode_w, nl), GRAY)
            if gp is None:
                return head + pad(paint("?", GRAY), gu_w, right=True) + " " \
                    + pad(paint("?", GRAY), gm_nw, right=True) + "/" \
                    + pad(paint("?", GRAY), gm_dw, right=True) + " " \
                    + pad(paint("?", GRAY), gp_w, right=True)
            # the memory denominator is right-aligned, so G and W sit one apart
            mstr = "%.0f" % (gp["mu"] / 1024)
            mem = pad(paint(mstr, RED) if gp["mt"] and gp["mu"] / gp["mt"] > 0.9 else mstr,
                      gm_nw, right=True) + "/" \
                + pad(paint("%.0fG" % (gp["mt"] / 1024), GRAY), gm_dw, right=True)
            return "%s%s %s %s" % (head,
                                   pad(unit(paint("%.0f" % gp["util"],
                                                   *gutil_codes(gp["util"])), "%"),
                                       gu_w, right=True),
                                   mem, pad(unit("%.0f" % gp["pw"], "W"), gp_w, right=True))

        def job_name(j, nm, w):
            # bold and inked with the job's qos, italic when it holds nodes
            # exclusively -- the same italic marker the map uses
            codes = (1,) + qos_codes(j["qos"]) + ((ITALIC,) if j["excl"] else ())
            return pad(paint(shorten(nm, w), *codes), w)

        def cpu_cell(j, nm, nl):
            run_for = fmt_dur((now - j["start"]).total_seconds()) if j["start"] else "?"
            # the node is context, the runtime is a number worth reading
            return "%s %s %s %s" % (job_name(j, nm, nw_run),
                                    pad(paint(nl, GRAY), node_w, right=True),
                                    cpu_block(j),
                                    pad(run_for, run_w, right=True))

        def job_gpus(j):
            live = j.get("live") or {}
            # live gpus carry their own node; fall back to the job's first node
            return live.get("gpus") or [(j["node"], None)] * j["gpu"]

        def gpu_lines(L, j, nm):
            # the label sits in the same column the packed single-gpu cells
            # give it, so both kinds of row start their numbers together
            grid_lines(L, "  " + job_name(j, nm, nw_gpu),
                       [gpu_block(short_node(n), gp) for n, gp in job_gpus(j)],
                       width, gap=COL_GAP_MIN, lead_w=2 + nw_gpu + 1)

        def pend_cell(p, want):
            # same ink as running jobs; the qos is not repeated here
            codes = (1,) + qos_codes(p["qos"]) + ((ITALIC,) if p.get("excl") else ())
            return "%s %s  %s" % (
                pad(paint(shorten(p["name"], nw_pend), *codes), nw_pend),
                pad(" ".join(want), want_w), pad(fmt_eta(p["eta"], now), eta_w))

        gpu_triples = [x for x in triples if x[0]["gpu"] > 0]

        def single_cell(j, nm):
            gps = job_gpus(j)
            n, gp = gps[0] if gps else (j["node"], None)
            return job_name(j, nm, nw_gpu) + " " + gpu_block(short_node(n), gp)

        # ---- adaptive name column ---------------------------------------
        # Names are worth as much room as the layout can spare: measure a
        # section at the floor width, then give its name column all the slack
        # that is left once the outer columns keep COL_GAP_MIN blanks between
        # them. NAME_MAX is only a floor -- a cramped section never trims
        # below it, and each section is sized on its own.
        def fit_name(cells, want, indent, gap=3):
            # a cell is the name plus a fixed remainder, so whatever room the
            # column layout grants beyond that remainder is the name's
            if not cells:
                return NAME_MAX
            rest = max(vlen(c) for c in cells) - NAME_MAX
            room = fit_cell_width(cells, width, indent, gap) - rest
            return min(want, max(NAME_MAX, room))

        single_tri = [x for x in gpu_triples if len(job_gpus(x[0])) <= 1]
        nw_run = fit_name([cpu_cell(j, nm, nl) for j, nm, nl in triples],
                          max([len(nm) for _j, nm, _nl in triples] or [1]), 2)
        # multi-gpu jobs only wear the name as a label, so the packed
        # single-gpu cells are what the gpu section is sized on
        nw_gpu = fit_name([single_cell(j, nm) for j, nm, _nl in single_tri],
                          max([len(nm) for _j, nm, _nl in gpu_triples] or [1]), 2)
        # grid_lines never justifies, so its gap has to be the real one
        nw_pend = fit_name([pend_cell(p, [""]) for p in pending],
                           max([len(p["name"]) for p in pending] or [1]), 4,
                           gap=COL_GAP_MIN)

        # every running job appears under "my cpus" with its cpu usage; the ones
        # holding gpus appear again under "my gpus", there with gpu numbers only
        if triples:
            sec_cpus_mine.append(
                paint("my running", 1) + " " + paint("(", GRAY)
                + qos_split([(j["qos"], 1) for j, _nm, _nl in triples])
                + paint(")", GRAY))
            pack_cells(sec_cpus_mine, [cpu_cell(j, nm, nl) for j, nm, nl in triples],
                       width, indent="  ")

        if gpu_triples:
            sec_gpus_mine.append(
                paint("my gpus", 1) + " " + paint("(", GRAY)
                + qos_split([(j["qos"], j["gpu"]) for j, _nm, _nl in gpu_triples])
                + paint(")", GRAY))
            # multi-gpu jobs keep a grid of their own; single-gpu jobs are one
            # line each, so they are packed into columns together instead
            singles = []
            for j, nm, _nl in gpu_triples:
                if len(job_gpus(j)) <= 1:
                    singles.append(single_cell(j, nm))
                else:
                    gpu_lines(sec_gpus_mine, j, nm)
            pack_cells(sec_gpus_mine, singles, width, indent="  ")

        # queued jobs get a section of their own
        pend = sorted(pending, key=lambda p: (p["eta"] is None, p["eta"] or now))
        sec_pending.append(paint("my pending", 1) + " " + paint("(", GRAY)
                           + qos_split([(p["qos"], 1) for p in pend])
                           + paint(")", GRAY))
        # jobs waiting for the same thing belong together: the reason is the
        # label, its jobs tile beside it exactly as a job's gpus do
        groups = {}
        for p in pend:
            want = []
            if p["gpu"]:
                want.append(unit("%d" % p["gpu"], "×" + disp_type(p["type"])))
            want.append(unit("%d" % p["cpu"], "c"))
            if p["mem"]:
                want.append(unit("%.0f" % hum_gib(p["mem"]), "G"))
            why = p.get("reason") or ""
            why = "" if why.lower() in ("none", "null") else why
            groups.setdefault(why, []).append(pend_cell(p, want))
        why_w = max([len(w) for w in groups] or [0])
        for why, cells in groups.items():
            grid_lines(sec_pending, paint(pad(why, why_w), GRAY), cells,
                       width, gap=COL_GAP_MIN)
        # the header stays even when the queue is empty, so its absence is
        # never mistaken for the section having scrolled off
        if not pend:
            sec_pending.append("  " + paint("-", GRAY))

    L = []
    for sec in (sec_gpus, sec_gpus_mine, sec_pending, sec_cpus_mine,
                sec_gpus_free, sec_cpus_free, sec_users):
        if not sec:
            continue
        L += sec
    return L


def fmt_dur(secs):
    if secs is None:
        return "?"
    m = int(secs // 60)
    if m < 60:
        return "%dm" % m
    h, m = divmod(m, 60)
    if h < 24:
        return "%dh%02dm" % (h, m)
    d, h = divmod(h, 24)
    return "%dd%02dh" % (d, h)


def fmt_eta(dt, now):
    if dt is None:
        return paint("—", GRAY)
    m = int((dt - now).total_seconds() // 60)
    if m < 0:
        return "now"
    if m < 60:
        return "%dm" % m
    h, m = divmod(m, 60)
    if h < 24:
        return "%dh%02dm" % (h, m)
    d, h = divmod(h, 24)
    return "%dd%02dh%02dm" % (d, h, m)


def _my_sig(my, pending):
    return sorted([[j["jobid"], "R"] for j in my] + [[p["jobid"], "PD"] for p in pending])


def _read_snapshot():
    d = _cache_dir()
    if not d:
        return None
    try:
        import json
        with open(os.path.join(d, "snapshot.json")) as f:
            snap = json.load(f)
        if isinstance(snap, dict) and snap.get("v") == 2:
            return snap
    except Exception:
        pass
    return None


def _load_view(d):
    try:
        with open(os.path.join(d, "view")) as f:
            parts = f.read().strip().split("\t")
        if len(parts) == 2 and parts[0].isdigit() and parts[1] in PALETTES:
            return max(20, int(parts[0])), parts[1]
    except OSError:
        pass
    return max(20, term_width() - 1), THEME


def _save_view(d, width, theme):
    if not d:
        return
    dst = os.path.join(d, "view")
    want = "%d\t%s\n" % (width, theme)
    try:
        with open(dst) as f:
            if f.read() == want:
                return
    except OSError:
        pass
    tmp = os.path.join(d, "view.%d" % os.getpid())
    try:
        with open(tmp, "w") as f:
            f.write(want)
        os.replace(tmp, dst)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _write_screen_file(d, name, ts, width, use_color, theme, text):
    tmp = os.path.join(d, "%s.%d" % (name, os.getpid()))
    dst = os.path.join(d, name)
    hdr = "%.3f\t%d\t%d\t%s\t%s\n" % (ts, width, 1 if use_color else 0, theme, _script_stamp())
    try:
        with open(tmp, "w") as f:
            f.write(hdr)
            f.write(text)
            f.write("\n")
        os.replace(tmp, dst)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _render_with(nodes, running, my, pending, cpus, width, use_color, theme):
    global USE_COLOR
    old_c, old_t = USE_COLOR, THEME
    try:
        USE_COLOR = use_color
        if use_color:
            init_palette(theme)
        return "\n".join(render(nodes, running, my, pending, cpus, width))
    finally:
        USE_COLOR = old_c
        init_palette(old_t)


def _write_screens(d, ts, nodes, running, my, pending, cpus, has_live, width=None, theme=None):
    if not d:
        return
    vw, vt = _load_view(d)
    w = width if width is not None else vw
    t = theme if theme is not None else vt
    if has_live:
        _write_screen_file(d, "screen-1", ts, w, True, t,
                           _render_with(nodes, running, my, pending, cpus, w, True, t))
        _write_screen_file(d, "screen-0", ts, w, False, "auto",
                           _render_with(nodes, running, my, pending, cpus, w, False, "auto"))
    my_nl = [{k: v for k, v in j.items() if k != "live"} for j in my]
    _write_screen_file(d, "screen-n1", ts, w, True, t,
                       _render_with(nodes, running, my_nl, pending, cpus, w, True, t))
    _write_screen_file(d, "screen-n0", ts, w, False, "auto",
                       _render_with(nodes, running, my_nl, pending, cpus, w, False, "auto"))


def _ser_my(my):
    out = []
    for j in my:
        r = dict(j)
        r["start"] = r["start"].isoformat() if r.get("start") else None
        out.append(r)
    return out


def _deser_my(my, keep_live):
    out = []
    for j in my:
        r = dict(j)
        r["start"] = parse_time(r["start"]) if r.get("start") else None
        if not keep_live:
            r.pop("live", None)
        out.append(r)
    return out


def _ser_pending(pending):
    out = []
    for p in pending:
        r = dict(p)
        r["eta"] = r["eta"].isoformat() if r.get("eta") else None
        out.append(r)
    return out


def _deser_pending(pending):
    out = []
    for p in pending:
        r = dict(p)
        r["eta"] = parse_time(r["eta"]) if r.get("eta") else None
        out.append(r)
    return out


def _write_snapshot(d, nodes, running, my, pending, cpus, cg_next, has_live,
                    width=None, theme=None):
    if not d:
        return
    if not has_live:
        old = _read_snapshot()
        if old and old.get("has_live") and (time.time() - old.get("ts", 0)) < CACHE_TTL:
            return
    import json
    ts = time.time()
    payload = dict(
        v=2,
        ts=ts,
        has_live=has_live,
        nodes=nodes,
        cpus=cpus,
        running=running,
        my=_ser_my(my),
        pending=_ser_pending(pending),
        live={j["jobid"]: j["live"] for j in my if j.get("live")} if has_live else {},
        my_sig=_my_sig(my, pending),
        cg_prev=cg_next or {},
    )
    tmp = os.path.join(d, "snapshot.json.%d" % os.getpid())
    dst = os.path.join(d, "snapshot.json")
    try:
        with open(tmp, "w") as f:
            json.dump(payload, f, separators=(",", ":"))
        os.replace(tmp, dst)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    _write_screens(d, ts, nodes, running, my, pending, cpus, has_live, width, theme)


def _touch_cache():
    d = _ensure_cache_dir()
    if not d:
        return None
    p = os.path.join(d, "touch")
    try:
        os.utime(p, None)
    except OSError:
        try:
            with open(p, "w"):
                pass
        except OSError:
            pass
    return d


def _touch_mtime(d):
    try:
        return os.path.getmtime(os.path.join(d, "touch"))
    except OSError:
        return 0.0


def _daemon_pid(d):
    try:
        with open(os.path.join(d, "daemon.pid")) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def _poke_daemon(d):
    if not d:
        return
    pid = _daemon_pid(d)
    if pid:
        try:
            import signal
            os.kill(pid, signal.SIGUSR1)
        except OSError:
            pass


def _daemon_script():
    try:
        if os.path.isfile(__file__):
            return os.path.abspath(__file__)
    except OSError:
        pass
    return _find_bin("ilctop")


def _ensure_daemon(d):
    if not d or _daemon_pid(d) is not None:
        return
    script = _daemon_script()
    if not script:
        return
    try:
        subprocess.Popen(
            [sys.executable, script, "--_daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
            env=ENV,
        )
    except OSError:
        pass


def _collect_full(no_live, cg_prev=None):
    self_snap = None
    if not no_live:
        sjid = _self_cgroup_jobid()
        if sjid:
            cg = "/sys/fs/cgroup/system.slice/slurmstepd.scope/job_" + sjid
            try:
                u1 = _read_cg_usec(cg + "/cpu.stat")
                if u1 is not None:
                    self_snap = (sjid, cg, time.monotonic_ns(), u1, _ru_usec())
            except OSError:
                pass

    res = {}
    my_ready = threading.Event()
    live_threads = []
    live_res = {}
    local_snaps = []
    cg_next = {}
    cg_lock = threading.Lock()
    prev_by_node = {}
    if cg_prev:
        for jid, nmap in cg_prev.items():
            for nd, pair in nmap.items():
                prev_by_node.setdefault(nd, {})[jid] = pair

    def t_cluster():
        res["cluster"] = get_cluster_info()

    def t_my():
        try:
            my, my_run, my_ids, pend = get_my_and_pending()
            res["my"] = my
            res["my_run"] = my_run
            res["my_ids"] = my_ids
            res["pend"] = pend
        finally:
            my_ready.set()
        my = res.get("my", [])
        if not no_live and my:
            tasks = [(j, nd) for j in my for nd in (j["nodes"] or [])]
            res["tasks"] = tasks
            remote_gpu = {}
            remote_cpu = {}
            now_wall = time.time()
            local_prev = prev_by_node.get(LOCAL_HOST, {})
            for idx, (j, nd) in enumerate(tasks):
                if not nd:
                    continue
                jid = j["jobid"]
                if j["gpu"] == 0 and nd == LOCAL_HOST:
                    if jid in local_prev:
                        tp, up = local_prev[jid]
                        dt = now_wall - tp
                        if 0.2 <= dt <= CG_PREV_MAX:
                            cg = "/sys/fs/cgroup/system.slice/slurmstepd.scope/job_" + jid
                            try:
                                u2 = _read_cg_usec(cg + "/cpu.stat")
                                t2 = time.time()
                                if u2 is not None and u2 >= up and t2 > tp:
                                    anon, mmax = _read_local_mem(cg)
                                    cores = (u2 - up) / 1e6 / (t2 - tp)
                                    live_res[idx] = dict(node=LOCAL_HOST, gpus=[], anon=anon, mmax=mmax, cores=cores)
                                    with cg_lock:
                                        cg_next.setdefault(jid, {})[LOCAL_HOST] = [t2, u2]
                                    continue
                            except OSError:
                                pass
                    if self_snap and jid == self_snap[0]:
                        local_snaps.append((idx, jid, self_snap[1], self_snap[2], self_snap[3], True))
                        continue
                    cg = "/sys/fs/cgroup/system.slice/slurmstepd.scope/job_" + jid
                    try:
                        u1 = _read_cg_usec(cg + "/cpu.stat")
                        if u1 is not None:
                            local_snaps.append((idx, jid, cg, time.monotonic_ns(), u1, False))
                            continue
                    except OSError:
                        pass
                if j["gpu"] > 0:
                    remote_gpu.setdefault(nd, []).append((idx, jid))
                else:
                    remote_cpu.setdefault(nd, []).append((idx, jid))

            batches = []
            for nd, glst in remote_gpu.items():
                clst = remote_cpu.pop(nd, [])
                batches.append((nd, glst[0], True, clst))
                for item in glst[1:]:
                    batches.append((nd, item, True, []))
            for nd, clst in remote_cpu.items():
                batches.append((nd, clst[0], False, clst[1:]))

            sem = threading.Semaphore(32)
            for nd, (host_idx, host_jid), want_gpu, extras in batches:
                sem.acquire()
                nd_prev = prev_by_node.get(nd)

                def probe(node=nd, h_idx=host_idx, h_jid=host_jid, wg=want_gpu, ex=extras, pm=nd_prev):
                    try:
                        out_map, cgn = _probe_srun(h_jid, node, wg, [j for _, j in ex], pm)
                        live_res[h_idx] = out_map.get(h_jid)
                        for e_idx, e_jid in ex:
                            live_res[e_idx] = out_map.get(e_jid)
                        if cgn:
                            with cg_lock:
                                for j_k, pair in cgn.items():
                                    cg_next.setdefault(j_k, {})[node] = pair
                    finally:
                        sem.release()

                th = threading.Thread(target=probe)
                th.start()
                live_threads.append(th)

    def t_running():
        res["running"] = get_running(my_ready, res)

    th_c = threading.Thread(target=t_cluster)
    th_m = threading.Thread(target=t_my)
    th_r = threading.Thread(target=t_running)
    th_c.start()
    th_m.start()
    th_r.start()
    th_c.join()
    th_m.join()
    th_r.join()
    for th in live_threads:
        th.join()

    if local_snaps:
        latest_t1 = max(t1 for _, _, _, t1, _, _ in local_snaps)
        rem = SAMPLE_SECS - (time.monotonic_ns() - latest_t1) / 1e9
        if rem > 0:
            time.sleep(rem)
        ru2 = _ru_usec()
        ru1 = self_snap[4] if self_snap else ru2
        self_du = max(0, ru2 - ru1)
        for idx, jid, cg, t1, u1, is_self in local_snaps:
            try:
                u2 = _read_cg_usec(cg + "/cpu.stat")
                t2 = time.monotonic_ns()
                tw = time.time()
                anon, mmax = _read_local_mem(cg)
                cores = None
                if u2 is not None and t2 > t1:
                    du = u2 - u1
                    if is_self:
                        du = max(0, du - self_du)
                    cores = du / 1e6 / ((t2 - t1) / 1e9)
                    cg_next.setdefault(jid, {})[LOCAL_HOST] = [tw, u2]
                live_res[idx] = dict(node=LOCAL_HOST, gpus=[], anon=anon, mmax=mmax, cores=cores)
            except OSError:
                out_map, cgn = _probe_srun(jid, LOCAL_HOST, False)
                live_res[idx] = out_map.get(jid)
                if jid in cgn:
                    cg_next.setdefault(jid, {})[LOCAL_HOST] = cgn[jid]

    nodes, cpus = res["cluster"]
    running = res["running"]
    my = res["my"]
    pending = res["pend"]
    tasks = res.get("tasks", [])
    if not no_live and tasks:
        per_job = {}
        for idx, (j, _nd) in enumerate(tasks):
            r = live_res.get(idx)
            if r:
                per_job.setdefault(id(j), []).append(r)
        for j in my:
            rs = per_job.get(id(j))
            if not rs:
                continue
            cores = [r["cores"] for r in rs if r["cores"] is not None]
            anon = [r["anon"] for r in rs if r["anon"] is not None]
            mmax = [r["mmax"] for r in rs if r["mmax"] and r["mmax"] < 2 ** 62]
            j["live"] = dict(
                gpus=[(r["node"], gp) for r in rs for gp in r["gpus"]],
                cores=sum(cores) if cores else None,
                anon=sum(anon) if anon else None,
                mmax=sum(mmax) if mmax else None)
    return nodes, running, my, pending, cpus, cg_next


def _collect_hybrid(snap, no_live):
    res = {}

    def t_cluster():
        res["cluster"] = get_cluster_info()

    def t_my():
        res["mine"] = get_my_and_pending()

    th_c = threading.Thread(target=t_cluster)
    th_m = threading.Thread(target=t_my)
    th_c.start()
    th_m.start()
    th_c.join()
    th_m.join()
    nodes, cpus = res["cluster"]
    my, my_run, _my_ids, pending = res["mine"]
    running = [j for j in snap.get("running", ()) if j.get("user") != ME] + my_run
    if not no_live:
        live_map = snap.get("live") or {}
        for j in my:
            lv = live_map.get(j["jobid"])
            if lv:
                j["live"] = lv
    changed = _my_sig(my, pending) != snap.get("my_sig")
    return nodes, running, my, pending, cpus, changed


def collect(no_live, fresh=False, use_daemon=True, hybrid=False):
    d = _touch_cache() if use_daemon else _ensure_cache_dir()
    snap = _read_snapshot() if d else None
    now = time.time()
    age = (now - snap.get("ts", 0)) if snap else None
    if not fresh and snap and age <= CACHE_TTL and (no_live or snap.get("has_live")):
        if use_daemon:
            _ensure_daemon(d)
        if hybrid:
            nodes, running, my, pending, cpus, changed = _collect_hybrid(snap, no_live)
            if use_daemon and (changed or age > DAEMON_FAST_INTERVAL):
                _poke_daemon(d)
            return nodes, running, my, pending, cpus
        if use_daemon and age > 1.5:
            _poke_daemon(d)
        return (
            snap["nodes"],
            snap["running"],
            _deser_my(snap["my"], keep_live=not no_live),
            _deser_pending(snap["pending"]),
            snap["cpus"],
        )
    cg_prev = snap.get("cg_prev") if (snap and 0.25 <= age <= CG_PREV_MAX) else None
    nodes, running, my, pending, cpus, cg_next = _collect_full(no_live, cg_prev=cg_prev)
    _write_snapshot(d, nodes, running, my, pending, cpus, cg_next, has_live=not no_live)
    if use_daemon:
        _ensure_daemon(d)
    return nodes, running, my, pending, cpus


def run_daemon():
    import fcntl
    import signal

    d = _ensure_cache_dir()
    if not d:
        return
    lock_path = os.path.join(d, "daemon.lock")
    try:
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    pid_path = os.path.join(d, "daemon.pid")
    tmp_pid = os.path.join(d, "daemon.pid.%d" % os.getpid())
    try:
        with open(tmp_pid, "w") as f:
            f.write("%d\n" % os.getpid())
        os.replace(tmp_pid, pid_path)
    except OSError:
        pass
    try:
        os.nice(10)
    except OSError:
        pass

    script = _daemon_script()
    try:
        script_mtime = os.path.getmtime(script) if script else None
    except OSError:
        script_mtime = None

    wake = threading.Event()
    stop = [False]

    def on_wake(_sig, _frm):
        wake.set()

    def on_stop(_sig, _frm):
        stop[0] = True
        wake.set()

    signal.signal(signal.SIGUSR1, on_wake)
    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)

    snap = _read_snapshot()
    now = time.time()
    cg_prev = snap.get("cg_prev") if (snap and (now - snap.get("ts", 0)) <= CG_PREV_MAX) else None
    if _touch_mtime(d) == 0.0:
        _touch_cache()
    if snap and snap.get("has_live") and (now - snap.get("ts", 0)) < DAEMON_FAST_INTERVAL:
        wake.wait(DAEMON_FAST_INTERVAL - (now - snap.get("ts", 0)))

    try:
        while not stop[0]:
            if script and script_mtime is not None:
                try:
                    if os.path.getmtime(script) != script_mtime:
                        break
                except OSError:
                    break
            idle = time.time() - _touch_mtime(d)
            if idle > DAEMON_IDLE_EXIT:
                break
            wake.clear()
            try:
                nodes, running, my, pending, cpus, cg_next = _collect_full(False, cg_prev=cg_prev)
                cg_prev = cg_next
                _write_snapshot(d, nodes, running, my, pending, cpus, cg_next, has_live=True)
            except Exception:
                pass
            idle = time.time() - _touch_mtime(d)
            if idle > DAEMON_IDLE_EXIT:
                break
            wait_s = DAEMON_FAST_INTERVAL if idle < 60.0 else DAEMON_SLOW_INTERVAL
            if wake.is_set():
                time.sleep(0.3)
            else:
                wake.wait(wait_s)
    finally:
        try:
            with open(pid_path) as f:
                if f.read().strip() == str(os.getpid()):
                    os.unlink(pid_path)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def build(no_live, data=None, fresh=False):
    nodes, running, my, pending, cpus = collect(no_live, fresh=fresh) if data is None else data
    width = max(20, term_width() - 1)
    return render(nodes, running, my, pending, cpus, width)


def as_json(nodes, running, my, pending, cpus):
    """The same data as the screen, as records: nothing packed, inked or cut."""
    iso = lambda t: t.isoformat() if t else None
    gib = lambda b: round(b / 2 ** 30, 1) if b else None
    held = {}            # node -> {(user, qos, exclusive): gpus}
    users = {}           # user -> {cpus, gpus: {type: n}}
    for j in running:
        u = users.setdefault(j["user"], dict(cpus=0, gpus={}))
        u["cpus"] += j["cpu"]
        nds = [nd for nd in expand_nodes(j["nodelist"]) if nd in nodes]
        if j["gpu"] <= 0 or not nds:
            continue
        per = max(1, j["gpu"] // len(nds))
        for nd in nds:
            key = (j["user"], j["qos"], j["excl"])
            held.setdefault(nd, {})[key] = held.get(nd, {}).get(key, 0) + per
            t = nodes[nd]["type"]
            u["gpus"][t] = u["gpus"].get(t, 0) + per
    free = {}
    for nd, n in nodes.items():
        f = free.setdefault(n["type"], dict(free=0, total=0))
        f["total"] += n["cap"]
        if available(n["state"]):
            f["free"] += n["cap"] - sum(held.get(nd, {}).values())
    running_out = []
    for j in my:
        live = j.get("live") or {}
        running_out.append(dict(
            jobid=j["jobid"], name=j["name"], qos=j["qos"], nodes=j["nodes"],
            exclusive=j["excl"], start=iso(j["start"]),
            gpus=j["gpu"], cpus=j["cpu"], mem_gib=gib(j["mem"]),
            cpus_used=round(live["cores"], 1) if live.get("cores") is not None else None,
            mem_used_gib=gib(live.get("anon")),
            gpu_live=[dict(node=nd, index=g["idx"], util_pct=g["util"],
                           mem_used_gib=round(g["mu"] / 1024, 1),
                           mem_total_gib=round(g["mt"] / 1024, 1), power_w=g["pw"])
                      for nd, g in live.get("gpus", [])]))
    return dict(
        me=ME,
        free_gpus=free,
        nodes=[dict(node=nd, type=n["type"], gpus=n["cap"], state=n["state"],
                    available=available(n["state"]),
                    cpus_idle=cpus.get(nd, {}).get("idle"),
                    cpus_total=cpus.get(nd, {}).get("total"),
                    held=[dict(user=k[0], qos=k[1], exclusive=k[2], gpus=v)
                          for k, v in sorted(held.get(nd, {}).items())])
               for nd, n in sorted(nodes.items(), key=lambda kv: natkey(kv[0]))],
        users=users,
        running=running_out,
        pending=[dict(jobid=p["jobid"], name=p["name"], qos=p["qos"],
                      reason=p["reason"], eta=iso(p["eta"]), gpu_type=p["type"],
                      gpus=p["gpu"], cpus=p["cpu"], mem_gib=gib(p["mem"]),
                      nodes=p["nn"], exclusive=p["excl"]) for p in pending])


def _ssh_mux_path():
    sock = "/tmp/ilctop-ssh-%d-ilc" % os.getuid()
    if os.path.exists(sock):
        try:
            p = subprocess.run(
                ["ssh", "-O", "check", "-o", "ControlPath=" + sock, "ilc"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=3,
            )
            if p.returncode == 0:
                return sock
            os.unlink(sock)
        except OSError:
            pass
    try:
        p = subprocess.run(
            ["ssh", "-MNf", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "ControlPersist=300", "-o", "ControlPath=" + sock, "ilc"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10,
        )
        if p.returncode == 0 and os.path.exists(sock):
            return sock
    except Exception:
        pass
    return None


def run_remote(argv, capture=False):
    import shlex
    parts = [
        "ILCTOP_REMOTE=1",
        "COLUMNS=%d" % term_width(),
        "FORCE_COLOR=1" if USE_COLOR else "NO_COLOR=1",
        "TOP_THEME=%s" % THEME,
    ]
    args_str = (" " + " ".join(shlex.quote(a) for a in argv)) if argv else ""
    remote = "%s exec python3 -%s" % (" ".join(parts), args_str)
    cmd = ["ssh"]
    sock = _ssh_mux_path()
    if sock:
        cmd += ["-o", "ControlPath=" + sock]
    if not sys.stdin.isatty():
        cmd += ["-o", "BatchMode=yes"]
    cmd += ["ilc", "sh -c " + shlex.quote(remote)]
    with open(__file__, "rb") as f:
        return subprocess.run(cmd, stdin=f,
                              stdout=subprocess.PIPE if capture else None)


def parse_args(argv):
    if not argv:
        return None, False, False, False, False
    watch = None
    no_live = False
    as_j = False
    fresh = False
    daemon = False
    i = 0
    ok = True
    while i < len(argv):
        a = argv[i]
        if a in ("-n", "--no-live"):
            no_live = True
        elif a in ("-j", "--json"):
            as_j = True
        elif a in ("-f", "--fresh"):
            fresh = True
        elif a == "--_daemon":
            daemon = True
        elif a in ("-w", "--watch"):
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                try:
                    watch = float(argv[i + 1])
                    i += 1
                except ValueError:
                    watch = 5.0
            else:
                watch = 5.0
        else:
            ok = False
            break
        i += 1
    if ok:
        return watch, no_live, as_j, fresh, daemon
    import argparse
    ap = argparse.ArgumentParser(description="at-a-glance ILC cluster GPU/job view")
    ap.add_argument("-w", "--watch", nargs="?", type=float, const=5.0, default=None,
                    metavar="SEC", help="refresh every SEC seconds (default 5)")
    ap.add_argument("-n", "--no-live", action="store_true",
                    help="skip per-job srun probes (SLURM allocation view only, fast)")
    ap.add_argument("-j", "--json", action="store_true",
                    help="print the data as json, for scripts and agents")
    ap.add_argument("-f", "--fresh", action="store_true",
                    help="bypass cache and probe synchronously")
    ap.add_argument("--_daemon", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    return args.watch, args.no_live, args.json, args.fresh, args._daemon


def main():
    if _try_fast_screen(sys.argv[1:]):
        return

    watch, no_live, as_j, fresh, daemon = parse_args(sys.argv[1:])

    if daemon:
        if os.path.isdir("/dfs/user") and _has_bin("sinfo"):
            run_daemon()
        return

    if not (os.path.isdir("/dfs/user") and _has_bin("sinfo")):
        if USE_COLOR and not as_j:
            init_palette(detect_theme())
        if os.environ.get("ILCTOP_REMOTE"):
            sys.exit("ilctop: ILC cluster not found on remote host")
        rargs = ((["-n"] if no_live else [])
                 + (["--json"] if as_j else [])
                 + (["-f"] if fresh else []))
        try:
            if watch:
                sys.exit(run_remote(rargs + ["-w", str(watch)]).returncode)
            else:
                sys.exit(run_remote(rargs).returncode)
        except KeyboardInterrupt:
            pass
        return

    if as_j:
        import json
        print(json.dumps(as_json(*collect(no_live, fresh=fresh, hybrid=True)), indent=1))
        return

    d = _ensure_cache_dir()
    width = max(20, term_width() - 1)
    first_data = None
    if USE_COLOR:
        box = {}

        def bg():
            box["data"] = collect(no_live, fresh=fresh or bool(watch), use_daemon=not watch)

        th = threading.Thread(target=bg)
        th.start()
        init_palette(detect_theme())
        if d:
            _save_view(d, width, THEME)
        th.join()
        first_data = box["data"]
    elif d and not os.path.exists(os.path.join(d, "view")):
        _save_view(d, width, "auto")

    if watch:
        cg_prev = None
        try:
            while True:
                if first_data is not None:
                    out = "\n".join(render(*first_data, width))
                    first_data = None
                else:
                    nodes, running, my, pending, cpus, cg_next = _collect_full(no_live, cg_prev=cg_prev)
                    cg_prev = cg_next
                    _write_snapshot(d, nodes, running, my, pending, cpus, cg_next,
                                    has_live=not no_live, width=width, theme=THEME)
                    out = "\n".join(render(nodes, running, my, pending, cpus, width))
                sys.stdout.write("\033[H\033[2J" + out + "\n")
                sys.stdout.flush()
                time.sleep(watch)
        except KeyboardInterrupt:
            pass
    else:
        data = first_data if first_data is not None else collect(no_live, fresh=fresh)
        out = "\n".join(render(*data, width))
        if d:
            snap = _read_snapshot()
            ts = snap["ts"] if snap else time.time()
            fname = ("screen-n%d" if no_live else "screen-%d") % (1 if USE_COLOR else 0)
            _write_screen_file(d, fname, ts, width, USE_COLOR, THEME if USE_COLOR else "auto", out)
        print(out)


if __name__ == "__main__":
    main()
