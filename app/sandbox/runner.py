"""Explicit offline reproduction of one catalogued finding and its controls."""

import hashlib
import re
from pathlib import Path
from time import monotonic
from uuid import uuid4

from app.sandbox.docker import (
    PROOF,
    PYTHON,
    Deadline,
    Docker,
    LocalDocker,
    Refused,
    checked,
    cleanup,
    create_args,
    image_id,
    inspect_policy,
)

ROOT = Path(__file__).resolve().parents[2] / "sandbox"
PROBE_SHA = "15f0eba9401386d0c6d6972ae0d22cb91b4477d63b384db5157f691c2e88f731"
# Limits and content hashes are reviewed together. Never take a path from a PR.
CASES = {
    "last": ("68bf6d74de8fe4008fd208fd819ad22d3605d507cc34077dd11b57efcb11e27e", 4),
    "control": ("89f9ef869e4092cd6a987d2a21c95cc9628efb6be0fc3ebb484368df2a727439", 4),
    "timeout": ("f98f1e6f4960371b61b7327267ae89c00d475be6459b9c7e7fd6015c077d9159", 2),
}
TARGET = {
    "id": "last_item",
    "file_path": "last_item.py",
    "line": 2,
    "category": "bug",
    "severity": "major",
}
OUTCOMES = {
    "IndexError:2": ("reproduced", "index_out_of_range"),
    "last=7": ("not_reproduced", "expected_last_value"),
}


def digest(source: Path) -> str:
    path = source / "subject.txt"
    if (
        path.resolve(strict=True) != path
        or not path.is_file()
        or "," in str(source)
        or list(source.iterdir()) != [path]
    ):
        raise Refused("unsafe_source")
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def reproduce(
    case: str, *, enabled: bool = False, docker: Docker | None = None, reject_check: bool = False
) -> dict:
    started = monotonic()
    result = dict(
        status="unverifiable",
        reason="disabled",
        case=case if case in CASES else None,
        finding=TARGET,
        exit_code=None,
        timed_out=False,
        killed=False,
        cleaned=None,
        duration_ms=0,
        stdout="",
        stderr="",
        evidence={},
    )
    if enabled is not True:
        return result
    if case not in CASES:
        return {**result, "reason": "unknown_case"}

    expected, seconds = CASES[case]
    source = ROOT / "cases" / case
    client = docker if docker is not None else LocalDocker()
    name = "pr-doctor-" + uuid4().hex
    cid = None
    attempted = False
    phase = "setup"
    evidence = result["evidence"]
    result["limits"] = dict(
        network="none",
        user=65532,
        read_only=True,
        cpu=0.5,
        memory_mib=128,
        pids=32,
        tmpfs_mib=8,
        timeout_s=seconds,
    )
    try:
        probe = (ROOT / "probe.py").read_bytes()
        if hashlib.sha256(probe).hexdigest() != PROBE_SHA:
            raise Refused("untrusted_probe")
        if digest(source) != expected:
            raise Refused("untrusted_source")
        evidence["sha256"] = expected
        image = image_id(client)
        result["image_id"] = image
        attempted = True
        created = checked(client.call(*create_args(name, source, image)), "create_failed")
        if not re.fullmatch("[a-f0-9]{64}", created):
            raise Refused("invalid_container_id")
        cid = created
        inspect_policy(client, cid, image, source, False)
        checked(client.call("start", cid), "start_failed")
        inspect_policy(client, cid, image, source, True)
        evidence["inspected"] = True
        phase = "preflight"
        command = ("exec", "-i", cid, *PYTHON, "-")
        # Verification can only tighten the gate, never skip it.
        check = client.call(*command, "check", "0" * 64 if reject_check else expected, data=probe)
        if check.code or check.err or check.out != PROOF or reject_check:
            result["exit_code"] = check.code
            raise Refused("preflight_failed")
        evidence["isolation"] = PROOF
        phase = "probe"
        reply = client.call(*command, "run", expected, data=probe, timeout=seconds)
        result["exit_code"] = reply.code
        # Exact allowlist also discards secrets split across lines or hidden in tracebacks.
        if reply.code or reply.err or reply.out not in OUTCOMES:
            result.update(
                stdout="[redacted]" if reply.out else "", stderr="[redacted]" if reply.err else ""
            )
            raise Refused("unexpected_probe_result")
        state, reason = OUTCOMES[reply.out]
        result.update(status=state, reason=reason, stdout=reply.out[:128])
    except Deadline as exc:
        result.update(reason=phase + "_timeout", timed_out=True)
        if exc.sleeping:
            result["stdout"] = "sleeping"
    except Refused as exc:
        result["reason"] = str(exc)
    except (ValueError, KeyError, IndexError, TypeError, OSError, AttributeError):
        result["reason"] = "invalid_configuration"
    finally:
        if attempted:
            try:
                if result["timed_out"] and cid:
                    killed = client.call("kill", cid, timeout=4)
                    result["killed"] = killed.code == 0 and killed.out == cid
            except (Deadline, Refused, OSError):
                result["killed"] = False  # Force removal below is still mandatory.
            result["cleaned"] = cleanup(client, name, cid)
            try:
                evidence["unchanged"] = digest(source) == expected
            except (OSError, Refused):
                evidence["unchanged"] = False
            if not evidence["unchanged"]:
                result.update(status="unverifiable", reason="source_changed")
            if not result["cleaned"]:
                result.update(status="unverifiable", reason="cleanup_unconfirmed")
        result["duration_ms"] = round((monotonic() - started) * 1000)
    return result
