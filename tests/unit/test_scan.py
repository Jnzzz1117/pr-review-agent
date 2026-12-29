import json
import subprocess
from pathlib import Path

import pytest

from app.core.config import ROOT
from app.schemas.review import ChangedFile
from app.services.diff_parser import added_lines, parse_diff
from app.services.static_scanner import ScanError, scan


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ("@@ -0,0 +1,2 @@\n+one\n+two", {1, 2}),
        ("@@ -5 +5 @@ def f():\n-old\n+new", {5}),
        ("@@ -3,2 +3 @@\n-old\n same", set()),
        ("@@ -1 +0,0 @@\n-old", set()),
        ("@@ -2,2 +2,3 @@\n a\n+x\n b\n@@ -9 +10 @@\n-y\n+z", {3, 10}),
        ("--- a/file\n+++ b/file\n@@ -1 +1 @@\n-a\n+++b\n\\ No newline at end of file", {1}),
        ("@@ -8,3 +7,2 @@\r\n-a\r\n b\r\n-c\r\n+d\r\n", {8}),
    ],
)
def test_added_lines(patch, expected):
    assert added_lines(patch) == expected


@pytest.mark.parametrize("patch", ["@@ bad", "@@ -1,2 +1 @@\n a", "+oops", "@@ -0,0 +1 @@\n+x\n+y"])
def test_malformed_diff_rejected(patch):
    with pytest.raises(ValueError):
        added_lines(patch)


def test_mismatched_content_rejected():
    with pytest.raises(ValueError, match="content"):
        added_lines("@@ -0,0 +1 @@\n+foo", "bar")


def test_files_have_separate_positions(defective, clean):
    defective.files.extend(clean.files)
    defective.files.extend(
        [
            ChangedFile(filename="README.md", status="added", patch="", content="text"),
            ChangedFile(filename="old.py", status="removed", patch="@@ -1 +0,0 @@\n-a", content=""),
        ]
    )
    assert parse_diff(defective) == {"src/parser.py": {1, 2, 3, 4, 5}, "src/names.py": {1, 2}}


def test_static_rules_have_real_positions(defective):
    hits = scan(defective, 30)
    assert [(h.file_path, h.line, h.title, h.severity, h.category) for h in hits] == [
        ("src/parser.py", 1, "ruff F401", "minor", "maintainability"),
        ("src/parser.py", 5, "bandit B307", "major", "security"),
    ]
    assert all(h.line in parse_diff(defective)[h.file_path] for h in hits)


def test_clean_scan(clean):
    assert scan(clean, 30) == []


def test_fixture_is_only_text(clean, monkeypatch):
    seen = []
    run = subprocess.run

    def track(argv, **kwargs):
        seen.append((argv, Path(kwargs["cwd"])))
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", track)
    clean.files[0].filename = "../../escaped.py"
    clean.files[0].content = 'raise RuntimeError("must never execute")\n'
    scan(clean, 30)
    assert [args[args.index("-m") + 1] for args, _ in seen] == ["ruff", "bandit"]
    for argv, path in seen:
        assert "-I" in argv and argv[-1] == "change.py"
        assert path.parent == ROOT and not path.exists()


def test_failed_scanner_is_not_clean(clean, monkeypatch):
    def failed(*args, **kwargs):
        return subprocess.CompletedProcess([], 1, json.dumps({"errors": ["parse error"]}))

    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(ScanError):
        scan(clean, 30)


def test_comments_cannot_suppress_inspection(defective):
    defective.files[0].content = "import os  # noqa: F401\nvalue = eval('1')  # nosec B307\n"
    assert [(hit.title, hit.line) for hit in scan(defective, 30)] == [
        ("ruff I001", 1),
        ("ruff F401", 1),
        ("bandit B307", 2),
    ]


def test_no_extra_line_after_final_newline():
    with pytest.raises(ValueError, match="content"):
        added_lines("@@ -1,0 +2 @@\n+\n", "a\n")
