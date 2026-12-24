# roach -- fearless experiment management

Per [wikipedia](https://en.wikipedia.org/wiki/Cockroach#Hardiness), roaches:
> * are capable of remaining active for a month without food
> * are able to survive on limited resources
> * can go without air for 45 minutes
> * have survived twelve hours at −5 to −8 °C (23 to 18 °F)
> * are also able to survive decapitation
> * will "inherit the Earth" if humanity destroys itself in a nuclear war

Same goes for `roach` experiments.

`roach` is an experiment management framework, intended primarily for use by
close collaborators and me.

## install

As an unpinned git dependency; `pixi update roach` moves the lock to the
latest commit:

```toml
# pixi.toml / pyproject.toml [tool.pixi.pypi-dependencies]
roach = { git = "https://github.com/rishabh-ranjan/roach" }
```

To install the [agent skills](#skills) with the
[`skills`](https://skills.sh) CLI:

```bash
skills add rishabh-ranjan/roach
```

For development:

```bash
git clone https://github.com/rishabh-ranjan/roach
cd roach
pixi install
pixi run test
```

## roach slurm

Run a python function on slurm -- one job, one rank per GPU, resumable across
preemption and the wall clock. **[roach/slurm/README.md](roach/slurm/README.md)**.

## ilctop & marlowetop

`ilctop` and `marlowetop`: GPUs, CPUs and jobs on ILC and Marlowe at a glance --
who holds which card under which qos/partition, what is free, and live
utilisation of your own jobs (plus GPU-hour budget on Marlowe). `-w` refreshes;
`ilctop --json` prints the same data as records, for scripts and agents.
Installed with the package: `pixi run ilctop`, `pixi run marlowetop`.

## marlowe hold pool

`marlowe-pool` keeps [holds](roach/slurm/README.md#holding-an-allocation-while-iterating)
queued on Marlowe, so a GPU is often already allocated when work arrives;
`marlowe-holds` shows them and hands one out. The kinds -- one GPU on
`preempt`, a node's GPUs on `preempt` as capped job arrays, a daily node on
`batch` billed to the allocation -- and their caps are in
[`roach/slurm/clusters/marlowe/pool.py`](roach/slurm/clusters/marlowe/pool.py).
Set up once, on a Marlowe login node, from an environment with roach:

```bash
pixi run marlowe-pool cron      # every 5 min on this login node; --remove to stop
```

Then from anywhere `ssh marlowe` works:

```bash
pixi run marlowe-holds          # live: e restarts an idle hold's clock, t releases one
pixi run marlowe-holds --plain  # one snapshot; --json for scripts and agents
id=$(pixi run marlowe-holds pick 8gpu)   # claim an idle running hold
```

and `submit(..., inside=id)`. The tick logs to `~/scratch/marlowe-pool/cron.log`
on Marlowe, each hold to `~/scratch/marlowe-pool/logs/`.

## skills

The repository ships [agent skills](skills): `roach-slurm` for driving
`roach.slurm`, `roach-paper` for making figures and tables with
`roach.paper`, and `roach-overleaf` for the pull-build-push habit in a clone of
an Overleaf project.

Install and update them with [`skills`](https://skills.sh) (or `npx skills`):

```bash
skills add rishabh-ranjan/roach                  # all skills
skills add rishabh-ranjan/roach -s roach-slurm   # one skill
skills check
skills update
```

## roach paper

`roach.paper`: a figure design system for papers, plus save helpers for
figures and tables. `paper.apply()` before creating figures.

- **Fonts**: Inter (vendored in `roach/fonts/`, pinned so output is identical on
  any machine); STIX math; TrueType embedding.
- **Type scale** (print points): `LABEL_SIZE`/`TITLE_SIZE`/`LEGEND_SIZE` 7,
  `TICK_SIZE` 6, `FINE_SIZE` 5 (never data). Emphasis via weight and darkness,
  not size.
- **Palette**: `CARDINAL_RED` `#8C1515`, `PALO_ALTO` `#175E54`, `COOL_GREY`
  `#53565A`, `BLACK` `#1A1A1A`, `WHITE`. Cardinal red is reserved for the
  paper's own method, whatever it is named: use `paper.OURS` for its curves,
  markers and text, and the same hex for its name in LaTeX. Every other method
  gets one fixed muted color, reused identically across figures.
- **Chrome**: no top/right spines, no legend frames, 0.6 pt axes, 0.5 pt grid,
  1 pt data lines.
- **True-size saving**: generate each figure at its `\includegraphics` slot
  width so LaTeX applies no rescaling and point sizes render at true size.
  `save_at_width(fig, path, width_in)` pins the width and crops only
  vertically; for content that spans the full slot (e.g. an outside legend),
  `fit_to_width(fig, width_in, pad)` then `save_fig(fig, path, pad)`.
  `LINEWIDTH_IN = 5.5` is `\linewidth` for NeurIPS/ICLR.
- **Tables**: `save_tex`, `align_tex`.
