import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.config import ROOT
from app.schemas.review import Finding, Fixture


class ScanError(RuntimeError):
    """A failed scan must not be reported as a clean result."""


def _run(tool: str, args: list[str], directory: Path, timeout: float):
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-m", tool, *args, "change.py"],
            cwd=directory,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode not in (0, 1):
            raise ScanError(f"{tool} exited with code {proc.returncode}")
        data = json.loads(proc.stdout)
        if tool == "bandit":
            if data["errors"]:
                raise ScanError("bandit could not parse the file")
            data = data["results"]
        if not isinstance(data, list) or (proc.returncode == 1 and not data):
            raise ScanError(f"{tool} returned inconsistent results")
        return data
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        raise ScanError(f"{tool}: {type(exc).__name__}") from exc


def _ruff(path: str, item: dict) -> Finding:
    code = item["code"] or "invalid-syntax"
    if code == "F401":
        severity, category, suggestion = "minor", "maintainability", "移除未使用的导入。"
    elif code.startswith("F") or code in {"E999", "invalid-syntax"}:
        severity, category, suggestion = (
            "major",
            "bug",
            "检查名称绑定和语法，修复静态检查指出的错误。",
        )
    else:
        severity, category, suggestion = "minor", "style", "按规则说明调整代码格式。"
    return Finding(
        file_path=path,
        line=item["location"]["row"],
        severity=severity,
        category=category,
        title=f"ruff {code}",
        body=item["message"],
        suggestion=suggestion,
        confidence=1.0,
        source="static",
    )


def _bandit(path: str, item: dict) -> Finding:
    code = item["test_id"]
    return Finding(
        file_path=path,
        line=item["line_number"],
        category="security",
        severity={"HIGH": "blocker", "MEDIUM": "major", "LOW": "minor"}.get(
            item["issue_severity"], "minor"
        ),
        title=f"bandit {code}",
        body=item["issue_text"],
        suggestion=(
            "避免执行输入表达式，按预期数据格式使用受限解析器。"
            if code == "B307"
            else f"核对 {code} 告警的数据来源和安全边界。"
        ),
        confidence={"HIGH": 1.0, "MEDIUM": 0.7, "LOW": 0.4}.get(item["issue_confidence"], 0.0),
        source="static",
    )


def scan(fixture: Fixture, timeout: float) -> list[Finding]:
    results = []
    for file in fixture.files:
        if not file.reviewable:
            continue
        # Never use a PR-controlled path as a filesystem path or import its content.
        with TemporaryDirectory(dir=ROOT, prefix=".scan-") as directory:
            root = Path(directory)
            (root / "change.py").write_text(file.content, encoding="utf-8", newline="")
            ruff = _run(
                "ruff",
                ["check", "--output-format", "json", "--isolated", "--no-cache", "--ignore-noqa"],
                root,
                timeout,
            )
            bandit = _run("bandit", ["-f", "json", "--ignore-nosec"], root, timeout)
        results.extend(_ruff(file.filename, item) for item in ruff)
        results.extend(_bandit(file.filename, item) for item in bandit)
    return results
