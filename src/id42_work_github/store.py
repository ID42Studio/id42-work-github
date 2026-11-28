"""Local record of write attempts, keyed by the SDK operation id.

The record is written before the request is sent. ``prepared`` means this
process has not sent the write. ``dispatched`` means the request may have left
the process. ``completed`` means GitHub returned success and the result was
saved. Reconciliation reads this file after a crash. The file is not a
substitute for the marker or the label on GitHub: it only says where to look.
"""

import json
import os
import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import JsonValue

from id42_work_github.auth import assert_private_file
from id42_work_github.errors import (
    GithubApiError,
    GithubConfigError,
    GithubError,
    GithubOperationConflictError,
)
from id42_work_github.jsonutil import as_json, as_object

PREPARED = "prepared"
DISPATCHED = "dispatched"
COMPLETED = "completed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY,
    capability TEXT NOT NULL,
    repository TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL,
    result TEXT,
    updated_at TEXT NOT NULL
)
"""


@dataclass(frozen=True, slots=True)
class OperationRecord:
    """One write the connector has prepared, sent, or finished."""

    operation_id: str
    capability: str
    repository: str
    payload: dict[str, JsonValue]
    state: str
    result: JsonValue | None = None


class OperationStore(Protocol):
    """Persistence for operation records. Implementations must be safe to call
    from the provider's write lock and from ``reconcile``.
    """

    def prepare(
        self,
        *,
        operation_id: str,
        capability: str,
        repository: str,
        payload: Mapping[str, JsonValue],
    ) -> OperationRecord: ...

    def mark_dispatched(self, operation_id: str) -> bool: ...

    def begin_send(self, operation_id: str) -> None: ...

    def mark_completed(self, operation_id: str, result: JsonValue) -> None: ...

    def revert_to_prepared(self, operation_id: str) -> None: ...

    def get(self, operation_id: str) -> OperationRecord | None: ...

    def close(self) -> None: ...


def dump_payload(payload: Mapping[str, JsonValue]) -> str:
    """Canonical JSON for comparing a retried operation with the first attempt."""
    return json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class MemoryOperationStore:
    """Process-local log. Reconciliation cannot see it after the process exits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[str, OperationRecord] = {}
        self._closed = False

    def prepare(
        self,
        *,
        operation_id: str,
        capability: str,
        repository: str,
        payload: Mapping[str, JsonValue],
    ) -> OperationRecord:
        encoded = dump_payload(payload)
        with self._lock:
            self._require_open()
            existing = self._rows.get(operation_id)
            if existing is not None:
                _require_same(existing, capability, repository, encoded)
                return existing
            record = OperationRecord(
                operation_id=operation_id,
                capability=capability,
                repository=repository,
                payload=dict(payload),
                state=PREPARED,
            )
            self._rows[operation_id] = record
            return record

    def mark_dispatched(self, operation_id: str) -> bool:
        with self._lock:
            self._require_open()
            record = self._rows.get(operation_id)
            if record is None or record.state != PREPARED:
                return False
            self._rows[operation_id] = _replace(record, state=DISPATCHED)
            return True

    def begin_send(self, operation_id: str) -> None:
        with self._lock:
            self._require_open()
            record = self._rows.get(operation_id)
            if record is None:
                msg = f"operation {operation_id} is not in the log"
                raise GithubError(msg)
            if record.state != DISPATCHED:
                self._rows[operation_id] = _replace(record, state=DISPATCHED)

    def mark_completed(self, operation_id: str, result: JsonValue) -> None:
        with self._lock:
            self._require_open()
            record = self._rows.get(operation_id)
            if record is None or record.state not in {PREPARED, DISPATCHED}:
                msg = f"operation {operation_id} could not be marked completed"
                raise GithubError(msg)
            self._rows[operation_id] = _replace(record, state=COMPLETED, result=result)

    def revert_to_prepared(self, operation_id: str) -> None:
        with self._lock:
            self._require_open()
            record = self._rows.get(operation_id)
            if record is not None and record.state == DISPATCHED:
                self._rows[operation_id] = _replace(record, state=PREPARED, result=None)

    def get(self, operation_id: str) -> OperationRecord | None:
        with self._lock:
            self._require_open()
            return self._rows.get(operation_id)

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def _require_open(self) -> None:
        if self._closed:
            msg = "operation log is closed"
            raise GithubError(msg)


