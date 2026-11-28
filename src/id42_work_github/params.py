"""Validate capability parameters. The SDK does not check ``params_schema``."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

from id42_work_github.allowlist import RepositoryAllowList
from id42_work_github.capabilities import (
    ISSUE_COMMENT,
    ISSUE_CREATE,
    ISSUE_GET,
    ISSUE_LIST,
    LABEL_ADD,
    PULL_COMMENT,
    PULL_GET,
    PULL_LIST,
    REPO_GET,
)
from id42_work_github.errors import GithubParamsError
from id42_work_github.marker import embed_marker

_MAX_TITLE = 256
_MAX_BODY = 65_536
_CONTROL_CHARACTER = 32
_MAX_LABEL = 50
_MAX_REF = 256
_MAX_PAGE = 10_000
_MAX_PER_PAGE = 100
_DEFAULT_PER_PAGE = 30
_STATES = frozenset({"open", "closed", "all"})

_ALLOWED: dict[str, frozenset[str]] = {
    REPO_GET: frozenset({"repository"}),
    ISSUE_LIST: frozenset({"repository", "state", "page", "per_page", "labels", "since"}),
    ISSUE_GET: frozenset({"repository", "issue_number"}),
    PULL_LIST: frozenset({"repository", "state", "page", "per_page", "head", "base"}),
    PULL_GET: frozenset({"repository", "pull_number"}),
    ISSUE_CREATE: frozenset({"repository", "title", "body"}),
    ISSUE_COMMENT: frozenset({"repository", "issue_number", "body"}),
    PULL_COMMENT: frozenset({"repository", "pull_number", "body"}),
    LABEL_ADD: frozenset({"repository", "issue_number", "label"}),
}


@dataclass(frozen=True, slots=True)
class RepoGetParams:
    repository: str


@dataclass(frozen=True, slots=True)
class IssueListParams:
    repository: str
    state: str
    page: int
    per_page: int
    labels: tuple[str, ...] | None
    since: str | None


@dataclass(frozen=True, slots=True)
class IssueGetParams:
    repository: str
    issue_number: int


@dataclass(frozen=True, slots=True)
class PullListParams:
    repository: str
    state: str
    page: int
    per_page: int
    head: str | None
    base: str | None


@dataclass(frozen=True, slots=True)
class PullGetParams:
    repository: str
    pull_number: int


@dataclass(frozen=True, slots=True)
class IssueCreateParams:
    repository: str
    title: str
    body: str


@dataclass(frozen=True, slots=True)
class IssueCommentParams:
    repository: str
    issue_number: int
    body: str


@dataclass(frozen=True, slots=True)
class PullCommentParams:
    repository: str
    pull_number: int
    body: str


@dataclass(frozen=True, slots=True)
class LabelAddParams:
    repository: str
    issue_number: int
    label: str


def as_param_dict(params: Mapping[str, object]) -> dict[str, object]:
    """Copy ``params`` so later checks cannot observe caller mutations."""
    return dict(params)


def require_known(capability: str, params: Mapping[str, object]) -> dict[str, object]:
    """Reject unknown capability names and unknown parameter names."""
    allowed = _ALLOWED.get(capability)
    if allowed is None:
        msg = f"unknown capability {capability!r}"
        raise GithubParamsError(msg)
    raw = as_param_dict(params)
    unknown = sorted(key for key in raw if key not in allowed)
    if unknown:
        msg = f"unknown parameters: {', '.join(unknown)}"
        raise GithubParamsError(msg)
    return raw


def parse_repo_get(params: Mapping[str, object], allow: RepositoryAllowList) -> RepoGetParams:
    raw = require_known(REPO_GET, params)
    return RepoGetParams(repository=_repository(raw, allow))


def parse_issue_list(params: Mapping[str, object], allow: RepositoryAllowList) -> IssueListParams:
    raw = require_known(ISSUE_LIST, params)
    return IssueListParams(
        repository=_repository(raw, allow),
        state=_state(raw),
        page=_bounded_int(raw.get("page"), name="page", default=1, maximum=_MAX_PAGE),
        per_page=_bounded_int(
            raw.get("per_page"), name="per_page", default=_DEFAULT_PER_PAGE, maximum=_MAX_PER_PAGE
        ),
        labels=_optional_labels(raw.get("labels")) if "labels" in raw else None,
        since=_optional_since(raw.get("since")) if "since" in raw else None,
    )


def parse_issue_get(params: Mapping[str, object], allow: RepositoryAllowList) -> IssueGetParams:
    raw = require_known(ISSUE_GET, params)
    return IssueGetParams(
        repository=_repository(raw, allow),
        issue_number=_number(raw, "issue_number"),
    )


def parse_pull_list(params: Mapping[str, object], allow: RepositoryAllowList) -> PullListParams:
    raw = require_known(PULL_LIST, params)
    return PullListParams(
        repository=_repository(raw, allow),
        state=_state(raw),
        page=_bounded_int(raw.get("page"), name="page", default=1, maximum=_MAX_PAGE),
        per_page=_bounded_int(
            raw.get("per_page"), name="per_page", default=_DEFAULT_PER_PAGE, maximum=_MAX_PER_PAGE
        ),
        head=_optional_ref(raw.get("head"), name="head") if "head" in raw else None,
        base=_optional_ref(raw.get("base"), name="base") if "base" in raw else None,
    )


def parse_pull_get(params: Mapping[str, object], allow: RepositoryAllowList) -> PullGetParams:
    raw = require_known(PULL_GET, params)
    return PullGetParams(
        repository=_repository(raw, allow),
        pull_number=_number(raw, "pull_number"),
    )


def parse_issue_create(
    params: Mapping[str, object], allow: RepositoryAllowList
) -> IssueCreateParams:
    raw = require_known(ISSUE_CREATE, params)
    return IssueCreateParams(
        repository=_repository(raw, allow),
        title=_text(_required(raw, "title"), name="title", maximum=_MAX_TITLE, allow_empty=False),
        body=_text(raw.get("body", ""), name="body", maximum=_MAX_BODY, allow_empty=True),
    )


def parse_issue_comment(
    params: Mapping[str, object], allow: RepositoryAllowList
) -> IssueCommentParams:
    raw = require_known(ISSUE_COMMENT, params)
    return IssueCommentParams(
        repository=_repository(raw, allow),
        issue_number=_number(raw, "issue_number"),
        body=_text(_required(raw, "body"), name="body", maximum=_MAX_BODY, allow_empty=True),
    )


def parse_pull_comment(
    params: Mapping[str, object], allow: RepositoryAllowList
) -> PullCommentParams:
    raw = require_known(PULL_COMMENT, params)
    return PullCommentParams(
        repository=_repository(raw, allow),
        pull_number=_number(raw, "pull_number"),
        body=_text(_required(raw, "body"), name="body", maximum=_MAX_BODY, allow_empty=True),
    )


def with_marker(body: str, operation_id: UUID) -> str:
    """Append the operation marker and reject a body that no longer fits."""
    embedded = embed_marker(body, operation_id)
    if len(embedded) > _MAX_BODY:
        msg = f"body must be at most {_MAX_BODY} characters"
        raise GithubParamsError(msg)
    return embedded


def parse_label_add(params: Mapping[str, object], allow: RepositoryAllowList) -> LabelAddParams:
    raw = require_known(LABEL_ADD, params)
    return LabelAddParams(
        repository=_repository(raw, allow),
        issue_number=_number(raw, "issue_number"),
        label=_label(_required(raw, "label")),
    )


def _repository(raw: Mapping[str, object], allow: RepositoryAllowList) -> str:
    if "repository" not in raw:
        msg = "repository is required"
        raise GithubParamsError(msg)
    return allow.require(raw["repository"])


def _required(raw: Mapping[str, object], name: str) -> object:
    if name not in raw:
        msg = f"{name} is required"
        raise GithubParamsError(msg)
    return raw[name]


def _number(raw: Mapping[str, object], name: str) -> int:
    value = _required(raw, name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"{name} must be a positive integer"
        raise GithubParamsError(msg)
    return value


def _bounded_int(value: object, *, name: str, default: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        msg = f"{name} must be an integer from 1 to {maximum}"
        raise GithubParamsError(msg)
    return value


def _state(raw: Mapping[str, object]) -> str:
    if "state" not in raw:
        return "open"
    value = raw["state"]
    if not isinstance(value, str) or value not in _STATES:
        msg = "state must be open, closed, or all"
        raise GithubParamsError(msg)
    return value


def _text(value: object, *, name: str, maximum: int, allow_empty: bool) -> str:
    if not isinstance(value, str):
        msg = f"{name} must be a string"
        raise GithubParamsError(msg)
    if "\x00" in value or any(ord(ch) < _CONTROL_CHARACTER and ch not in "\n\r\t" for ch in value):
        msg = f"{name} contains a control character"
        raise GithubParamsError(msg)
    if len(value) > maximum:
        msg = f"{name} must be at most {maximum} characters"
        raise GithubParamsError(msg)
    if not allow_empty and value.strip() == "":
        msg = f"{name} must not be empty"
        raise GithubParamsError(msg)
    return value


def _label(value: object) -> str:
    text = _text(value, name="label", maximum=_MAX_LABEL, allow_empty=False)
    if text != text.strip() or "," in text or "\n" in text or "\r" in text:
        msg = "label must not contain commas, newlines, or surrounding space"
        raise GithubParamsError(msg)
    return text


def _optional_labels(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        items: list[object] = [value]
    elif isinstance(value, list):
        items = list(cast("list[object]", value))
    else:
        msg = "labels must be a string or a list of strings"
        raise GithubParamsError(msg)
    if not items:
        msg = "labels must not be empty"
        raise GithubParamsError(msg)
    return tuple(_label(item) for item in items)


def _optional_since(value: object) -> str:
    if not isinstance(value, str):
        msg = "since must be a timezone-aware ISO-8601 timestamp"
        raise GithubParamsError(msg)
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        msg = "since must be a timezone-aware ISO-8601 timestamp"
        raise GithubParamsError(msg) from None
    if parsed.tzinfo is None:
        msg = "since must include a timezone"
        raise GithubParamsError(msg)
    return text


def _optional_ref(value: object, *, name: str) -> str:
    text = _text(value, name=name, maximum=_MAX_REF, allow_empty=False)
    if any(ch.isspace() for ch in text):
        msg = f"{name} must not contain whitespace"
        raise GithubParamsError(msg)
    return text
