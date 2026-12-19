"""The connect-time health guard must not walk an initialized rollback-journal
(DELETE) board: ``PRAGMA integrity_check`` holds SHARED for the whole scan, and in
DELETE mode every live commit waits for it (the committer sits in PENDING and every
other writer's ``BEGIN IMMEDIATE`` queues behind it). The healthy-path cache is per
process, so a short-lived CLI (``hermes kanban create``) re-ran the walk on every
invocation and a delivery burst serialised several scans under the init flock.

WAL stores keep the always-on walk (a WAL reader blocks no writer), a store with no
kanban schema keeps it (that is the path that would create the schema), and
``hermes kanban repair`` is still the explicit unconditional full walk.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


def _build_board_db(db_path: Path, *, journal_mode: str = "delete", tasks: int = 4) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    kb.init_db(db_path=db_path)
    conn = kbc.connect(db_path=db_path)
    try:
        for i in range(tasks):
            kb.create_task(conn, title=f"task-{i}")
    finally:
        conn.close()
    probe = sqlite3.connect(db_path, isolation_level=None)
    try:
        assert probe.execute(f"PRAGMA journal_mode={journal_mode.upper()}").fetchone()[0].lower() == journal_mode
    finally:
        probe.close()
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))


def _spy_on_probe(monkeypatch) -> list[Path]:
    calls: list[Path] = []
    real = kbc._probe_for_corruption

    def spy(resolved):
        calls.append(resolved)
        return real(resolved)

    monkeypatch.setattr(kbc, "_probe_for_corruption", spy)
    return calls


def _isolate_home(tmp_path, monkeypatch) -> None:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))


def _write_corrupt_db(path: Path) -> None:
    """A valid SQLite header with garbage pages: the shape the walk must classify."""
    header = b"SQLite format 3\x00" + b"\x10\x00\x02\x02\x00\x40\x20\x20"
    header += b"\x00\x00\x00\x0c\x00\x00\x23\x46\x00\x00\x00\x00"
    header = header.ljust(100, b"\x00")
    path.write_bytes(header + b"definitely not a valid sqlite page \x00\x01\x02\x03" * 64)


def test_an_initialized_delete_board_skips_the_connect_time_walk(tmp_path: Path, monkeypatch) -> None:
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _build_board_db(db_path, journal_mode="delete")
    calls = _spy_on_probe(monkeypatch)

    conn = kbc.connect(db_path=db_path)
    try:
        assert calls == [], "connect-time integrity_check walked an initialized DELETE board"
        titles = {t.title for t in kb.list_tasks(conn)}
        assert "task-0" in titles
    finally:
        conn.close()


def test_the_skip_works_beside_an_open_connection_and_leaves_no_lock_behind(
    tmp_path: Path, monkeypatch,
) -> None:
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _build_board_db(db_path, journal_mode="delete")
    calls = _spy_on_probe(monkeypatch)

    other = sqlite3.connect(db_path, timeout=5)
    try:
        other.execute("SELECT count(*) FROM tasks").fetchone()
        conn = kbc.connect(db_path=db_path)
        try:
            assert calls == []
            assert any(t.title == "task-0" for t in kb.list_tasks(conn))
        finally:
            conn.close()
    finally:
        other.close()

    writer = sqlite3.connect(db_path, isolation_level=None, timeout=0)
    try:
        writer.execute("PRAGMA busy_timeout=0")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("ROLLBACK")
    finally:
        writer.close()


def test_a_wal_board_keeps_the_always_on_walk(tmp_path: Path, monkeypatch) -> None:
    """WAL readers block no writer, so the guard keeps walking every fresh process."""
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _build_board_db(db_path, journal_mode="wal")
    calls = _spy_on_probe(monkeypatch)

    conn = kbc.connect(db_path=db_path)
    try:
        assert calls == [db_path.resolve()], "WAL-mode guard stopped walking"
        assert any(t.title == "task-0" for t in kb.list_tasks(conn))
    finally:
        conn.close()


def test_a_delete_store_with_no_schema_still_walks_and_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """The walk is what stops a corrupt board from having its schema recreated on top."""
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _write_corrupt_db(db_path)
    calls = _spy_on_probe(monkeypatch)

    with pytest.raises(kbc.KanbanDbCorruptError) as excinfo:
        kbc.connect(db_path=db_path)
    assert len(calls) == 1, "the guard skipped the walk on an uninitialized board"
    assert excinfo.value.backup_path is not None


def test_repair_db_keeps_walking_an_initialized_delete_board(tmp_path: Path, monkeypatch) -> None:
    """`hermes kanban repair` is the explicit full walk and stays unconditional."""
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _build_board_db(db_path, journal_mode="delete")
    calls = _spy_on_probe(monkeypatch)

    result = kbc.repair_db(db_path=db_path)
    assert result.status == "ok"
    assert calls == [db_path.resolve()]


def test_the_walk_probe_treats_a_busy_store_as_in_use(tmp_path: Path, monkeypatch) -> None:
    """A peer mid-write (RESERVED/PENDING) must make the probe skip, not walk and wait."""
    _isolate_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    _build_board_db(db_path, journal_mode="delete")

    holder = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    holder.execute("PRAGMA busy_timeout=5000")
    holder.execute("BEGIN IMMEDIATE")
    try:
        assert kbc._walk_would_block_live_writers(db_path.resolve()) is True
    finally:
        holder.execute("ROLLBACK")
        holder.close()
