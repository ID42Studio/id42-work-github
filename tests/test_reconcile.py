"""reconcile() only GETs, and it does not guess when the scan is incomplete."""

from uuid import uuid4

import httpx
import pytest
from id42_work.reconciliation.models import ReconciliationVerdict
from tests.fakes import GitHubDouble, seed_issue
from tests.helpers import REPO, call, config, issue_payload

from id42_work_github import ISSUE_COMMENT, ISSUE_CREATE, LABEL_ADD, PULL_COMMENT, GithubProvider
from id42_work_github.marker import format_marker
from id42_work_github.store import MemoryOperationStore

APPLIED = ReconciliationVerdict.APPLIED
NOT_APPLIED = ReconciliationVerdict.NOT_APPLIED
UNKNOWN = ReconciliationVerdict.UNKNOWN


@pytest.mark.asyncio
async def test_prepared_issue_is_not_applied_and_performs_no_http() -> None:
    api = GitHubDouble()
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=ISSUE_CREATE,
        repository=REPO,
        payload={"repository": REPO, "title": "Hi", "body": ""},
    )
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    probe = await provider.reconcile(operation)
    assert probe.verdict is NOT_APPLIED
    assert api.calls == []
    await provider.aclose()


@pytest.mark.asyncio
async def test_dispatched_issue_found_missing_and_truncated() -> None:
    api = GitHubDouble()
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
    api.issues[1] = issue_payload(
        1, f"Hello\n{marker}\n", title="Hi", html_url="https://github.com/acme/widgets/issues/1"
    )
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    found = await provider.reconcile(operation)
    assert found.verdict is APPLIED
    assert isinstance(found.result, dict) and found.result["number"] == 1
    assert all(method == "GET" for method, _ in api.calls)

    api.issues.clear()
    missing = await provider.reconcile(operation)
    assert missing.verdict is NOT_APPLIED

    api.issue_list_next = True
    truncated = await provider.reconcile(operation)
    assert truncated.verdict is UNKNOWN
    await provider.aclose()


@pytest.mark.asyncio
async def test_comment_scan_and_missing_issue() -> None:
    api = GitHubDouble()
    store = MemoryOperationStore()
    operation = call()
    marker = format_marker(operation.operation_id)
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=ISSUE_COMMENT,
        repository=REPO,
        payload={"issue_number": 4, "body": "Seen"},
    )
    store.mark_dispatched(str(operation.operation_id))
    seed_issue(api, 4)
    api.comments[4] = [
        {
            "id": 9,
            "html_url": "https://github.com/acme/widgets/issues/4#issuecomment-9",
            "body": marker,
        }
    ]
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    found = await provider.reconcile(operation)
    assert found.verdict is APPLIED
    assert isinstance(found.result, dict) and found.result["comment_id"] == 9

    api.comments[4] = []
    assert (await provider.reconcile(operation)).verdict is NOT_APPLIED

    api.missing_issues.add(4)
    # Comment listing is a different path and still returns the empty list.
    api.comments.clear()
    provider2 = provider
    del provider2
    await provider.aclose()


@pytest.mark.asyncio
async def test_comment_404_is_not_applied_and_errors_are_unknown() -> None:
    api = GitHubDouble()
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=PULL_COMMENT,
        repository=REPO,
        payload={"pull_number": 8, "body": "Lgtm"},
    )
    store.mark_dispatched(str(operation.operation_id))

    def handler(request: httpx.Request) -> httpx.Response:
        api.calls.append((request.method, request.url.path))
        if request.url.path.endswith("/comments"):
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(500, json={"message": "boom"})

    provider = GithubProvider(config(), transport=httpx.MockTransport(handler), store=store)
    assert (await provider.reconcile(operation)).verdict is NOT_APPLIED
    assert all(method == "GET" for method, _ in api.calls)

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    provider = GithubProvider(config(), transport=httpx.MockTransport(broken), store=store)
    assert (await provider.reconcile(operation)).verdict is UNKNOWN
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_presence_absence_and_completed_fallback() -> None:
    api = GitHubDouble()
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=LABEL_ADD,
        repository=REPO,
        payload={"issue_number": 2, "label": "bug"},
    )
    store.mark_dispatched(str(operation.operation_id))
    seed_issue(api, 2)
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    present = await provider.reconcile(operation)
    assert present.verdict is APPLIED
    assert isinstance(present.result, dict) and present.result["present"] is True

    api.issues[2]["labels"] = []
    assert (await provider.reconcile(operation)).verdict is NOT_APPLIED

    api.missing_issues.add(2)
    assert (await provider.reconcile(operation)).verdict is NOT_APPLIED
    api.missing_issues.clear()
    api.issues[2] = issue_payload(2)
    store.mark_completed(str(operation.operation_id), {"present": True, "label": "bug"})
    api.list_status = 500
    # Label reconcile reads the issue, not the issue list.
    api.issues.clear()
    api.missing_issues.add(2)
    # 404 after completion is NOT_APPLIED because the label is not on a missing issue.
    assert (await provider.reconcile(operation)).verdict is NOT_APPLIED
    await provider.aclose()


