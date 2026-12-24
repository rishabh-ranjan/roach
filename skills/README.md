# skills

Agent skills shipped with `roach`:

- **[`roach-slurm`](roach-slurm/SKILL.md)**: driving `roach.slurm` --
  submitting, watching, rebalancing and recovering runs on supported clusters.
- **[`roach-paper`](roach-paper/SKILL.md)**: making figures (matplotlib plots,
  HTML/SVG diagrams) and LaTeX tables with `roach.paper`.
- **[`roach-overleaf`](roach-overleaf/SKILL.md)**: pull-build-push habit and
  `\ai{}` comment watcher in a clone of an Overleaf project.

## install

Install and update with [`skills`](https://skills.sh) (or `npx skills`):

```bash
skills add rishabh-ranjan/roach                  # all skills
skills add rishabh-ranjan/roach -s roach-slurm   # one skill
skills check
skills update
```
