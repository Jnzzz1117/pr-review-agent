import re

from app.schemas.review import Fixture

HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$")


def added_lines(patch: str, content: str | None = None) -> set[int]:
    """Track the new side of each hunk. Reject truncated or misaligned patches."""
    changed = set()
    lines = None
    if content is not None:
        lines = content.replace("\r\n", "\n").split("\n")
        if lines[-1] == "":
            lines.pop()  # A final newline is not an additional addressable line.
    old_left = new_left = 0
    row = 0
    in_hunk = False
    for line in patch.replace("\r\n", "\n").split("\n"):
        if line.startswith("@@"):
            match = HEADER.fullmatch(line)
            if not match or old_left or new_left:
                raise ValueError("invalid diff header or incomplete hunk")
            old_left = int(match[2] or 1)
            row, new_left = int(match[3]), int(match[4] or 1)
            in_hunk = True
            continue
        if line == r"\ No newline at end of file" or not line:
            continue
        if not in_hunk:
            if line.startswith(("diff ", "index ", "--- ", "+++ ", "new file ", "deleted file ")):
                continue
            raise ValueError("missing diff header")
        marker = line[0]
        if marker not in " +-":
            raise ValueError("invalid diff line")
        if marker in " -":
            old_left -= 1
        if marker in " +":
            if row < 1 or (lines is not None and (row > len(lines) or lines[row - 1] != line[1:])):
                raise ValueError("patch does not match content")
            if marker == "+":
                changed.add(row)
            new_left -= 1
            row += 1
        if min(old_left, new_left) < 0:
            raise ValueError("hunk exceeds declared size")
    if old_left or new_left:
        raise ValueError("incomplete hunk")
    return changed


def parse_diff(fixture: Fixture) -> dict[str, set[int]]:
    return {
        file.filename: added_lines(file.patch, file.content)
        for file in fixture.files
        if file.reviewable
    }
