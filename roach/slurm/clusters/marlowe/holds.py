"""marlowe-holds: the hold pool's holds (`roach.slurm.clusters.marlowe.pool`),
queued and running, and the three things done with one.

  marlowe-holds               live view: e restarts an idle hold's clock, t releases one
  marlowe-holds --plain       one snapshot (--json for scripts and agents)
  marlowe-holds pick KIND     claim an idle running hold and print its job id,
                              for `submit(..., inside=<id>)`
  marlowe-holds extend ID     USR2: restart the hold's idle clock
  marlowe-holds release ID    TERM a running hold (it waits for its step to
                              finish), cancel a waiting one; `<array>_[..]`
                              cancels an array's waiting holds

Runs anywhere: off Marlowe every command goes over `ssh marlowe`, like
`submit()`. A claim is a directory under `CLAIMS` named after the hold, so two
sessions picking at once never get the same one; it goes when the hold does.
"""

import argparse
import curses
import json
import shlex
import sys
import time
from datetime import datetime

from roach.slurm._submit import home
from roach.slurm.clusters.marlowe.pool import CLAIMS, CRON_LOG, KINDS, LOGS, ON_MARLOWE, slurm, slurm_env

KIND_NAMES = tuple(KINDS)
NAMES = ",".join(f"hold-pool-{k}" for k in KIND_NAMES)
# One round trip for the whole view, in sections: '#Q' the holds, '#S' every
# step of yours (a hold with a numbered step is busy), '#C' the claims, '#E'
# when each running hold's last step ended, '#I' each running hold's idle
# limit and USR2 handling (from its batch script) and last USR2 (from its log).
SNAPSHOT = f"""
echo '#T'; date +%s
echo '#Q'; squeue -h --me -n {NAMES} -o '%A|%i|%j|%T|%M|%L|%l|%N|%r|%S|%V|%b|%P|%a'
echo '#S'; squeue -h -s --me -o '%i|%j|%M'
echo '#C'; ls {home(CLAIMS)} 2>/dev/null
echo '#E'; ids=$(squeue -h --me -n {NAMES} -t R -o %i | paste -sd,); [ -n "$ids" ] && sacct -n -P -j "$ids" -o JobID,End
echo '#I'; for id in $(squeue -h --me -n {NAMES} -t R -o %A); do s=$(scontrol write batch_script $id - 2>/dev/null); echo "$id|$(grep -o -E 'last >= [0-9]+' <<< "$s" | grep -o -E '[0-9]+$')|$(grep -q -E 'trap .* USR2' <<< "$s" && echo y)|$(cat {home(LOGS)}/hold_pool-*_$id.out 2>/dev/null | grep -o -E 'USR2 at [0-9:]+' | tail -1 | cut -d' ' -f3)"; done
echo '#L'; tail -2 {CRON_LOG} 2>/dev/null
true
"""

# %A is a hold's own job id, what `submit(inside=)` and the claims use; %i is
# its label, `<array>_<task>` for an array's, which is what signals and
# cancels must name (an array's first task can carry the array's own id).
PICK = r"""
mkdir -p "$claims"
live=$(squeue -h -r --me -n "hold-pool-$kind" -o %A)
for c in "$claims"/*; do
    [[ -e $c ]] && ! grep -qx "$(basename "$c")" <<< "$live" && rmdir "$c"
done
while IFS='|' read -r id label; do
    [[ -n $id ]] || continue
    squeue -h -s -j "$label" -o %i | grep -q -E '\.[0-9]+$' && continue
    mkdir "$claims/$id" 2>/dev/null || continue
    echo "$id"
    exit 0
done < <(squeue -h --me -n "hold-pool-$kind" -t RUNNING -S -S -o "%A|%i")
echo "no idle running hold-pool-$kind" >&2
exit 1
"""

