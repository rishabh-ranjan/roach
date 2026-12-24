# ILC

`ClusterName=ilc`. Submit from an ILC node (where `~` is `/lfs/local/0/$USER`);
the `ilc` login host has no `~/scratch` and is not a submit host.
Code: `roach.slurm.clusters.ilc` (`ILC`, `AMPERE`, `AMPERE_LO`, `BLACKWELL`).
Monitor: [`scripts/ilc-watch.sh`](../scripts/ilc-watch.sh).

Partition `il`, account `infolab`. Per-node NVMe at `/lfs/local/0` (the node
environment puts `HOME`, pixi, caches and `TMPDIR` there); `/dfs/user/$USER`
is shared across nodes and slow; secrets in `/dfs/user/$USER/.secrets`.

## Nodes

| nodes | cards each |
| --- | --- |
| `ampere1`-`ampere9` | 8 x a100 |
| `blackwell1` | 8 x b200 |
| `hyperturing1`-`hyperturing2` | 10 x rtx8000 |
| `turing1`-`turing3` | 10 x 2080ti |
| `hyperion1`, `hyperion3` | 3-4 x titanxp |

A `Resources` for a b200 pins `nodelist="blackwell1"`, so those jobs can only
ever run on that one node. Nothing pins the amperes. The scheduler treats a
node with a full local disk as healthy, so a job placed there starts and then
wedges: keep a known-bad node out with `Resources.exclude`.

### CPU-only work: partition `il-cpu`

Zero-gres jobs (LightGBM fits, featurizing, index builds) go to partition
`il-cpu`, qos `il-cpu`, account `infolab`: no per-user cap, 31d wall clock,
priority 100 with nothing else queued there (`il-cpu-long`, 90d, is capped at
8 cpus / 60G per user and is what a dev-node job holds). Under `il` a
zero-gres job is outside the GPU cap too, but it lands on the GPU nodes and
the interactive one: fifteen 16-cpu LightGBM jobs held all 252 cpus of
hyperturing1 for three hours (2026-08-27).

| node | cpus | memory | 2026-08-27 |
| --- | --- | --- | --- |
| `rambo` | 288 | 8.5T | set up, used |
| `furiosa` | 144 | 2T | set up, used |
| `trinity` | 144 | 6T | never set up; local disk 94% full |
| `madmax2`-`madmax4`, `madmax7` | 80 | 1T | never set up |
| `madmax1`, `madmax6` | 64-80 | 1T | down |

The GPU nodes (`hyperion1/3`, `hyperturing1/2`, `turing1-3`) are in the
partition as well; pick the set with `Resources.exclude` listing the others
(`nodelist` with several hosts and one node per job is a conflict). A first
job on a node that was never set up bootstraps it through the node
environment (dotfiles home, pixi, `~/scratch` link: ~8 min on furiosa before
the clone, then the env build) and works, but its slurm-level stdout is lost
until `~/scratch` exists, since slurm cannot open a log under a path that is
not there yet -- probe such a node with `-o /dfs/user/$USER/...`, and never
`mkdir -p` a log path under `/lfs/local/0/$USER/scratch` on it: a real
directory there makes every later job on that node die in the environment
check until it is removed by hand.

## Allocating a sweep

**The three qos tiers are a budget to spend, not a preference order over
cards.** Each cap is per user, counted across every job you have. Spend the
scarce, high-priority tiers on the fastest cards, then let the uncapped tier
take the rest. Fill in this order and stop when the sweep is placed:

| order | qos | budget | priority | wall | put it on |
| --- | --- | --- | --- | --- | --- |
| 1 | `il-interactive` | 2 gpus, any type | 1500 | 12h | **blackwell** — both of them |
| 2 | `il` | 10 gpus, **at most 2 b200** | 1000 | 7d | **2 blackwell, then ampere** for the other 8 |
| 3 | `il-lo` | uncapped (100) | 100 | 21d | ampere, and everything left over |

So a sweep's high-priority ceiling is **4 blackwell + 8 ampere = 12 jobs**;
job 13 onwards is `il-lo` and preemptible (GraceTime 300s). `il`'s two b200
are a separate sub-cap, not a slice of the ten — spending them costs 2 of the
10 as well.

