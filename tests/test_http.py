"""REST client: headers, rate limits, and uncertain writes. No retries."""

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from tests.helpers import CREDENTIAL, assert_secret_absent, config

from id42_work_github.errors import (
    GithubApiError,
    GithubError,
    GithubRateLimitError,
    GithubTransportError,
    GithubUncertainWriteError,
)
from id42_work_github.http import (
    GithubClient,
    _rate_limit,
    decode_json,
    github_message,
    is_rate_limited,
    link_has_next,
    request_may_have_been_sent,
    retry_after_seconds,
)

OP = uuid4()
NOW = datetime(2026, 11, 28, tzinfo=UTC)


def _client(handler: httpx.MockTransport, **overrides: object) -> GithubClient:
    return GithubClient(config(**overrides), CREDENTIAL, transport=handler)


def test_retry_after_and_link_headers() -> None:
    later = str(int(NOW.timestamp()) + 9)
    headers = httpx.Headers({"retry-after": "1.2", "x-ratelimit-reset": later})
    assert retry_after_seconds(headers, now=NOW) == 2
    dated = httpx.Headers({"retry-after": "Sat, 28 Nov 2026 00:00:30 GMT"})
    assert retry_after_seconds(dated, now=NOW) == 30
    past = httpx.Headers({"retry-after": "Fri, 27 Nov 2026 00:00:00 GMT"})
    assert retry_after_seconds(past, now=NOW) == 0
    naive = httpx.Headers({"retry-after": "Sat, 28 Nov 2026 00:00:30"})
    assert retry_after_seconds(naive, now=NOW) == 30
    reset_only = httpx.Headers({"retry-after": "soon", "x-ratelimit-reset": later})
    assert retry_after_seconds(reset_only, now=NOW) == 9
    assert retry_after_seconds(httpx.Headers({"x-ratelimit-reset": "nope"}), now=NOW) is None
    assert retry_after_seconds(httpx.Headers(), now=NOW) is None
    assert link_has_next('<https://next>; rel="next"')
    assert link_has_next("<https://next>; rel='next'")
    assert link_has_next("<https://next>; rel=next")
    assert not link_has_next('<https://last>; rel="prev"')


def test_rate_limit_detection_and_message() -> None:
    limited = httpx.Response(429, json={"message": "slow"})
    assert is_rate_limited(limited)
    forbidden = httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
    assert is_rate_limited(forbidden)
    waited = httpx.Response(403, headers={"retry-after": "3"})
    assert is_rate_limited(waited)
    text = httpx.Response(403, json={"message": "secondary rate limit"})
    assert is_rate_limited(text)
    denied = httpx.Response(403, json={"message": "Resource not accessible"})
    assert not is_rate_limited(denied)
    assert github_message(httpx.Response(400, content=b"nope")) == ""
    assert github_message(httpx.Response(400, json=["no"])) == ""
    assert github_message(httpx.Response(400, json={"message": 1})) == ""
    assert github_message(httpx.Response(400, json={"message": "x" * 400})) == "x" * 300


def test_request_may_have_been_sent() -> None:
    request = httpx.Request("POST", "https://api.github.com/repos/acme/widgets/issues")
    assert not request_may_have_been_sent(httpx.ConnectError("no", request=request))
    assert not request_may_have_been_sent(httpx.ConnectTimeout("no", request=request))
    assert not request_may_have_been_sent(httpx.PoolTimeout("no", request=request))
    assert not request_may_have_been_sent(httpx.LocalProtocolError("no", request=request))
    assert not request_may_have_been_sent(httpx.UnsupportedProtocol("no", request=request))
    assert request_may_have_been_sent(httpx.ReadTimeout("no", request=request))
    assert request_may_have_been_sent(httpx.WriteTimeout("no", request=request))
    assert request_may_have_been_sent(httpx.RemoteProtocolError("no", request=request))
    assert request_may_have_been_sent(TimeoutError())
    assert not request_may_have_been_sent(RuntimeError("closed"))


@pytest.mark.asyncio
async def test_get_sends_bearer_and_version_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    client = _client(httpx.MockTransport(handler), user_agent="id42-test")
    response = await client.get("/repos/acme/widgets")
    await client.aclose()
    assert response.status_code == 200
    headers = seen[0].headers
    assert headers["authorization"] == f"Bearer {CREDENTIAL}"
    assert headers["accept"] == "application/vnd.github+json"
    assert headers["x-github-api-version"] == "2022-11-28"
    assert headers["user-agent"] == "id42-test"
    assert CREDENTIAL not in str(seen[0].url)


