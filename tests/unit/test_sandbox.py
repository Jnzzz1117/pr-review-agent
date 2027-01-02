"""Exercise the controller with synthetic Docker replies. No sample is executed."""

import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest
from sqlalchemy import select

from app.db.models import FindingRow, ReviewRun
from app.sandbox import docker, runner
from app.sandbox.__main__ import main
from app.sandbox.docker import Deadline, Reply
from app.services import review_engine

CID = "a" * 64
IMAGE = "sha256:" + "b" * 64
CANARY = "do-not-log-demo-data"


DEFAULT_REPLY = Reply(0, "IndexError:2")


class FakeDocker:
    def __init__(self, reply=DEFAULT_REPLY):
        self.reply = reply
        self.calls = []
        self.running = self.exists = self.stuck = False
        self.failed = None
        self.override = {}
        self.mount_rw = False
        self.config = dict(
            User="65532:65532",
            Entrypoint=docker.HOLD,
            WorkingDir="/case",
            Env=["LANG=C"],
            Labels={"pr-doctor.sandbox.version": "1"},
        )

    def call(self, *args, data=b"", timeout=8):
        cmd = args[0]
        self.calls.append(cmd)
        if cmd == self.failed:
            return Reply(1, CANARY, CANARY)
        if cmd == "version":
            return Reply(0, "linux")
        if cmd == "image":
            return Reply(0, json.dumps([dict(Id=IMAGE, Config=self.config)]))
        if cmd == "create":
            assert args[-1] == IMAGE and "--pull=never" in args and "--rm" in args
            for flag, value in (
                ("--network", "none"),
                ("--cap-drop", "ALL"),
                ("--user", "65532:65532"),
                ("--security-opt", "no-new-privileges"),
            ):
                assert args[args.index(flag) + 1] == value
            assert "--read-only" in args and "--privileged" not in args
            mount = args[args.index("--mount") + 1]
            assert mount.endswith(",dst=/case,readonly,bind-recursive=disabled")
            self.source = mount.split("src=")[1].split(",")[0]
            self.exists = True
            return Reply(0, CID)
        if cmd == "start":
            self.running = True
            return Reply(0, CID)
        if cmd == "inspect":
            h = dict(
                NetworkMode="none",
                IpcMode="none",
                PidMode="",
                Privileged=False,
                ReadonlyRootfs=True,
                AutoRemove=True,
                CapDrop=["ALL"],
                CapAdd=None,
                Devices=[],
                SecurityOpt=["no-new-privileges"],
                PortBindings={},
                PublishAllPorts=False,
                Memory=134217728,
                MemorySwap=134217728,
                NanoCpus=500000000,
                PidsLimit=32,
                Tmpfs={"/tmp": "rw,noexec,nosuid,nodev,size=8m"},
                LogConfig={"Type": "none"},
            )
            if self.running:
                h.update(self.override)
            mounts = [dict(Type="bind", Source=self.source, Destination="/case", RW=self.mount_rw)]
            info = dict(
                Id=CID,
                Image=IMAGE,
                Config=self.config,
                HostConfig=h,
                State=dict(Running=self.running),
                Mounts=mounts,
                NetworkSettings={"Networks": {"none": {}}},
            )
            return Reply(0, json.dumps([info]))
        if cmd == "exec":
            assert args[1:8] == ("-i", CID, "/usr/local/bin/python", "-I", "-S", "-B", "-")
            assert data == (runner.ROOT / "probe.py").read_bytes()
            self.calls.append(args[-2])
            if args[-2] == "check":
                return Reply(20) if args[-1] == "0" * 64 else Reply(0, docker.PROOF)
            assert args[-2] == "run"
            if self.reply is None:
                assert timeout == 2
                raise Deadline(True)
            return self.reply
        if cmd == "kill":
            assert args[1] == CID
            return Reply(0, CID)
        if cmd == "ps":
            return Reply(0, CID if self.exists else "")
        if cmd == "rm":
            assert args == ("rm", "-f", CID)
            self.exists = self.stuck
            return Reply(int(self.stuck))
        pytest.fail("Unexpected command")


@pytest.fixture(autouse=True)
def no_real_docker(monkeypatch):
    monkeypatch.setattr(docker.shutil, "which", lambda _: pytest.fail("Unexpected host executable"))


