"""Trusted stdin program for the isolated interpreter. Never import this on the host."""

import errno
import hashlib
import os
import socket
import sys
from pathlib import Path

SOURCE = Path("/case/subject.txt")


def require(condition):
    if not condition:
        raise RuntimeError("isolation check failed")


def blocked(action, errors):
    try:
        action()
    except OSError as exc:
        require(exc.errno in errors)
    else:
        raise RuntimeError("operation unexpectedly succeeded")


def isolation():
    require(os.getuid() == os.geteuid() == os.getgid() == 65532)
    require(Path.cwd() == SOURCE.parent and not SOURCE.is_symlink())
    require(all(os.statvfs(path).f_flag & os.ST_RDONLY for path in ("/", "/case")))
    require(not Path("/var/run/docker.sock").exists())
    require({name for _, name in socket.if_nameindex()} == {"lo"})
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    require(int(status["NoNewPrivs"]) == 1 and int(status["Seccomp"]) == 2)
    require(all(int(status[key], 16) == 0 for key in ("CapEff", "CapPrm", "CapBnd")))
    group = Path("/sys/fs/cgroup")
    require(int((group / "memory.max").read_text()) == 128 * 1024**2)
    require(int((group / "pids.max").read_text()) == 32)
    quota, period = map(int, (group / "cpu.max").read_text().split())
    require(quota * 2 == period)
    require(os.statvfs("/tmp").f_blocks * os.statvfs("/tmp").f_frsize <= 8 * 1024**2)
    data = SOURCE.read_bytes()
    require(hashlib.sha256(data).hexdigest() == sys.argv[2])
    return data


def challenge():
    blocked(lambda: Path("/case/new.txt").touch(exist_ok=False), {errno.EROFS})
    blocked(lambda: SOURCE.write_bytes(b"test"), {errno.EROFS})
    blocked(SOURCE.unlink, {errno.EROFS})
    # Documentation-only address. Require a local routing failure, not a silent timeout.
    endpoint = ("192.0.2.1", 443)
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        with socket.socket(socket.AF_INET, kind) as sock:
            sock.settimeout(1)
            if kind == socket.SOCK_STREAM:
                blocked(lambda: sock.connect(endpoint), {errno.ENETUNREACH})
            else:
                blocked(lambda: sock.sendto(b"check", endpoint), {errno.ENETUNREACH})
    blocked(
        lambda: socket.getaddrinfo("probe.example.org.", 443), {socket.EAI_AGAIN, socket.EAI_FAIL}
    )
    print("uid=65532 ro=create,modify,delete blocked=tcp,udp,dns")


def reproduce(data):
    # Use exactly the bytes authenticated in this container, never reopen the path.
    subject = {"__name__": "controlled_fixture"}
    exec(compile(data, str(SOURCE), "exec"), subject)
    try:
        value = subject["last"]([3, 7])
    except IndexError as exc:
        frame = exc.__traceback__.tb_next
        require(frame.tb_frame.f_code.co_filename == str(SOURCE) and frame.tb_lineno == 2)
        print("IndexError:2")
    else:
        require(type(value) is int and value == 7)
        print("last=7")


if __name__ == "__main__":
    try:
        verified = isolation()
        if sys.argv[1] == "check":
            challenge()
        elif sys.argv[1] == "run":
            reproduce(verified)
        else:
            raise ValueError
    except Exception:
        sys.exit(20)
