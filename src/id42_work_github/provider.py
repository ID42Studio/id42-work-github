"""GitHub capability provider for ID42 Work.

Reads call the REST API and return a small JSON projection. Writes embed the
SDK operation id, record the attempt locally, and send the request once. A
timeout or an HTTP 3xx/5xx on that request is ``GithubUncertainWriteError``.
The connector does not merge, delete, or push.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from uuid import UUID

import httpx
from id42_work.policy.capabilities import CapabilityCall, CapabilitySpec
from id42_work.reconciliation.models import ReconciliationProbe, ReconciliationVerdict
from pydantic import JsonValue

from id42_work_github.auth import resolve_token
from id42_work_github.capabilities import (
    ISSUE_COMMENT,
    ISSUE_CREATE,
    ISSUE_GET,
    ISSUE_LIST,
    LABEL_ADD,
    PULL_COMMENT,
    PULL_LIST,
    READ_CAPABILITIES,
    REPO_GET,
    WRITE_CAPABILITIES,
    capability_specs,
)
from id42_work_github.config import GithubConfig
from id42_work_github.errors import (
    GithubApiError,
    GithubError,
    GithubParamsError,
    GithubUncertainWriteError,
)
from id42_work_github.http import GithubClient, decode_json, link_has_next
from id42_work_github.jsonutil import as_object
from id42_work_github.params import (
    IssueCommentParams,
    IssueCreateParams,
    IssueGetParams,
    IssueListParams,
    LabelAddParams,
    PullCommentParams,
    PullGetParams,
    PullListParams,
    RepoGetParams,
    parse_issue_comment,
    parse_issue_create,
    parse_issue_get,
    parse_issue_list,
    parse_label_add,
    parse_pull_comment,
    parse_pull_get,
    parse_pull_list,
    parse_repo_get,
    with_marker,
)
from id42_work_github.projection import (
    comment_write_result,
    issue_write_result,
    label_names,
    label_write_result,
    objects,
    project_issue,
    project_pull,
    project_repository,
)
from id42_work_github.reconcile import Reconciler, repo_path
from id42_work_github.store import (
    COMPLETED,
    DISPATCHED,
    PREPARED,
    OperationRecord,
    OperationStore,
    open_store,
)

_logger = logging.getLogger("id42_work_github")
_NOT_FOUND = 404


class GithubProvider:
    """Capability provider over the GitHub REST API.

    Construct it with a :class:`GithubConfig`, register it on a
    ``CapabilityRegistry``, and close it when the process stops. ``reconcile``
    is optional on the SDK protocol and is implemented here.
    """

    def __init__(
        self,
        config: GithubConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        store: OperationStore | None = None,
    ) -> None:
        token = resolve_token(config)
        self._config = config
        self._allow = config.allow_list
        self._store = open_store(config.operation_log) if store is None else store
        self._client = GithubClient(config, token, transport=transport)
        self._reconciler = Reconciler(
            self._client,
            self._store,
            repositories=self._allow.canonical,
            max_pages=config.reconcile_max_pages,
        )
        self._write_lock = asyncio.Lock()
        if config.operation_log is None and store is None:
            _logger.warning(
                "github operation log is in-memory; reconciliation does not survive a restart"
            )

    def capabilities(self) -> tuple[CapabilitySpec, ...]:
        """The nine v0 capabilities."""
        return capability_specs()

    async def invoke(
        self, capability: str, params: Mapping[str, object], call: CapabilityCall
    ) -> JsonValue:
        """Perform one capability. Writes are not retried inside this call."""
        if capability in READ_CAPABILITIES:
            return await self._read(capability, params)
        if capability in WRITE_CAPABILITIES:
            async with self._write_lock:
                return await self._write(capability, params, call)
        msg = f"unknown capability {capability!r}"
        raise GithubParamsError(msg)

    async def reconcile(self, call: CapabilityCall) -> ReconciliationProbe:
        """Look up ``call.operation_id``. Does not create, comment, or label."""
        return await self._reconciler.probe(call.operation_id)

    async def aclose(self) -> None:
        """Close the HTTP client and the operation log."""
        await self._client.aclose()
        self._store.close()

    async def __aenter__(self) -> "GithubProvider":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        repos = ", ".join(self._allow.canonical)
        return f"GithubProvider(base_url={self._config.base_url!r}, repositories=[{repos}])"

    async def _read(self, capability: str, params: Mapping[str, object]) -> JsonValue:
        if capability == REPO_GET:
            return await self._repo_get(parse_repo_get(params, self._allow))
        if capability == ISSUE_LIST:
            return await self._issue_list(parse_issue_list(params, self._allow))
        if capability == ISSUE_GET:
            return await self._issue_get(parse_issue_get(params, self._allow))
        if capability == PULL_LIST:
            return await self._pull_list(parse_pull_list(params, self._allow))
        return await self._pull_get(parse_pull_get(params, self._allow))

    async def _write(
        self, capability: str, params: Mapping[str, object], call: CapabilityCall
    ) -> JsonValue:
        if capability == ISSUE_CREATE:
            return await self._create_issue(parse_issue_create(params, self._allow), call)
        if capability == ISSUE_COMMENT:
            return await self._comment_issue(parse_issue_comment(params, self._allow), call)
        if capability == PULL_COMMENT:
            return await self._comment_pull(parse_pull_comment(params, self._allow), call)
        return await self._add_label(parse_label_add(params, self._allow), call)

    async def _repo_get(self, parsed: RepoGetParams) -> JsonValue:
        payload = await self._get_object(repo_path(parsed.repository), what="repository")
        return project_repository(parsed.repository, payload)

    async def _issue_list(self, parsed: IssueListParams) -> JsonValue:
        query: dict[str, str | int] = {
            "state": parsed.state,
            "page": parsed.page,
            "per_page": parsed.per_page,
        }
        if parsed.labels is not None:
            query["labels"] = ",".join(parsed.labels)
        if parsed.since is not None:
            query["since"] = parsed.since
        response = await self._client.get(repo_path(parsed.repository, "issues"), query=query)
        issues, skipped = _issues_from(response, parsed.repository)
        return {
            "repository": parsed.repository,
            "issues": issues,
            "page": parsed.page,
            "per_page": parsed.per_page,
            "has_next": link_has_next(response.headers.get("link", "")),
            "filtered_pull_requests": skipped,
        }

    async def _issue_get(self, parsed: IssueGetParams) -> JsonValue:
        payload = await self._get_object(
            repo_path(parsed.repository, "issues", str(parsed.issue_number)), what="issue"
        )
        projected = project_issue(parsed.repository, payload)
        if projected["pull_request"] is True:
            msg = f"issue {parsed.issue_number} is a pull request; use github.pull.get"
            raise GithubApiError(msg, status_code=200)
        return projected

    async def _pull_list(self, parsed: PullListParams) -> JsonValue:
        query: dict[str, str | int] = {
            "state": parsed.state,
            "page": parsed.page,
            "per_page": parsed.per_page,
        }
        if parsed.head is not None:
            query["head"] = parsed.head
        if parsed.base is not None:
            query["base"] = parsed.base
        response = await self._client.get(repo_path(parsed.repository, "pulls"), query=query)
        pulls = _pulls_from(response, parsed.repository)
        return {
            "repository": parsed.repository,
            "pulls": pulls,
            "page": parsed.page,
            "per_page": parsed.per_page,
            "has_next": link_has_next(response.headers.get("link", "")),
        }

    async def _pull_get(self, parsed: PullGetParams) -> JsonValue:
        payload = await self._get_object(
            repo_path(parsed.repository, "pulls", str(parsed.pull_number)), what="pull request"
        )
        return project_pull(parsed.repository, payload)

    async def _create_issue(self, parsed: IssueCreateParams, call: CapabilityCall) -> JsonValue:
        body = with_marker(parsed.body, call.operation_id)
        record = self._prepare(
            call,
            ISSUE_CREATE,
            parsed.repository,
            {"repository": parsed.repository, "title": parsed.title, "body": parsed.body},
        )
        previous = await self._previous(record, call.operation_id)
        if previous is not None:
            return previous
        return await self._post_once(
            call.operation_id,
            dispatch=record.state == PREPARED,
            post=lambda: self._post_issue(parsed, body, call.operation_id),
        )

    async def _comment_issue(self, parsed: IssueCommentParams, call: CapabilityCall) -> JsonValue:
        return await self._comment(
            call,
            capability=ISSUE_COMMENT,
            repository=parsed.repository,
            number_key="issue_number",
            number=parsed.issue_number,
            body=parsed.body,
        )

    async def _comment_pull(self, parsed: PullCommentParams, call: CapabilityCall) -> JsonValue:
        return await self._comment(
            call,
            capability=PULL_COMMENT,
            repository=parsed.repository,
            number_key="pull_number",
            number=parsed.pull_number,
            body=parsed.body,
        )

    async def _comment(
        self,
        call: CapabilityCall,
        *,
        capability: str,
        repository: str,
        number_key: str,
        number: int,
        body: str,
    ) -> JsonValue:
        embedded = with_marker(body, call.operation_id)
        record = self._prepare(
            call,
            capability,
            repository,
            {"repository": repository, number_key: number, "body": body},
        )
        previous = await self._previous(record, call.operation_id)
        if previous is not None:
            return previous
        if record.state == PREPARED:
            await self._require_issue(repository, number)
        return await self._post_once(
            call.operation_id,
            dispatch=record.state == PREPARED,
            post=lambda: self._post_comment(
                repository, number_key, number, embedded, call.operation_id
            ),
        )

    async def _add_label(self, parsed: LabelAddParams, call: CapabilityCall) -> JsonValue:
        record = self._prepare(
            call,
            LABEL_ADD,
            parsed.repository,
            {
                "repository": parsed.repository,
                "issue_number": parsed.issue_number,
                "label": parsed.label,
            },
        )
        if record.state != PREPARED:
            probe = await self._reconciler.probe(call.operation_id)
            if probe.verdict is ReconciliationVerdict.APPLIED:
                return probe.result
            if probe.verdict is not ReconciliationVerdict.NOT_APPLIED:
                raise _uncertain(call.operation_id, "label state could not be read")
        else:
            names = await self._issue_label_names(parsed.repository, parsed.issue_number)
            if _has_label(names, parsed.label):
                result = label_write_result(
                    parsed.repository,
                    issue_number=parsed.issue_number,
                    label=parsed.label,
                    operation_id=call.operation_id,
                )
                self._store.mark_completed(str(call.operation_id), result)
                return result
        await self._require_label_defined(parsed.repository, parsed.label)
        self._store.begin_send(str(call.operation_id))
        return await self._post_once(
            call.operation_id,
            dispatch=False,
            post=lambda: self._post_label(parsed, call.operation_id),
        )

    async def _previous(self, record: OperationRecord, operation_id: UUID) -> JsonValue | None:
        if record.state == COMPLETED and record.result is not None:
            return record.result
        if record.state != DISPATCHED:
            return None
        probe = await self._reconciler.probe(operation_id)
        if probe.verdict is ReconciliationVerdict.APPLIED:
            self._finish(operation_id, probe.result)
            return probe.result
        if probe.verdict is ReconciliationVerdict.NOT_APPLIED:
            return None
        raise _uncertain(operation_id, "previous write could not be found or ruled out")

    async def _post_once(
        self,
        operation_id: UUID,
        *,
        dispatch: bool,
        post: Callable[[], Awaitable[JsonValue]],
    ) -> JsonValue:
        key = str(operation_id)
        if dispatch and not self._store.mark_dispatched(key):
            raise _uncertain(operation_id, "another writer is sending this operation")
        try:
            result = await post()
        except GithubUncertainWriteError:
            raise
        except GithubError:
            self._store.revert_to_prepared(key)
            raise
        self._finish(operation_id, result)
        return result

    def _finish(self, operation_id: UUID, result: JsonValue) -> None:
        try:
            self._store.mark_completed(str(operation_id), result)
        except GithubError:
            raise _uncertain(operation_id, "the write succeeded but was not recorded") from None

    def _prepare(
        self,
        call: CapabilityCall,
        capability: str,
        repository: str,
        payload: dict[str, JsonValue],
    ) -> OperationRecord:
        return self._store.prepare(
            operation_id=str(call.operation_id),
            capability=capability,
            repository=repository,
            payload=payload,
        )

    async def _post_issue(
        self, parsed: IssueCreateParams, body: str, operation_id: UUID
    ) -> JsonValue:
        response = await self._client.post(
            repo_path(parsed.repository, "issues"),
            body={"title": parsed.title, "body": body},
            operation_id=operation_id,
        )
        try:
            payload = as_object(
                decode_json(response, side_effecting=True, operation_id=operation_id),
                what="issue",
            )
            return issue_write_result(parsed.repository, payload, operation_id)
        except GithubApiError:
            message = "GitHub accepted the issue but the body was unusable"
            raise _uncertain(operation_id, message) from None

    async def _post_comment(
        self,
        repository: str,
        number_key: str,
        number: int,
        body: str,
        operation_id: UUID,
    ) -> JsonValue:
        response = await self._client.post(
            repo_path(repository, "issues", str(number), "comments"),
            body={"body": body},
            operation_id=operation_id,
        )
        try:
            payload = as_object(
                decode_json(response, side_effecting=True, operation_id=operation_id),
                what="comment",
            )
            return comment_write_result(
                repository,
                number_key=number_key,
                number=number,
                payload=payload,
                operation_id=operation_id,
            )
        except GithubApiError:
            raise _uncertain(
                operation_id, "GitHub accepted the comment but the body was unusable"
            ) from None

    async def _post_label(self, parsed: LabelAddParams, operation_id: UUID) -> JsonValue:
        labels: list[JsonValue] = [parsed.label]
        response = await self._client.post(
            repo_path(parsed.repository, "issues", str(parsed.issue_number), "labels"),
            body={"labels": labels},
            operation_id=operation_id,
        )
        try:
            payload = decode_json(response, side_effecting=True, operation_id=operation_id)
            names = label_names(payload)
        except GithubApiError:
            message = "GitHub accepted the label but the body was unusable"
            raise _uncertain(operation_id, message) from None
        if not _has_label(names, parsed.label):
            message = "GitHub accepted the label request but the label is absent"
            raise _uncertain(operation_id, message)
        return label_write_result(
            parsed.repository,
            issue_number=parsed.issue_number,
            label=parsed.label,
            operation_id=operation_id,
        )

    async def _require_issue(self, repository: str, number: int) -> None:
        await self._get_object(repo_path(repository, "issues", str(number)), what="issue")

    async def _issue_label_names(self, repository: str, number: int) -> list[str]:
        payload = await self._get_object(repo_path(repository, "issues", str(number)), what="issue")
        return label_names(payload.get("labels", []))

    async def _require_label_defined(self, repository: str, label: str) -> None:
        path = repo_path(repository, "labels", label)
        try:
            await self._client.get(path)
        except GithubApiError as exc:
            if exc.status_code == _NOT_FOUND:
                msg = f"label {label!r} does not exist; v0 does not create labels"
                raise GithubApiError(msg, status_code=exc.status_code) from None
            raise

    async def _get_object(self, path: str, *, what: str) -> dict[str, JsonValue]:
        response = await self._client.get(path)
        return as_object(decode_json(response, side_effecting=False, operation_id=None), what=what)


def _uncertain(operation_id: UUID, message: str) -> GithubUncertainWriteError:
    return GithubUncertainWriteError(
        f"{message}; reconcile operation {operation_id}",
        operation_id=operation_id,
    )


def _has_label(names: list[str], label: str) -> bool:
    folded = label.casefold()
    return any(name.casefold() == folded for name in names)


def _issues_from(response: httpx.Response, repository: str) -> tuple[list[JsonValue], int]:
    payload = decode_json(response, side_effecting=False, operation_id=None)
    issues: list[JsonValue] = []
    skipped = 0
    for item in objects(payload, what="issues"):
        if "pull_request" in item and item["pull_request"] is not None:
            skipped += 1
            continue
        issues.append(project_issue(repository, item))
    return issues, skipped


def _pulls_from(response: httpx.Response, repository: str) -> list[JsonValue]:
    payload = decode_json(response, side_effecting=False, operation_id=None)
    pulls: list[JsonValue] = []
    for item in objects(payload, what="pulls"):
        pulls.append(project_pull(repository, item))
    return pulls
