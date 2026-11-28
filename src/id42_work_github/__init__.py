"""GitHub connector for ID42 Work.

The provider speaks the GitHub REST API. Hosts register it as a capability
provider and decide, in policy, which of its capabilities an actor may use.
"""

import logging
from importlib.metadata import PackageNotFoundError, version

from id42_work_github.capabilities import (
    AUTONOMOUS_CAPABILITIES,
    ISSUE_COMMENT,
    ISSUE_CREATE,
    ISSUE_GET,
    ISSUE_LIST,
    LABEL_ADD,
    PULL_COMMENT,
    PULL_GET,
    PULL_LIST,
    READ_CAPABILITIES,
    REPO_GET,
    SUPERVISED_CAPABILITIES,
    WRITE_CAPABILITIES,
    capability_specs,
    supervised_write_requirements,
)
from id42_work_github.config import GithubConfig
from id42_work_github.errors import (
    GithubApiError,
    GithubConfigError,
    GithubError,
    GithubOperationConflictError,
    GithubParamsError,
    GithubRateLimitError,
    GithubTransportError,
    GithubUncertainWriteError,
)
from id42_work_github.marker import MARKER_PREFIX, format_marker
from id42_work_github.provider import GithubProvider

try:
    __version__ = version("id42-work-github")
except PackageNotFoundError:  # pragma: no cover - source tree without an install
    __version__ = "0.1.0"

logging.getLogger("id42_work_github").addHandler(logging.NullHandler())

__all__ = [
    "AUTONOMOUS_CAPABILITIES",
    "ISSUE_COMMENT",
    "ISSUE_CREATE",
    "ISSUE_GET",
    "ISSUE_LIST",
    "LABEL_ADD",
    "MARKER_PREFIX",
    "PULL_COMMENT",
    "PULL_GET",
    "PULL_LIST",
    "READ_CAPABILITIES",
    "REPO_GET",
    "SUPERVISED_CAPABILITIES",
    "WRITE_CAPABILITIES",
    "GithubApiError",
    "GithubConfig",
    "GithubConfigError",
    "GithubError",
    "GithubOperationConflictError",
    "GithubParamsError",
    "GithubProvider",
    "GithubRateLimitError",
    "GithubTransportError",
    "GithubUncertainWriteError",
    "__version__",
    "capability_specs",
    "format_marker",
    "supervised_write_requirements",
]
