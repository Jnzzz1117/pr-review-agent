from app.schemas.review import Finding

ORDER = {"blocker": 0, "major": 1, "minor": 2}


def select_findings(
    findings: list[Finding], changed: dict[str, set[int]], limit: int
) -> tuple[list[Finding], int]:
    """Prefer the severest finding per location, with static winning ties."""
    ranked = sorted(
        findings,
        key=lambda f: (ORDER[f.severity], f.file_path, f.line, f.category, f.source != "static"),
    )
    seen = set()
    kept = []
    inline = truncated = 0
    for hit in ranked:
        key = hit.file_path, hit.line, hit.category
        if key in seen:
            continue
        seen.add(key)
        in_diff = hit.line in changed.get(hit.file_path, set())
        if in_diff:
            if inline >= limit:
                truncated += 1
                continue
            inline += 1
        kept.append(hit.model_copy(update={"in_diff": in_diff}))
    return kept, truncated