@pytest.mark.asyncio
async def test_methods_outside_v0_are_refused() -> None:
    client = _client(httpx.MockTransport(lambda request: httpx.Response(200)))
    with pytest.raises(GithubError, match="not part"):
        await client.request("DELETE", "/repos/acme/widgets", side_effecting=True, operation_id=OP)
    with pytest.raises(GithubError, match="merging"):
        await client.post("/repos/acme/widgets/pulls/1/merge", body={}, operation_id=OP)
    await client.aclose()


@pytest.mark.asyncio
async def test_rate_limit_is_reported_once_and_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            json={"message": "API rate limit exceeded"},
            headers={"retry-after": "4", "x-ratelimit-resource": "core"},
        )

    client = _client(httpx.MockTransport(handler))
    with pytest.raises(GithubRateLimitError) as exc:
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    await client.aclose()
    assert calls == 1
    assert exc.value.retry_after == 4
    assert exc.value.status_code == 429
    assert "core" in str(exc.value)
    assert_secret_absent(str(exc.value))


@pytest.mark.asyncio
async def test_write_timeouts_and_server_errors_are_uncertain() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = _client(httpx.MockTransport(timeout))
    with pytest.raises(GithubUncertainWriteError) as exc:
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    assert exc.value.operation_id == OP
    assert_secret_absent(str(exc.value))
    await client.aclose()

    def server(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "unavailable"})

    client = _client(httpx.MockTransport(server))
    with pytest.raises(GithubUncertainWriteError, match="503"):
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    await client.aclose()

    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://evil.example"})

    client = _client(httpx.MockTransport(redirect))
    with pytest.raises(GithubUncertainWriteError, match="302"):
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    await client.aclose()


@pytest.mark.asyncio
async def test_connect_failure_and_read_errors_are_definite() -> None:
    def connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(httpx.MockTransport(connect))
    with pytest.raises(GithubTransportError) as exc:
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    assert_secret_absent(str(exc.value))
    await client.aclose()

    def read_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = _client(httpx.MockTransport(read_timeout))
    with pytest.raises(GithubTransportError):
        await client.get("/repos/acme/widgets")
    await client.aclose()

    client = _client(
        httpx.MockTransport(lambda request: httpx.Response(404, json={"message": "no"}))
    )
    with pytest.raises(GithubApiError) as exc:
        await client.get("/missing")
    assert exc.value.status_code == 404
    assert "no" in str(exc.value)
    await client.aclose()

    client = _client(httpx.MockTransport(lambda request: httpx.Response(500)))
    with pytest.raises(GithubApiError, match="HTTP 500"):
        await client.get("/repos/acme/widgets")
    await client.aclose()


@pytest.mark.asyncio
async def test_oversized_and_unreadable_bodies() -> None:
    client = _client(
        httpx.MockTransport(lambda request: httpx.Response(201, content=b"x" * 2048)),
        max_response_bytes=1024,
    )
    with pytest.raises(GithubUncertainWriteError, match="too large"):
        await client.post("/repos/acme/widgets/issues", body={"title": "A"}, operation_id=OP)
    await client.aclose()

    client = _client(
        httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 2048)),
        max_response_bytes=1024,
    )
    with pytest.raises(GithubApiError, match="too large"):
        await client.get("/repos/acme/widgets")
    await client.aclose()

    bad = httpx.Response(201, content=b"not-json")
    with pytest.raises(GithubUncertainWriteError, match="not usable JSON"):
        decode_json(bad, side_effecting=True, operation_id=OP)
    with pytest.raises(GithubApiError, match="not usable JSON"):
        decode_json(bad, side_effecting=False, operation_id=None)
    with pytest.raises(GithubUncertainWriteError):
        decode_json(httpx.Response(201, json={"n": 1.5}), side_effecting=True, operation_id=OP)


def test_rate_limit_without_retry_and_odd_resource() -> None:
    response = httpx.Response(429, json={"message": "slow"})
    assert is_rate_limited(response)
    error = _rate_limit(response)
    assert error.retry_after is None
    assert "slow" in str(error)
    named = httpx.Response(
        429,
        json={"message": "API rate limit exceeded"},
        headers={"retry-after": "1", "x-ratelimit-resource": "Not Valid"},
    )
    text = str(_rate_limit(named))
    assert "Not Valid" not in text
    assert "retry after 1" in text
