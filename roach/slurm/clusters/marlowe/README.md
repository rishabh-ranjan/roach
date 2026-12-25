# Marlowe

Stanford's DGX H100 SuperPOD: partitions `preempt` / `batch`, driven over
`ssh marlowe`. [`__init__.py`](__init__.py) defines `MARLOWE` and the node
presets (`H100` on metered `batch`, `H100_PREEMPT` on unmetered `preempt`),
with site declarations in [`marlowe.site.sh`](marlowe.site.sh). See also
[`marlowetop`](../README.md#ilctop--marlowetop).

## Hold pool

`marlowe-pool` keeps [holds](../../README.md#holding-an-allocation-while-iterating)
queued on Marlowe, so a GPU is often already allocated when work arrives;
`marlowe-holds` ([`holds.py`](holds.py)) shows them and hands one out. The
kinds -- one GPU on `preempt` (`1gpu`), a node's GPUs on `preempt` as capped
job arrays (`8gpu`), and an opt-in daily node on `batch` billed to the
allocation (`batch8`) -- and their caps are in [`pool.py`](pool.py).

Install (or update) from anywhere `ssh marlowe` works, or directly on a Marlowe
login node:

```bash
pixi run marlowe-pool install              # clones/updates roach in ~/scratch/marlowe-pool/roach, installs 5-min preempt cron (1gpu, 8gpu), runs initial tick
pixi run marlowe-pool install --with-batch # also queues metered batch8 holds (only on explicit request)
pixi run marlowe-pool install --remove     # stop the pool cron
```

Then from anywhere `ssh marlowe` works:

```bash
pixi run marlowe-holds          # live: e restarts an idle hold's clock, t releases one
pixi run marlowe-holds --plain  # one snapshot; --json for scripts and agents
id=$(pixi run marlowe-holds pick 8gpu)   # claim an idle running hold
```

and `submit(..., inside=id)`. The tick logs to `~/scratch/marlowe-pool/cron.log`
on Marlowe, each hold to `~/scratch/marlowe-pool/logs/`.