EXTEND = r"""
row=$(squeue -h -j "$id" -t RUNNING -o "%A|%i|%j" 2>/dev/null | awk -F'|' -v id="$id" '$1 == id' | head -1)
IFS='|' read -r _ label name <<< "$row"
[[ ${name:-} == hold-pool-* ]] || { echo "$id is not a running pool hold" >&2; exit 1; }
scontrol write batch_script "$label" - 2>/dev/null | grep -q -E "trap .* USR2" ||
    { echo "$label does not handle USR2 (it has no idle limit); USR2 would end it, not extend it" >&2; exit 1; }
scancel --signal=USR2 --batch "$label" && echo "$label: idle clock restarted"
"""

RELEASE = r"""
if [[ $id == *_\[* ]]; then
    master=${id%%_*}
    [[ $(squeue -h -j "$master" -o %j 2>/dev/null | head -1) == hold-pool-* ]] || { echo "$id is not a pool hold array" >&2; exit 1; }
    scancel -t PENDING "$master" && echo "$id: cancelled the array's waiting holds; its running holds stay"
    exit
fi
rows=$(squeue -h -j "$id" -o "%A|%i|%j|%T" 2>/dev/null | awk -F'|' -v id="$id" '$1 == id')
row=$(grep '|RUNNING$' <<< "$rows" | head -1)
[[ -n $row ]] || row=$(head -1 <<< "$rows")
IFS='|' read -r _ label name state <<< "$row"
[[ ${name:-} == hold-pool-* ]] || { echo "$id is not a pool hold (${name:-not in queue})" >&2; exit 1; }
if [[ $state == RUNNING ]]; then
    scancel --signal=TERM --batch "$label" && echo "$label: TERM sent to the hold; it releases once no job is running in it"
else
    scancel -t PENDING "$label" && echo "$label: cancelled (was $state)"
fi
"""


def pick(kind: str) -> str:
    return slurm(f"kind={shlex.quote(kind)}\nclaims={home(CLAIMS)}\n" + PICK).strip()


def extend(jid: str) -> str:
    return slurm(f"id={shlex.quote(jid)}\n" + EXTEND).strip()


def release(jid: str) -> str:
    return slurm(f"id={shlex.quote(jid)}\n" + RELEASE).strip()


def said(e: RuntimeError) -> str:
    """The last thing the remote command printed, not the whole script."""
    return str(e).strip().splitlines()[-1]


def run_remote() -> str:
    return slurm(SNAPSHOT)


