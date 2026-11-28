"""Shared builders for connector tests. No live GitHub calls."""

from collections.abc import Mapping
from uuid import UUID, uuid4

from id42_work.policy.capabilities import CapabilityCall
from pydantic import JsonValue, SecretStr

from id42_work_github import GithubConfig
from id42_work_github.allowlist import RepositoryAllowList

CREDENTIAL = "ghp_id42workgithubtestsecret"
REPO = "acme/widgets"


def config(**overrides: object) -> GithubConfig:
    """A private allow-listed config. ``overrides`` replace the defaults."""
    data: dict[str, object] = {
        "repositories": (REPO,),
        "token": SecretStr(CREDENTIAL),
        "operation_log": None,
    }
    data.update(overrides)
    return GithubConfig.model_validate(data)


def allow(*names: str) -> RepositoryAllowList:
    return RepositoryAllowList(names)


def call(
    operation_id: UUID | None = None,
    *,
    action_id: str = "act",
    execution_id: UUID | None = None,
) -> CapabilityCall:
    return CapabilityCall(
        execution_id=execution_id or uuid4(),
        action_id=action_id,
        operation_id=operation_id or uuid4(),
        actor_id="user:ada",
    )


def repository_payload(**extra: JsonValue) -> dict[str, JsonValue]:
    payload: dict[str, JsonValue] = {
        "id": 7,
        "name": "widgets",
        "full_name": "acme/widgets",
        "private": False,
        "description": "Parts",
        "default_branch": "main",
        "html_url": "https://github.com/acme/widgets",
        "visibility": "public",
        "archived": False,
        "disabled": False,
        "fork": False,
        "open_issues_count": 1,
    }
    payload.update(extra)
    return payload


def issue_payload(
    number: int, body: str | None = "Body", **extra: JsonValue
) -> dict[str, JsonValue]:
    payload: dict[str, JsonValue] = {
        "number": number,
        "title": f"Issue {number}",
        "state": "open",
        "html_url": f"https://github.com/acme/widgets/issues/{number}",
        "user": {"login": "ada"},
        "body": body,
        "labels": [{"name": "bug"}],
        "created_at": "2026-11-28T00:00:00Z",
        "updated_at": "2026-11-28T00:00:00Z",
        "comments": 0,
    }
    payload.update(extra)
    return payload


def pull_payload(number: int, body: str | None = "Diff") -> dict[str, JsonValue]:
    return {
        "number": number,
        "title": f"Pull {number}",
        "state": "open",
        "html_url": f"https://github.com/acme/widgets/pull/{number}",
        "user": {"login": "ada"},
        "body": body,
        "draft": False,
        "merged": False,
        "base": {"ref": "main"},
        "head": {"ref": "feature", "sha": "abc123"},
        "labels": [{"name": "bug"}],
        "created_at": "2026-11-28T00:00:00Z",
        "updated_at": "2026-11-28T00:00:00Z",
    }


def comment_payload(comment_id: int, body: str) -> dict[str, JsonValue]:
    return {
        "id": comment_id,
        "html_url": f"https://github.com/acme/widgets/issues/1#issuecomment-{comment_id}",
        "body": body,
    }


def assert_secret_absent(text: str) -> None:
    assert CREDENTIAL not in text


def as_object_params(params: Mapping[str, object]) -> dict[str, object]:
    return dict(params)
