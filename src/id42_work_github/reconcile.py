"""Find a write by its operation id without performing it.

Issue and comment writes are found by the hidden marker in the raw REST body.
Label writes are found by whether that label is currently on the issue. The
operation log says which repository and issue to read. Without a log record,
only an issue body that still contains the marker can be proven. A missing
comment or label is ``UNKNOWN``: absence in a partial scan is not proof that
the write did not happen, and a comment marker is not in the issue body.
"""

import logging
from urllib.parse import quote
from uuid import UUID

import httpx
from id42_work.reconciliation.models import ReconciliationProbe, ReconciliationVerdict
from pydantic import JsonValue

from id42_work_github.capabilities import ISSUE_COMMENT, ISSUE_CREATE, LABEL_ADD, PULL_COMMENT
from id42_work_github.errors import GithubApiError, GithubError
from id42_work_github.http import GithubClient, decode_json, link_has_next
from id42_work_github.jsonutil import as_object
from id42_work_github.marker import contains_marker
from id42_work_github.projection import (
    comment_write_result,
    issue_write_result,
    label_names,
    label_write_result,
    objects,
)
from id42_work_github.store import COMPLETED, PREPARED, OperationRecord, OperationStore

_logger = logging.getLogger("id42_work_github")

_PAGE_SIZE = 100
_APPLIED = ReconciliationVerdict.APPLIED
_NOT_APPLIED = ReconciliationVerdict.NOT_APPLIED
_UNKNOWN = ReconciliationVerdict.UNKNOWN
_NOT_FOUND = 404


class Reconciler:
    """Read-only probe. It performs GET requests and never POST."""

    def __init__(
        self,
        client: GithubClient,
        store: OperationStore,
        *,
        repositories: tuple[str, ...],
        max_pages: int,
    ) -> None:
        self._client = client
        self._store = store
        self._repositories = repositories
        self._max_pages = max_pages

    async def probe(self, operation_id: UUID) -> ReconciliationProbe:
        """Report whether ``operation_id`` is visible on GitHub."""
        record = self._store.get(str(operation_id))
        if record is None:
            return await self._untracked(operation_id)
        return await self._recorded(record, operation_id)

    async def _recorded(self, record: OperationRecord, operation_id: UUID) -> ReconciliationProbe:
        if record.state == PREPARED:
            return ReconciliationProbe(verdict=_NOT_APPLIED)
        if record.capability == LABEL_ADD:
            return await self._label(record, operation_id)
        if record.state == COMPLETED and record.result is not None:
            return ReconciliationProbe(verdict=_APPLIED, result=record.result)
        if record.capability == ISSUE_CREATE:
            return await self._issue(record, operation_id)
        if record.capability in {ISSUE_COMMENT, PULL_COMMENT}:
            return await self._comment(record, operation_id)
        _logger.warning(
            "operation log has an unknown capability",
            extra={"operation_id": str(operation_id), "capability": record.capability},
        )
        return ReconciliationProbe(verdict=_UNKNOWN)

    async def _untracked(self, operation_id: UUID) -> ReconciliationProbe:
        matches: list[tuple[str, dict[str, JsonValue]]] = []
        truncated = False
        for repository in self._repositories:
            found, stopped = await self._scan_issues(repository, operation_id)
            matches.extend(found)
            truncated = truncated or stopped
        return _issues(matches, operation_id, truncated=truncated, absence=_UNKNOWN)

    async def _issue(self, record: OperationRecord, operation_id: UUID) -> ReconciliationProbe:
        matches, truncated = await self._scan_issues(record.repository, operation_id)
        return _issues(matches, operation_id, truncated=truncated, absence=_NOT_APPLIED)

    async def _comment(self, record: OperationRecord, operation_id: UUID) -> ReconciliationProbe:
        number = _comment_number(record)
        if number is None:
            return ReconciliationProbe(verdict=_UNKNOWN)
        number_key = "pull_number" if record.capability == PULL_COMMENT else "issue_number"
        path = repo_path(record.repository, "issues", str(number), "comments")
        matches: list[dict[str, JsonValue]] = []
        for page in range(1, self._max_pages + 1):
            response = await self._get(path, query={"per_page": _PAGE_SIZE, "page": page})
            if response is None or response.status_code == _NOT_FOUND:
                return _comments(
                    matches,
                    record.repository,
                    number_key,
                    number,
                    operation_id,
                    truncated=response is None,
                )
            try:
                payload = decode_json(response, side_effecting=False, operation_id=None)
                comments = objects(payload, what="comments")
            except GithubApiError:
                return _comments(
                    matches, record.repository, number_key, number, operation_id, truncated=True
                )
            for comment in comments:
                body = comment.get("body")
                if isinstance(body, str) and contains_marker(body, operation_id):
                    matches.append(comment)
            if not link_has_next(response.headers.get("link", "")):
                return _comments(
                    matches, record.repository, number_key, number, operation_id, truncated=False
                )
        return _comments(
            matches, record.repository, number_key, number, operation_id, truncated=True
        )

    async def _label(self, record: OperationRecord, operation_id: UUID) -> ReconciliationProbe:
        label = record.payload.get("label")
        number = record.payload.get("issue_number")
        if not isinstance(label, str) or isinstance(number, bool) or not isinstance(number, int):
            return ReconciliationProbe(verdict=_UNKNOWN)
        response = await self._get(repo_path(record.repository, "issues", str(number)))
        if response is None:
            return _completed_or_unknown(record)
        if response.status_code == _NOT_FOUND:
            return ReconciliationProbe(verdict=_NOT_APPLIED)
        try:
            payload = as_object(
                decode_json(response, side_effecting=False, operation_id=None), what="issue"
            )
            names = label_names(payload.get("labels", []))
        except GithubApiError:
            return _completed_or_unknown(record)
        if not any(name.casefold() == label.casefold() for name in names):
            return ReconciliationProbe(verdict=_NOT_APPLIED)
        result = label_write_result(
            record.repository, issue_number=number, label=label, operation_id=operation_id
        )
        return ReconciliationProbe(verdict=_APPLIED, result=result)

    async def _scan_issues(
        self, repository: str, operation_id: UUID
    ) -> tuple[list[tuple[str, dict[str, JsonValue]]], bool]:
        matches: list[tuple[str, dict[str, JsonValue]]] = []
        path = repo_path(repository, "issues")
        for page in range(1, self._max_pages + 1):
            response = await self._get(
                path,
                query={
                    "state": "all",
                    "sort": "created",
                    "direction": "desc",
                    "per_page": _PAGE_SIZE,
                    "page": page,
                },
            )
            if response is None or response.status_code == _NOT_FOUND:
                return matches, True
            try:
                payload = decode_json(response, side_effecting=False, operation_id=None)
                issues = objects(payload, what="issues")
            except GithubApiError:
                return matches, True
            for issue in issues:
                body = issue.get("body")
                if isinstance(body, str) and contains_marker(body, operation_id):
                    matches.append((repository, issue))
            if not link_has_next(response.headers.get("link", "")):
                return matches, False
        return matches, True

    async def _get(
        self, path: str, *, query: dict[str, str | int] | None = None
    ) -> httpx.Response | None:
        """GET, mapping a lost response to ``None`` and HTTP 404 to a 404 response."""
        try:
            return await self._client.get(path, query=query)
        except GithubApiError as exc:
            if exc.status_code == _NOT_FOUND:
                return httpx.Response(_NOT_FOUND, json={"message": "Not Found"})
            _log_read_failure(exc)
            return None
        except GithubError as exc:
            _log_read_failure(exc)
            return None


