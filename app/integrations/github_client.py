"""Synchronous GitHub App client used only from the worker's review thread."""

import base64
import binascii
import re
import time
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Protocol
from urllib.parse import quote

import httpx
import jwt
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app.core.config import ROOT, Settings


class GitHubClient(Protocol):
    def get_pr(self, repo: str, number: int) -> dict: ...
    def list_files(self, repo: str, number: int) -> list[dict]: ...
    def get_content(self, repo: str, path: str, sha: str) -> str | None: ...
    def list_review_comments(self, repo: str, number: int) -> list[dict]: ...
    def list_issue_comments(self, repo: str, number: int) -> list[dict]: ...
    def create_review_comment(
        self, repo: str, number: int, *, body: str, commit_id: str, path: str, line: int, side: str
    ) -> int: ...
    def create_issue_comment(self, repo: str, number: int, *, body: str) -> int: ...


class GitHubError(RuntimeError):
    """Never include request headers, response text or URLs in a task failure."""

    def __init__(self, status: int):
        self.status = status
        super().__init__(f"GitHub API status {status}")


def _repo(repo: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repo) or repo.split("/")[1] in {
        ".",
        "..",
    }:
        raise ValueError("Invalid GitHub repo")
    return f"repos/{repo}"


class HttpGitHubClient:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None):
        if not (
            settings.github_app_id.isdecimal()
            and settings.github_installation_id
            and settings.github_private_key_path
        ):
            raise ValueError("Missing GitHub App configuration")
        base = httpx.URL(settings.github_api_base_url)
        if base.scheme != "https" or base.userinfo or base.query or base.fragment or not base.host:
            raise ValueError("Expected HTTPS GitHub API base URL")
        path = ROOT / Path(settings.github_private_key_path)
        try:
            self._key = load_pem_private_key(path.read_bytes(), password=None)
        except (OSError, ValueError, TypeError):
            raise ValueError("Check the GitHub App PEM file") from None
        self._settings = settings
        self._token = ""
        self._expires = 0.0
        self._bot = None
        self._lock = Lock()
        self._http = httpx.Client(
            base_url=base,
            transport=transport,
            timeout=settings.github_timeout_seconds,
            follow_redirects=False,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
        )

    def close(self) -> None:
        self._http.close()

    def _jwt(self) -> str:
        now = int(time.time())
        return jwt.encode(
            {"iss": self._settings.github_app_id, "iat": now - 60, "exp": now + 540},
            self._key,
            algorithm="RS256",
        )

    def _send(self, method: str, path: str, token: str, **kwargs) -> httpx.Response:
        try:
            response = self._http.request(
                method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
            )
        except httpx.HTTPError:
            raise GitHubError(0) from None
        if not response.is_success:
            raise GitHubError(response.status_code)
        return response

    def _installation_token(self) -> str:
        with self._lock:
            if time.time() >= self._expires - 60:
                installation = self._settings.github_installation_id
                data = self._send(
                    "POST", f"app/installations/{installation}/access_tokens", self._jwt()
                ).json()
                expires = datetime.fromisoformat(data["expires_at"]).timestamp()
                if not data.get("token") or expires <= time.time():
                    raise GitHubError(401)
                self._token = data["token"]
                self._expires = expires
            return self._token

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        token = self._installation_token()
        try:
            return self._send(method, path, token, **kwargs)
        except GitHubError as exc:
            if exc.status == 401:
                with self._lock:
                    if self._token == token:
                        self._expires = 0
            raise

    def _pages(self, path: str) -> list[dict]:
        result = []
        page = 1
        while True:
            response = self._request("GET", path, params={"per_page": 100, "page": page})
            items = response.json()
            if not isinstance(items, list):
                raise ValueError("Expected GitHub list")
            result.extend(items)
            # Never follow an arbitrary link with an installation token.
            if "next" not in response.links:
                return result
            page += 1

    def get_pr(self, repo: str, number: int) -> dict:
        return self._request("GET", f"{_repo(repo)}/pulls/{number}").json()

    def list_files(self, repo: str, number: int) -> list[dict]:
        return self._pages(f"{_repo(repo)}/pulls/{number}/files")

    def get_content(self, repo: str, path: str, sha: str) -> str | None:
        if any(part in {"", ".", ".."} for part in path.split("/")) or "\\" in path:
            return None
        try:
            data = self._request(
                "GET", f"{_repo(repo)}/contents/{quote(path, safe='/')}", params={"ref": sha}
            ).json()
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        limit = self._settings.github_max_file_bytes
        if (
            not isinstance(data, dict)
            or data.get("encoding") != "base64"
            or data.get("type", "file") != "file"
            or data.get("size", 0) > limit
        ):
            return None
        try:
            raw = base64.b64decode("".join(data["content"].split()), validate=True)
            if len(raw) > limit or b"\x00" in raw:
                return None
            return raw.decode("utf-8")
        except (ValueError, KeyError, binascii.Error, AttributeError):
            return None

    def _ours(self, comment: dict) -> bool:
        user = comment.get("user") or {}
        if user.get("type") != "Bot" or "<!-- pr-review-agent:" not in (comment.get("body") or ""):
            return False
        app = comment.get("performed_via_github_app")
        if app:
            return str(app.get("id")) == self._settings.github_app_id
        with self._lock:
            if not self._bot:
                slug = self._send("GET", "app", self._jwt()).json()["slug"]
                self._bot = f"{slug}[bot]"
        return user.get("login") == self._bot

    def list_review_comments(self, repo: str, number: int) -> list[dict]:
        return [c for c in self._pages(f"{_repo(repo)}/pulls/{number}/comments") if self._ours(c)]

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        return [c for c in self._pages(f"{_repo(repo)}/issues/{number}/comments") if self._ours(c)]

    def _create(self, endpoint: str, **payload) -> int:
        result = self._request("POST", endpoint, json=payload).json()
        value = result.get("id")
        if type(value) is not int or value <= 0:
            raise ValueError("Missing GitHub comment id")
        return value

    def create_review_comment(
        self, repo: str, number: int, *, body: str, commit_id: str, path: str, line: int, side: str
    ) -> int:
        return self._create(
            f"{_repo(repo)}/pulls/{number}/comments",
            body=body,
            commit_id=commit_id,
            path=path,
            line=line,
            side=side,
        )

    def create_issue_comment(self, repo: str, number: int, *, body: str) -> int:
        return self._create(f"{_repo(repo)}/issues/{number}/comments", body=body)