def secs(t: str) -> int | None:
    if not t or t in ("INVALID", "UNLIMITED", "NOT_SET", "N/A"):
        return None
    d = 0
    if "-" in t:
        d, t = t.split("-")
    parts = [int(x) for x in t.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(d) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def epoch(t: str) -> int | None:
    if not t or t in ("N/A", "Unknown", "None"):
        return None
    return int(datetime.fromisoformat(t).timestamp())


def collect(kind: str | None = None) -> dict:
    sections, cur = {}, None
    for line in run_remote().splitlines():
        if line.startswith("#") and len(line) == 2:
            cur = line[1]
            sections[cur] = []
        elif cur and line.strip():
            sections[cur].append(line)
    now = int(sections.get("T", [str(int(time.time()))])[0])
    steps, ends = {}, {}
    for line in sections.get("S", []):
        sid, name, _ = line.split("|")
        job, _, step = sid.partition(".")
        if step.isdigit():
            steps.setdefault(job, []).append(name)
    for line in sections.get("E", []):
        sid, end = line.split("|")
        job, _, step = sid.partition(".")
        if step.isdigit() and epoch(end):
            ends[job] = max(ends.get(job, 0), epoch(end))
    claims = set(sections.get("C", []))
    limits, ext, usr2 = {}, set(), {}
    for line in sections.get("I", []):
        i, s, u, r = (line.split("|") + ["", "", ""])[:4]
        if s.isdigit():
            limits[i] = int(s)
        if u == "y":
            ext.add(i)
        if r:
            at = datetime.combine(datetime.fromtimestamp(now).date(), datetime.strptime(r, "%H:%M:%S").time())
            usr2[i] = int(at.timestamp()) - (86400 if at.timestamp() > now else 0)
    holds = []
    for line in sections.get("Q", []):
        jid, label, name, state, elapsed, left, limit, node, reason, start, submit, tres, part, acct = line.split("|")
        gpus = int(tres.rsplit(":", 1)[-1]) if "gpu" in tres else 0
        h = dict(id=jid, label=label, kind=name.removeprefix("hold-pool-"), gpus=gpus, partition=part, account=acct,
                 state=state, node=node or None, limit=limit, elapsed_s=secs(elapsed), left_s=secs(left),
                 submitted=submit, waited_s=now - epoch(submit) if epoch(submit) else None, reason=reason,
                 est_start=start if state == "PENDING" and start != "N/A" else None,
                 steps=steps.get(label, []), claimed=jid in claims, idle_s=None, idle_limit_s=limits.get(jid),
                 extendable=jid in ext, last_extended=datetime.fromtimestamp(usr2[jid]).isoformat() if jid in usr2 else None)
        if state == "RUNNING" and not h["steps"]:
            since = max(epoch(start) or now, ends.get(label, 0), usr2.get(jid, 0))
            h["idle_s"] = now - since
        if kind is None or h["kind"] == kind:
            holds.append(h)
    holds.sort(key=lambda h: (h["state"] != "RUNNING", h["kind"], -(h["left_s"] or 0), h["submitted"]))
    return dict(now=now, holds=holds, cron=sections.get("L", []))


def hm(s: int | None) -> str:
    if s is None:
        return "-"
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def work(h: dict) -> str:
    if h["state"] != "RUNNING":
        return "-"
    if h["steps"]:
        return "busy: " + ",".join(sorted(set(h["steps"])))
    tag = "claimed, " if h["claimed"] else ""
    left = f" (exits ~{hm(max(0, h['idle_limit_s'] - (h['idle_s'] or 0)))})" if h["idle_limit_s"] else ""
    ext = ", USR2 extends" if h["extendable"] else ""
    return f"{tag}idle {hm(h['idle_s'])}{left}{ext}"


COLS = [("ID", 16), ("KIND", 6), ("GPU", 3), ("PART", 7), ("STATE", 8), ("NODE", 5), ("RUN", 7), ("WALL LEFT", 9), ("WAITED", 7), ("EST START", 16), ("WORK / REASON", 40)]


def rows(data: dict) -> list[tuple[str, list[str]]]:
    out = []
    for h in data["holds"]:
        detail = work(h) if h["state"] == "RUNNING" else h["reason"]
        est = h["est_start"][5:16].replace("T", " ") if h["est_start"] else "-"
        running = h["state"] == "RUNNING"
        cells = [h["label"], h["kind"], str(h["gpus"]), h["partition"], h["state"][:8], h["node"] or "-",
                 hm(h["elapsed_s"]) if running else "-", hm(h["left_s"]) if running else "-",
                 hm(h["waited_s"]) if h["state"] == "PENDING" else "-", est, detail]
        tone = "busy" if h["steps"] else "idle" if running else "wait"
        out.append((tone, cells))
    return out


def summary(data: dict, kind: str | None) -> list[str]:
    lines = []
    for k in (kind,) if kind else KIND_NAMES:
        hs = [h for h in data["holds"] if h["kind"] == k]
        run = [h for h in hs if h["state"] == "RUNNING"]
        busy = sum(1 for h in run if h["steps"])
        ests = sorted(h["est_start"] for h in hs if h["est_start"])
        nxt = f", next est. start {ests[0][5:16].replace('T', ' ')}" if ests and not run else ""
        lines.append(f"{k}: {len(run)} running ({busy} busy, {len(run) - busy} idle), {len(hs) - len(run)} queued{nxt}")
    return lines


def fmt(cells: list[str]) -> str:
    return "  ".join(c.ljust(w) if i < len(COLS) - 1 else c for i, (c, (_, w)) in enumerate(zip(cells, COLS)))


def plain(data: dict, kind: str | None) -> str:
    out = [datetime.fromtimestamp(data["now"]).strftime("%Y-%m-%d %H:%M:%S") + " Marlowe hold pool", *summary(data, kind)]
    out.append(fmt([c for c, _ in COLS]))
    out += [fmt(cells) for _, cells in rows(data)]
    if data["cron"]:
        out.append("last cron: " + data["cron"][-1])
    return "\n".join(out)


def act(fn, jid: str) -> str:
    try:
        return fn(jid).splitlines()[-1]
    except RuntimeError as e:
        return said(e)


def short(kind: str) -> str:
    return kind.replace("gpu", "g").replace("batch", "b")


def tiny_header(data: dict, kind: str | None) -> str:
    parts = []
    for k in (kind,) if kind else KIND_NAMES:
        hs = [h for h in data["holds"] if h["kind"] == k]
        run = [h for h in hs if h["state"] == "RUNNING"]
        busy = sum(1 for h in run if h["steps"])
        ests = sorted(h["est_start"] for h in hs if h["est_start"])
        eta = f"~{ests[0][11:16]}" if ests and not run else ""
        parts.append(f"{short(k)} {busy}/{len(run) - busy} {len(hs) - len(run)}q{eta}")
    return datetime.fromtimestamp(data["now"]).strftime("%H:%M") + " " + " ".join(parts)


def tiny_row(h: dict) -> str:
    if h["steps"]:
        what = "busy " + ",".join(sorted(set(h["steps"])))
    else:
        rel = f">{hm(max(0, h['idle_limit_s'] - (h['idle_s'] or 0)))}" if h["idle_limit_s"] else ""
        what = f"idle {hm(h['idle_s'])} {rel}{' E' if h['extendable'] else ''}{' C' if h['claimed'] else ''}"
    return f"{h['label']} {short(h['kind'])} {h['node'] or '-':4} {what}"


def tui(stdscr, every: int, kind: str | None, tiny: bool = False) -> None:
    curses.curs_set(0)
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN, -1)
    curses.init_pair(2, curses.COLOR_YELLOW, -1)
    curses.init_pair(3, curses.COLOR_CYAN, -1)
    tone = {"busy": curses.color_pair(1), "idle": curses.color_pair(2), "wait": curses.color_pair(3)}
    stdscr.timeout(1000)
    data, err, last, sel, msg, confirm, top, page = None, None, 0.0, 0, "", None, 0, 1
    while True:
        if time.time() - last >= every:
            try:
                data, err = collect(kind), None
            except Exception as e:
                err = str(e)
            last = time.time()
        holds = data["holds"] if data else []
        if tiny:
            holds = [hd for hd in holds if hd["state"] == "RUNNING"]
        sel = max(0, min(sel, len(holds) - 1))
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        put = lambda y, s, a=0: y < h and stdscr.addnstr(y, 0, s, w - 1, a)
        y = 0
        if data and tiny:
            put(y, tiny_header(data, kind), curses.A_BOLD); y += 1
            page = max(1, h - y - 1)
            top = min(max(top, sel - page + 1), sel) if holds else 0
            for i, hd in enumerate(holds[top:top + page], start=top):
                t = "busy" if hd["steps"] else "idle"
                put(y, tiny_row(hd), tone[t] | (curses.A_REVERSE if i == sel else 0)); y += 1
            if not holds:
                put(y, "no hold running"); y += 1
        elif data:
            put(y, datetime.fromtimestamp(data["now"]).strftime("%H:%M:%S") + f"  Marlowe hold pool  (refresh {every}s)  up/down: select  e: extend (USR2)  t: terminate  r: refresh  q: quit", curses.A_BOLD); y += 1
            for line in summary(data, kind):
                put(y, line); y += 1
            put(y, fmt([c for c, _ in COLS]), curses.A_UNDERLINE); y += 1
            page = max(1, h - y - (3 if data["cron"] else 1))
            top = min(max(top, sel - page + 1), sel) if holds else 0
            for i, (t, cells) in list(enumerate(rows(data)))[top:top + page]:
                put(y, fmt(cells), tone[t] | (curses.A_REVERSE if i == sel else 0)); y += 1
            if data["cron"]:
                y += 1
                put(y, "last cron: " + data["cron"][-1]); y += 1
        if err:
            y += 1
            put(y, "error: " + err, curses.A_BOLD); y += 1
        if confirm:
            put(h - 1, f"terminate {confirm[0]}? y/N" if tiny else confirm[1], curses.A_BOLD)
        elif msg:
            put(h - 1, msg)
        elif tiny:
            put(h - 1, f"[{sel + 1}/{len(holds)}] jk e t r q" if holds else "r q", curses.A_DIM)
        elif holds:
            put(h - 1, f"[{sel + 1}/{len(holds)}]  PgUp/PgDn: page  Home/End (g/G): first/last", curses.A_DIM)
        stdscr.refresh()
        k = stdscr.getch()
        if confirm:
            if k == ord("y"):
                msg = act(release, confirm[0])
                last = 0.0
            elif k != -1:
                msg = "terminate: cancelled"
            if k != -1:
                confirm = None
            continue
        if k in (ord("q"), 27):
            return
        if k == ord("r"):
            last = 0.0
        elif k in (curses.KEY_DOWN, ord("j")):
            sel += 1
        elif k in (curses.KEY_UP, ord("k")):
            sel -= 1
        elif k == curses.KEY_NPAGE:
            sel += page
        elif k == curses.KEY_PPAGE:
            sel -= page
        elif k in (curses.KEY_HOME, ord("g")):
            sel = 0
        elif k in (curses.KEY_END, ord("G")):
            sel = len(holds) - 1
        elif k == ord("e") and holds:
            hd = holds[sel]
            if hd["state"] != "RUNNING":
                msg = f"{hd['id']}: not running, nothing to extend"
            elif not hd["extendable"]:
                msg = f"{hd['id']}: submitted before holds handled USR2; not extending (USR2 would end it)"
            else:
                msg = act(extend, hd["id"])
                last = 0.0
        elif k == ord("t") and holds:
            hd = holds[sel]
            what = ("TERM to the hold: it releases once no job is running in it" if hd["state"] == "RUNNING"
                    else "cancel the array's waiting holds (running ones stay)" if "[" in hd["label"]
                    else f"cancel the {hd['state'].lower()} hold")
            confirm = (hd["label"] if "[" in hd["label"] else hd["id"], f"terminate {hd['label']} ({hd['kind']}): {what}? [y/N]")


