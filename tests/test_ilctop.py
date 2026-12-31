import pytest
from roach.slurm.clusters import ilctop


def test_expand_hostlist():
    assert ilctop._expand_hostlist("ampere1") == ["ampere1"]
    assert ilctop._expand_hostlist("ampere[1-3,5]") == ["ampere1", "ampere2", "ampere3", "ampere5"]
    assert ilctop._expand_hostlist("node[01-03,05,09-11]") == [
        "node01", "node02", "node03", "node05", "node09", "node10", "node11"
    ]
    assert ilctop._expand_hostlist("ampere[1-2],blackwell1,turing[1,3]") == [
        "ampere1", "ampere2", "blackwell1", "turing1", "turing3"
    ]
    assert ilctop._expand_hostlist("a[1-2]b") == ["a1b", "a2b"]
    assert ilctop._expand_hostlist("node[0-2]") == ["node0", "node1", "node2"]
    assert ilctop._expand_hostlist("a[1-2]b[3-4]") is None
    assert ilctop._expand_hostlist("a[3-1]") is None
    assert ilctop._expand_hostlist("a[1-2") is None


def test_parse_scontrol_running():
    lines = [
        (
            "JobId=500460 JobName=weird QOS=fake AllocTRES=cpu=999 UserId=kuanpang(24194) "
            "GroupId=users(100) QOS=il JobState=RUNNING Reason=None NodeList=ampere4 "
            "NumNodes=1-1 AllocTRES=cpu=48,mem=400G,node=1,gres/gpu=4,gres/gpu:a100=4 "
            "OverSubscribe=OK Command=/bin/sh SubmitLine=sbatch QOS=wrong AllocTRES=cpu=1"
        ),
        (
            "JobId=500474 ArrayJobId=495928 ArrayTaskId=68 JobName=arr UserId=roed(23269) "
            "QOS=il-lo JobState=RUNNING NodeList=ampere[1-2] NumNodes=2 "
            "AllocTRES=cpu=28,mem=280G,node=2,gres/gpu=2 OverSubscribe=NO"
        ),
        (
            "JobId=500474 ArrayJobId=495928 ArrayTaskId=68 JobName=arr UserId=roed(23269) "
            "QOS=il-lo JobState=RUNNING NodeList=ampere[1-2] NumNodes=2 "
            "AllocTRES=cpu=28,mem=280G,node=2,gres/gpu=2 OverSubscribe=NO"
        ),
        (
            "JobId=500475 JobName=done UserId=roed(23269) QOS=il JobState=COMPLETED "
            "NodeList=ampere1 NumNodes=1 AllocTRES=cpu=8,gres/gpu=1 OverSubscribe=OK"
        ),
    ]
    parsed = ilctop._parse_scontrol_running(["\n".join(lines)])
    assert set(parsed) == {"500460", "500474"}
    assert parsed["500460"] == dict(
        user="kuanpang", qos="il", nn=1, nodelist="ampere4", gpu=4, cpu=48, excl=False
    )
    assert parsed["500474"] == dict(
        user="roed", qos="il-lo", nn=2, nodelist="ampere[1-2]", gpu=2, cpu=28, excl=True
    )


def test_get_cluster_info(monkeypatch):
    sample = "\n".join([
        "ampere1|gpu:a100:8(S:0-1)|mix|64/64/0/128",
        "ampere1|gpu:a100:8(S:0-1)|mix|64/64/0/128",
        "rambo|(null)|alloc|288/0/0/288",
        "rambo|(null)|alloc|288/0/0/288",
    ])
    monkeypatch.setattr(ilctop, "run", lambda cmd, **kw: (0, sample))
    nodes, cpus = ilctop.get_cluster_info()
    assert nodes == {"ampere1": dict(type="a100", cap=8, state="mix")}
    assert cpus == {
        "ampere1": dict(alloc=64, idle=64, total=128),
        "rambo": dict(alloc=288, idle=0, total=288),
    }


