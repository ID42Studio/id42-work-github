"""Provider reads and writes against a scripted GitHub API."""

from pathlib import Path

import httpx
import pytest
from tests.fakes import GitHubDouble, seed_issue, seed_pull
from tests.helpers import CREDENTIAL, REPO, assert_secret_absent, call, config

from id42_work_github import (
    ISSUE_COMMENT,
    ISSUE_CREATE,
    ISSUE_GET,
    ISSUE_LIST,
    LABEL_ADD,
    PULL_COMMENT,
    PULL_GET,
    PULL_LIST,
    REPO_GET,
    GithubProvider,
)
from id42_work_github.errors import (
    GithubApiError,
    GithubError,
    GithubOperationConflictError,
    GithubParamsError,
    GithubRateLimitError,
    GithubTransportError,
    GithubUncertainWriteError,
)
from id42_work_github.marker import format_marker
from id42_work_github.store import MemoryOperationStore


def _provider(
    api: GitHubDouble,
    *,
    store: MemoryOperationStore | None = None,
    **overrides: object,
) -> GithubProvider:
    return GithubProvider(config(**overrides), transport=api.transport(), store=store)


@pytest.mark.asyncio
async def test_reads_project_and_filter_pull_requests() -> None:
    api = GitHubDouble()
    seed_issue(api, 3, "hello")
    seed_pull(api, 9)
    provider = _provider(api)
    repo = await provider.invoke(REPO_GET, {"repository": "ACME/WIDGETS"}, call())
    assert isinstance(repo, dict)
    assert repo["full_name"] == "acme/widgets"
    listed = await provider.invoke(
        ISSUE_LIST,
        {"repository": REPO, "state": "all", "labels": ["bug"], "since": "2026-11-28T00:00:00Z"},
        call(),
    )
    assert isinstance(listed, dict)
    assert listed["filtered_pull_requests"] == 1
    issues = listed["issues"]
    assert isinstance(issues, list)
    first_issue = issues[0]
    assert isinstance(first_issue, dict)
    assert first_issue["number"] == 3
    issue = await provider.invoke(ISSUE_GET, {"repository": REPO, "issue_number": 3}, call())
    assert isinstance(issue, dict) and issue["pull_request"] is False
    with pytest.raises(GithubApiError, match=r"github\.pull\.get"):
        await provider.invoke(ISSUE_GET, {"repository": REPO, "issue_number": 9}, call())
    pulls = await provider.invoke(
        PULL_LIST, {"repository": REPO, "head": "ada:feature", "base": "main"}, call()
    )
    assert isinstance(pulls, dict)
    pull_rows = pulls["pulls"]
    assert isinstance(pull_rows, list)
    first_pull = pull_rows[0]
    assert isinstance(first_pull, dict)
    assert first_pull["number"] == 9
    pull = await provider.invoke(PULL_GET, {"repository": REPO, "pull_number": 9}, call())
    assert isinstance(pull, dict) and pull["head_sha"] == "abc123"
    assert api.posts() == []
    assert_secret_absent(repr(provider))
    await provider.aclose()


@pytest.mark.asyncio
async def test_issue_list_reports_a_next_page() -> None:
    api = GitHubDouble()
    api.issue_list_next = True
    seed_issue(api, 1)
    provider = _provider(api)
    listed = await provider.invoke(
        ISSUE_LIST, {"repository": REPO, "page": 2, "per_page": 10}, call()
    )
    assert isinstance(listed, dict) and listed["has_next"] is True
    await provider.aclose()


@pytest.mark.asyncio
async def test_refuses_unknown_repos_and_capabilities_before_http() -> None:
    api = GitHubDouble()
    provider = _provider(api)
    with pytest.raises(GithubParamsError, match="allow-list"):
        await provider.invoke(REPO_GET, {"repository": "other/repo"}, call())
    with pytest.raises(GithubParamsError, match="unknown capability"):
        await provider.invoke("github.repo.delete", {}, call())
    assert api.calls == []
    await provider.aclose()


@pytest.mark.asyncio
async def test_create_embeds_the_marker_and_replays_the_stored_result() -> None:
    api = GitHubDouble()
    provider = _provider(api)
    operation = call()
    created = await provider.invoke(
        ISSUE_CREATE, {"repository": REPO, "title": "Leak", "body": "Please"}, operation
    )
    assert isinstance(created, dict)
    assert created["number"] == 1
    assert created["operation_id"] == str(operation.operation_id)
    stored = api.issues[1]["body"]
    assert isinstance(stored, str)
    assert format_marker(operation.operation_id) in stored
    assert CREDENTIAL not in stored
    again = await provider.invoke(
        ISSUE_CREATE, {"repository": REPO, "title": "Leak", "body": "Please"}, operation
    )
    assert again == created
    assert api.posts() == ["/repos/acme/widgets/issues"]
    with pytest.raises(GithubOperationConflictError):
        await provider.invoke(
            ISSUE_CREATE, {"repository": REPO, "title": "Other", "body": "Please"}, operation
        )
    await provider.aclose()