def main() -> None:
    p = argparse.ArgumentParser(prog="marlowe-holds", description="Marlowe hold pool: queued and running holds")
    p.add_argument("--json", action="store_true", help="one snapshot as JSON")
    p.add_argument("--plain", action="store_true", help="one snapshot as a table")
    p.add_argument("--kind", choices=KIND_NAMES, help="only this kind of hold")
    p.add_argument("--every", type=int, default=15, help="seconds between refreshes in the live view")
    p.add_argument("--tiny", action="store_true", help="live view small enough for a floating tmux pane")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("pick", help="claim an idle running hold, print its job id").add_argument("kind", choices=KIND_NAMES)
    sub.add_parser("extend", help="restart a running hold's idle clock (USR2)").add_argument("id")
    sub.add_parser("release", help="release a running hold, cancel a waiting one").add_argument("id")
    a = p.parse_args()
    if ON_MARLOWE:
        slurm_env()
    if a.cmd:
        try:
            print(pick(a.kind) if a.cmd == "pick" else extend(a.id) if a.cmd == "extend" else release(a.id))
        except RuntimeError as e:
            sys.exit(said(e))
    elif a.json:
        print(json.dumps(collect(a.kind), indent=1))
    elif a.plain or not sys.stdout.isatty():
        print(plain(collect(a.kind), a.kind))
    else:
        try:
            curses.wrapper(tui, a.every, a.kind, a.tiny)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
