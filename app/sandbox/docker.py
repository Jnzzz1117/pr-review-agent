"""Only the local Docker CLI is a subprocess. No shell, checkout or host interpreter."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

IMAGE = "pr-doctor-sandbox:1"
USER = "65532:65532"
PYTHON = ["/usr/local/bin/python", "-I", "-S", "-B"]
HOLD = [*PYTHON, "-c", "import time; time.sleep(45)"]
TMPFS = "rw,noexec,nosuid,nodev,size=8m"
MEMORY = 128 * 1024**2
LABEL = "pr-doctor.sandbox"
PROOF = "uid=65532 ro=create,modify,delete blocked=tcp,udp,dns"
ENV_KEYS = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256", "PYTHON_PIP_VERSION"}


class Refused(Exception):
    """Only fixed reason codes are allowed across the logging boundary."""


class Deadline(Exception):
    def __init__(self, sleeping=False):
        self.sleeping = sleeping


@dataclass(frozen=True)
class Reply:
    code: int
    out: str = ""
    err: str = ""


class Docker(Protocol):
    def call(self, *args: str, data: bytes = b"", timeout: float = 8) -> Reply: ...


class LocalDocker:
    def call(self, *args: str, data: bytes = b"", timeout: float = 8) -> Reply:
        docker = shutil.which("docker.exe" if os.name == "nt" else "docker")
        if not docker:
            raise Refused("docker_unavailable")
        host = (
            "npipe:////./pipe/dockerDesktopLinuxEngine"
            if os.name == "nt"
            else "unix:///var/run/docker.sock"
        )
        env = {
            k: os.environ[k]
            for k in (
                "SystemRoot",
                "PATH",
                "USERPROFILE",
                "HOME",
                "TEMP",
                "TMP",
                "LOCALAPPDATA",
                "APPDATA",
            )
            if k in os.environ
        }
        try:
            proc = subprocess.run(
                [docker, "--host", host, *args],
                input=data,
                capture_output=True,
                timeout=timeout,
                env=env,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise Deadline((exc.stdout or b"").strip() == b"sleeping") from None
        except OSError:
            raise Refused("docker_unavailable") from None
        return Reply(
            proc.returncode,
            proc.stdout.decode(errors="replace").strip(),
            proc.stderr.decode(errors="replace").strip(),
        )


def checked(reply: Reply, reason: str) -> str:
    if reply.code or reply.err:
        raise Refused(reason)
    return reply.out


def image_id(docker: Docker) -> str:
    if (
        checked(docker.call("version", "--format", "{{.Server.Os}}"), "docker_unavailable")
        != "linux"
    ):
        raise Refused("linux_required")
    raw = checked(docker.call("image", "inspect", IMAGE), "image_unavailable")
    (image,) = json.loads(raw)
    config = image["Config"]
    if not (
        re.fullmatch(r"sha256:[0-9a-f]{64}", image["Id"])
        and config["Labels"].get("pr-doctor.sandbox.version") == "1"
        and config["User"] == USER
        and config["Entrypoint"] == HOLD
        and not config.get("Cmd")
        and not config.get("Volumes")
        and not config.get("Healthcheck")
    ):
        raise Refused("image_policy")
    return image["Id"]


def create_args(name: str, source: Path, image: str) -> list[str]:
    return [
        "create",
        "--pull=never",
        "--rm",
        "--name",
        name,
        "--label",
        f"{LABEL}={name}",
        "--network",
        "none",
        "--ipc",
        "none",
        "--user",
        USER,
        "--workdir",
        "/case",
        "--read-only",
        "--tmpfs",
        f"/tmp:{TMPFS}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--cpus",
        "0.5",
        "--memory",
        "128m",
        "--memory-swap",
        "128m",
        "--pids-limit",
        "32",
        "--log-driver",
        "none",
        "--mount",
        f"type=bind,src={source},dst=/case,readonly,bind-recursive=disabled",
        image,
    ]


def inspect_policy(docker: Docker, cid: str, image: str, source: Path, running: bool) -> None:
    raw = checked(docker.call("inspect", "--type", "container", cid), "inspect_failed")
    (info,) = json.loads(raw)
    c, h = info["Config"], info["HostConfig"]
    binds = info["Mounts"]
    if not (
        info["Id"] == cid
        and info["Image"] == image
        and info["State"]["Running"] is running
        and c["User"] == USER
        and c["WorkingDir"] == "/case"
        and c["Entrypoint"] == HOLD
        and not c.get("Cmd")
        and not c.get("ExposedPorts")
        and all(pair.partition("=")[0] in ENV_KEYS for pair in c["Env"])
        and h["NetworkMode"] == "none"
        and h["IpcMode"] == "none"
        and h["PidMode"] == ""
        and h["Privileged"] is False
        and h["ReadonlyRootfs"] is True
        and h["AutoRemove"] is True
        and h["CapDrop"] == ["ALL"]
        and not h["CapAdd"]
        and not h["Devices"]
        and h["SecurityOpt"] in (["no-new-privileges"], ["no-new-privileges:true"])
        and not h["PortBindings"]
        and h["PublishAllPorts"] is False
        and h["Memory"] == h["MemorySwap"] == MEMORY
        and h["NanoCpus"] == 500_000_000
        and h["PidsLimit"] == 32
        and h["Tmpfs"] == {"/tmp": TMPFS}
        and h["LogConfig"]["Type"] == "none"
        and len(binds) == 1
        and binds[0]["Type"] == "bind"
        and binds[0]["Destination"] == "/case"
        and binds[0]["RW"] is False
        and Path(binds[0]["Source"]) == source
        and (not running or set(info["NetworkSettings"]["Networks"]) == {"none"})
    ):
        raise Refused("isolation_mismatch")


def cleanup(docker: Docker, name: str, cid: str | None) -> bool:
    """Recover by random label even when create lost its reply. Verify removal."""
    selector = f"id={cid}" if cid else f"label={LABEL}={name}"
    query = ("ps", "-aq", "--no-trunc", "--filter", selector)
    try:
        for _ in range(3):
            ids = checked(docker.call(*query), "cleanup_failed").splitlines()
            if not ids:
                return True
            for ident in ids:
                if not re.fullmatch("[0-9a-f]{64}", ident) or (cid and ident != cid):
                    return False
                docker.call("rm", "-f", ident)
    except (Refused, Deadline, OSError):
        return False
    return False