def test_get_my_and_pending(monkeypatch):
    sample = "\n".join([
        "R|500474|495928_68|me|il-lo|ampere5|cpu=14,mem=140G,node=1,gres/gpu=1|OK|2026-12-31T14:18:20|gres/gpu:a100:1|14|1|None|my|piped|name|",
        "PD|500481|500481|me|il||cpu=32,mem=300000M,node=1,gres/gpu=1,gres/gpu:b200=1|NO|N/A|gres/gpu:b200:1|32|1|Resources|hold-b200|",
        "PD|500482|500482|me|il-cpu||cpu=16,mem=96G,node=1|OK|N/A|N/A|16|1|Priority|cpu-job|",
    ])
    monkeypatch.setattr(ilctop, "run", lambda cmd, **kw: (0, sample))
    my, my_run, my_ids, pend = ilctop.get_my_and_pending()
    assert len(my) == 1
    assert my[0]["jobid"] == "500474"
    assert my[0]["name"] == "my|piped|name"
    assert my[0]["gpu"] == 1
    assert my[0]["cpu"] == 14
    assert my[0]["mem"] == 140 * 2 ** 30
    assert my_ids == {"500474", "495928_68"}
    assert len(my_run) == 1
    assert len(pend) == 2
    assert pend[0]["type"] == "b200"
    assert pend[0]["gpu"] == 1
    assert pend[0]["cpu"] == 32
    assert pend[0]["mem"] == 300000 * 2 ** 20
    assert pend[0]["excl"] is True
    assert pend[1]["type"] == "cpu"
    assert pend[1]["gpu"] == 0
    assert pend[1]["mem"] == 96 * 2 ** 30
    assert pend[1]["excl"] is False


def test_probe_srun_batched_and_step_subtraction(monkeypatch):
    out = "\n".join([
        "0, 85, 40960, 81920, 250.5",
        "@CG",
        "T1 1000.000000",
        "T2 1000.250000",
        "S1 10000",
        "S2 35000",
        "U1 101:1000000 102:2000000",
        "U2 101 1525000",
        "AN 101 1073741824",
        "MX 101 8589934592",
        "U2 102 2500000",
        "AN 102 2147483648",
        "MX 102 4294967296",
    ])
    monkeypatch.setattr(ilctop, "run", lambda cmd, **kw: (0, out))
    res = ilctop._probe_srun("101", "ampere1", True, ["102"])
    assert set(res) == {"101", "102"}
    assert res["101"]["cores"] == pytest.approx(2.0)
    assert len(res["101"]["gpus"]) == 1
    assert res["101"]["gpus"][0]["util"] == 85.0
    assert res["102"]["cores"] == pytest.approx(2.0)
    assert res["102"]["gpus"] == []
    assert res["102"]["anon"] == 2147483648


def test_probe_srun_retry_on_host_failure(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        jid = cmd[cmd.index("--jobid") + 1]
        calls.append(jid)
        if jid == "201":
            return 1, ""
        return 0, "@CG\nT1 10.0\nT2 10.25\nU1 202:100000\nU2 202 350000\nAN 202 1024\n"

    monkeypatch.setattr(ilctop, "run", fake_run)
    res = ilctop._probe_srun("201", "furiosa", False, ["202"])
    assert calls == ["201", "202"]
    assert "201" not in res
    assert res["202"]["cores"] == pytest.approx(1.0)
    assert res["202"]["anon"] == 1024


@pytest.mark.parametrize("argv,expected", [
    ([], (None, False, False)),
    (["-n"], (None, True, False)),
    (["--no-live"], (None, True, False)),
    (["-j"], (None, False, True)),
    (["--json", "-n"], (None, True, True)),
    (["-w"], (5.0, False, False)),
    (["-w", "2.5"], (2.5, False, False)),
    (["-w", "-n"], (5.0, True, False)),
    (["-nj"], (None, True, True)),
    (["--watch=3"], (3.0, False, False)),
])
def test_parse_args(argv, expected):
    assert ilctop.parse_args(argv) == expected