def test_disabled_and_unknown_are_inert(capsys):
    assert main(["last"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "disabled"
    assert runner.reproduce("../example.py", enabled=True)["reason"] == "unknown_case"
    with pytest.raises(SystemExit):
        main(["last", "--en"])


@pytest.mark.parametrize(
    ("case", "reply", "state"),
    [
        ("last", Reply(0, "IndexError:2"), "reproduced"),
        ("control", Reply(0, "last=7"), "not_reproduced"),
        ("last", Reply(0, "IndexError:1"), "unverifiable"),
        ("last", Reply(1, "IndexError:2", CANARY), "unverifiable"),
        ("last", Reply(0, CANARY * 500), "unverifiable"),
    ],
)
def test_evidence_and_redaction(case, reply, state):
    fake = FakeDocker(reply)
    report = runner.reproduce(case, enabled=True, docker=fake)
    assert report["status"] == state and report["cleaned"] and report["evidence"]["unchanged"]
    assert report["exit_code"] == reply.code
    assert CANARY not in json.dumps(report) and len(report["stdout"]) <= 128
    assert fake.calls.count("inspect") == 2 and fake.calls.index("check") < fake.calls.index("run")
    assert not fake.exists


@pytest.mark.parametrize("failed", ["version", "image", "create", "inspect", "start", "exec"])
def test_infrastructure_failures_never_run(failed):
    fake = FakeDocker()
    fake.failed = failed
    report = runner.reproduce("last", enabled=True, docker=fake)
    assert report["status"] == "unverifiable" and CANARY not in json.dumps(report)
    assert "run" not in fake.calls and not fake.exists
    if failed in ("version", "image"):
        assert "create" not in fake.calls


@pytest.mark.parametrize(
    "overrides",
    [
        {"NetworkMode": "bridge"},
        {"PidMode": "host"},
        {"Privileged": True},
        {"ReadonlyRootfs": False},
        {"CapDrop": []},
        {"SecurityOpt": []},
        {"PidsLimit": 0},
        {"Memory": 0},
        {"NanoCpus": 0},
        {"Tmpfs": {}},
        {"PortBindings": {"80/tcp": []}},
    ],
)
def test_running_container_drift_aborts_before_exec(overrides):
    fake = FakeDocker()
    fake.override = overrides
    report = runner.reproduce("last", enabled=True, docker=fake)
    assert report["reason"] == "isolation_mismatch"
    assert "start" in fake.calls and "exec" not in fake.calls and not fake.exists


@pytest.mark.parametrize("failure", ["user", "env", "mount", "probe", "source"])
def test_refuse_before_start(failure, monkeypatch):
    fake = FakeDocker()
    if failure == "user":
        fake.config["User"] = "0"
    elif failure == "env":
        fake.config["Env"] = ["LLM_API_KEY=" + CANARY]
    elif failure == "mount":
        fake.mount_rw = True
    elif failure == "probe":
        monkeypatch.setattr(runner, "PROBE_SHA", "f" * 64)
    else:
        monkeypatch.setattr(runner, "digest", lambda path: "f" * 64)
    result = runner.reproduce("last", enabled=True, docker=fake)
    assert result["status"] == "unverifiable" and CANARY not in json.dumps(result)
    assert "start" not in fake.calls and not fake.exists


def test_preflight_and_cleanup_fail_closed():
    fake = FakeDocker()
    report = runner.reproduce("last", enabled=True, docker=fake, reject_check=True)
    assert report["reason"] == "preflight_failed" and "run" not in fake.calls
    fake.stuck = True
    report = runner.reproduce("last", enabled=True, docker=fake)
    assert report["reason"] == "cleanup_unconfirmed" and not report["cleaned"]
    assert report["status"] == "unverifiable"


@pytest.mark.parametrize("kill_failure", [True, False])
def test_deadline_forces_removal(kill_failure):
    fake = FakeDocker(None)
    if kill_failure:
        fake.failed = "kill"
    report = runner.reproduce("timeout", enabled=True, docker=fake)
    assert report["timed_out"] and report["reason"] == "probe_timeout"
    assert report["killed"] is not kill_failure and report["exit_code"] is None
    assert fake.calls[-4:] == ["kill", "ps", "rm", "ps"] and not fake.exists


def test_subprocess_is_only_docker_and_no_fallback(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", CANARY)
    monkeypatch.setattr(docker.shutil, "which", lambda _: str(Path("mock") / "docker"))
    calls = []

    def invoke(argv, **kwargs):
        calls.append(argv)
        assert Path(argv[0]).name == "docker" and not kwargs["shell"]
        assert CANARY not in str(kwargs["env"]) and kwargs["timeout"] > 0
        if len(calls) == 1:
            return CompletedProcess(argv, 1, b"", CANARY.encode())
        raise TimeoutExpired(argv, 1, output=CANARY.encode())

    monkeypatch.setattr(docker.subprocess, "run", invoke)
    first = runner.reproduce("last", enabled=True)
    second = runner.reproduce("last", enabled=True)
    assert first["reason"] == "docker_unavailable" and second["timed_out"]
    assert CANARY not in str([first, second]) and len(calls) == 2


def test_review_and_sandbox_have_independent_lifecycles(session, settings, defective, monkeypatch):
    monkeypatch.setattr(review_engine, "scan", lambda *_: [])
    baseline = review_engine.review(defective, settings, session)
    fake = FakeDocker(None)
    assert runner.reproduce("timeout", enabled=True, docker=fake)["timed_out"]
    assert review_engine.review(defective, settings, session) == baseline
    assert session.scalars(select(ReviewRun)).one().status == "completed"
    assert not session.scalars(select(FindingRow)).all()
