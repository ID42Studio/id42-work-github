"""Allow-list matching is case-insensitive and happens before HTTP."""

import pytest

from id42_work_github.allowlist import RepositoryAllowList, normalize_repository
from id42_work_github.errors import GithubConfigError, GithubParamsError


def test_normalize_keeps_configured_spelling() -> None:
    assert normalize_repository("  Acme/Widgets  ") == "Acme/Widgets"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "acme",
        "acme/widgets/extra",
        "acme/../widgets",
        "../widgets",
        "acme/..",
        "./widgets",
        "a b/c",
    ],
)
def test_normalize_rejects_unsafe_names(value: str) -> None:
    with pytest.raises(GithubConfigError):
        normalize_repository(value)


def test_owner_and_name_length_limits() -> None:
    with pytest.raises(GithubConfigError, match="longer"):
        normalize_repository(f"{'a' * 40}/widgets")
    with pytest.raises(GithubConfigError, match="longer"):
        normalize_repository(f"acme/{'b' * 101}")


def test_empty_allow_list_is_forbidden() -> None:
    with pytest.raises(GithubConfigError, match="empty"):
        RepositoryAllowList(())


def test_entries_must_be_strings() -> None:
    with pytest.raises(GithubConfigError, match="strings"):
        RepositoryAllowList((1,))


def test_case_insensitive_duplicates() -> None:
    with pytest.raises(GithubConfigError, match="repeats"):
        RepositoryAllowList(("Acme/Widgets", "acme/widgets"))


def test_require_returns_configured_spelling() -> None:
    allow = RepositoryAllowList(("Acme/Widgets",))
    assert allow.canonical == ("Acme/Widgets",)
    assert allow.require("acme/widgets") == "Acme/Widgets"


def test_require_rejects_non_strings_and_unknown_repos() -> None:
    allow = RepositoryAllowList(("acme/widgets",))
    with pytest.raises(GithubParamsError, match="string"):
        allow.require(1)
    with pytest.raises(GithubParamsError, match="owner/name"):
        allow.require("not a repo")
    with pytest.raises(GithubParamsError, match="not in the allow-list"):
        allow.require("other/repo")
