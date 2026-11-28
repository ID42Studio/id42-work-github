"""The operation marker is exact, idempotent, and rejects foreign markers."""

from uuid import UUID, uuid4

import pytest

from id42_work_github.errors import GithubParamsError
from id42_work_github.marker import contains_marker, embed_marker, format_marker

OP = UUID("12345678-1234-5678-1234-567812345678")


def test_format_and_contains_are_exact() -> None:
    marker = format_marker(OP)
    assert marker == "<!-- id42-work:op=12345678-1234-5678-1234-567812345678 -->"
    assert contains_marker(f"hello\n{marker}\n", OP)
    assert not contains_marker(None, OP)
    assert not contains_marker("", OP)
    assert not contains_marker("no marker here", OP)
    assert not contains_marker(marker.upper(), OP)


def test_a_second_or_foreign_marker_does_not_match() -> None:
    marker = format_marker(OP)
    other = format_marker(uuid4())
    assert not contains_marker(f"{marker}\n{marker}", OP)
    assert not contains_marker(f"{marker}\n{other}", OP)
    assert not contains_marker(other, OP)


def test_embed_is_idempotent_and_appends_once() -> None:
    assert embed_marker("", OP).count(format_marker(OP)) == 1
    once = embed_marker("Note", OP)
    assert once == f"Note\n{format_marker(OP)}\n"
    assert embed_marker(once, OP) == once
    assert embed_marker("Note\n", OP) == f"Note\n{format_marker(OP)}\n"


def test_embed_rejects_a_different_or_broken_marker() -> None:
    with pytest.raises(GithubParamsError, match="different operation"):
        embed_marker(format_marker(uuid4()), OP)
    with pytest.raises(GithubParamsError, match="different operation"):
        embed_marker(format_marker(OP) + format_marker(OP), OP)
    with pytest.raises(GithubParamsError, match="malformed"):
        embed_marker("<!-- id42-work:op=not-a-uuid -->", OP)
