"""Branches that the main provider tests do not pass through."""

import httpx
import pytest
from tests.fakes import GitHubDouble, seed_issue
from tests.helpers import REPO, call, config, issue_payload, pull_payload

from id42_work_github import (
    ISSUE_COMMENT,
    ISSUE_CREATE,
    LABEL_ADD,
    PULL_LIST,
    GithubProvider,
)
from id42_work_github.errors import GithubApiError, GithubUncertainWriteError
from id42_work_github.marker import format_marker
from id42_work_github.projection import project_issue, project_pull
from id42_work_github.store import MemoryOperationStore


def test_pull_projection_tolerates_a_missing_login() -> None:
    pull = pull_payload(1)
    pull["user"] = {"login": 1}
    assert project_pull(REPO, pull)["user"] is None
    pull["user"] = "ada"
    assert project_pull(REPO, pull)["user"] is None
    issue = issue_payload(1)
    issue["html_url"] = ""
    with pytest.raises(GithubApiError, match="html_url"):
        project_issue(REPO, issue)
    pull["draft"] = None
    assert project_pull(REPO, pull)["draft"] is False
    pull["draft"] = "no"
    with pytest.raises(GithubApiError, match="boolean"):
        project_pull(REPO, pull)


@pytest.mark.asyncio
async def test_pull_list_omits_optional_filters() -> None:
    api = GitHubDouble()
    provider = GithubProvider(config(), transport=api.transport())
    listed = await provider.invoke(PULL_LIST, {"repository": REPO}, call())
    assert isinstance(listed, dict) and listed["pulls"] == []
    only_head = await provider.invoke(
        PULL_LIST, {"repository": REPO, "head": "ada:feature"}, call()
    )
    assert isinstance(only_head, dict)
    await provider.aclose()


@pytest.mark.asyncio
async def test_comment_server_error_retries_without_another_precheck() -> None:
    api = GitHubDouble()
    seed_issue(api, 4)
    api.post_failure = "500"
    provider = GithubProvider(config(), transport=api.transport())
    operation = call()
    params = {"repository": REPO, "issue_number": 4, "body": "Seen"}
    with pytest.raises(GithubUncertainWriteError):
        await provider.invoke(ISSUE_COMMENT, params, operation)
    created = await provider.invoke(ISSUE_COMMENT, params, operation)
    assert isinstance(created, dict) and created["comment_id"] == 100
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_probe_failure_stays_uncertain() -> None:
    api = GitHubDouble()
    seed_issue(api, 2, "plain")
    api.issues[2]["labels"] = []
    api.post_failure = "read_timeout"
    provider = GithubProvider(config(), transport=api.transport())
    operation = call()
    params = {"repository": REPO, "issue_number": 2, "label": "bug"}
    with pytest.raises(GithubUncertainWriteError):
        await provider.invoke(LABEL_ADD, params, operation)

    def fail_issue(request: httpx.Request) -> httpx.Response:
        if "/issues/" in request.url.path:
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(200, json={"name": "bug"})

    stalled = GithubProvider(
        config(), transport=httpx.MockTransport(fail_issue), store=provider._store
    )
    with pytest.raises(GithubUncertainWriteError, match="could not be read"):
        await stalled.invoke(LABEL_ADD, params, operation)
    await provider.aclose()
    await stalled.aclose()


@pytest.mark.asyncio
async def test_accepted_bodies_that_cannot_be_projected_are_uncertain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/comments"):
            return httpx.Response(201, json={"body": "no id"})
        if request.url.path.endswith("/labels") and request.method == "POST":
            return httpx.Response(200, json={"name": "bug"})
        if "/labels/" in request.url.path:
            return httpx.Response(200, json={"name": "bug"})
        if request.url.path.endswith("/2"):
            return httpx.Response(200, json=issue_payload(2, "plain", labels=[]))
        return httpx.Response(404, json={"message": "Not Found"})

    provider = GithubProvider(config(), transport=httpx.MockTransport(handler))
    with pytest.raises(GithubUncertainWriteError, match="comment"):
        await provider.invoke(
            ISSUE_COMMENT, {"repository": REPO, "issue_number": 2, "body": "Hi"}, call()
        )
    with pytest.raises(GithubUncertainWriteError, match="label"):
        await provider.invoke(
            LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, call()
        )
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_definition_errors_other_than_404_propagate() -> None:
    api = GitHubDouble()
    seed_issue(api, 2, "plain")
    api.issues[2]["labels"] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/labels/" in request.url.path:
            return httpx.Response(500, json={"message": "unavailable"})
        return api(request)

    provider = GithubProvider(config(), transport=httpx.MockTransport(handler))
    with pytest.raises(GithubApiError, match="500"):
        await provider.invoke(
            LABEL_ADD, {"repository": REPO, "issue_number": 2, "label": "bug"}, call()
        )
    await provider.aclose()


