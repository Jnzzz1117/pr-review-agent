import base64
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.config import ROOT
from app.integrations.github_client import GitHubError, HttpGitHubClient
from app.services.github_fixture import StaleHead, build_fixture


@pytest.fixture
def app(settings):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with TemporaryDirectory(dir=ROOT) as tmp:
        path = Path(tmp) / "test.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        settings.github_app_id = "147"
        settings.github_installation_id = 225
        settings.github_private_key_path = str(path)
        settings.github_api_base_url = "https://github.invalid"
        yield settings, key.public_key()


def make_client(app, handler, expires=3600):
    config, public_key = app
    calls = []

    def handle(request):
        assert request.url.host == "github.invalid"
        assert request.extensions["timeout"]["read"] == config.github_timeout_seconds
        calls.append(request)
        auth = request.headers["authorization"].split(" ")[1]
        if request.url.path in {"/app/installations/225/access_tokens", "/app"}:
            token = jwt.decode(auth, public_key, algorithms=["RS256"], issuer="147")
            now = int(time.time())
            assert 59 <= now - token["iat"] <= 63 and 535 <= token["exp"] - now <= 540
            if request.url.path == "/app":
                return httpx.Response(200, json={"slug": "test-reviewer"})
            assert request.method == "POST"
            expiry = datetime.now(UTC) + timedelta(seconds=expires)
            return httpx.Response(
                201, json={"token": "installation-credential", "expires_at": expiry.isoformat()}
            )
        assert auth == "installation-credential"
        return handler(request)

    return HttpGitHubClient(config, transport=httpx.MockTransport(handle)), calls


def test_jwt_cache_pagination_and_comments(app):
    posts = []

    def respond(req):
        path = req.url.path
        if req.method == "POST":
            posts.append((path, json.loads(req.content)))
            return httpx.Response(201, json={"id": 6_000_000_000})
        if path.endswith("/pulls/8"):
            return httpx.Response(200, json={"head": {"sha": "f" * 40}})
        page = int(req.url.params["page"])
        assert req.url.params["per_page"] == "100"
        headers = {"Link": '<https://unrelated.invalid/page2>; rel="next"'} if page == 1 else {}
        if path.endswith("/files"):
            return httpx.Response(200, headers=headers, json=[{"filename": f"{page}.py"}])
        marker = "<!-- pr-review-agent:run:1:summary -->"
        user = (
            {"type": "User", "login": "malicious"}
            if page == 1
            else {"type": "Bot", "login": "test-reviewer[bot]"}
        )
        return httpx.Response(
            200, headers=headers, json=[{"user": user, "body": marker, "id": page}]
        )

    github, calls = make_client(app, respond)
    try:
        assert github.get_pr("a/b", 8)["head"]["sha"] == "f" * 40
        assert [f["filename"] for f in github.list_files("a/b", 8)] == ["1.py", "2.py"]
        for method in (github.list_review_comments, github.list_issue_comments):
            assert [item["id"] for item in method("a/b", 8)] == [2]
        params = {
            "body": "test",
            "commit_id": "f" * 40,
            "path": "src/x.py",
            "line": 12,
            "side": "RIGHT",
        }
        assert github.create_review_comment("a/b", 8, **params) == 6_000_000_000
        assert github.create_issue_comment("a/b", 8, body="summary") == 6_000_000_000
        assert posts == [
            ("/repos/a/b/pulls/8/comments", params),
            ("/repos/a/b/issues/8/comments", {"body": "summary"}),
        ]
        assert sum(r.url.path.endswith("access_tokens") for r in calls) == 1
    finally:
        github.close()


def test_token_is_renewed_before_expiry(app):
    github, calls = make_client(app, lambda req: httpx.Response(200, json={}), expires=40)
    try:
        github.get_pr("a/b", 1)
        github.get_pr("a/b", 1)
        assert sum(r.url.path.endswith("access_tokens") for r in calls) == 2
    finally:
        github.close()


@pytest.mark.parametrize("code", [401, 403, 429, 500])
def test_api_error_redacts_response(app, code):
    github, _ = make_client(app, lambda req: httpx.Response(code, text="server sensitive detail"))
    try:
        with pytest.raises(GitHubError) as exc:
            github.get_pr("a/b", 1)
        assert exc.value.status == code and "sensitive" not in str(exc.value)
    finally:
        github.close()


def test_fixture_uses_exact_revision_skips_invalid_files(app, clean, defective):
    sha = "a" * 40
    files = [clean.files[0].model_dump(), defective.files[0].model_dump()]
    files[0]["status"] = "renamed"
    files[1]["status"] = "modified"
    files.extend(
        [
            {"filename": "delete.py", "status": "removed", "patch": "@@ skip"},
            {"filename": "notes.md", "status": "added", "patch": "@@ skip"},
            {"filename": "no.py", "status": "added"},
            {"filename": "large.py", "status": "added", "patch": "@@ skip", "size": 10**8},
        ]
    )
    files.extend(
        {"filename": name, "status": "added", "patch": "@@ -0,0 +1 @@\n+ok\n"}
        for name in ("binary.py", "invalid.py", "wrong.py", "unavailable.py", "dir/file #3.py")
    )
    expected = {"binary.py": b"\x00", "wrong.py": b"mismatch", "dir/file #3.py": b"ok\n"}
    expected.update({f["filename"]: f["content"].encode() for f in files[:2]})

    def respond(req):
        if req.url.path.endswith("/pulls/8"):
            return httpx.Response(200, json={"head": {"sha": sha}, "title": "pr"})
        if req.url.path.endswith("/files"):
            return httpx.Response(200, json=files)
        assert req.url.params["ref"] == sha
        path = req.url.path.split("/contents/")[1]
        if path == "unavailable.py":
            return httpx.Response(404)
        body = base64.b64encode(expected[path]).decode() if path != "invalid.py" else "?"
        return httpx.Response(200, json={"encoding": "base64", "content": body})

    github, _ = make_client(app, respond)
    try:
        result = build_fixture(github, "a/b", 8, sha, app[0])
        assert [f.filename for f in result.files] == [
            "src/names.py",
            "src/parser.py",
            "dir/file #3.py",
        ]
        assert result.files[0].content == clean.files[0].content and result.head_sha == sha
        with pytest.raises(StaleHead):
            build_fixture(github, "a/b", 8, "b" * 40, app[0])
    finally:
        github.close()


def test_no_network_for_invalid_paths(app):
    github, calls = make_client(app, lambda _: pytest.fail("unexpected request"))
    try:
        assert github.get_content("a/b", "../unsafe.py", "a" * 40) is None
        with pytest.raises(ValueError):
            github.get_pr("a/..", 42)
        assert not calls
    finally:
        github.close()
