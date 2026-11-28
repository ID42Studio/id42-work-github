"""Capability names and the specs registered with ID42 Work.

Reads are not side-effecting. A policy at ``AUTONOMOUS`` can grant them with no
ACTION gate. Writes are side-effecting. At ``SUPERVISED`` or ``MANUAL`` the SDK
requires an ACTION approval before each of them. ``supervised_write_requirements``
keeps those gates when the policy autonomy is higher, or points them at a
reviewer grant other than ``approve:<work_id>``.
"""

from datetime import timedelta

from id42_work.policy.capabilities import CapabilitySpec
from id42_work.policy.models import ApprovalGate, ApprovalRequirement
from pydantic import JsonValue

REPO_GET = "github.repo.get"
ISSUE_LIST = "github.issue.list"
ISSUE_GET = "github.issue.get"
PULL_LIST = "github.pull.list"
PULL_GET = "github.pull.get"
ISSUE_CREATE = "github.issue.create"
ISSUE_COMMENT = "github.issue.comment"
PULL_COMMENT = "github.pull.comment"
LABEL_ADD = "github.label.add"

READ_CAPABILITIES = frozenset({REPO_GET, ISSUE_LIST, ISSUE_GET, PULL_LIST, PULL_GET})
WRITE_CAPABILITIES = frozenset({ISSUE_CREATE, ISSUE_COMMENT, PULL_COMMENT, LABEL_ADD})
AUTONOMOUS_CAPABILITIES = READ_CAPABILITIES
SUPERVISED_CAPABILITIES = WRITE_CAPABILITIES

_REPOSITORY: dict[str, JsonValue] = {
    "type": "string",
    "description": "Repository as owner/name. It must be on the connector allow-list.",
}


def _object(properties: dict[str, JsonValue], required: list[str]) -> dict[str, JsonValue]:
    required_names: list[JsonValue] = list(required)
    return {
        "type": "object",
        "properties": properties,
        "required": required_names,
        "additionalProperties": False,
    }


def _page_properties() -> dict[str, JsonValue]:
    return {
        "repository": _REPOSITORY,
        "state": {
            "type": "string",
            "enum": ["open", "closed", "all"],
            "description": "Defaults to open.",
        },
        "page": {"type": "integer", "minimum": 1},
        "per_page": {"type": "integer", "minimum": 1, "maximum": 100},
    }


def capability_specs() -> tuple[CapabilitySpec, ...]:
    """The nine v0 capabilities, in a stable order."""
    page = _page_properties()
    return (
        CapabilitySpec(
            name=REPO_GET,
            side_effecting=False,
            description="Read one repository. Not side-effecting; suitable for AUTONOMOUS.",
            params_schema=_object({"repository": _REPOSITORY}, ["repository"]),
        ),
        CapabilitySpec(
            name=ISSUE_LIST,
            side_effecting=False,
            description=(
                "List issues in one repository. Pull requests returned by GitHub "
                "are filtered out. Not side-effecting."
            ),
            params_schema=_object(
                {
                    **page,
                    "labels": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Filter to issues that have all of these labels.",
                    },
                    "since": {
                        "type": "string",
                        "description": "Timezone-aware ISO-8601 timestamp.",
                    },
                },
                ["repository"],
            ),
        ),
        CapabilitySpec(
            name=ISSUE_GET,
            side_effecting=False,
            description="Read one issue. A pull request number is rejected. Not side-effecting.",
            params_schema=_object(
                {"repository": _REPOSITORY, "issue_number": {"type": "integer", "minimum": 1}},
                ["repository", "issue_number"],
            ),
        ),
        CapabilitySpec(
            name=PULL_LIST,
            side_effecting=False,
            description="List pull requests in one repository. Not side-effecting.",
            params_schema=_object(
                {
                    **page,
                    "head": {"type": "string", "description": "Filter by head ref, user:branch."},
                    "base": {"type": "string", "description": "Filter by base branch name."},
                },
                ["repository"],
            ),
        ),
        CapabilitySpec(
            name=PULL_GET,
            side_effecting=False,
            description="Read one pull request. Not side-effecting.",
            params_schema=_object(
                {"repository": _REPOSITORY, "pull_number": {"type": "integer", "minimum": 1}},
                ["repository", "pull_number"],
            ),
        ),
        CapabilitySpec(
            name=ISSUE_CREATE,
            side_effecting=True,
            description=(
                "Create an issue. Side-effecting. The connector appends an "
                "id42-work operation marker to the body. A SUPERVISED policy "
                "requires approval before this call. v0 does not set labels here."
            ),
            params_schema=_object(
                {
                    "repository": _REPOSITORY,
                    "title": {"type": "string"},
                    "body": {"type": "string", "description": "Optional. The marker is appended."},
                },
                ["repository", "title"],
            ),
        ),
        CapabilitySpec(
            name=ISSUE_COMMENT,
            side_effecting=True,
            description=(
                "Comment on an issue conversation. Side-effecting. The marker is "
                "appended to the comment body."
            ),
            params_schema=_object(
                {
                    "repository": _REPOSITORY,
                    "issue_number": {"type": "integer", "minimum": 1},
                    "body": {"type": "string"},
                },
                ["repository", "issue_number", "body"],
            ),
        ),
        CapabilitySpec(
            name=PULL_COMMENT,
            side_effecting=True,
            description=(
                "Comment on a pull request conversation (the issues comments API). "
                "Side-effecting. v0 does not create review comments on a diff line."
            ),
            params_schema=_object(
                {
                    "repository": _REPOSITORY,
                    "pull_number": {"type": "integer", "minimum": 1},
                    "body": {"type": "string"},
                },
                ["repository", "pull_number", "body"],
            ),
        ),
        CapabilitySpec(
            name=LABEL_ADD,
            side_effecting=True,
            description=(
                "Add one existing label to an issue or pull request. Side-effecting. "
                "v0 does not create the label definition. Reconciliation checks "
                "whether the label is currently present."
            ),
            params_schema=_object(
                {
                    "repository": _REPOSITORY,
                    "issue_number": {"type": "integer", "minimum": 1},
                    "label": {"type": "string", "maxLength": 50},
                },
                ["repository", "issue_number", "label"],
            ),
        ),
    )


def supervised_write_requirements(
    reviewer_capability: str,
    *,
    reason_required: bool = True,
    ttl: timedelta = timedelta(hours=24),
) -> tuple[ApprovalRequirement, ...]:
    """ACTION approval gates for every v0 write capability.

    A policy that is already ``SUPERVISED`` or ``MANUAL`` gets these gates from
    the SDK for each side-effecting capability the work requires, with reviewer
    grant ``approve:<work_id>``. Pass the result as ``approval_requirements``
    when autonomy is ``AUTONOMOUS`` or ``GUIDED`` and writes must still wait,
    or when the reviewer grant should be this value instead of the default.
    """
    return tuple(
        ApprovalRequirement(
            gate=ApprovalGate.ACTION,
            capability=name,
            reviewer_capability=reviewer_capability,
            reason_required=reason_required,
            ttl=ttl,
        )
        for name in sorted(WRITE_CAPABILITIES)
    )