class SqliteOperationStore:
    """Durable log. The file is created mode ``0600`` and refused if it is looser."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = _open_database(path)

    def prepare(
        self,
        *,
        operation_id: str,
        capability: str,
        repository: str,
        payload: Mapping[str, JsonValue],
    ) -> OperationRecord:
        encoded = dump_payload(payload)
        with self._lock:
            conn = self._require_open()
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = _read(conn, operation_id)
                if existing is not None:
                    _require_same(existing, capability, repository, encoded)
                    conn.commit()
                    return existing
                now = _now()
                conn.execute(
                    """
                    INSERT INTO operations (
                        operation_id, capability, repository, payload, state, result, updated_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (operation_id, capability, repository, encoded, PREPARED, now),
                )
                conn.commit()
            except (sqlite3.Error, GithubError):
                conn.rollback()
                raise
            loaded = _read(conn, operation_id)
            if loaded is None:  # pragma: no cover - the insert just committed this row
                msg = f"operation {operation_id} was not stored"
                raise GithubError(msg)
            return loaded

    def mark_dispatched(self, operation_id: str) -> bool:
        with self._lock:
            conn = self._require_open()
            cursor = conn.execute(
                """
                UPDATE operations
                SET state = ?, updated_at = ?
                WHERE operation_id = ? AND state = ?
                """,
                (DISPATCHED, _now(), operation_id, PREPARED),
            )
            conn.commit()
            return cursor.rowcount == 1

    def begin_send(self, operation_id: str) -> None:
        with self._lock:
            conn = self._require_open()
            existing = _read(conn, operation_id)
            if existing is None:
                msg = f"operation {operation_id} is not in the log"
                raise GithubError(msg)
            if existing.state == DISPATCHED:
                return
            conn.execute(
                """
                UPDATE operations
                SET state = ?, result = NULL, updated_at = ?
                WHERE operation_id = ?
                """,
                (DISPATCHED, _now(), operation_id),
            )
            conn.commit()

    def mark_completed(self, operation_id: str, result: JsonValue) -> None:
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with self._lock:
            conn = self._require_open()
            cursor = conn.execute(
                """
                UPDATE operations
                SET state = ?, result = ?, updated_at = ?
                WHERE operation_id = ? AND state IN (?, ?)
                """,
                (COMPLETED, encoded, _now(), operation_id, PREPARED, DISPATCHED),
            )
            conn.commit()
            if cursor.rowcount != 1:
                msg = f"operation {operation_id} could not be marked completed"
                raise GithubError(msg)

    def revert_to_prepared(self, operation_id: str) -> None:
        with self._lock:
            conn = self._require_open()
            conn.execute(
                """
                UPDATE operations
                SET state = ?, result = NULL, updated_at = ?
                WHERE operation_id = ? AND state = ?
                """,
                (PREPARED, _now(), operation_id, DISPATCHED),
            )
            conn.commit()

    def get(self, operation_id: str) -> OperationRecord | None:
        with self._lock:
            return _read(self._require_open(), operation_id)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _require_open(self) -> sqlite3.Connection:
        if self._conn is None:
            msg = "operation log is closed"
            raise GithubError(msg)
        return self._conn


def open_store(path: str | None) -> OperationStore:
    """Open the configured log, or an in-memory log when ``path`` is omitted."""
    if path is None:
        return MemoryOperationStore()
    return SqliteOperationStore(Path(path))


def _open_database(path: Path) -> sqlite3.Connection:
    if path.is_symlink():
        msg = "operation log must not be a symlink"
        raise GithubConfigError(msg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        msg = "cannot create operation log directory"
        raise GithubConfigError(msg) from None
    if path.exists():
        assert_private_file(path)
    else:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError:
            msg = "cannot create operation log"
            raise GithubConfigError(msg) from None
        os.close(descriptor)
    try:
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(_SCHEMA)
        conn.commit()
    except sqlite3.Error:
        msg = "operation log is not a database"
        raise GithubConfigError(msg) from None
    return conn


def _read(conn: sqlite3.Connection, operation_id: str) -> OperationRecord | None:
    row = conn.execute(
        """
        SELECT operation_id, capability, repository, payload, state, result
        FROM operations WHERE operation_id = ?
        """,
        (operation_id,),
    ).fetchone()
    if row is None:
        return None
    operation_id, capability, repository, payload_text, state, result_text = row
    parts = (operation_id, capability, repository, payload_text, state)
    if not all(isinstance(part, str) for part in parts):  # pragma: no cover
        msg = "operation log row is corrupt"
        raise GithubError(msg)
    payload = as_object(_load_json(payload_text, what="payload"), what="operation payload")
    result = None if result_text is None else _load_json(result_text, what="result")
    return OperationRecord(
        operation_id=operation_id,
        capability=capability,
        repository=repository,
        payload=payload,
        state=state,
        result=result,
    )


def _load_json(text: str, *, what: str) -> JsonValue:
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError:
        msg = f"operation log {what} is corrupt"
        raise GithubError(msg) from None
    try:
        return as_json(loaded)
    except GithubApiError:
        msg = f"operation log {what} is corrupt"
        raise GithubError(msg) from None


def _require_same(
    existing: OperationRecord, capability: str, repository: str, encoded: str
) -> None:
    if (
        existing.capability != capability
        or existing.repository != repository
        or dump_payload(existing.payload) != encoded
    ):
        msg = (
            f"operation {existing.operation_id} was already used for a different "
            f"{existing.capability} request"
        )
        raise GithubOperationConflictError(msg)


def _replace(
    record: OperationRecord, *, state: str, result: JsonValue | None = None
) -> OperationRecord:
    return OperationRecord(
        operation_id=record.operation_id,
        capability=record.capability,
        repository=record.repository,
        payload=record.payload,
        state=state,
        result=result,
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()
