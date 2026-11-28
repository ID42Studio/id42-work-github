# id42-work-github

GitHub connector for [ID42 Work](https://github.com/ID42Studio/id42-work). The
host registers nine capabilities. Policy decides who may call them and which
writes wait for a person. v0 speaks the GitHub REST API over `httpx` and does
not merge, delete, or push.

## Install

The package needs Python 3.11+ and ID42 Work `0.1.0rc2`
(`ae07623aa67c0b5d0535cb58f6a2e2b204736e50`).

```bash
uv sync --all-groups --locked
```

`id42-work` is not on PyPI yet. The lockfile pins that git revision.

## Configuration

```python
from id42_work_github import GithubConfig, GithubProvider

config = GithubConfig(
    repositories=["acme/widgets"],
    token_file="/run/secrets/github.token",  # or token=..., or GITHUB_TOKEN
    operation_log="/var/lib/id42/github-operations.sqlite",
)
provider = GithubProvider(config)
```

The token is a fine-grained personal access token or a GitHub App installation
token, sent as `Authorization: Bearer`. This package does not mint App JWTs
and does not refresh installation tokens. Set `token`, or `token_file`, or
neither and leave `token_env` as `GITHUB_TOKEN`. A token file must be mode
`0600`, owned by the current user, and not a symlink. The token is excluded
from `repr` and `model_dump`.

`repositories` is required. Every call is refused, before HTTP, unless
`owner/name` is on that list. Matching is case-insensitive; the connector sends
the spelling you configured. An empty list cannot be constructed.

`operation_log` is the SQLite file reconciliation reads after a crash. Leave it
unset only in tests: the log is then in memory and does not survive the
process. See [docs/reconciliation.md](docs/reconciliation.md).

Redirects are not followed. `trust_env` defaults to false, so the bearer token
is not sent to a proxy or `.netrc` entry from the environment.

Token permissions for v0: repository metadata (read), issues (read and write),
pull requests (read). Issue comments and pull-request conversation comments
use the issues API. Contents, administration, and merge are not used.

## Capabilities

| Capability | Effect | Autonomy |
| --- | --- | --- |
| `github.repo.get` | Read one repository | not side-effecting |
| `github.issue.list` | List issues. Pull requests in that feed are omitted | not side-effecting |
| `github.issue.get` | Read one issue. A pull request number is rejected | not side-effecting |
| `github.pull.list` | List pull requests | not side-effecting |
| `github.pull.get` | Read one pull request | not side-effecting |
| `github.issue.create` | Create an issue. The operation marker is appended to the body | side-effecting |
| `github.issue.comment` | Comment on an issue conversation | side-effecting |
| `github.pull.comment` | Comment on a pull request conversation, not on a diff line | side-effecting |
| `github.label.add` | Add one existing label. v0 does not create the label definition | side-effecting |

A policy at `AUTONOMOUS` can grant the reads with no action gate. At
`SUPERVISED` or `MANUAL`, ID42 Work requires an action approval before each
side-effecting capability. `supervised_write_requirements` adds those gates
when autonomy is higher, or points them at a reviewer grant other than
`approve:<work_id>`.

v0 does not merge, close, edit, delete, push, or set labels on
`github.issue.create`.

## Governed call

`examples/governed_issue.py` is a complete run against a scripted API: an
autonomous read, then a supervised issue create that does not POST until a
reviewer approves.

```python
capabilities = CapabilityRegistry()
capabilities.add(provider)
runner = WorkRunner(
    registry=registry,
    policies=StaticPolicyResolver({("open-issue", "1.0.0"): policy}),
    capabilities=capabilities,
    actor_authority=authority,
    storage=MemoryStorage(),
)
```

Writes need an `idempotency_key`. The SDK derives `operation_id` from the
execution and the action id and passes the same id to `invoke` and to
`reconcile`.

## Rate limits and uncertain writes

A rate limit raises `GithubRateLimitError`. `retry_after` is the number of
seconds from `Retry-After` or `x-ratelimit-reset`. The connector does not sleep
and does not send the write again.

A timeout, a dropped connection after the request may have been sent, or an
HTTP 3xx or 5xx on a write raises `GithubUncertainWriteError`. ID42 Work
journals `UNCERTAIN` and sets `execution.requires_reconciliation`. Resume probes
first. `APPLIED` replays the stored effect. `NOT_APPLIED` sends the same
operation id once more. `UNKNOWN` stays unresolved.

Keep `timeout_seconds` shorter than the work's execution timeout so this
classification happens inside the connector.

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
uv run python examples/governed_issue.py
```
