"""HTTP calls to the GitHub REST API.

Writes are never retried here. A response that proves GitHub refused the call
(HTTP 4xx, including rate limit) raises ``GithubApiError``. A timeout or
transport error after the request may have been sent, and HTTP 3xx or 5xx on a
write, raise ``GithubUncertainWriteError``.
"""

import logging
import math
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import cast
from uuid import UUID

import httpx
from pydantic import JsonValue

from id42_work_github.config import GithubConfig
from id42_work_github.errors import (
    GithubApiError,
    GithubError,
    GithubRateLimitError,
    GithubTransportError,
    GithubUncertainWriteError,
)
from id42_work_github.jsonutil import as_json

_logger = logging.getLogger("id42_work_github")

HTTP_OK = 200
HTTP_REDIRECT = 300
HTTP_BAD_REQUEST = 400
HTTP_FORBIDDEN = 403
HTTP_TOO_MANY = 429
HTTP_SERVER_ERROR = 500

_RETRY_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
_RESOURCE_NAME = re.compile(r"^[a-z0-9_]{1,40}$")
_NOT_SENT = (
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.PoolTimeout,
    httpx.LocalProtocolError,
    httpx.UnsupportedProtocol,
)
_MESSAGE_LIMIT = 300


def request_may_have_been_sent(exc: BaseException) -> bool:
    """Whether ``exc`` happened after the bytes may have reached GitHub."""
    if isinstance(exc, _NOT_SENT):
        return False
    return isinstance(exc, httpx.TimeoutException | httpx.TransportError | TimeoutError)


def retry_after_seconds(headers: httpx.Headers, *, now: datetime) -> int | None:
    """Seconds until GitHub asked us to try again, or ``None`` when it did not say."""
    raw = headers.get("retry-after")
    if raw is not None:
        parsed = _parse_retry_after(raw.strip(), now=now)
        if parsed is not None:
            return parsed
    reset = headers.get("x-ratelimit-reset")
    if reset is not None and reset.isdigit():
        return max(0, int(reset) - int(now.timestamp()))
    return None


def link_has_next(header: str) -> bool:
    """Whether a GitHub ``Link`` header offers a ``next`` page."""
    for part in header.split(","):
        section = part.strip()
        if 'rel="next"' in section or "rel='next'" in section or section.endswith("rel=next"):
            return True
    return False


def is_rate_limited(response: httpx.Response) -> bool:
    """Whether GitHub refused this response because of a rate limit."""
    if response.status_code == HTTP_TOO_MANY:
        return True
    if response.status_code != HTTP_FORBIDDEN:
        return False
    if response.headers.get("x-ratelimit-remaining") == "0":
        return True
    if response.headers.get("retry-after"):
        return True
    return "rate limit" in github_message(response).lower()


def github_message(response: httpx.Response) -> str:
    """Short ``message`` field from a GitHub error body, or an empty string."""
    try:
        payload: object = response.json()
    except ValueError:
        return ""
    if isinstance(payload, dict):
        body = cast("dict[object, object]", payload)
        message = body.get("message")
        if isinstance(message, str):
            return message[:_MESSAGE_LIMIT]
    return ""


