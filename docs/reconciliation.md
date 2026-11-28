# Reconciliation

A write can leave the process and still fail in this process: the socket times
out, the connection drops, or GitHub answers with a redirect or a 5xx. ID42
Work journals that call as `UNCERTAIN` and will not send it again until
`reconcile` reports `NOT_APPLIED`. This connector implements `reconcile` as a
read-only probe. It never creates, comments, labels, merges, or deletes.

`CapabilityCall` passed to `reconcile` carries `operation_id` and does not
carry the capability name or the parameters. The connector therefore keeps an
operation log so it knows where to look, and it embeds `operation_id` in the
GitHub object so it can prove the effect.

## Marker

Issue and comment bodies get one HTML comment:

```html
<!-- id42-work:op=<operation_id> -->
```

`<operation_id>` is the canonical UUID from `CapabilityCall.operation_id`. The
comment is hidden when GitHub renders the body and is still present in the raw
REST body. GitHub's search index drops HTML comments, so the probe reads the
REST API. It does not call `/search`.

A body that already contains a different operation id, or a broken
`<!-- id42-work:op=` prefix, is rejected before the request is sent. Embedding
the same marker twice is a no-op.

## Operation log

`GithubConfig.operation_log` is a SQLite file, created mode `0600`, with WAL
and `synchronous=FULL`. The provider writes `dispatched` and flushes it before
the HTTP request. `None` keeps the log in memory: a restart cannot tell a
`dispatched` write from one that never left, and the provider logs a warning.

| State | Meaning |
| --- | --- |
| `prepared` | Recorded here. The request has not been sent. |
| `dispatched` | The request may have left this process. |
| `completed` | GitHub returned success and the result was stored. |

The log stores the capability, the repository, and the payload (title, body, or
label). Treat the file as private. It is an index, not the proof: the proof is
the marker or the label on GitHub.

Preparing the same operation id with a different payload raises
`GithubOperationConflictError`.

## What the probe returns

| Situation | Verdict |
| --- | --- |
| Log says `prepared` | `NOT_APPLIED`. No HTTP. |
| Issue or comment log says `completed` | `APPLIED`, using the stored result. No HTTP. |
| Issue create was `dispatched`, one issue body has the marker | `APPLIED`. |
| Issue create was `dispatched`, a full scan has no marker | `NOT_APPLIED`. |
| Issue scan stopped early, errored, or found several markers | `UNKNOWN`. |
| Comment was `dispatched`, one comment on that issue or pull has the marker | `APPLIED`. |
| Comment thread returns 404, or a full comment scan has no marker | `NOT_APPLIED`. |
| Comment scan stopped early, errored, or found several markers | `UNKNOWN`. |
| Label is currently on the issue (case-insensitive) | `APPLIED`. |
| Label is absent, or the issue returns 404 | `NOT_APPLIED`. |
| Label read fails, and a completed result is stored | `APPLIED`. |
| Label read fails, and nothing completed was stored | `UNKNOWN`. |
| No log record, one allow-listed issue body has the marker | `APPLIED` as an issue. |
| No log record, and the scan cannot prove an issue | `UNKNOWN`. |

Issue scans request `state=all`, `sort=created`, `direction=desc`, 100 per
page, up to `reconcile_max_pages` (default 5). Stopping before the last page is
`UNKNOWN`, not `NOT_APPLIED`: a missing page is not proof that the write did
not happen. A false `NOT_APPLIED` would create a second issue.

Comments are read with the issues comments API, including pull-request
conversation comments. Review comments on a diff line are not part of v0.

Labels have no body. The probe checks whether that label is on the issue now.
Removing the label later looks like `NOT_APPLIED`, and a later resume adds it
again. That is desired-state idempotency, not a record that the original
request was the one that added it.

Without a log record the probe can only see issue bodies. A comment or a label
cannot be ruled out, so the verdict stays `UNKNOWN`.

## Timeouts and rate limits

`GithubRateLimitError.retry_after` is `Retry-After` when GitHub sent one
(seconds or an HTTP date), otherwise `x-ratelimit-reset` minus now. The
connector does not sleep and does not send the request again. HTTP 429, and
HTTP 403 when the remaining budget is 0, a `Retry-After` header is present, or
the message says `rate limit`, are definite failures: GitHub did not apply the
write.

A write timeout (`ReadTimeout`, `WriteTimeout`), a transport error after the
request may have been sent, an HTTP 3xx, or an HTTP 5xx raises
`GithubUncertainWriteError`. The connector does not retry. Connect failures,
connect timeouts, and pool timeouts mean the request was not sent and raise
`GithubTransportError` instead.

Set `timeout_seconds` (default 30) below the work's `execution_limits.timeout`.
The connector can then classify its own timeout. If the SDK timeout wins,
ID42 Work still journals a side-effecting call as `UNCERTAIN`, because the
cancellation happens after the request may have left.

A 4xx other than the rate-limit cases, including a rejected body, is definite.
The log returns to `prepared` so a later invoke with the same operation id can
send again. The SDK does not auto-retry `FAILED`.
