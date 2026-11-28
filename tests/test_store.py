"""Operation log: memory and sqlite share the prepare / dispatch / complete rules."""

import os
import sqlite3
import stat
from pathlib import Path

import pytest
from tests.helpers import REPO

from id42_work_github.errors import GithubConfigError, GithubError, GithubOperationConflictError
from id42_work_github.store import (
    MemoryOperationStore,
    OperationStore,
    SqliteOperationStore,
    open_store,
)


def _stores(tmp_path: Path) -> list[OperationStore]:
    path = tmp_path / "ops.sqlite"
    return [MemoryOperationStore(), SqliteOperationStore(path)]


def test_prepare_is_idempotent_until_the_payload_changes(tmp_path: Path) -> None:
    for store in _stores(tmp_path):
        first = store.prepare(
            operation_id="op-1",
            capability="github.issue.create",
            repository=REPO,
            payload={"title": "A"},
        )
        again = store.prepare(
            operation_id="op-1",
            capability="github.issue.create",
            repository=REPO,
            payload={"title": "A"},
        )
        assert first.state == again.state == "prepared"
        assert store.get("missing") is None
        with pytest.raises(GithubOperationConflictError):
            store.prepare(
                operation_id="op-1",
                capability="github.issue.create",
                repository=REPO,
                payload={"title": "B"},
            )
        store.close()
        with pytest.raises(GithubError, match="closed"):
            store.get("op-1")


def test_dispatch_complete_and_revert(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "ops.sqlite"
    store = SqliteOperationStore(path)
    store.prepare(
        operation_id="op-1",
        capability="github.label.add",
        repository=REPO,
        payload={"label": "bug"},
    )
    assert store.mark_dispatched("missing") is False
    assert store.mark_dispatched("op-1") is True
    assert store.mark_dispatched("op-1") is False
    store.begin_send("op-1")
    store.mark_completed("op-1", {"present": True})
    completed = store.get("op-1")
    assert (
        completed is not None
        and completed.state == "completed"
        and completed.result == {"present": True}
    )
    store.begin_send("op-1")
    assert store.get("op-1") is not None and store.get("op-1").state == "dispatched"  # type: ignore[union-attr]
    store.revert_to_prepared("op-1")
    prepared = store.get("op-1")
    assert prepared is not None and prepared.state == "prepared" and prepared.result is None
    store.revert_to_prepared("op-1")
    store.close()
    store.close()

    reopened = SqliteOperationStore(path)
    seen = reopened.get("op-1")
    assert seen is not None and seen.state == "prepared"
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode & 0o077 == 0
    journal = sqlite3.connect(path).execute("PRAGMA journal_mode").fetchone()
    assert journal == ("wal",)
    reopened.close()


def test_memory_begin_send_and_completion_guards() -> None:
    store = MemoryOperationStore()
    with pytest.raises(GithubError, match="not in the log"):
        store.begin_send("missing")
    store.prepare(
        operation_id="op-1", capability="github.issue.create", repository=REPO, payload={"n": 1}
    )
    assert store.mark_dispatched("missing") is False
    store.revert_to_prepared("op-1")
    store.begin_send("op-1")
    store.begin_send("op-1")
    with pytest.raises(GithubError, match="completed"):
        store.mark_completed("missing", {})
    store.mark_completed("op-1", {"ok": True})
    with pytest.raises(GithubError, match="completed"):
        store.mark_completed("op-1", {"ok": True})
    store.close()


def test_sqlite_rejects_unsafe_paths(tmp_path: Path) -> None:
    target = tmp_path / "real.sqlite"
    target.write_bytes(b"")
    target.chmod(0o600)
    link = tmp_path / "link.sqlite"
    link.symlink_to(target)
    with pytest.raises(GithubConfigError, match="symlink"):
        SqliteOperationStore(link)

    loose = tmp_path / "loose.sqlite"
    loose.write_bytes(b"")
    loose.chmod(0o644)
    with pytest.raises(GithubConfigError, match="group or others"):
        SqliteOperationStore(loose)

    with pytest.raises(GithubConfigError, match="regular file"):
        SqliteOperationStore(tmp_path)

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(GithubConfigError, match="directory"):
        SqliteOperationStore(blocker / "ops.sqlite")


def test_sqlite_rejects_a_non_database(tmp_path: Path) -> None:
    path = tmp_path / "junk.sqlite"
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    os.write(descriptor, b"this is not a database\n")
    os.close(descriptor)
    with pytest.raises(GithubConfigError, match="not a database"):
        SqliteOperationStore(path)


def test_corrupt_payload_and_result(tmp_path: Path) -> None:
    path = tmp_path / "ops.sqlite"
    store = SqliteOperationStore(path)
    store.prepare(
        operation_id="op-1", capability="github.issue.create", repository=REPO, payload={"a": 1}
    )
    store.close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE operations SET payload = ? WHERE operation_id = ?", ("{", "op-1"))
    conn.commit()
    broken = SqliteOperationStore(path)
    with pytest.raises(GithubError, match="payload is corrupt"):
        broken.get("op-1")
    conn.execute(
        "UPDATE operations SET payload = ?, result = ? WHERE operation_id = ?",
        ('{"a":1}', "{", "op-1"),
    )
    conn.commit()
    with pytest.raises(GithubError, match="result is corrupt"):
        broken.get("op-1")
    conn.execute(
        "UPDATE operations SET result = ? WHERE operation_id = ?",
        ('{"n":1.5}', "op-1"),
    )
    conn.commit()
    with pytest.raises(GithubError, match="result is corrupt"):
        broken.get("op-1")
    conn.close()
    broken.close()


def test_create_failure_is_a_config_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = os.open

    def refuse(file: int | str | bytes, flags: int, *args: object) -> int:
        if flags & os.O_CREAT:
            raise OSError("full")
        return real_open(file, flags, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", refuse)
    with pytest.raises(GithubConfigError, match="cannot create operation log"):
        SqliteOperationStore(tmp_path / "ops.sqlite")


def test_open_store_selects_the_implementation(tmp_path: Path) -> None:
    memory = open_store(None)
    assert isinstance(memory, MemoryOperationStore)
    memory.close()
    path = tmp_path / "ops.sqlite"
    durable = open_store(str(path))
    assert isinstance(durable, SqliteOperationStore)
    durable.close()


def test_sqlite_conflict_rolls_back(tmp_path: Path) -> None:
    store = SqliteOperationStore(tmp_path / "ops.sqlite")
    store.prepare(
        operation_id="op-1", capability="github.issue.create", repository=REPO, payload={"a": 1}
    )
    with pytest.raises(GithubOperationConflictError):
        store.prepare(
            operation_id="op-1",
            capability="github.issue.comment",
            repository=REPO,
            payload={"a": 1},
        )
    seen = store.get("op-1")
    assert seen is not None and seen.capability == "github.issue.create"
    store.close()


def test_mark_completed_from_prepared_and_missing_begin(tmp_path: Path) -> None:
    store = SqliteOperationStore(tmp_path / "ops.sqlite")
    store.prepare(
        operation_id="op-1",
        capability="github.label.add",
        repository=REPO,
        payload={"label": "bug"},
    )
    store.mark_completed("op-1", {"present": True})
    with pytest.raises(GithubError, match="not in the log"):
        store.begin_send("missing")
    with pytest.raises(GithubError, match="completed"):
        store.mark_completed("missing", {})
    store.close()