def repo_path(repository: str, *parts: str) -> str:
    """Absolute REST path for ``owner/name`` and extra segments."""
    owner, name = repository.split("/", 1)
    segments = ["repos", quote(owner, safe=""), quote(name, safe="")]
    segments.extend(quote(part, safe="") for part in parts)
    return "/" + "/".join(segments)


def _issues(
    matches: list[tuple[str, dict[str, JsonValue]]],
    operation_id: UUID,
    *,
    truncated: bool,
    absence: ReconciliationVerdict,
) -> ReconciliationProbe:
    if len(matches) > 1:
        return ReconciliationProbe(verdict=_UNKNOWN)
    if len(matches) == 1:
        repository, issue = matches[0]
        try:
            result = issue_write_result(repository, issue, operation_id)
        except GithubApiError:
            return ReconciliationProbe(verdict=_UNKNOWN)
        return ReconciliationProbe(verdict=_APPLIED, result=result)
    if truncated:
        return ReconciliationProbe(verdict=_UNKNOWN)
    return ReconciliationProbe(verdict=absence)


def _comments(
    matches: list[dict[str, JsonValue]],
    repository: str,
    number_key: str,
    number: int,
    operation_id: UUID,
    *,
    truncated: bool,
) -> ReconciliationProbe:
    if len(matches) > 1:
        return ReconciliationProbe(verdict=_UNKNOWN)
    if len(matches) == 1:
        try:
            result = comment_write_result(
                repository,
                number_key=number_key,
                number=number,
                payload=matches[0],
                operation_id=operation_id,
            )
        except GithubApiError:
            return ReconciliationProbe(verdict=_UNKNOWN)
        return ReconciliationProbe(verdict=_APPLIED, result=result)
    if truncated:
        return ReconciliationProbe(verdict=_UNKNOWN)
    return ReconciliationProbe(verdict=_NOT_APPLIED)


def _completed_or_unknown(record: OperationRecord) -> ReconciliationProbe:
    if record.state == COMPLETED and record.result is not None:
        return ReconciliationProbe(verdict=_APPLIED, result=record.result)
    return ReconciliationProbe(verdict=_UNKNOWN)


def _comment_number(record: OperationRecord) -> int | None:
    key = "pull_number" if record.capability == PULL_COMMENT else "issue_number"
    value = record.payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _log_read_failure(exc: GithubError) -> None:
    _logger.warning("github reconcile read failed", extra={"error_type": type(exc).__name__})
