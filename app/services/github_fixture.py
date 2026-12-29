from loguru import logger

from app.core.config import Settings
from app.integrations.github_client import GitHubClient
from app.schemas.review import ChangedFile, Fixture
from app.services.diff_parser import added_lines


class StaleHead(Exception):
    """The queued revision is no longer the pull request's head."""


def ensure_current(github: GitHubClient, repo: str, number: int, head_sha: str) -> dict:
    pr = github.get_pr(repo, number)
    if pr["head"]["sha"] != head_sha:
        raise StaleHead
    return pr


def build_fixture(
    github: GitHubClient, repo: str, number: int, head_sha: str, settings: Settings
) -> Fixture:
    pr = ensure_current(github, repo, number, head_sha)
    files = []
    skipped = 0
    for item in github.list_files(repo, number):
        path, status = item["filename"], item["status"]
        if status not in {"added", "modified", "renamed"} or not path.endswith(".py"):
            continue
        patch = item.get("patch")
        if (
            not isinstance(patch, str)
            or "@@ " not in patch
            or item.get("size", 0) > settings.github_max_file_bytes
        ):
            logger.warning("skip_missing_patch_or_large_file")
            skipped += 1
            continue
        content = github.get_content(repo, path, head_sha)
        if (
            content is None
            or "\x00" in content
            or len(content.encode()) > settings.github_max_file_bytes
        ):
            logger.warning("skip_unavailable_binary_or_large_file")
            skipped += 1
            continue
        try:
            added_lines(patch, content)
            files.append(ChangedFile(filename=path, status=status, patch=patch, content=content))
        except ValueError:
            logger.warning("skip_invalid_diff")
            skipped += 1
    # The files endpoint tracks the live PR. Reject mixed versions after pagination.
    ensure_current(github, repo, number, head_sha)
    logger.bind(scanned_files=len(files), skipped_files=skipped).info("fixture_ready")
    return Fixture(
        repo_full_name=repo,
        pr_number=number,
        head_sha=head_sha,
        title=pr.get("title") or f"PR #{number}",
        files=files,
    )
