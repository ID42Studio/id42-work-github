# Changelog

## [Unreleased]

## [0.1.0] - 2026-12-01

### Changed

- Depend on ID42 Work `0.1.0` through its git tag `v0.1.0` (`>=0.1.0,<0.2`),
  instead of an untagged pre-release commit.

### Added

- v0 GitHub connector for ID42 Work over the REST API (`httpx`).
- Read capabilities `github.repo.get`, `github.issue.list`, `github.issue.get`,
  `github.pull.list` and `github.pull.get` (not side-effecting).
- Write capabilities `github.issue.create`, `github.issue.comment`, `github.pull.comment`
  and `github.label.add` (side-effecting). No merges, deletions or pushes.
- Token auth from an explicit token, a private token file, or `GITHUB_TOKEN`
  (fine-grained PAT or GitHub App installation token).
- A repository allow-list. Calls to any other repository are refused before HTTP.
- Operation markers `<!-- id42-work:op=<operation_id> -->` in issue and comment
  bodies, plus current-state checks for labels, so `reconcile` can report
  `APPLIED`, `NOT_APPLIED` or `UNKNOWN`.
- Rate-limit errors expose `retry_after`. Writes are not retried. A timeout or
  HTTP 5xx/3xx on a write raises `GithubUncertainWriteError` (`UNCERTAIN`).
