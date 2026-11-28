"""Configuration refuses unsafe hosts and keeps the token out of dumps."""

import pytest
from pydantic import SecretStr, ValidationError
from tests.helpers import CREDENTIAL, assert_secret_absent, config


def test_token_is_absent_from_repr_and_dump() -> None:
    built = config()
    assert_secret_absent(repr(built))
    dumped = built.model_dump()
    assert "token" not in dumped
    assert built.allow_list.require("ACME/WIDGETS") == "acme/widgets"


def test_explicit_valid_fields_are_kept() -> None:
    built = config(
        api_version="2026-11-28",
        user_agent="id42-work-github/test",
        base_url="https://github.example/api",
    )
    assert built.api_version == "2026-11-28"
    assert built.user_agent == "id42-work-github/test"
    assert built.base_url == "https://github.example/api"


def test_trailing_slash_is_stripped() -> None:
    built = config(base_url="https://api.github.example/")
    assert built.base_url == "https://api.github.example"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com",
        "https://user:secret@api.github.com",
        "https://api.github.com/search?q=1",
        "https://api.github.com/path#frag",
        "not a url",
    ],
)
def test_base_url_must_be_https_without_extras(url: str) -> None:
    with pytest.raises(ValidationError):
        config(base_url=url)


def test_repositories_must_be_a_non_empty_allow_list() -> None:
    with pytest.raises(ValidationError):
        config(repositories="acme/widgets")
    with pytest.raises(ValidationError):
        config(repositories=[])
    with pytest.raises(ValidationError, match="repeats"):
        config(repositories=["Acme/Widgets", "acme/widgets"])
    with pytest.raises(ValidationError, match="strings"):
        config(repositories=[1])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("api_version", "2022/11/28"),
        ("user_agent", ""),
        ("user_agent", "bad\nagent"),
        ("user_agent", "x" * 129),
        ("token_env", "1TOKEN"),
        ("timeout_seconds", 0),
        ("reconcile_max_pages", 0),
        ("max_response_bytes", 10),
    ],
)
def test_field_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        config(**{field: value})


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        config(extra=True)


def test_secret_value_round_trip() -> None:
    built = config(token=SecretStr(CREDENTIAL))
    assert built.token is not None
    assert built.token.get_secret_value() == CREDENTIAL
