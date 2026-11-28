# Security

## Token

The connector sends `Authorization: Bearer <token>` to the configured HTTPS API
host. The token is a fine-grained personal access token or a GitHub App
installation token supplied by the host. This package does not mint GitHub App
JWTs and does not refresh installation tokens.

- Pass the token in memory, in a mode `0600` file owned by the current user, or
  in `GITHUB_TOKEN`. A token file that is a symlink, or that is group- or
  world-readable, is refused.
- The token is excluded from `GithubConfig` repr and dumps. Exceptions raised by
  the connector do not include the `Authorization` header or the token value.
- HTTP redirects are not followed. Environment proxies and `.netrc` are ignored
  unless `trust_env` is set.

## Allow-list

Every capability takes `repository` as `owner/name`. The name must appear on
`GithubConfig.repositories`. An empty allow-list cannot be constructed. The
check happens before any HTTP request.

## Writes

v0 can create an issue, comment on an issue or pull request conversation, and
add an existing label. It cannot merge, close, delete, edit, push, or change
repository contents.

A write that times out, loses the connection after it may have been sent, or
receives HTTP 3xx or 5xx becomes `UNCERTAIN`. The connector does not send that
request again. Reconciliation has to look the effect up. A refused request
(4xx, including rate limit) is a definite failure and is not reconciled as
applied.

The operation log stores capability names, repository names, titles, comment
bodies and label names so reconciliation can find the effect after a crash.
Point `operation_log` at a private file. Without it, the log is in-memory and
does not survive the process.

## Reporting

Report vulnerabilities privately to talkid42studio@gmail.com. Please do not
open a public issue that includes a live token.