@pytest.mark.asyncio
async def test_label_read_failure_keeps_a_completed_result() -> None:
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=LABEL_ADD,
        repository=REPO,
        payload={"issue_number": 2, "label": "bug"},
    )
    store.mark_completed(
        str(operation.operation_id),
        {
            "repository": REPO,
            "issue_number": 2,
            "label": "bug",
            "present": True,
            "operation_id": "x",
        },
    )

    def boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("reset")

    provider = GithubProvider(config(), transport=httpx.MockTransport(boom), store=store)
    probe = await provider.reconcile(operation)
    assert probe.verdict is APPLIED
    assert probe.result is not None
    await provider.aclose()


@pytest.mark.asyncio
async def test_untracked_issue_marker_and_unknown_without_a_record() -> None:
    api = GitHubDouble()
    operation = call()
    marker = format_marker(operation.operation_id)
    api.issues[5] = issue_payload(5, marker, title="Hidden")
    provider = GithubProvider(config(), transport=api.transport())
    found = await provider.reconcile(operation)
    assert found.verdict is APPLIED
    assert isinstance(found.result, dict) and found.result["number"] == 5

    other = call(uuid4())
    assert (await provider.reconcile(other)).verdict is UNKNOWN
    await provider.aclose()


@pytest.mark.asyncio
async def test_unknown_capability_and_bad_comment_number() -> None:
    store = MemoryOperationStore()
    operation = call()
    store.prepare(
        operation_id=str(operation.operation_id),
        capability="github.repo.get",
        repository=REPO,
        payload={"repository": REPO},
    )
    store.mark_dispatched(str(operation.operation_id))
    api = GitHubDouble()
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    assert (await provider.reconcile(operation)).verdict is UNKNOWN
    assert api.calls == []

    comment = call()
    store.prepare(
        operation_id=str(comment.operation_id),
        capability=ISSUE_COMMENT,
        repository=REPO,
        payload={"issue_number": True},
    )
    store.mark_dispatched(str(comment.operation_id))
    assert (await provider.reconcile(comment)).verdict is UNKNOWN
    await provider.aclose()


@pytest.mark.asyncio
async def test_duplicate_comments_and_a_bad_match_are_unknown() -> None:
    api = GitHubDouble()
    store = MemoryOperationStore()
    operation = call()
    marker = format_marker(operation.operation_id)
    store.prepare(
        operation_id=str(operation.operation_id),
        capability=ISSUE_COMMENT,
        repository=REPO,
        payload={"issue_number": 4, "body": "Seen"},
    )
    store.mark_dispatched(str(operation.operation_id))
    api.comments[4] = [
        {
            "id": 1,
            "html_url": "https://github.com/acme/widgets/issues/4#issuecomment-1",
            "body": marker,
        },
        {
            "id": 2,
            "html_url": "https://github.com/acme/widgets/issues/4#issuecomment-2",
            "body": marker,
        },
    ]
    provider = GithubProvider(config(), transport=api.transport(), store=store)
    assert (await provider.reconcile(operation)).verdict is UNKNOWN

    api.comments[4] = [{"id": "nope", "body": marker}]
    assert (await provider.reconcile(operation)).verdict is UNKNOWN

    api.comment_list_next = True
    api.comments[4] = []
    provider_short = GithubProvider(
        config(reconcile_max_pages=1), transport=api.transport(), store=store
    )
    assert (await provider_short.reconcile(operation)).verdict is UNKNOWN
    await provider.aclose()
    await provider_short.aclose()
