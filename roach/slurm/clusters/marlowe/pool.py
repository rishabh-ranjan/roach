import argparse
import contextlib
import dataclasses
import io
import os
import socket
import subprocess
import sys
from datetime import datetime

from roach.slurm import hold
from roach.slurm._submit import home, on_cluster
from roach.slurm.clusters.marlowe import H100, H100_PREEMPT, MARLOWE

REPO = "https://github.com/rishabh-ranjan/roach"
ON_MARLOWE = os.path.isdir("/marlowe")
CLUSTER = dataclasses.replace(MARLOWE, submit_host=None) if ON_MARLOWE else MARLOWE
ROOT = "~/scratch/marlowe-pool"
LOGS = f"{ROOT}/logs"
CLAIMS = f"{ROOT}/claims"
POOL_REPO = f"{ROOT}/roach"
CRON_HOST = f"{ROOT}/cron.host"
CRON_LOG = f"{home(ROOT)}/cron.log"
EXCLUDE = "n[01,15,26]"
MAX_SUBMIT = 250

KINDS = {
    "1gpu": dict(
        resources=dataclasses.replace(H100_PREEMPT, gpus="1", exclusive=False, exclude=EXCLUDE, time="1:00:00"),
        per_round=4,
        hours=set(range(24)),
        refill_when_empty=True,
        cap=96,
        idle_exit_secs=600,
    ),
    "8gpu": dict(
        resources=dataclasses.replace(
            H100_PREEMPT, exclusive=False, cpus_per_task=12, mem="1600G", exclude=EXCLUDE, time="4:00:00"
        ),
        array="0-15%1",
        idle_exit_secs=None,
    ),
    "batch8": dict(
        resources=dataclasses.replace(H100, exclude=EXCLUDE),
        per_round=1,
        hours={9},
        refill_when_empty=False,
        cap=2,
        idle_exit_secs=7200,
    ),
}
DEFAULT_KINDS = tuple(k for k, v in KINDS.items() if v["resources"].partition == "preempt")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def host() -> str:
    return socket.gethostname().split(".")[0]


def slurm(cmd: str) -> str:
    return on_cluster(CLUSTER, cmd)


def pending(kind: str) -> int:
    out = slurm(f"squeue -h -r --me -n hold-pool-{kind} -t PENDING -o %r")
    return sum(1 for reason in out.splitlines() if reason and "held" not in reason.lower())


def account_jobs(account: str) -> int:
    return len(slurm(f"squeue -h -r -A {account} -o %i").split())


def array_size(spec: str) -> int:
    return sum(int(b or a) - int(a) + 1 for a, _, b in (r.partition("-") for r in spec.split("%")[0].split(",")))


def submit(kind: str, why: str) -> int:
    k = KINDS[kind]
    name = f"pool-{kind}"
    if "array" in k:
        used = account_jobs(k["resources"].account)
        n = (MAX_SUBMIT - used) // array_size(k["array"])
        if n <= 0:
            return 0
        print(f"{now()} {name} ({why}): account {used}/{MAX_SUBMIT}, submitting {n} array(s) {k['array']}")
        for _ in range(n):
            hold(k["resources"], cluster=CLUSTER, name=name, log_root=LOGS,
                 idle_exit_secs=k["idle_exit_secs"], array=k["array"])
        return n
    w = pending(kind)
    if why == "empty" and w:
        return 0
    n = max(0, min(k["per_round"], k["cap"] - w))
    if n <= 0:
        return 0
    print(f"{now()} {name} ({why}): {w} waiting, cap {k['cap']}, submitting {n}")
    for _ in range(n):
        hold(k["resources"], cluster=CLUSTER, name=name, log_root=LOGS, idle_exit_secs=k["idle_exit_secs"])
    return n


def reap() -> int:
    names = ",".join(f"hold-pool-{kind}" for kind in KINDS)
    out = slurm(f"squeue -h -r --me -n {names} -t PENDING,REQUEUE_HOLD -o '%i|%T|%r'")
    ids = [i for i, state, reason in (line.split("|", 2) for line in out.splitlines() if line)
           if state == "REQUEUE_HOLD" or "held" in reason.lower()]
    if ids:
        slurm("scancel " + " ".join(ids))
        print(f"{now()} reaped {len(ids)} held: {' '.join(ids)}")
    return len(ids)


def tick(with_batch: bool) -> None:
    kinds = tuple(KINDS) if with_batch else DEFAULT_KINDS
    acted = reap() > 0
    t = datetime.now()
    for kind in kinds:
        k = KINDS[kind]
        try:
            if "array" in k:
                acted |= submit(kind, "array") > 0
            elif t.minute < 5 and t.hour in k["hours"]:
                acted |= submit(kind, "round") > 0
            elif k["refill_when_empty"]:
                acted |= submit(kind, "empty") > 0
        except RuntimeError as e:
            why = next((line for line in str(e).splitlines() if "error:" in line), str(e).splitlines()[0])
            print(f"{now()} pool-{kind}: submit FAILED: {why.strip()}")
            acted = True
    if not acted:
        print(f"{now()} tick ({host()}): {', '.join(kinds)} (idle)")


