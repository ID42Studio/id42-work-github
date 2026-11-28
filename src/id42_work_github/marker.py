"""Hidden operation marker embedded in issue and comment bodies.

The marker is a single HTML comment, so GitHub renders the body without showing
it, and the raw REST body still contains it:

``<!-- id42-work:op=<operation_id> -->``

``<operation_id>`` is the canonical UUID from ``CapabilityCall.operation_id``.
Reconciliation searches raw issue and comment bodies for that exact comment.
GitHub's search index drops HTML comments, so the probe reads the REST API
rather than ``/search``.
"""

import re
from uuid import UUID

from id42_work_github.errors import GithubParamsError

MARKER_PREFIX = "<!-- id42-work:op="
_MARKER_RE = re.compile(
    r"<!-- id42-work:op=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}) -->"
)


def format_marker(operation_id: UUID) -> str:
    """Return the hidden comment for ``operation_id``."""
    return f"{MARKER_PREFIX}{operation_id} -->"


def contains_marker(body: str | None, operation_id: UUID) -> bool:
    """Whether ``body`` contains the marker for this operation and no other."""
    if not body or MARKER_PREFIX not in body:
        return False
    return _MARKER_RE.findall(body) == [str(operation_id)]


def embed_marker(body: str, operation_id: UUID) -> str:
    """Append the marker, or return ``body`` when that marker is already present.

    A body that already carries a different operation id, or a broken marker, is
    rejected so one write cannot impersonate another.
    """
    marker = format_marker(operation_id)
    found = _MARKER_RE.findall(body)
    if found:
        if found != [str(operation_id)] or body.count(marker) != 1:
            msg = "body contains an id42-work operation marker for a different operation"
            raise GithubParamsError(msg)
        return body
    if MARKER_PREFIX in body:
        msg = "body contains a malformed id42-work operation marker"
        raise GithubParamsError(msg)
    if body == "":
        return f"{marker}\n"
    separator = "" if body.endswith("\n") else "\n"
    return f"{body}{separator}{marker}\n"
