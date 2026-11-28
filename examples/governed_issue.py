"""Open a governed GitHub issue against a scripted REST API.

Run: uv run python examples/governed_issue.py

Nothing in this example contacts GitHub. The transport records the one POST
that follows approval and shows that the autonomous read did not write.
"""

import asyncio
import json
from datetime import timedelta

import httpx
from id42_work import (
    ActorAuthority,
    AutonomyLevel,
    CapabilityRegistry,
    ExecutionContext,
    ExecutionStatus,
    MemoryStorage,
    Policy,
    StaticPolicyResolver,
    Work,
    WorkRegistry,
    WorkRunner,
)
from pydantic import BaseModel

from id42_work_github import ISSUE_CREATE, REPO_GET, GithubConfig, GithubProvider


class ReadIn(BaseModel):
    repository: str


class ReadOut(BaseModel):
    name: str


class WriteIn(BaseModel):
    title: str


class WriteOut(BaseModel):
    number: int


class ReadRepo:
    async def execute(self, input_data: ReadIn, context: ExecutionContext) -> ReadOut:
        repo = await context.invoke(
            REPO_GET, action_id="read", params={"repository": input_data.repository}
        )
        if not isinstance(repo, dict):
            msg = "repository response was not an object"
            raise TypeError(msg)
        return ReadOut(name=str(repo["name"]))


class OpenIssue:
    async def execute(self, input_data: WriteIn, context: ExecutionContext) -> WriteOut:
        created = await context.invoke(
            ISSUE_CREATE,
            action_id="open",
            params={"repository": "acme/widgets", "title": input_data.title, "body": "From work"},
        )
        if not isinstance(created, dict):
            msg = "issue response was not an object"
            raise TypeError(msg)
        number = created["number"]
        if isinstance(number, bool) or not isinstance(number, int):
            msg = "issue number was not an integer"
            raise TypeError(msg)
        return WriteOut(number=number)


class ScriptedGitHub:
    """Repository read plus one issue create."""

    def __init__(self) -> None:
        self.posts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.posts.append(request.url.path)
            body = json.loads(request.content.decode())
            text = body.get("body")
            return httpx.Response(
                201,
                json={
                    "number": 1,
                    "title": body.get("title"),
                    "state": "open",
                    "html_url": "https://github.com/acme/widgets/issues/1",
                    "user": {"login": "ada"},
                    "body": text if isinstance(text, str) else "",
                    "labels": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": 7,
                "name": "widgets",
                "full_name": "acme/widgets",
                "private": False,
                "description": None,
                "default_branch": "main",
                "html_url": "https://github.com/acme/widgets",
            },
        )


def _config() -> GithubConfig:
    return GithubConfig.model_validate(
        {"repositories": ["acme/widgets"], "token": "example-token-not-a-secret"}
    )


async def main() -> None:
    api = ScriptedGitHub()
    provider = GithubProvider(_config(), transport=httpx.MockTransport(api))
    authority = ActorAuthority("governed-issue-example")
    capabilities = CapabilityRegistry()
    capabilities.add(provider)

    read = Work(
        id="read-repo",
        version="1.0.0",
        name="Read a repository",
        input_schema=ReadIn,
        output_schema=ReadOut,
        required_capabilities=frozenset({REPO_GET}),
    )
    write = Work(
        id="open-issue",
        version="1.0.0",
        name="Open an issue",
        input_schema=WriteIn,
        output_schema=WriteOut,
        required_capabilities=frozenset({ISSUE_CREATE}),
    )
    registry = WorkRegistry()
    registry.register(read, executor=ReadRepo())
    registry.register(write, executor=OpenIssue())
    runner = WorkRunner(
        registry=registry,
        policies=StaticPolicyResolver(
            {
                ("read-repo", "1.0.0"): Policy(
                    id="read",
                    version="1.0.0",
                    autonomy=AutonomyLevel.AUTONOMOUS,
                    allowed_capabilities=frozenset({REPO_GET}),
                ),
                ("open-issue", "1.0.0"): Policy(
                    id="supervised",
                    version="1.0.0",
                    autonomy=AutonomyLevel.SUPERVISED,
                    allowed_capabilities=frozenset({ISSUE_CREATE}),
                ),
            }
        ),
        capabilities=capabilities,
        actor_authority=authority,
        storage=MemoryStorage(),
    )

    reader = authority.issue(actor_id="user:ada", grants={REPO_GET}, ttl=timedelta(minutes=5))
    looked_up = await runner.run(
        work_id="read-repo",
        version="1.0.0",
        input_data={"repository": "acme/widgets"},
        actor=reader,
    )
    read_outcome = looked_up.raise_for_status()
    if not isinstance(read_outcome.output, ReadOut) or read_outcome.output.name != "widgets":
        msg = "the repository read did not return widgets"
        raise RuntimeError(msg)
    if api.posts:
        msg = "the autonomous read posted to GitHub"
        raise RuntimeError(msg)

    actor = authority.issue(actor_id="user:ada", grants={ISSUE_CREATE}, ttl=timedelta(minutes=5))
    reviewer = authority.issue(
        actor_id="user:reviewer", grants={"approve:open-issue"}, ttl=timedelta(minutes=5)
    )
    waiting = await runner.run(
        work_id="open-issue",
        version="1.0.0",
        input_data={"title": "Governed"},
        actor=actor,
        idempotency_key="issue-1",
    )
    if waiting.status is not ExecutionStatus.WAITING_APPROVAL or api.posts:
        msg = "the supervised write ran before approval"
        raise RuntimeError(msg)
    pending = await runner.approvals.list_pending(waiting.execution_id)
    await runner.approvals.approve(pending[0].approval_id, reviewer=reviewer, reason="looks right")
    done = await runner.resume(waiting.execution_id, actor=actor)
    outcome = done.raise_for_status()
    if (
        not isinstance(outcome.output, WriteOut)
        or outcome.output.number != 1
        or api.posts != ["/repos/acme/widgets/issues"]
    ):
        msg = "the approved write did not create exactly one issue"
        raise RuntimeError(msg)
    await provider.aclose()
    print("OK")


if __name__ == "__main__":
    asyncio.run(main())