class GithubClient:
    """Async REST client. One provider owns one client."""

    def __init__(
        self,
        config: GithubConfig,
        token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._max_bytes = config.max_response_bytes
        self._client = httpx.AsyncClient(
            base_url=config.base_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": config.api_version,
                "User-Agent": config.user_agent,
            },
            timeout=httpx.Timeout(config.timeout_seconds),
            follow_redirects=False,
            trust_env=config.trust_env,
            transport=transport,
        )

    async def get(self, path: str, *, query: dict[str, str | int] | None = None) -> httpx.Response:
        """Perform a read. Transport and HTTP failures are definite."""
        return await self.request("GET", path, query=query, side_effecting=False, operation_id=None)

    async def post(
        self,
        path: str,
        *,
        body: dict[str, JsonValue],
        operation_id: UUID,
    ) -> httpx.Response:
        """Perform one write. This method does not retry."""
        return await self.request(
            "POST",
            path,
            json_body=body,
            side_effecting=True,
            operation_id=operation_id,
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str | int] | None = None,
        json_body: dict[str, JsonValue] | None = None,
        side_effecting: bool,
        operation_id: UUID | None,
    ) -> httpx.Response:
        """Send one request and classify the outcome. Does not follow redirects."""
        _guard_method(method, path)
        try:
            response = await self._client.request(method, path, params=query, json=json_body)
        except Exception as exc:  # noqa: BLE001 - transport errors must not leak the request
            raise _transport_failure(
                exc, side_effecting=side_effecting, operation_id=operation_id
            ) from None
        return self._checked(response, side_effecting=side_effecting, operation_id=operation_id)

    async def aclose(self) -> None:
        """Close the underlying connection pool."""
        await self._client.aclose()

    def _checked(
        self,
        response: httpx.Response,
        *,
        side_effecting: bool,
        operation_id: UUID | None,
    ) -> httpx.Response:
        if len(response.content) > self._max_bytes:
            msg = "GitHub response is too large"
            if side_effecting and operation_id is not None:
                raise _uncertain(msg, operation_id)
            raise GithubApiError(msg, status_code=response.status_code)
        if is_rate_limited(response):
            raise _rate_limit(response)
        code = response.status_code
        if HTTP_OK <= code < HTTP_REDIRECT:
            return response
        redirect = HTTP_REDIRECT <= code < HTTP_BAD_REQUEST
        server_error = code >= HTTP_SERVER_ERROR
        if side_effecting and operation_id is not None and (redirect or server_error):
            raise _uncertain(f"GitHub returned HTTP {code} for a write", operation_id)
        raise GithubApiError(_http_failure(response), status_code=code)


def decode_json(
    response: httpx.Response,
    *,
    side_effecting: bool,
    operation_id: UUID | None,
) -> JsonValue:
    """Parse a response body. A write whose body cannot be read is uncertain."""
    try:
        payload: object = response.json()
        return as_json(payload)
    except (ValueError, GithubApiError):
        msg = "GitHub returned a body that is not usable JSON"
        if side_effecting and operation_id is not None:
            raise _uncertain(msg, operation_id) from None
        raise GithubApiError(msg, status_code=response.status_code) from None


def _guard_method(method: str, path: str) -> None:
    if method not in {"GET", "POST"}:
        msg = f"HTTP {method} is not part of the GitHub connector v0"
        raise GithubError(msg)
    if method == "POST" and path.rstrip("/").endswith("/merge"):
        msg = "merging pull requests is not part of the GitHub connector v0"
        raise GithubError(msg)


def _transport_failure(
    exc: Exception,
    *,
    side_effecting: bool,
    operation_id: UUID | None,
) -> GithubError | GithubUncertainWriteError:
    kind = type(exc).__name__
    if side_effecting and operation_id is not None and request_may_have_been_sent(exc):
        text = f"GitHub write failed in transit ({kind}); reconcile operation {operation_id}"
        _logger.warning(
            "github write outcome is uncertain",
            extra={"operation_id": str(operation_id), "error_type": kind},
        )
        return GithubUncertainWriteError(text, operation_id=operation_id)
    return GithubTransportError(f"GitHub request failed before it was applied ({kind})")


def _uncertain(message: str, operation_id: UUID) -> GithubUncertainWriteError:
    _logger.warning(
        "github write outcome is uncertain",
        extra={"operation_id": str(operation_id)},
    )
    return GithubUncertainWriteError(
        f"{message}; reconcile operation {operation_id}",
        operation_id=operation_id,
    )


def _rate_limit(response: httpx.Response) -> GithubRateLimitError:
    wait = retry_after_seconds(response.headers, now=datetime.now(UTC))
    resource = response.headers.get("x-ratelimit-resource", "")
    suffix = f" on {resource}" if _RESOURCE_NAME.fullmatch(resource) else ""
    if wait is None:
        text = f"GitHub rate limit exceeded{suffix} (HTTP {response.status_code})"
    else:
        text = (
            f"GitHub rate limit exceeded{suffix} (HTTP {response.status_code}); "
            f"retry after {wait} seconds"
        )
    detail = github_message(response)
    if detail and "rate limit" not in detail.lower():
        text = f"{text}: {detail}"
    return GithubRateLimitError(text, status_code=response.status_code, retry_after=wait)


def _http_failure(response: httpx.Response) -> str:
    detail = github_message(response)
    if detail:
        return f"GitHub returned HTTP {response.status_code}: {detail}"
    return f"GitHub returned HTTP {response.status_code}"


def _parse_retry_after(value: str, *, now: datetime) -> int | None:
    if _RETRY_NUMBER.fullmatch(value):
        return max(0, math.ceil(float(value)))
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0, math.ceil((parsed - now).total_seconds()))
