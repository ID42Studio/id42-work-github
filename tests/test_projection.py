"""Projections keep a stable shape and reject incomplete GitHub documents."""

from uuid import uuid4

import pytest
from tests.helpers import REPO, issue_payload, pull_payload, repository_payload

from id42_work_github.errors import GithubApiError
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

OP = uuid4()


def test_repository_issue_and_pull_shapes() -> None:
    repo = project_repository(REPO, repository_payload(description=None, visibility=None))
    assert repo["description"] is None
    assert repo["archived"] is False
    assert repo["open_issues_count"] == 1
    issue = project_issue(REPO, issue_payload(3, None, user=None, labels=None))
    assert issue["user"] is None
    assert issue["body"] is None
    assert issue["labels"] == []
    assert issue["pull_request"] is False
    pull = project_pull(REPO, pull_payload(8))
    assert pull["base_ref"] == "main"
    assert pull["head_sha"] == "abc123"
    assert pull["draft"] is False


def test_optional_defaults_and_label_names() -> None:
    bare = issue_payload(1)
    for key in ("body", "created_at", "updated_at", "comments", "labels"):
        del bare[key]
    projected = project_issue(REPO, bare)
    assert projected["comments"] == 0
    assert projected["labels"] == []
    assert label_names(["bug", {"name": "help"}]) == ["bug", "help"]
    names = label_write_result(REPO, issue_number=1, label="bug", operation_id=OP)
    assert names["present"] is True


def test_write_results() -> None:
    created = issue_write_result(REPO, issue_payload(4), OP)
    assert created["number"] == 4
    assert created["operation_id"] == str(OP)
    comment = comment_write_result(
        REPO,
        number_key="issue_number",
        number=4,
        payload={"id": 9, "html_url": "https://github.com/acme/widgets/issues/4#issuecomment-9"},
        operation_id=OP,
    )
    assert comment["comment_id"] == 9
    assert objects([{"a": 1}], what="issues") == [{"a": 1}]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.__setitem__("name", ""),
        lambda payload: payload.__setitem__("private", 1),
        lambda payload: payload.__setitem__("id", True),
        lambda payload: payload.__setitem__("description", 1),
        lambda payload: payload.__setitem__("archived", "no"),
        lambda payload: payload.__setitem__("open_issues_count", True),
    ],
)
def test_repository_fields_are_checked(mutate: object) -> None:
    payload = repository_payload()
    assert callable(mutate)
    mutate(payload)
    with pytest.raises(GithubApiError):
        project_repository(REPO, payload)


def test_pull_and_comment_and_label_errors() -> None:
    pull = pull_payload(1)
    pull["head"] = "feature"
    with pytest.raises(GithubApiError, match="ref"):
        project_pull(REPO, pull)
    pull = pull_payload(1)
    pull["base"] = {"ref": ""}
    with pytest.raises(GithubApiError, match="ref"):
        project_pull(REPO, pull)
    with pytest.raises(GithubApiError, match="html_url"):
        comment_write_result(
            REPO,
            number_key="pull_number",
            number=1,
            payload={"id": True, "html_url": ""},
            operation_id=OP,
        )
    with pytest.raises(GithubApiError, match="name"):
        label_names([{"color": "red"}])
    with pytest.raises(GithubApiError, match="array"):
        label_names({})
    with pytest.raises(GithubApiError, match="object"):
        objects(["nope"], what="issues")