@pytest.mark.asyncio
async def test_completed_issue_reconcile_does_not_scan() -> None:
    api = GitHubDouble()
    provider = GithubProvider(config(), transport=api.transport())
    operation = call()
    await provider.invoke(ISSUE_CREATE, {"repository": REPO, "title": "Hi"}, operation)
    calls = len(api.calls)
    probe = await provider.reconcile(operation)
    assert probe.verdict.value == "APPLIED"
    assert len(api.calls) == calls
    await provider.aclose()


@pytest.mark.asyncio
async def test_reconcile_scan_failures_are_unknown() -> None:
    store = MemoryOperationStore()
    operation = call()
    marker = format_marker(operation.operation_id)
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=ISSUE_CREATE,
        repository=REPO,
        payload={"title": "Hi"},
    )
    store.mark_dispatched(str(operation.operation_id))

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    provider = GithubProvider(config(), transport=httpx.MockTransport(missing), store=store)
    assert (await provider.reconcile(operation)).verdict.value == "UNKNOWN"

    def garbage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    provider = GithubProvider(config(), transport=httpx.MockTransport(garbage), store=store)
    assert (await provider.reconcile(operation)).verdict.value == "UNKNOWN"

    def broken_issue(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"body": marker}])

    provider = GithubProvider(config(), transport=httpx.MockTransport(broken_issue), store=store)
    assert (await provider.reconcile(operation)).verdict.value == "UNKNOWN"
    await provider.aclose()


@pytest.mark.asyncio
async def test_comment_pages_and_bad_label_records() -> None:
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=ISSUE_COMMENT,
        repository=REPO,
        payload={"issue_number": 4, "body": "Seen"},
    )
    store.mark_dispatched(str(operation.operation_id))
    pages = {"n": 0}

    def comments(request: httpx.Request) -> httpx.Response:
        pages["n"] += 1
        if pages["n"] == 1:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 1,
                        "html_url": "https://github.com/acme/widgets/issues/4#issuecomment-1",
                        "body": "plain",
                    }
                ],
                headers={"link": '<https://api.github.com/next>; rel="next"'},
            )
        if pages["n"] == 2:
            return httpx.Response(200, json={"not": "a list"})
        return httpx.Response(200, json=[])

    provider = GithubProvider(
        config(reconcile_max_pages=2), transport=httpx.MockTransport(comments), store=store
    )
    assert (await provider.reconcile(operation)).verdict.value == "UNKNOWN"

    label = call()
    store.prepare(
        operation_id=str(label.operation_id),
        capability=LABEL_ADD,
        repository=REPO,
        payload={"issue_number": True, "label": "bug"},
    )
    store.mark_dispatched(str(label.operation_id))
    assert (await provider.reconcile(label)).verdict.value == "UNKNOWN"

    live = call()
    store.prepare(
        operation_id=str(live.operation_id),
        capability=LABEL_ADD,
        repository=REPO,
        payload={"issue_number": 2, "label": "bug"},
    )
    store.mark_dispatched(str(live.operation_id))

    def not_object(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["nope"])

    reader = GithubProvider(config(), transport=httpx.MockTransport(not_object), store=store)
    assert (await reader.reconcile(live)).verdict.value == "UNKNOWN"

    lost = call()
    store.prepare(
        operation_id=str(lost.operation_id),
        capability=LABEL_ADD,
        repository=REPO,
        payload={"issue_number": 2, "label": "bug"},
    )
    store.mark_dispatched(str(lost.operation_id))

    def reset(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    failing = GithubProvider(config(), transport=httpx.MockTransport(reset), store=store)
    assert (await failing.reconcile(lost)).verdict.value == "UNKNOWN"
    await provider.aclose()
    await reader.aclose()
    await failing.aclose()
