"""ID42 Work runs the connector: approvals before writes, uncertain writes resume."""

from datetime import timedelta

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
from id42_work.journal import JournalEntry, JournalStatus
from pydantic import BaseModel, SecretStr
from tests.fakes import GitHubDouble
from tests.helpers import CREDENTIAL, REPO

from id42_work_github import ISSUE_CREATE, REPO_GET, GithubConfig, GithubProvider


class ReadIn(BaseModel):
    repository: str


class ReadOut(BaseModel):
    name: str


class ReadRepo:
    async def execute(self, input_data: ReadIn, context: ExecutionContext) -> ReadOut:
        repo = await context.invoke(
            REPO_GET, action_id="read", params={"repository": input_data.repository}
        )
        assert isinstance(repo, dict)
        return ReadOut(name=str(repo["name"]))


class WriteIn(BaseModel):
    title: str


class WriteOut(BaseModel):
    number: int


class OpenIssue:
    async def execute(self, input_data: WriteIn, context: ExecutionContext) -> WriteOut:
        created = await context.invoke(
            ISSUE_CREATE,
            action_id="open",
            params={"repository": REPO, "title": input_data.title, "body": "From work"},
        )
        assert isinstance(created, dict)
        number = created["number"]
        assert isinstance(number, int) and not isinstance(number, bool)
        return WriteOut(number=number)


def _runner(
    provider: GithubProvider, work: Work, executor: object, policy: Policy
) -> tuple[WorkRunner, ActorAuthority]:
    registry = WorkRegistry()
    registry.register(work, executor=executor)  # type: ignore[arg-type]
    capabilities = CapabilityRegistry()
    capabilities.add(provider)
    authority = ActorAuthority("github-tests")
    runner = WorkRunner(
        registry=registry,
        policies=StaticPolicyResolver({(work.id, work.version): policy}),
        capabilities=capabilities,
        actor_authority=authority,
        storage=MemoryStorage(),
    )
    return runner, authority


async def test_autonomous_read_completes_without_a_post() -> None:
    api = GitHubDouble()
    provider = GithubProvider(
        GithubConfig(repositories=(REPO,), token=SecretStr(CREDENTIAL)),
        transport=api.transport(),
    )
    work = Work(
        id="read-repo",
        version="1.0.0",
        name="Read a repository",
        input_schema=ReadIn,
        output_schema=ReadOut,
        required_capabilities=frozenset({REPO_GET}),
    )
    policy = Policy(
        id="read",
        version="1.0.0",
        autonomy=AutonomyLevel.AUTONOMOUS,
        allowed_capabilities=frozenset({REPO_GET}),
    )
    runner, authority = _runner(provider, work, ReadRepo(), policy)
    actor = authority.issue(actor_id="user:ada", grants={REPO_GET}, ttl=timedelta(minutes=5))
    execution = await runner.run(
        work_id="read-repo", version="1.0.0", input_data={"repository": REPO}, actor=actor
    )
    outcome = execution.raise_for_status()
    assert execution.status is ExecutionStatus.COMPLETED
    assert isinstance(outcome.output, ReadOut)
    assert outcome.output.name == "widgets"
    assert api.posts() == []
    await provider.aclose()


async def test_supervised_write_waits_and_posts_once_after_approval() -> None:
    api = GitHubDouble()
    provider = GithubProvider(
        GithubConfig.model_validate(
            {"repositories": [REPO], "token": CREDENTIAL, "operation_log": None}
        ),
        transport=api.transport(),
    )
    work = Work(
        id="open-issue",
        version="1.0.0",
        name="Open an issue",
        input_schema=WriteIn,
        output_schema=WriteOut,
        required_capabilities=frozenset({ISSUE_CREATE}),
    )
    policy = Policy(
        id="supervised",
        version="1.0.0",
        autonomy=AutonomyLevel.SUPERVISED,
        allowed_capabilities=frozenset({ISSUE_CREATE}),
    )
    runner, authority = _runner(provider, work, OpenIssue(), policy)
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
    assert waiting.status is ExecutionStatus.WAITING_APPROVAL
    assert api.posts() == []
    pending = await runner.approvals.list_pending(waiting.execution_id)
    assert len(pending) == 1
    await runner.approvals.approve(pending[0].approval_id, reviewer=reviewer, reason="looks right")
    done = await runner.resume(waiting.execution_id, actor=actor)
    outcome = done.raise_for_status()
    assert done.status is ExecutionStatus.COMPLETED
    assert isinstance(outcome.output, WriteOut)
    assert outcome.output.number == 1
    assert api.posts() == ["/repos/acme/widgets/issues"]
    await provider.aclose()


