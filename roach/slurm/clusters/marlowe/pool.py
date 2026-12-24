"""A standing pool of holds on Marlowe, so that a GPU is often already
allocated when work arrives: claim a running one with `marlowe-holds pick`
and `submit(..., inside=<its id>)`.

`marlowe-pool tick` runs from cron on one login node every five minutes
(`marlowe-pool cron` installs it). Each tick cancels the pool's holds that
slurm has held after repeated launch failures -- they would otherwise wait
forever and count as waiting -- then tops up every kind in `KINDS`. A kind
either submits a round of single holds (at the listed hours, and again
whenever none of it is waiting, up to `cap` waiting), or, with `array`,
submits whole job arrays whenever the base account has room for one.

Which kinds exist, how many and when is the human's call: `batch8` spends
the metered allocation every day it runs.
"""

import argparse
import dataclasses
import os
import socket
import subprocess
import sys
from datetime import datetime

from roach.slurm import hold
from roach.slurm._submit import home, on_cluster
from roach.slurm.clusters.marlowe import H100, H100_PREEMPT, MARLOWE

ON_MARLOWE = os.path.isdir("/marlowe")
CLUSTER = dataclasses.replace(MARLOWE, submit_host=None) if ON_MARLOWE else MARLOWE
ROOT = "~/scratch/marlowe-pool"
LOGS = f"{ROOT}/logs"
CLAIMS = f"{ROOT}/claims"
CRON_LOG = f"{home(ROOT)}/cron.log"
# n26 lacks libnvJitLink; n01 and n15 failed every hold's environment setup
# ("user env retrieval failed requeued held"), other users' jobs too.
EXCLUDE = "n[01,15,26]"
MAX_SUBMIT = 250  # MaxSubmitPA of qos `normal`: pending plus running jobs per account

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
        # 96 of the node's 112 cores and no --exclusive: a node that is
        # running a small cpu job can still take the hold.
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
"""Per kind: the shape, and when to submit it. Single holds: `per_round` at
each hour in `hours` (and whenever none is waiting, with
`refill_when_empty`), never more than `cap` waiting; `idle_exit_secs` is
`hold()`'s. `array`: sbatch's ``--array``, submitted whenever the account has
room for all of it -- every task is a job against `MAX_SUBMIT`, and a waiting
task keeps the array's age, so each hold that ends hands its node to the
next."""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def slurm(cmd: str) -> str:
    return on_cluster(CLUSTER, cmd)


def pending(kind: str) -> int:
    """Waiting holds of a kind; one that slurm has held will never start."""
    out = slurm(f"squeue -h -r --me -n hold-pool-{kind} -t PENDING -o %r")
    return sum(1 for reason in out.splitlines() if reason and "held" not in reason.lower())


def account_jobs(account: str) -> int:
    return len(slurm(f"squeue -h -r -A {account} -o %i").split())


def array_size(spec: str) -> int:
    return sum(int(b or a) - int(a) + 1 for a, _, b in (r.partition("-") for r in spec.split("%")[0].split(",")))


def submit(kind: str, why: str) -> None:
    k = KINDS[kind]
    name = f"pool-{kind}"
    if "array" in k:
        used = account_jobs(k["resources"].account)
        n = (MAX_SUBMIT - used) // array_size(k["array"])
        if n <= 0:
            return
        print(f"{now()} {name} ({why}): account {used}/{MAX_SUBMIT}, submitting {n} array(s) {k['array']}")
        for _ in range(n):
            hold(k["resources"], cluster=CLUSTER, name=name, log_root=LOGS,
                 idle_exit_secs=k["idle_exit_secs"], array=k["array"])
        return
    w = pending(kind)
    if why == "empty" and w:
        return
    n = max(0, min(k["per_round"], k["cap"] - w))
    print(f"{now()} {name} ({why}): {w} waiting, cap {k['cap']}, submitting {n}")
    for _ in range(n):
        hold(k["resources"], cluster=CLUSTER, name=name, log_root=LOGS, idle_exit_secs=k["idle_exit_secs"])


def reap() -> None:
    """Cancel the pool's holds that slurm has held: REQUEUE_HOLD after the
    restart limit, or a "... requeued held" reason after a launch failure."""
    names = ",".join(f"hold-pool-{kind}" for kind in KINDS)
    out = slurm(f"squeue -h -r --me -n {names} -t PENDING,REQUEUE_HOLD -o '%i|%T|%r'")
    ids = [i for i, state, reason in (line.split("|", 2) for line in out.splitlines() if line)
           if state == "REQUEUE_HOLD" or "held" in reason.lower()]
    if ids:
        slurm("scancel " + " ".join(ids))
        print(f"{now()} reaped {len(ids)} held: {' '.join(ids)}")


def tick() -> None:
    reap()
    t = datetime.now()
    for kind, k in KINDS.items():
        try:
            if "array" in k:
                submit(kind, "array")
            elif t.minute < 5 and t.hour in k["hours"]:
                submit(kind, "round")
            elif k["refill_when_empty"]:
                submit(kind, "empty")
        except RuntimeError as e:
            # One kind refused (the account's job limit, a closed partition)
            # must not starve the kinds after it.
            why = next((line for line in str(e).splitlines() if "error:" in line), str(e).splitlines()[0])
            print(f"{now()} pool-{kind}: submit FAILED: {why.strip()}")


def crontab_with(current: str, line: str | None) -> str:
    """`current` without any pool line (each logs under `ROOT`), plus `line`."""
    keep = [x for x in current.splitlines() if "marlowe-pool" not in x]
    return "\n".join(keep + ([line] if line else [])) + "\n"


def cron(remove: bool) -> None:
    """Install (or remove) the tick in this login node's crontab. Cron is per
    node: the pool runs where this ran, and a reboot of that node can drop it."""
    if not ON_MARLOWE:
        sys.exit("marlowe-pool cron: run this on a Marlowe login node")
    line = f"*/5 * * * * {sys.executable} -m roach.slurm.clusters.marlowe.pool tick >> {CRON_LOG} 2>&1"
    listed = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    current = listed.stdout if listed.returncode == 0 else ""
    os.makedirs(os.path.dirname(os.path.expandvars(CRON_LOG)), exist_ok=True)
    subprocess.run(["crontab", "-"], input=crontab_with(current, None if remove else line), text=True, check=True)
    print(f"{socket.gethostname()}: " + ("removed the pool's cron line" if remove else line))


def slurm_env() -> None:
    """Cron gives a bare environment: take slurm's location from the site file."""
    out = subprocess.run(["bash", "-c", f'. "{MARLOWE.site}" && echo "$SLURM_BIN" && echo "$SLURM_CONF"'],
                         capture_output=True, text=True, check=True).stdout.split("\n")
    os.environ["PATH"] = f"{out[0]}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    os.environ["SLURM_CONF"] = out[1]


def main() -> None:
    p = argparse.ArgumentParser(prog="marlowe-pool", description="the standing pool of roach holds on Marlowe")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick", help="what cron runs: reap held holds, top up every kind")
    s = sub.add_parser("submit", help="submit one round of a kind now")
    s.add_argument("kind", choices=KINDS)
    c = sub.add_parser("cron", help="install the tick in this login node's crontab")
    c.add_argument("--remove", action="store_true", help="remove it instead")
    a = p.parse_args()
    if ON_MARLOWE:
        slurm_env()
    if a.cmd == "tick":
        tick()
    elif a.cmd == "submit":
        submit(a.kind, "round")
    else:
        cron(a.remove)


if __name__ == "__main__":
    main()
