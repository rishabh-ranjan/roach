# AWS

An AWS ParallelCluster named `roach` in `us-east-1`, driven over `ssh aws`.
[`../aws.py`](../aws.py) defines `AWS` and the instance presets (`H100`,
`H100_SPOT`, `A100`, `A100_SPOT`, `H100_1`, `H100_1_SPOT`, `A10G`), with site
declarations in [`../aws.site.sh`](../aws.site.sh).

## Cluster lifecycle

[`cluster.yaml`](cluster.yaml) is the cluster definition and
[`pcluster.sh`](pcluster.sh) manages it:

```bash
roach/slurm/clusters/aws/pcluster.sh create | update | setup | status | ip | delete
```

`setup` runs once after `create` (creates `/fsx` home and scratch, copies
secrets, configures the head node login and prints the `ssh` alias); `update`
drains the compute fleet before applying `cluster.yaml`.
