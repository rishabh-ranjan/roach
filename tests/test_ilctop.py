import time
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
    res, cgn = ilctop._probe_srun("101", "ampere1", True, ["102"])
    assert set(res) == {"101", "102"}
    assert res["101"]["cores"] == pytest.approx(2.0)
    assert len(res["101"]["gpus"]) == 1
    assert res["101"]["gpus"][0]["util"] == 85.0
    assert res["102"]["cores"] == pytest.approx(2.0)
    assert res["102"]["gpus"] == []
    assert res["102"]["anon"] == 2147483648
    assert cgn == {"101": [1000.25, 1525000], "102": [1000.25, 2500000]}


def test_probe_srun_zero_sleep_prev_map(monkeypatch):
    seen_snippets = []

    def fake_run(cmd, **kw):
        seen_snippets.append(cmd[-1])
        out = "\n".join([
            "0, 50, 10240, 81920, 180.0",
            "@CG",
            "T2 1004.000000",
            "S2 20000",
            "U2 101 9020000",
            "AN 101 536870912",
            "MX 101 8589934592",
        ])
        return 0, out

    monkeypatch.setattr(ilctop, "run", fake_run)
    prev = {"101": [1000.0, 1000000]}
    res, cgn = ilctop._probe_srun("101", "ampere1", True, prev_map=prev)
    assert "sleep " not in seen_snippets[0]
    assert res["101"]["cores"] == pytest.approx(2.0)
    assert res["101"]["gpus"][0]["util"] == 50.0
    assert cgn == {"101": [1004.0, 9020000]}


def test_probe_srun_retry_on_host_failure(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        jid = cmd[cmd.index("--jobid") + 1]
        calls.append(jid)
        if jid == "201":
            return 1, ""
        return 0, "@CG\nT1 10.0\nT2 10.25\nU1 202:100000\nU2 202 350000\nAN 202 1024\n"

    monkeypatch.setattr(ilctop, "run", fake_run)
    res, _ = ilctop._probe_srun("201", "furiosa", False, ["202"])
    assert calls == ["201", "202"]
    assert "201" not in res
    assert res["202"]["cores"] == pytest.approx(1.0)
    assert res["202"]["anon"] == 1024


def test_collect_hybrid_splices_fresh_jobs_and_cached_live(monkeypatch, tmp_path):
    monkeypatch.setattr(ilctop, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(ilctop, "ME", "me")
    snap = dict(
        v=1,
        ts=time.time(),
        has_live=True,
        running=[
            dict(user="other", qos="il", nn=1, nodelist="ampere1", gpu=2, cpu=16, excl=False),
            dict(user="me", qos="il", nn=1, nodelist="ampere2", gpu=1, cpu=8, excl=False),
        ],
        live={"10": dict(gpus=[["ampere2", dict(idx=0, util=90.0, mu=10240.0, mt=81920.0, pw=200.0)]],
                         cores=4.2, anon=1024, mmax=8192)},
        my_sig=[["10", "R"]],
        cg_prev={},
    )
    monkeypatch.setattr(ilctop, "get_cluster_info", lambda: ({"ampere1": {}}, {"ampere1": {}}))
    fresh_my = [
        dict(jobid="10", qos="il", nodes=["ampere2"], node="ampere2", gpu=1, cpu=8, mem=None, excl=False, start=None, name="old"),
        dict(jobid="11", qos="il", nodes=["ampere3"], node="ampere3", gpu=1, cpu=8, mem=None, excl=False, start=None, name="new"),
    ]
    fresh_run = [
        dict(jobid="10", user="me", qos="il", nn=1, nodelist="ampere2", gpu=1, cpu=8, excl=False),
        dict(jobid="11", user="me", qos="il", nn=1, nodelist="ampere3", gpu=1, cpu=8, excl=False),
    ]
    monkeypatch.setattr(ilctop, "get_my_and_pending", lambda: (fresh_my, fresh_run, {"10", "11"}, []))
    nodes, running, my, pending, cpus, changed = ilctop._collect_hybrid(snap, no_live=False)
    assert changed is True
    assert len(running) == 3
    assert sum(1 for j in running if j["user"] == "me") == 2
    assert my[0]["live"]["cores"] == 4.2
    assert "live" not in my[1]


def test_write_snapshot_preserves_live_on_nolive(monkeypatch, tmp_path):
    monkeypatch.setattr(ilctop, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(ilctop, "_ensure_cache_dir", lambda: str(tmp_path))
    my = [dict(jobid="10", qos="il", nodes=["rambo"], node="rambo", gpu=0, cpu=4, mem=None,
               excl=False, start=None, name="j",
               live=dict(gpus=[], cores=1.5, anon=100, mmax=200))]
    ilctop._write_snapshot(str(tmp_path), {}, [], my, [], {}, {"10": {"rambo": [1.0, 2]}}, has_live=True)
    my_nl = [dict(jobid="10", qos="il", nodes=["rambo"], node="rambo", gpu=0, cpu=4, mem=None,
                  excl=False, start=None, name="j")]
    ilctop._write_snapshot(str(tmp_path), {}, [], my_nl, [], {}, {}, has_live=False)
    snap = ilctop._read_snapshot()
    assert snap["has_live"] is True
    assert snap["live"]["10"]["cores"] == 1.5
    assert (tmp_path / "screen-0").exists()
    assert (tmp_path / "screen-1").exists()
    assert (tmp_path / "screen-n0").exists()
    assert (tmp_path / "screen-n1").exists()


def test_try_fast_screen_hit_and_miss(monkeypatch, tmp_path, capsys):
    import os
    monkeypatch.setattr(ilctop, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    (tmp_path / "daemon.pid").write_text("%d\n" % os.getpid())
    (tmp_path / "touch").write_text("")
    ilctop._write_screen_file(str(tmp_path), "screen-0", time.time(), 119, False, "auto", "hello-screen")
    assert ilctop._try_fast_screen([]) is True
    assert capsys.readouterr().out == "hello-screen\n"
    monkeypatch.setenv("COLUMNS", "100")
    assert ilctop._try_fast_screen([]) is False
    monkeypatch.setenv("COLUMNS", "120")
    assert ilctop._try_fast_screen(["-f"]) is False
    assert ilctop._try_fast_screen(["--json"]) is False
    (tmp_path / "daemon.pid").write_text("99999999\n")
    assert ilctop._try_fast_screen([]) is False


def test_theme_cache_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(ilctop, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(ilctop, "_ensure_cache_dir", lambda: str(tmp_path))
    ilctop._save_theme_cache("tty0|xterm||", "dark")
    assert ilctop._load_theme_cache("tty0|xterm||") == "dark"
    assert ilctop._load_theme_cache("tty1|xterm||") is None


@pytest.mark.parametrize("argv,expected", [
    ([], (None, False, False, False, False)),
    (["-n"], (None, True, False, False, False)),
    (["--no-live"], (None, True, False, False, False)),
    (["-j"], (None, False, True, False, False)),
    (["-f"], (None, False, False, True, False)),
    (["--fresh"], (None, False, False, True, False)),
    (["--_daemon"], (None, False, False, False, True)),
    (["--json", "-n"], (None, True, True, False, False)),
    (["-w"], (5.0, False, False, False, False)),
    (["-w", "2.5"], (2.5, False, False, False, False)),
    (["-w", "-n"], (5.0, True, False, False, False)),
    (["-nj"], (None, True, True, False, False)),
    (["--watch=3"], (3.0, False, False, False, False)),
])
def test_parse_args(argv, expected):
    assert ilctop.parse_args(argv) == expected
