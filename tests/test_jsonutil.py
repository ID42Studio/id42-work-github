"""JSON copied into ID42 Work rejects non-integers and deep documents."""

import pytest

from id42_work_github.errors import GithubApiError
from id42_work_github.jsonutil import as_array, as_json, as_object


def test_scalars_and_integer_floats() -> None:
    assert as_json(None) is None
    assert as_json(True) is True
    assert as_json(2) == 2
    assert as_json(2.0) == 2
    assert as_json("ok") == "ok"
    assert as_json([{"n": 1.0}]) == [{"n": 1}]


def test_rejects_non_integers_and_unknown_types() -> None:
    with pytest.raises(GithubApiError, match="non-integer"):
        as_json(1.5)
    with pytest.raises(GithubApiError, match="non-integer"):
        as_json(float("nan"))
    with pytest.raises(GithubApiError, match="tuple"):
        as_json(("a",))
    with pytest.raises(GithubApiError, match="non-string"):
        as_json({1: "a"})


def test_depth_limit() -> None:
    value: object = 1
    for _ in range(33):
        value = [value]
    with pytest.raises(GithubApiError, match="too deep"):
        as_json(value)


def test_object_and_array_guards() -> None:
    assert as_object({"a": 1}, what="issue") == {"a": 1}
    assert as_array([1], what="issues") == [1]
    with pytest.raises(GithubApiError, match="issue"):
        as_object([], what="issue")
    with pytest.raises(GithubApiError, match="issues"):
        as_array({}, what="issues")