async def test_write_timeout_is_uncertain_and_resume_finds_the_marker() -> None:
    api = GitHubDouble()
    api.post_failure = "read_timeout"
    api.record_failed_post = True
    provider = GithubProvider(
        GithubConfig.model_validate({"repositories": [REPO], "token": CREDENTIAL}),
        transport=api.transport(),
    )
    work = Work(
        id="open-issue",
        version="1.0.0",
        name="Open an issue",
        input_schema=WriteIn,
        output_schema=WriteOut,
        required_capabilities=frozenset({ISSUE_CREATE}),
    )
    policy = Policy(
        id="auto-write",
        version="1.0.0",
        autonomy=AutonomyLevel.AUTONOMOUS,
        allowed_capabilities=frozenset({ISSUE_CREATE}),
    )
    runner, authority = _runner(provider, work, OpenIssue(), policy)
    actor = authority.issue(actor_id="user:ada", grants={ISSUE_CREATE}, ttl=timedelta(minutes=5))
    failed = await runner.run(
        work_id="open-issue",
        version="1.0.0",
        input_data={"title": "Maybe"},
        actor=actor,
        idempotency_key="issue-timeout",
    )
    assert failed.status is ExecutionStatus.FAILED
    assert failed.requires_reconciliation
    journal = await runner.journal(failed.execution_id)
    assert _statuses(journal) == [JournalStatus.UNCERTAIN]
    assert api.posts() == ["/repos/acme/widgets/issues"]

    resumed = await runner.resume(failed.execution_id, actor=actor)
    outcome = resumed.raise_for_status()
    assert resumed.status is ExecutionStatus.COMPLETED
    assert isinstance(outcome.output, WriteOut)
    assert outcome.output.number == 1
    assert api.posts() == ["/repos/acme/widgets/issues"]
    await provider.aclose()


async def test_connect_error_fails_without_reconciliation() -> None:
    api = GitHubDouble()
    api.post_failure = "connect"
    provider = GithubProvider(
        GithubConfig.model_validate({"repositories": [REPO], "token": CREDENTIAL}),
        transport=api.transport(),
    )
    work = Work(
        id="open-issue",
        version="1.0.0",
        name="Open an issue",
        input_schema=WriteIn,
        output_schema=WriteOut,
        required_capabilities=frozenset({ISSUE_CREATE}),
    )
    policy = Policy(
        id="auto-write",
        version="1.0.0",
        autonomy=AutonomyLevel.AUTONOMOUS,
        allowed_capabilities=frozenset({ISSUE_CREATE}),
    )
    runner, authority = _runner(provider, work, OpenIssue(), policy)
    actor = authority.issue(actor_id="user:ada", grants={ISSUE_CREATE}, ttl=timedelta(minutes=5))
    failed = await runner.run(
        work_id="open-issue",
        version="1.0.0",
        input_data={"title": "No"},
        actor=actor,
        idempotency_key="issue-connect",
    )
    assert failed.status is ExecutionStatus.FAILED
    assert not failed.requires_reconciliation
    journal = await runner.journal(failed.execution_id)
    assert _statuses(journal) == [JournalStatus.FAILED]
    await provider.aclose()


def _statuses(journal: tuple[JournalEntry, ...]) -> list[JournalStatus]:
    return [entry.status for entry in journal]