@pytest.mark.asyncio
async def test_comments_use_the_issue_conversation_api() -> None:
    api = GitHubDouble()
    seed_issue(api, 4)
    seed_pull(api, 8)
    provider = _provider(api)
    issue_call = call()
    commented = await provider.invoke(
        ISSUE_COMMENT, {"repository": REPO, "issue_number": 4, "body": "Seen"}, issue_call
    )
    assert isinstance(commented, dict) and commented["issue_number"] == 4
    pull_call = call()
    pull_comment = await provider.invoke(
        PULL_COMMENT, {"repository": REPO, "pull_number": 8, "body": "Lgtm"}, pull_call
    )
    assert isinstance(pull_comment, dict) and pull_comment["pull_number"] == 8
    assert "/repos/acme/widgets/issues/8/comments" in api.posts()
    assert all("/pulls/" not in path or not path.endswith("/comments") for path in api.posts())
    replay = await provider.invoke(
        PULL_COMMENT, {"repository": REPO, "pull_number": 8, "body": "Lgtm"}, pull_call
    )
    assert replay == pull_comment
    assert api.posts().count("/repos/acme/widgets/issues/8/comments") == 1
    await provider.aclose()


@pytest.mark.asyncio
async def test_comment_on_a_missing_issue_does_not_post() -> None:
    api = GitHubDouble()
    provider = _provider(api)
    with pytest.raises(GithubApiError) as exc:
        await provider.invoke(
            ISSUE_COMMENT, {"repository": REPO, "issue_number": 404, "body": "hi"}, call()
        )
    assert exc.value.status_code == 404
    assert api.posts() == []
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_add_is_idempotent_and_does_not_create_definitions() -> None:
    api = GitHubDouble()
    seed_issue(api, 2, "plain")
    api.issues[2]["labels"] = []
    provider = _provider(api)
    operation = call()
    added = await provider.invoke(
        LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, operation
    )
    assert isinstance(added, dict) and added["present"] is True
    assert api.posts() == ["/repos/acme/widgets/issues/2/labels"]
    again = await provider.invoke(
        LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, operation
    )
    assert isinstance(again, dict) and again["present"] is True
    assert api.posts() == ["/repos/acme/widgets/issues/2/labels"]
    api.issues[2]["labels"] = []
    readded = await provider.invoke(
        LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, operation
    )
    assert isinstance(readded, dict) and readded["present"] is True
    assert api.posts().count("/repos/acme/widgets/issues/2/labels") == 2
    fresh = call()
    api.defined_labels.clear()
    with pytest.raises(GithubApiError, match="does not create labels"):
        await provider.invoke(
            LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "missing"}, fresh
        )
    assert "/repos/acme/widgets/issues/2/labels" not in api.posts()[2:]
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_already_present_does_not_post() -> None:
    api = GitHubDouble()
    seed_issue(api, 2)
    provider = _provider(api)
    result = await provider.invoke(
        LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "BUG"}, call()
    )
    assert isinstance(result, dict) and result["label"] == "BUG"
    assert api.posts() == []
    await provider.aclose()


@pytest.mark.asyncio
async def test_write_timeout_is_uncertain_and_a_later_invoke_finds_the_marker() -> None:
    api = GitHubDouble()
    api.post_failure = "read_timeout"
    api.record_failed_post = True
    provider = _provider(api)
    operation = call()
    with pytest.raises(GithubUncertainWriteError) as exc:
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert exc.value.operation_id == operation.operation_id
    assert_secret_absent(str(exc.value))
    found = await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert isinstance(found, dict) and found["number"] == 1
    assert api.posts() == ["/repos/acme/widgets/issues"]
    await provider.aclose()


@pytest.mark.asyncio
async def test_server_error_then_not_applied_sends_again() -> None:
    api = GitHubDouble()
    api.post_failure = "500"
    provider = _provider(api)
    operation = call()
    with pytest.raises(GithubUncertainWriteError, match="500"):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    created = await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert isinstance(created, dict) and created["number"] == 1
    assert len(api.posts()) == 2
    await provider.aclose()


@pytest.mark.asyncio
async def test_validation_error_and_rate_limit_are_definite() -> None:
    api = GitHubDouble()
    api.post_failure = "422"
    provider = _provider(api)
    operation = call()
    with pytest.raises(GithubApiError) as exc:
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert exc.value.status_code == 422
    api.post_failure = "429"
    with pytest.raises(GithubRateLimitError) as limited:
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert limited.value.retry_after == 12
    assert_secret_absent(str(limited.value))
    created = await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert isinstance(created, dict)
    await provider.aclose()


