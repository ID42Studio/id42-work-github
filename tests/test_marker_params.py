"""Parameter parsers reject anything the v0 capabilities do not accept."""

from uuid import UUID

import pytest
from tests.helpers import REPO, allow

from id42_work_github.errors import GithubParamsError
from id42_work_github.marker import format_marker
from id42_work_github.params import (
    parse_issue_comment,
    parse_issue_create,
    parse_issue_get,
    parse_issue_list,
    parse_label_add,
    parse_pull_comment,
    parse_pull_get,
    parse_pull_list,
    parse_repo_get,
    require_known,
    with_marker,
)

ALLOW = allow(REPO)
OP = UUID("12345678-1234-5678-1234-567812345678")


def test_reads_apply_defaults_and_the_allow_list() -> None:
    assert parse_repo_get({"repository": "ACME/WIDGETS"}, ALLOW).repository == REPO
    listed = parse_issue_list({"repository": REPO}, ALLOW)
    assert (listed.state, listed.page, listed.per_page, listed.labels, listed.since) == (
        "open",
        1,
        30,
        None,
        None,
    )
    filtered = parse_issue_list(
        {
            "repository": REPO,
            "state": "all",
            "page": 2,
            "per_page": 100,
            "labels": ["bug", "good"],
            "since": "2026-11-28T00:00:00+00:00",
        },
        ALLOW,
    )
    assert filtered.labels == ("bug", "good")
    assert filtered.since == "2026-11-28T00:00:00+00:00"
    pulls = parse_pull_list({"repository": REPO, "head": "ada:feature", "base": "main"}, ALLOW)
    assert pulls.head == "ada:feature"
    assert parse_issue_get({"repository": REPO, "issue_number": 4}, ALLOW).issue_number == 4
    assert parse_pull_get({"repository": REPO, "pull_number": 8}, ALLOW).pull_number == 8


def test_writes_keep_the_body_and_label() -> None:
    created = parse_issue_create({"repository": REPO, "title": "  Hi  "}, ALLOW)
    assert created.body == ""
    assert created.title == "  Hi  "
    comment = parse_issue_comment({"repository": REPO, "issue_number": 1, "body": "Note"}, ALLOW)
    assert comment.body == "Note"
    pull = parse_pull_comment({"repository": REPO, "pull_number": 2, "body": ""}, ALLOW)
    assert pull.body == ""
    label = parse_label_add({"repository": REPO, "issue_number": 1, "label": "bug"}, ALLOW)
    assert label.label == "bug"
    marked = with_marker("Note", OP)
    assert format_marker(OP) in marked
    assert with_marker(marked, OP) == marked


def test_unknown_capability_and_parameters() -> None:
    with pytest.raises(GithubParamsError, match="unknown capability"):
        require_known("github.repo.delete", {})
    with pytest.raises(GithubParamsError, match="unknown parameters"):
        parse_repo_get({"repository": REPO, "force": True}, ALLOW)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"repository": 1},
        {"repository": "other/repo"},
        {"repository": "not a repo"},
    ],
)
def test_repository_is_required_and_listed(params: dict[str, object]) -> None:
    with pytest.raises(GithubParamsError):
        parse_repo_get(params, ALLOW)


def test_numbers_reject_bools_and_zero() -> None:
    with pytest.raises(GithubParamsError, match="issue_number"):
        parse_issue_get({"repository": REPO, "issue_number": True}, ALLOW)
    with pytest.raises(GithubParamsError, match="pull_number"):
        parse_pull_get({"repository": REPO, "pull_number": 0}, ALLOW)
    with pytest.raises(GithubParamsError, match="issue_number is required"):
        parse_issue_comment({"repository": REPO, "body": "x"}, ALLOW)


@pytest.mark.parametrize(
    ("name", "value"),
    [("page", 0), ("page", True), ("per_page", 101), ("state", "merged"), ("state", 1)],
)
def test_list_bounds(name: str, value: object) -> None:
    with pytest.raises(GithubParamsError):
        parse_issue_list({"repository": REPO, name: value}, ALLOW)


def test_labels_filter_and_since() -> None:
    listed = parse_issue_list({"repository": REPO, "labels": "bug"}, ALLOW)
    assert listed.labels == ("bug",)
    with pytest.raises(GithubParamsError, match="labels"):
        parse_issue_list({"repository": REPO, "labels": 1}, ALLOW)
    with pytest.raises(GithubParamsError, match="empty"):
        parse_issue_list({"repository": REPO, "labels": []}, ALLOW)
    with pytest.raises(GithubParamsError, match="timezone"):
        parse_issue_list({"repository": REPO, "since": "yesterday"}, ALLOW)
    with pytest.raises(GithubParamsError, match="timezone"):
        parse_issue_list({"repository": REPO, "since": "2026-11-28T00:00:00"}, ALLOW)
    with pytest.raises(GithubParamsError, match="timezone"):
        parse_issue_list({"repository": REPO, "since": 1}, ALLOW)


def test_text_and_label_limits() -> None:
    with pytest.raises(GithubParamsError, match="title is required"):
        parse_issue_create({"repository": REPO}, ALLOW)
    with pytest.raises(GithubParamsError, match="title must be a string"):
        parse_issue_create({"repository": REPO, "title": 1}, ALLOW)
    with pytest.raises(GithubParamsError, match="empty"):
        parse_issue_create({"repository": REPO, "title": "  "}, ALLOW)
    with pytest.raises(GithubParamsError, match="control"):
        parse_issue_create({"repository": REPO, "title": "a\x00b"}, ALLOW)
    with pytest.raises(GithubParamsError, match="at most"):
        parse_issue_create({"repository": REPO, "title": "a" * 257}, ALLOW)
    with pytest.raises(GithubParamsError, match="body"):
        parse_issue_comment({"repository": REPO, "issue_number": 1, "body": 1}, ALLOW)
    with pytest.raises(GithubParamsError, match="at most"):
        with_marker("a" * 65536, OP)
    for label in ["", " bug", "bug ", "a,b", "a\nb", "a" * 51]:
        with pytest.raises(GithubParamsError):
            parse_label_add({"repository": REPO, "issue_number": 1, "label": label}, ALLOW)
    with pytest.raises(GithubParamsError, match="whitespace"):
        parse_pull_list({"repository": REPO, "head": "ada feature"}, ALLOW)
    with pytest.raises(GithubParamsError, match="base must not be empty"):
        parse_pull_list({"repository": REPO, "base": "   "}, ALLOW)
