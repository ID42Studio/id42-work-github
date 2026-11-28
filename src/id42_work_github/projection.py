"""Stable JSON projections. Callers never see the raw GitHub document."""

from uuid import UUID

from pydantic import JsonValue

from id42_work_github.errors import GithubApiError
from id42_work_github.jsonutil import as_array, as_object


def project_repository(repository: str, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Fields returned by ``github.repo.get``."""
    return {
        "repository": repository,
        "id": _required_int(payload, "id"),
        "name": _required_str(payload, "name"),
        "full_name": _required_str(payload, "full_name"),
        "private": _required_bool(payload, "private"),
        "description": _optional_str(payload, "description"),
        "default_branch": _required_str(payload, "default_branch"),
        "html_url": _required_str(payload, "html_url"),
        "visibility": _optional_str(payload, "visibility"),
        "archived": _optional_bool(payload, "archived"),
        "disabled": _optional_bool(payload, "disabled"),
        "fork": _optional_bool(payload, "fork"),
        "open_issues_count": _optional_int(payload, "open_issues_count"),
    }


def project_issue(repository: str, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Fields returned for one issue. ``pull_request`` is true when GitHub says so."""
    user = payload.get("user")
    login: JsonValue = None
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        login = user["login"]
    return {
        "repository": repository,
        "number": _required_int(payload, "number"),
        "title": _required_str(payload, "title"),
        "state": _required_str(payload, "state"),
        "html_url": _required_str(payload, "html_url"),
        "user": login,
        "body": _optional_str(payload, "body"),
        "labels": _label_names(payload.get("labels")),
        "created_at": _optional_str(payload, "created_at"),
        "updated_at": _optional_str(payload, "updated_at"),
        "comments": _optional_int(payload, "comments"),
        "pull_request": "pull_request" in payload and payload["pull_request"] is not None,
    }


def project_pull(repository: str, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Fields returned for one pull request."""
    user = payload.get("user")
    login: JsonValue = None
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        login = user["login"]
    base = _nested_str(payload.get("base"), "ref")
    head = payload.get("head")
    return {
        "repository": repository,
        "number": _required_int(payload, "number"),
        "title": _required_str(payload, "title"),
        "state": _required_str(payload, "state"),
        "html_url": _required_str(payload, "html_url"),
        "user": login,
        "body": _optional_str(payload, "body"),
        "draft": _optional_bool(payload, "draft"),
        "merged": _optional_bool(payload, "merged"),
        "base_ref": base,
        "head_ref": _nested_str(head, "ref"),
        "head_sha": _nested_str(head, "sha"),
        "labels": _label_names(payload.get("labels")),
        "created_at": _optional_str(payload, "created_at"),
        "updated_at": _optional_str(payload, "updated_at"),
    }


def issue_write_result(
    repository: str, payload: dict[str, JsonValue], operation_id: UUID
) -> dict[str, JsonValue]:
    """Result of creating an issue, also rebuilt by reconciliation."""
    projected = project_issue(repository, payload)
    return {
        "repository": repository,
        "number": projected["number"],
        "html_url": projected["html_url"],
        "title": projected["title"],
        "state": projected["state"],
        "operation_id": str(operation_id),
    }


def comment_write_result(
    repository: str,
    *,
    number_key: str,
    number: int,
    payload: dict[str, JsonValue],
    operation_id: UUID,
) -> dict[str, JsonValue]:
    """Result of creating a conversation comment."""
    comment_id = payload.get("id")
    html_url = payload.get("html_url")
    if _bad_comment(comment_id, html_url):
        msg = "GitHub comment response is missing id or html_url"
        raise GithubApiError(msg, status_code=201)
    return {
        "repository": repository,
        number_key: number,
        "comment_id": comment_id,
        "html_url": html_url,
        "operation_id": str(operation_id),
    }


def label_write_result(
    repository: str, *, issue_number: int, label: str, operation_id: UUID
) -> dict[str, JsonValue]:
    """Result of adding a label. ``present`` reflects the check that just succeeded."""
    return {
        "repository": repository,
        "issue_number": issue_number,
        "label": label,
        "present": True,
        "operation_id": str(operation_id),
    }


def _bad_comment(comment_id: JsonValue | None, html_url: JsonValue | None) -> bool:
    if isinstance(comment_id, bool) or not isinstance(comment_id, int):
        return True
    return not isinstance(html_url, str) or html_url == ""


def objects(value: JsonValue, *, what: str) -> list[dict[str, JsonValue]]:
    """Every element of a JSON array, each as an object."""
    return [as_object(item, what=what) for item in as_array(value, what=what)]


def label_names(value: JsonValue) -> list[str]:
    """Label names from a GitHub label array."""
    names: list[str] = []
    for item in as_array(value, what="labels"):
        if isinstance(item, str):
            names.append(item)
            continue
        item_object = as_object(item, what="label")
        name = item_object.get("name")
        if not isinstance(name, str):
            msg = "GitHub label is missing a name"
            raise GithubApiError(msg, status_code=200)
        names.append(name)
    return names


def _label_names(value: JsonValue | None) -> list[JsonValue]:
    if value is None:
        return []
    names: list[JsonValue] = []
    for name in label_names(value):
        names.append(name)
    return names


def _required_str(payload: dict[str, JsonValue], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or value == "":
        msg = f"GitHub response is missing {key}"
        raise GithubApiError(msg, status_code=200)
    return value


def _required_int(payload: dict[str, JsonValue], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitHub response is missing {key}"
        raise GithubApiError(msg, status_code=200)
    return value


def _required_bool(payload: dict[str, JsonValue], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        msg = f"GitHub response is missing {key}"
        raise GithubApiError(msg, status_code=200)
    return value


def _optional_str(payload: dict[str, JsonValue], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"GitHub response field {key} is not a string"
        raise GithubApiError(msg, status_code=200)
    return value


def _optional_bool(payload: dict[str, JsonValue], key: str) -> bool:
    value = payload.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        msg = f"GitHub response field {key} is not a boolean"
        raise GithubApiError(msg, status_code=200)
    return value


def _optional_int(payload: dict[str, JsonValue], key: str) -> int:
    value = payload.get(key)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitHub response field {key} is not an integer"
        raise GithubApiError(msg, status_code=200)
    return value


def _nested_str(value: JsonValue | None, key: str) -> str:
    if not isinstance(value, dict):
        msg = "GitHub pull response is missing ref"
        raise GithubApiError(msg, status_code=200)
    nested = value.get(key)
    if not isinstance(nested, str) or nested == "":
        msg = f"GitHub pull response is missing {key}"
        raise GithubApiError(msg, status_code=200)
    return nested
