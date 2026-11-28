"""Scripted GitHub REST API. Records calls and can fail one write."""

import json
from urllib.parse import unquote

import httpx
from pydantic import JsonValue
from tests.helpers import (
    CREDENTIAL,
    comment_payload,
    issue_payload,
    pull_payload,
    repository_payload,
)


class GitHubDouble:
    """Enough of the REST API for the v0 capabilities."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.headers: list[httpx.Headers] = []
        self.issues: dict[int, dict[str, JsonValue]] = {}
        self.pulls: dict[int, dict[str, JsonValue]] = {}
        self.comments: dict[int, list[dict[str, JsonValue]]] = {}
        self.defined_labels = {"bug"}
        self.next_issue = 1
        self.next_comment = 100
        self.post_failure: str | None = None
        self.record_failed_post = False
        self.issue_list_next = False
        self.comment_list_next = False
        self.list_status: int | None = None
        self.repo_status: int | None = None
        self.missing_issues: set[int] = set()
        self.raw_post_body: JsonValue | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        self.headers.append(request.headers)
        assert "token=" not in str(request.url)
        assert CREDENTIAL not in str(request.url)
        if request.method == "POST":
            return self._post(request)
        if request.method == "GET":
            return self._get(request)
        return httpx.Response(405, json={"message": "Method Not Allowed"})

    def posts(self) -> list[str]:
        return [path for method, path in self.calls if method == "POST"]

    def _parts(self, request: httpx.Request) -> list[str]:
        return [unquote(part) for part in request.url.path.split("/") if part]

    def _post(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode())
        self.raw_post_body = payload
        failure = self.post_failure
        self.post_failure = None
        if failure is not None and self.record_failed_post:
            self._apply_post(self._parts(request), payload)
        if failure == "read_timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if failure == "write_timeout":
            raise httpx.WriteTimeout("timed out", request=request)
        if failure == "connect_timeout":
            raise httpx.ConnectTimeout("timed out", request=request)
        if failure == "connect":
            raise httpx.ConnectError("refused", request=request)
        if failure == "pool":
            raise httpx.PoolTimeout("pool", request=request)
        if failure == "remote":
            raise httpx.RemoteProtocolError("reset", request=request)
        if failure == "runtime":
            raise RuntimeError("closed")
        if failure in {"500", "422", "302", "429"}:
            return self._failure_response(failure)
        if failure is not None:
            raise AssertionError(failure)
        return self._apply_post(self._parts(request), payload)

    def _failure_response(self, kind: str) -> httpx.Response:
        if kind == "500":
            return httpx.Response(500, json={"message": "boom"})
        if kind == "422":
            return httpx.Response(422, json={"message": "Validation Failed"})
        if kind == "302":
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        return httpx.Response(
            429,
            json={"message": "API rate limit exceeded"},
            headers={"retry-after": "12", "x-ratelimit-resource": "core"},
        )

    def _apply_post(self, parts: list[str], payload: object) -> httpx.Response:
        if not isinstance(payload, dict):
            return httpx.Response(400, json={"message": "bad"})
        if parts[-1] == "issues":
            number = self.next_issue
            self.next_issue += 1
            body = payload.get("body")
            issue = issue_payload(
                number, body if isinstance(body, str) else None, title=payload.get("title")
            )
            self.issues[number] = issue
            return httpx.Response(201, json=issue)
        if parts[-1] == "comments":
            number = int(parts[-2])
            comment_id = self.next_comment
            self.next_comment += 1
            body = payload.get("body")
            comment = comment_payload(comment_id, body if isinstance(body, str) else "")
            self.comments.setdefault(number, []).append(comment)
            return httpx.Response(201, json=comment)
        if parts[-1] == "labels":
            number = int(parts[-2])
            names = payload.get("labels")
            if not isinstance(names, list):
                return httpx.Response(422, json={"message": "Validation Failed"})
            issue = self.issues.setdefault(number, issue_payload(number))
            current = _label_list(issue)
            for name in names:
                if isinstance(name, str) and name not in current:
                    current.append(name)
            issue["labels"] = [{"name": name} for name in current]
            return httpx.Response(200, json=[{"name": name} for name in current])
        return httpx.Response(404, json={"message": "Not Found"})

    def _get(self, request: httpx.Request) -> httpx.Response:
        parts = self._parts(request)
        if self.repo_status is not None and parts == ["repos", "acme", "widgets"]:
            return httpx.Response(self.repo_status, json={"message": "no"})
        if parts == ["repos", "acme", "widgets"]:
            return httpx.Response(200, json=repository_payload())
        if len(parts) >= 4 and parts[3] == "issues" and len(parts) == 4:
            if self.list_status is not None:
                return httpx.Response(self.list_status, json={"message": "slow down"})
            headers = {}
            if self.issue_list_next:
                headers["link"] = '<https://api.github.com/next>; rel="next"'
            return httpx.Response(200, json=list(self.issues.values()), headers=headers)
        if len(parts) >= 5 and parts[3] == "issues" and parts[-1] == "comments":
            headers = {}
            if self.comment_list_next:
                headers["link"] = "<https://api.github.com/next>; rel='next'"
            return httpx.Response(200, json=self.comments.get(int(parts[-2]), []), headers=headers)
        if len(parts) == 5 and parts[3] == "issues":
            number = int(parts[4])
            if number in self.missing_issues or number not in self.issues:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=self.issues[number])
        if len(parts) == 4 and parts[3] == "pulls":
            return httpx.Response(200, json=list(self.pulls.values()))
        if len(parts) == 5 and parts[3] == "pulls":
            number = int(parts[4])
            pull = self.pulls.get(number)
            if pull is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=pull)
        if len(parts) == 5 and parts[3] == "labels":
            name = parts[4]
            if name.casefold() not in {item.casefold() for item in self.defined_labels}:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"name": name})
        return httpx.Response(404, json={"message": "Not Found"})


def _label_list(issue: dict[str, JsonValue]) -> list[str]:
    raw = issue.get("labels")
    names: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = item.get("name")
                if isinstance(name, str):
                    names.append(name)
    return names


def seed_issue(api: GitHubDouble, number: int, body: str | None = "Body") -> None:
    api.issues[number] = issue_payload(number, body)
    api.next_issue = max(api.next_issue, number + 1)


def seed_pull(api: GitHubDouble, number: int) -> None:
    api.pulls[number] = pull_payload(number)
    api.issues[number] = issue_payload(
        number, "Diff", pull_request={"url": "https://api.github.com/pulls/1"}
    )
