"""JSON values the connector will store or return to ID42 Work."""

import math
from collections.abc import Mapping
from typing import cast

from pydantic import JsonValue

from id42_work_github.errors import GithubApiError

_MAX_DEPTH = 32


def as_json(value: object, *, depth: int = 0) -> JsonValue:
    """Copy ``value`` into a JSON value, rejecting non-integers and deep documents."""
    if depth > _MAX_DEPTH:
        msg = "GitHub returned a document that is too deep"
        raise GithubApiError(msg, status_code=200)
    if value is None or isinstance(value, str | bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            msg = "GitHub returned a non-integer number"
            raise GithubApiError(msg, status_code=200)
        return int(value)
    if type(value) is list:
        items = cast("list[object]", value)
        return [as_json(item, depth=depth + 1) for item in items]
    if isinstance(value, Mapping):
        result: dict[str, JsonValue] = {}
        mapping = cast("Mapping[object, object]", value)
        for key, item in mapping.items():
            if not isinstance(key, str):
                msg = "GitHub returned a non-string object key"
                raise GithubApiError(msg, status_code=200)
            result[key] = as_json(item, depth=depth + 1)
        return result
    msg = f"GitHub returned an unsupported JSON value ({type(value).__name__})"
    raise GithubApiError(msg, status_code=200)


def as_object(value: JsonValue, *, what: str) -> dict[str, JsonValue]:
    """Return ``value`` when it is a JSON object."""
    if isinstance(value, dict):
        return value
    msg = f"GitHub {what} response was not an object"
    raise GithubApiError(msg, status_code=200)


def as_array(value: JsonValue, *, what: str) -> list[JsonValue]:
    """Return ``value`` when it is a JSON array."""
    if isinstance(value, list):
        return value
    msg = f"GitHub {what} response was not an array"
    raise GithubApiError(msg, status_code=200)