@pytest.mark.asyncio
async def test_connect_error_does_not_need_reconciliation() -> None:
    api = GitHubDouble()
    api.post_failure = "connect"
    provider = _provider(api)
    with pytest.raises(GithubTransportError):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, call())
    await provider.aclose()


@pytest.mark.asyncio
async def test_redirect_on_a_write_is_uncertain_and_not_followed() -> None:
    api = GitHubDouble()
    api.post_failure = "302"
    provider = _provider(api)
    with pytest.raises(GithubUncertainWriteError, match="302"):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, call())
    assert all(path.startswith("/repos/") for _, path in api.calls)
    await provider.aclose()


@pytest.mark.asyncio
async def test_incomplete_scan_does_not_send_the_write_again() -> None:
    api = GitHubDouble()
    api.post_failure = "500"
    api.issue_list_next = True
    provider = _provider(api, reconcile_max_pages=1)
    operation = call()
    with pytest.raises(GithubUncertainWriteError):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    posts = len(api.posts())
    with pytest.raises(GithubUncertainWriteError, match="could not be found"):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert len(api.posts()) == posts
    await provider.aclose()


@pytest.mark.asyncio
async def test_two_markers_are_unknown() -> None:
    api = GitHubDouble()
    api.post_failure = "read_timeout"
    api.record_failed_post = True
    provider = _provider(api)
    operation = call()
    with pytest.raises(GithubUncertainWriteError):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    api.issues[2] = dict(api.issues[1])
    api.issues[2]["number"] = 2
    with pytest.raises(GithubUncertainWriteError, match="could not be found"):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert api.posts() == ["/repos/acme/widgets/issues"]
    await provider.aclose()


@pytest.mark.asyncio
async def test_unusable_success_body_is_uncertain() -> None:
    api = GitHubDouble()

    def handler(request: httpx.Request) -> httpx.Response:
        api.calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(201, json={"title": "Hi"})
        return httpx.Response(404, json={"message": "Not Found"})

    provider = GithubProvider(config(), transport=httpx.MockTransport(handler))
    with pytest.raises(GithubUncertainWriteError, match="unusable"):
        await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, call())
    await provider.aclose()


@pytest.mark.asyncio
async def test_context_manager_and_in_memory_warning(caplog: pytest.LogCaptureFixture) -> None:
    api = GitHubDouble()
    caplog.set_level("WARNING")
    async with _provider(api) as provider:
        assert "in-memory" in caplog.text
        assert CREDENTIAL not in repr(provider)
    with pytest.raises(GithubTransportError):
        await provider.invoke(REPO_GET, {"repository": REPO}, call())


@pytest.mark.asyncio
async def test_passed_store_skips_the_in_memory_warning(caplog: pytest.LogCaptureFixture) -> None:
    api = GitHubDouble()
    caplog.set_level("WARNING")
    provider = _provider(api, store=MemoryOperationStore())
    assert "in-memory" not in caplog.text
    await provider.aclose()


class _LostDispatch(MemoryOperationStore):
    def mark_dispatched(self, operation_id: str) -> bool:
        return False


class _DiskFull(MemoryOperationStore):
    def mark_completed(self, operation_id: str, result: object) -> None:
        raise GithubError("disk full")


@pytest.mark.asyncio
async def test_lost_dispatch_and_unrecorded_success_are_uncertain() -> None:
    api = GitHubDouble()
    lost = GithubProvider(config(), transport=api.transport(), store=_LostDispatch())
    with pytest.raises(GithubUncertainWriteError, match="another writer"):
        await lost.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, call())
    assert api.posts() == []
    await lost.aclose()

    api = GitHubDouble()
    full = GithubProvider(config(), transport=api.transport(), store=_DiskFull())
    with pytest.raises(GithubUncertainWriteError, match="not recorded"):
        await full.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, call())
    assert api.posts() == ["/repos/acme/widgets/issues"]
    await full.aclose()


@pytest.mark.asyncio
async def test_sqlite_log_survives_a_new_provider(tmp_path: Path) -> None:
    api = GitHubDouble()
    path = tmp_path / "ops.sqlite"
    operation = call()
    provider = _provider(api, operation_log=str(path))
    created = await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    await provider.aclose()
    again = GitHubDouble()
    reopened = _provider(again, operation_log=str(path))
    replay = await reopened.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    assert replay == created
    assert again.posts() == []
    await reopened.aclose()


@pytest.mark.asyncio
async def test_label_response_without_the_label_is_uncertain() -> None:
    api = GitHubDouble()
    seed_issue(api, 2, "plain")
    api.issues[2]["labels"] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/labels") and request.method == "GET":
            return httpx.Response(200, json={"name": "bug"})
        if request.method == "POST":
            return httpx.Response(200, json=[{"name": "other"}])
        return api(request)

    provider = GithubProvider(config(), transport=httpx.MockTransport(handler))
    with pytest.raises(GithubUncertainWriteError, match="absent"):
        await provider.invoke(
            LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, call()
        )
    await provider.aclose()
