"""roach.slurm.clusters.marlowe.pool: when the pool submits, without slurm.

What is checked is what would go wrong quietly: a pool that never submits,
or one that fills the group's job limit with holds that can never start.
"""

from datetime import datetime

import pytest

from roach.slurm.clusters.marlowe import pool


@pytest.fixture
def queue(monkeypatch):
    state = dict(account=0, pending={}, held=[], submitted=[], cancelled=[])

    def fake_slurm(cmd):
        if cmd.startswith("scancel"):
            state["cancelled"] += cmd.split()[1:]
            return ""
        if "REQUEUE_HOLD" in cmd:
            return "".join(f"{i}|PENDING|launch failed requeued held\n" for i in state["held"])
        if " -A " in cmd:
            return "".join(f"{i}\n" for i in range(state["account"]))
        kind = cmd.split(" -n hold-pool-")[1].split()[0]
        return "Priority\n" * state["pending"].get(kind, 0) + "launch failed requeued held\n" * len(state["held"])

    def fake_hold(resources, **kw):
        state["submitted"].append((kw["name"], kw.get("array")))
        return "1"

    monkeypatch.setattr(pool, "slurm", fake_slurm)
    monkeypatch.setattr(pool, "hold", fake_hold)
    return state


def at(monkeypatch, hour, minute):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 24, hour, minute)

    monkeypatch.setattr(pool, "datetime", Clock)


def arrays(state):
    return [a for name, a in state["submitted"] if name == "pool-8gpu"]


def test_an_array_goes_in_only_when_the_account_has_room_for_all_of_it(queue, monkeypatch):
    """Every task is a job against the account's limit: a partial array is
    refused outright, so the pool waits for room rather than retrying."""
    at(monkeypatch, 11, 7)
    size = pool.array_size(pool.KINDS["8gpu"]["array"])
    for used, expected in [(pool.MAX_SUBMIT, 0), (pool.MAX_SUBMIT - size + 1, 0), (pool.MAX_SUBMIT - size, 1),
                           (pool.MAX_SUBMIT - 3 * size - 1, 3)]:
        queue.update(account=used, submitted=[], pending={"1gpu": 9})
        pool.tick()
        assert arrays(queue) == [pool.KINDS["8gpu"]["array"]] * expected, used


def test_array_size_counts_tasks_not_the_cap():
    assert pool.array_size("0-15%4") == 16
    assert pool.array_size("0-3,8,10-11%2") == 7


def test_a_held_hold_is_cancelled_and_not_counted_as_waiting(queue, monkeypatch):
    """Slurm holds a job after repeated launch failures and never starts it;
    counted as waiting, it would stop the refill that replaces it."""
    at(monkeypatch, 11, 7)
    queue.update(account=pool.MAX_SUBMIT, held=["7", "8"])
    pool.tick()
    assert queue["cancelled"] == ["7", "8"]
    assert ("pool-1gpu", None) in queue["submitted"]


def test_single_holds_stop_at_the_cap(queue, monkeypatch):
    at(monkeypatch, 11, 0)
    cap = pool.KINDS["1gpu"]["cap"]
    queue.update(account=pool.MAX_SUBMIT, pending={"1gpu": cap - 1})
    pool.tick()
    assert queue["submitted"].count(("pool-1gpu", None)) == 1


def test_one_refused_kind_does_not_starve_the_rest(queue, monkeypatch):
    at(monkeypatch, 9, 0)
    real = pool.hold

    def refuse_1gpu(resources, **kw):
        if kw["name"] == "pool-1gpu":
            raise RuntimeError("here: `sbatch` failed (1):\nsbatch: error: MaxSubmitJobsPerAccount")
        return real(resources, **kw)

    monkeypatch.setattr(pool, "hold", refuse_1gpu)
    queue.update(account=pool.MAX_SUBMIT)
    pool.tick()
    assert ("pool-batch8", None) in queue["submitted"]


def test_the_cron_line_replaces_an_old_pool_line_and_keeps_the_rest():
    old = "0 3 * * * backup\n*/5 * * * * $HOME/.local/bin/marlowe-pool tick >> $HOME/scratch/marlowe-pool/cron.log 2>&1\n"
    line = f"*/5 * * * * python -m roach.slurm.clusters.marlowe.pool tick >> {pool.CRON_LOG} 2>&1"
    new = pool.crontab_with(old, line)
    assert new == f"0 3 * * * backup\n{line}\n"
    assert pool.crontab_with(new, line) == new
    assert pool.crontab_with(new, None) == "0 3 * * * backup\n"
