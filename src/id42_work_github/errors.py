"""Failures the GitHub connector reports to a host.

``GithubUncertainWriteError`` is an ``UncertainOutcomeError``. ID42 Work journals
that status as ``UNCERTAIN`` and does not call the provider again until
reconciliation says the effect is absent. Every other type here means the write
was not applied.
"""

from uuid import UUID

from id42_work.exceptions import UncertainOutcomeError


class GithubError(Exception):
    """Base class for a definite GitHub connector failure."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class GithubConfigError(GithubError):
    """Token, allow-list, API URL or operation log is missing or unsafe."""


class GithubParamsError(GithubError):
    """Capability parameters are missing, unknown, or not accepted in v0."""


class GithubOperationConflictError(GithubError):
    """An operation id was reused for a different capability or payload."""


class GithubApiError(GithubError):
    """GitHub rejected the request. The effect was not applied."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class GithubRateLimitError(GithubApiError):
    """GitHub refused the request because a rate limit was exceeded.

    ``retry_after`` is how many seconds to wait before a later attempt, when
    GitHub sent ``Retry-After`` or ``x-ratelimit-reset``. The connector does not
    sleep and does not send the request again.
    """

    def __init__(self, message: str, *, status_code: int, retry_after: int | None) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after


class GithubTransportError(GithubError):
    """The request never reached GitHub, so nothing was applied."""


class GithubUncertainWriteError(UncertainOutcomeError):
    """A write may already have been applied. Reconciliation has to decide.

    Raised only for side-effecting calls, and only after the request may have
    left this process: a read or write timeout, a connection drop after
    connect, or an HTTP 3xx or 5xx response. The connector does not retry.
    """

    def __init__(self, message: str, *, operation_id: UUID) -> None:
        super().__init__(message)
        self.operation_id = operation_id
