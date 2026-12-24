# roach.slurm.clusters

Everything roach knows about a particular slurm cluster: a `Cluster` (the site
file, the preemption grace, the submit host), the `Resources` presets that are
usable there, and cluster-specific CLI tools. Everything outside this package
is any-slurm.

## Supported clusters

| module | cluster | details |
| --- | --- | --- |
| `roach.slurm.clusters.ilc` | ILC: partition `il`, qos `il-interactive` / `il` / `il-lo` | [`ilc.py`](ilc.py) |
| `roach.slurm.clusters.marlowe` | Marlowe: partitions `preempt` / `batch`, over `ssh marlowe`, plus hold pool | **[marlowe/README.md](marlowe/README.md)** |
| `roach.slurm.clusters.aws` | AWS ParallelCluster (`roach`, us-east-1), over `ssh aws` | **[aws/README.md](aws/README.md)** |

## Site files

A site file (`<name>.site.sh`) is declarations only -- where the node's home
is, where the shared store is, where slurm lives, where a job's scratch goes --
and [`roach/slurm/node.sh`](../node.sh) acts on them the same way on every
cluster: the home exists, `~/scratch` links to the shared store, a pinned pixi
is in `~/.pixi`, the tokens in `secrets_dir` are exported, `TMPDIR` is set.
Roach assumes nothing else about the home: a dotfiles checkout, global tools, a
shell are the user's login's business and are never read by a job. Adding a
cluster is a site file and a module of presets.

## ilctop & marlowetop

`ilctop` ([`ilctop.py`](ilctop.py)) and `marlowetop`
([`marlowetop.py`](marlowetop.py)): GPUs, CPUs and jobs on ILC and Marlowe at a
glance -- who holds which card under which qos/partition, what is free, and
live utilisation of your own jobs (plus GPU-hour budget on Marlowe). `-w`
refreshes; `ilctop --json` prints the same data as records, for scripts and
agents. Both forward over ssh when run off-cluster. Installed with the package:
`pixi run ilctop`, `pixi run marlowetop`.