**blackwell1 caps cpus per gpu at 34.** A job asking for more is rejected at
submit time (`36 CPUs for 1 b200 GPU(s) per node exceeds the limit of 34 CPUs
per GPU`), so a per-gpu task that wants a full slice asks for 34, and a
whole-node job scales it by the gpu count. Asking for node memory with
`--mem` breaks this a second way: the partition's `MaxMemPerCPU=10700M` makes
slurm raise the cpu count to cover the request, so `--mem=375000M` is rejected
as 36 cpus even when `cpus_per_task=34`. Request `mem_per_gpu` on blackwell
and leave `mem` unset.

**Priority buys the next card that frees, not a card.** A high-priority job
outranks every `il-lo` job in the queue, but it cannot take a card from a
running non-preemptible one — and `il` and `il-interactive` jobs are exactly
that. So before spending a tier on blackwell, check when a b200 will actually
free:

```
squeue -p il -h -t RUNNING -o "%u %b %M %l %q" | grep b200   # elapsed vs limit
```

Subtract elapsed from the limit for each of the 8 cards. If the soonest is
further out than the job itself would take on an ampere, **put the high tiers
on amperes instead** — a slower card now beats a faster card in four hours.
blackwell1 is one node of 8 shared with everyone, so this is the common case,
not the exception. Note it in the submit script when you do, with the numbers
you read.

Two other things that *are* reasons to place a job somewhere else:

- **Your own jobs holding the cap.** `il`'s ten count across all your sweeps,
  so a fine-tuning sweep already holding six leaves four here. Subtract what
  you hold before you spend.
- **A job that cannot resume having to fit the wall clock.** `il-interactive`
  is 12 hours and `il` is 7 days; a run that checkpoints resumes through both,
  one that does not restarts from the top. Do not put a 15-hour eval in a
  12-hour slot.
- **Retargeting a queued job across QOS tiers changes its wall-clock cap.**
  `scontrol update job <id> qos=il` on a job submitted with `il-lo`'s 21-day
  limit leaves it stuck on `QOSMaxWallDurationPerJobLimit` (`il` caps at 7
  days); update `timelimit=` in the same breath, to at most the target tier's
  MaxWall. Check the reason within a minute of any qos move.
- **Count the capped tier's claim in GPUs, running and pending together,
  before promoting into it.** A pending 8-gpu job already owns 8 of `il`'s
  ten; promoting a 1-gpu job on a job count (or on running GPUs alone) wedges
  it behind a full cap of long runners, where it waits longer than it would
  have on `il-lo`. A job found pending behind your own full cap while the
  uncapped tier has room is a move to undo, not to wait out.

### Always access the `il` queue via a hold

**Never submit a job directly to `qos="il"` — always take a 7-day `hold()`
first and run jobs against it with `submit(..., inside=<hold_id>)`.**

```python
from roach.slurm import hold
from roach.slurm.clusters.ilc import AMPERE, ILC

hold_id = hold(AMPERE, cluster=ILC, name="...",
               log_root="~/scratch/<repo>/<expt>/slurm-logs")
```

`il` is non-preemptible and heavily contended: letting a job end and release
its slot sends you back to the end of a multi-hour queue and loses the
node-local state (clones, prepared stream chunks, page cache) you already built
there. Holding the allocation for `il`'s full 7-day wall clock lets you launch,
debug, chain follow-ups, and run evals immediately as steps without re-queueing.

- **Reuse an existing running `il` hold** of yours before queueing a new one;
  holds count toward `il`'s 10-GPU cap (≤2 `b200`), running and pending
  together.
- **Wait until the hold is `RUNNING`** before calling
  `submit(..., inside=<hold_id>)` (`srun --jobid` fails against a pending job).
