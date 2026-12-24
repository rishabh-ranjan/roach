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

To install the [agent skills](skills/README.md) with the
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
preemption and the wall clock, with per-cluster presets and tools.
**[roach/slurm/README.md](roach/slurm/README.md)**.

## roach paper

A figure design system for papers (vendored Inter, fixed type scale, role
palette, true-size PDF saving) plus helpers for HTML/SVG diagrams and LaTeX
tables. **[roach/paper/README.md](roach/paper/README.md)**.

## skills

Agent skills shipped with the repository (`roach-slurm`, `roach-paper`,
`roach-overleaf`). **[skills/README.md](skills/README.md)**.
