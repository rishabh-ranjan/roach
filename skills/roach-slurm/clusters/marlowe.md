# Marlowe

Stanford's DGX H100 SuperPOD. `ClusterName=slurm` (not distinctive; the
submit host is what identifies it). Code: `roach.slurm.clusters.marlowe`
(`MARLOWE`, `H100`, `H100_PREEMPT`). Monitor:
[`scripts/marlowe-watch.sh`](../scripts/marlowe-watch.sh).

**Only on the human's instruction.** A submission goes to Marlowe when the
instruction names it, with the partition, account and node count the human
gave. There is no budget rule to apply and no tier to fill: `batch` spends a
metered GPU-hour allocation shared by the whole group, and how much of it a
sweep may take is the human's call every time.

## Remote

The session never runs on Marlowe. `MARLOWE.submit_host="marlowe"` makes
`submit()` and `Job.state` go over ssh, and every command on this page is
run the same way -- `ssh marlowe squeue -u ranjanr`, `ssh marlowe marlowetop`
(the dotfiles put slurm and `~/.local/bin` on PATH for non-interactive
shells). `$M` below is `ssh -o BatchMode=yes marlowe`. The host is
Duo-gated; ssh works non-interactively only through the ControlMaster in
`~/.ssh/config`. Check `ssh -O check marlowe` first: if there is no master,
ask the human to run `ssh marlowe true` once and continue. Never retry a
hanging ssh.

## Nodes and storage

31 identical nodes `n[01-31]`: 8 x H100-80G, 112 cores, 1950000M, 1 TB
`/dev/shm`. Every partition spans all of them.

| path | what | use for |
| --- | --- | --- |
| `~` = `/users/$USER` | shared NFS home, a dotfiles checkout, small quota | nothing of size |
| `~/scratch` -> `/scratch/m000137-pm07/$USER` | Lustre, the allocation's 5 T / 512 k inodes | logs, checkpoints, data, `~/.cache`, `~/roach_clones` |
| `/local_scratch/$USER.$SLURM_JOB_ID` | per-job dir on the node's 28 T NVMe, deleted by the epilog | `TMPDIR`, set by the env; nothing that outlives the job |
| `/tmp`, `/local` | the node's root disk, routinely full | never |

`~/roach_clones` is on Lustre. Measured on the first roach job there: the
first job at a commit spends ~2 min in `prepare:` (pixi install plus the rust
build), a later one seconds; a cold `import torch` on a node that has not
seen the environment is ~22 s (5 s warm), and `time_to_first_step` came 21 s
after the ranks started. Those are the expected gaps in a log, not stalls.

## Partitions

| partition | qos | account | max time | max nodes | preemption |
| --- | --- | --- | --- | --- | --- |
| `preempt` | `normal` | `marlowe-m000137` | 12 h | unlimited | requeued with 900 s grace whenever `batch`/`hero` wants the node; at most 96 GPUs per account |
| `batch` | `medium` | `marlowe-m000137-pm07` | 2 d | 16 | none; billed |
| `hero` | `large` | (none of ours) | 30 d | 31 | — |

A `pm07` job on `preempt` is still billed. `batch` does not preempt
`preempt` jobs of the same user any differently: a `preempt` job of yours is
requeued at any moment, **including after it has finished its work and
before the batch script exits** — `Restarts>0` with `PENDING` is a job that
will run again from its checkpoint, or from the top if it has none. Cancel
it if it is done.

The allocation is one pool, no per-user caps, first come first served:

```
$M sshare -A marlowe-m000137-pm07 -l -n -o Account,GrpTRESMins,GrpTRESRaw%200 | head -1   # gres/gpu= minutes: limit, used
```

`AssocGrpGRESMinutes` as a pending reason means the pool is spent.

## Read the cluster, every submission

```
$M squeue -u $USER -o "%.8i %.30j %.10P %.9T %.10M %R"        # yours, with reasons
$M sinfo -p batch -o "%P %D %C %t"                              # what is up
$M squeue -p batch,preempt -h -o "%P %T" | sort | uniq -c       # queue depth
$M scontrol show res                                            # maintenance reservations
$M sbatch --test-only -A marlowe-m000137-pm07 -p batch -N 1 --gpus=8 -c 112 -t 2-00:00:00 x.sh   # planned start
```

Both partitions are contended: an 8-GPU `batch` job has been quoted ~8 h out,
a `preempt` one ~12 h. Priority here is fair-share across projects; there is
no free card to find and nothing to promote between tiers. Rebalancing on
Marlowe is only: move a `preempt` job that keeps getting requeued to `batch`
**if the human said `batch` is allowed**, and cancel what is done.

## Resource shapes

The presets are whole nodes (`gpus="8"`, `cpus_per_task=14`, `exclusive=True`,
`mem=None` -> 1456000M via `DefMemPerCPU=13000`). `nodes=N` up to 16 on
`batch`. A smaller job is `dataclasses.replace(H100, gpus="1",
cpus_per_task=14, exclusive=False)`; the partition's default memory is then
13000M per cpu. `TaskPlugin=task/cgroup`, so `nproc` in a task is its
`cpus_per_task`. `ulimit -l` is unlimited by default. Internet works from
compute nodes.

## Hold pool

Marlowe's `preempt` priority is almost purely queue age (`PriorityWeightAge =
10M` over 7 days), so a standing hold pool (`roach.slurm.clusters.marlowe.pool`,
run every 5 minutes from cron on a login node) is how jobs get onto `preempt`
without waiting days every time.

**Whenever working on Marlowe, install (or verify) the standing `preempt` hold
pool first.** Check `pixi run marlowe-holds --plain`; if there is no `last
cron:` line, the timestamp is stale (>10 min old, e.g. after a login-node
reboot), or the pool has not been set up yet, run:

```
pixi run marlowe-pool install                # idempotent: installs/updates roach on Marlowe, sets up 5-min cron for preempt (1gpu, 8gpu), runs initial tick
```

The command runs locally over `ssh marlowe` (check `ssh -O check marlowe`
first), clones/updates `roach` under `~/scratch/marlowe-pool/roach` on Marlowe,
installs the crontab on the login node (removing any stale entry on another
login node), and runs an immediate tick so holds start aging right away.

**`batch8` is billed to the metered `batch` allocation and is NOT queued by
default.** Never pass `--with-batch` (and never run `marlowe-pool submit
batch8`) unless the human explicitly asks to queue the `batch8` pool:

```
pixi run marlowe-pool install --with-batch   # ONLY on explicit human request (metered batch8)
pixi run marlowe-pool install --remove       # stop the pool cron
```

To inspect and claim a running hold (all commands run locally over `ssh marlowe`):

```
pixi run marlowe-holds --plain               # every hold, running and waiting, with what is busy and last cron tick
id=$(pixi run marlowe-holds pick 8gpu)       # claims an idle one; exit 1 if none
```

then `submit(..., inside=$id)` with resources no larger than the hold's
(`8gpu`: 8 GPUs, 96 cpus, 1600G, shareable; `1gpu`: 1 GPU, 14 cpus). The
`preempt` kinds are requeue-prone like any `preempt` job; `batch8` is
billed. Holds that are busy, claimed by another session, or waiting are not
yours to use; do not manually release or re-cap pool holds without being asked.