def crontab_with(current: str, line: str | None) -> str:
    keep = [x for x in current.splitlines() if "marlowe-pool" not in x]
    lines = keep + ([line] if line else [])
    return "\n".join(lines) + "\n" if lines else ""


def _set_crontab(line: str | None) -> None:
    listed = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    current = listed.stdout if listed.returncode == 0 else ""
    subprocess.run(["crontab", "-"], input=crontab_with(current, line), text=True, check=True)


def _clear_host_crontab(other: str) -> None:
    cmd = "(crontab -l 2>/dev/null | grep -v marlowe-pool || true) | crontab -"
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", other, cmd], check=True)


def install(with_batch: bool, remove: bool) -> None:
    if not ON_MARLOWE:
        if remove:
            script = f"""
set -euo pipefail
here=$(hostname -s)
(crontab -l 2>/dev/null | grep -v marlowe-pool || true) | crontab -
host_file="{home(CRON_HOST)}"
if [[ -f "$host_file" ]]; then
    other=$(tr -d '[:space:]' < "$host_file")
    if [[ -n "$other" && "$other" != "$here" ]]; then
        ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new "$other" '(crontab -l 2>/dev/null | grep -v marlowe-pool || true) | crontab -'
        echo "$other: removed the pool's cron line"
    fi
    rm -f "$host_file"
fi
echo "$here: removed the pool's cron line"
"""
        else:
            flag = " --with-batch" if with_batch else ""
            script = f"""
set -euo pipefail
export PATH="$HOME/.pixi/bin:$PATH"
[[ -d "$HOME/scratch" ]] || {{ echo "missing $HOME/scratch on $(hostname -s)" >&2; exit 1; }}
command -v pixi >/dev/null || {{ echo "missing pixi on $(hostname -s)" >&2; exit 1; }}
mkdir -p "{home(ROOT)}" "$HOME/scratch/.cache"
repo="{home(POOL_REPO)}"
if [[ -d "$repo/.git" ]]; then
    git -C "$repo" fetch --quiet origin main
    git -C "$repo" reset --hard --quiet origin/main
else
    git clone --quiet "{REPO}" "$repo"
fi
export XDG_CACHE_HOME="$HOME/scratch/.cache"
(cd "$repo" && pixi install >&2)
"$repo/.pixi/envs/default/bin/python" -m roach.slurm.clusters.marlowe.pool install{flag}
"""
        print(slurm(script), end="")
        return

    here = host()
    host_path = os.path.expandvars(home(CRON_HOST))
    log_path = os.path.expandvars(CRON_LOG)
    if os.path.exists(host_path):
        other = open(host_path).read().strip()
        if other and other != here:
            _clear_host_crontab(other)
            print(f"{other}: removed the pool's cron line")
    if remove:
        _set_crontab(None)
        if os.path.exists(host_path):
            os.remove(host_path)
        print(f"{here}: removed the pool's cron line")
        return

    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    flag = " --with-batch" if with_batch else ""
    line = f"*/5 * * * * {sys.executable} -m roach.slurm.clusters.marlowe.pool tick{flag} >> {CRON_LOG} 2>&1"
    _set_crontab(line)
    with open(host_path, "w") as f:
        f.write(here + "\n")
    print(f"{here}: {line}")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        tick(with_batch)
    out = buf.getvalue()
    if out:
        with open(log_path, "a") as f:
            f.write(out)
        print(out, end="")


def slurm_env() -> None:
    out = subprocess.run(["bash", "-c", f'. "{MARLOWE.site}" && echo "$SLURM_BIN" && echo "$SLURM_CONF"'],
                         capture_output=True, text=True, check=True).stdout.split("\n")
    os.environ["PATH"] = f"{out[0]}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    os.environ["SLURM_CONF"] = out[1]


def main() -> None:
    p = argparse.ArgumentParser(prog="marlowe-pool", description="the standing pool of roach holds on Marlowe")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick", help="what cron runs: reap held holds, top up preempt kinds")
    t.add_argument("--with-batch", action="store_true", help="also top up metered batch8 holds")
    s = sub.add_parser("submit", help="submit one round of a kind now")
    s.add_argument("kind", choices=KINDS)
    i = sub.add_parser("install", help="install roach and the 5-min pool cron on Marlowe")
    g = i.add_mutually_exclusive_group()
    g.add_argument("--with-batch", action="store_true", help="also queue metered batch8 holds")
    g.add_argument("--remove", action="store_true", help="remove the pool cron instead")
    a = p.parse_args()
    if ON_MARLOWE:
        slurm_env()
    if a.cmd == "tick":
        tick(a.with_batch)
    elif a.cmd == "submit":
        submit(a.kind, "round")
    else:
        install(a.with_batch, a.remove)


if __name__ == "__main__":
    main()