- **Steps do not requeue on wall clock.** A step dies with its holder, so stop
  it cleanly (`pkill -USR1 -f roach.slurm.run`, see [SKILL.md](../SKILL.md#holds))
  a few minutes before the 7-day limit to flush a fresh checkpoint, and queue
  the next hold ahead of time if work continues past 7 days.
- **Release idle holds** when the experiment is done (`scancel`, or pass
  `idle_exit_secs=` on `hold()` so it releases automatically once idle).

### A reservation is il-lo only

A node reserved for you is yours whatever tier the job asks for: nobody else
can take its cards, and nothing preempts you there. So a `il` or
`il-interactive` job on a reserved node **spends a capped, scarce slot on a
card it would have got for free** — put `il-lo` jobs there and keep the high
tiers for the contended pool.

A reserved node is also out of general scheduling, so a job reaches it only
with `--reservation=<name>` (`Resources.reservation`), and a job that sets it
is confined to that reservation. A reservation that has ended is a
`--reservation` flag that fails the submission: read it every time.

```
scontrol show res                     # name, nodes, end time
```

### Read the cluster, every submission

`ilctop` ships with roach and reads most of this in one call:

```
pixi run ilctop --json -n    # free_gpus by type, nodes (who holds what, which are down), users, your running and pending
pixi run ilctop --json       # the same plus live numbers for your running jobs, a few seconds slower
```

Always `--json`: without it `ilctop` draws a screen for a person, with qos
carried by colour and names cut short. `free_gpus` leaves out nodes that are
down, drained or reserved. `pending` has the reason and slurm's start estimate
per job. The live call probes each of your jobs with `srun --overlap` and adds
`cpus_used`, `mem_used_gib` and per-card `gpu_live` (utilisation, memory,
power): a running job whose cards sit at 0% is hung or starved, which nothing
in `squeue` shows. `gpu_live` can list cards of your other jobs on the same
node.

What `ilctop` does not report -- tier caps, time limits, reservations -- comes
from slurm directly:

```
sacctmgr -np show qos format=Name,Priority,MaxTRESPU,MaxWall,Preempt
scontrol show node blackwell1 | grep -E "CfgTRES|AllocTRES|State"   # b200 free = Cfg - Alloc; RESERVED = not yours
squeue -p il -h -t RUNNING -o "%u %b %M %l %q"      # elapsed vs limit: when a card frees
```

Then write the three rows out before deciding anything:

| tier | cap | you hold | free |
| --- | --- | --- | --- |
| `il-interactive` | 2 gpus | ? | ? |
| `il` | 10 gpus, ≤2 b200 | ? | ? |
| `il-lo` | uncapped | — | — |

### Rebalancing, ILC specifics

- **Re-ask the blackwell question, both ways.** A high-tier job still pending on
  blackwell is a job you are paying priority for and getting nothing from: move
  it to an ampere. A high-tier job on an ampere when b200 cards have since freed
  is the same mistake mirrored: move it back. Read the remaining wall clocks, do
  not guess.
- **A freed `il-interactive` slot is worth a card check, not an assumption.**
  Having room in the tier does not mean blackwell1 has a b200 free; read
  `AllocTRES` before spending it.
- **`CfgTRES - AllocTRES > 0` is not a card you can have.** A spare b200 may be
  held by a reservation (`State=...RESERVED`), or planned by backfill for a
  higher-priority pending job — which shows up in no query at all. A blackwell
  submission is not done until you have seen it start: check its pending
  reason within a minute, and move it to an ampere the moment it reads
  `ReqNodeNotAvail`.
- `sbatch --test-only` shape for a b200:

  ```
  sbatch --test-only -p il -A infolab -q il-lo -t 4:00:00 \
      --gres=gpu:b200:1 --cpus-per-task=36 --mem=375000M --nodelist=blackwell1 probe.sh
  # sbatch: Job N to start at 2026-08-13T00:56 ... on nodes blackwell1
  ```

## Resource shapes

The presets in `roach.slurm.clusters.ilc` are the usable shapes and each
carries the constraint that forced it. Things that bite when writing a
`Resources` by hand:

- `il` caps wall clock at 7d; `il-lo` allows 21d; `il-interactive` 12h.
- The partition's own QOS (`il-part`, see `scontrol show partition il`) caps
  b200s at **2 per user across every QOS**: two `il` b200 jobs block an
  `il-interactive` b200 job with `QOSMaxGRESPerUser` even though that QOS
  shows room, and `sacctmgr show qos il-part` is the only place it appears.
  On 2026-08-28 13:38 two `il-interactive` b200 jobs of mine that had run
  alongside two `il` ones for hours were cancelled externally (exit 143) at
  the same second; treat four as never available.
- An `--exclusive` a100 job gets all 128 cores and, with `mem=None`, all
  2017232M — an explicit `--mem` is capped lower.
- `DefMemPerGPU=240000M`: with `mem` a job can hold at most RealMemory / that
  many GPUs (3 on a 770G node); use `mem_per_gpu` to hold a whole node's cards.
- Since 2026-09 the `il` partition is gpu-only (cpu work goes to `il-cpu`),
  so gpu jobs can and should take ampere nodes `--exclusive`; AMPERE_LO does
  as of roach v0.3.7.
