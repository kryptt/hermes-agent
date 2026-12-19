"""A fresh CLI process must not replay the kanban additive-migration pass on an
already-migrated board. The pass rewrites legacy event kinds with full-table
``UPDATE``s on ``task_events`` (the first one measured ~1.2 s cold on the 74k-row
quota-fitness board), holding RESERVED for the whole scan; running it on every
``hermes kanban create`` connect is what parked the board's writers.

The store's ``PRAGMA user_version`` carries the stamp: connect() runs the pass only
while it is below ``_KANBAN_MIGRATION_VERSION`` (or when ``init_db`` forces it) and
writes the stamp afterwards.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


def _fresh_home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    return home


def _forget_process_cache() -> None:
    kbc._INITIALIZED_PATHS.clear()
    kbc._INITIALIZED_FILES.clear()


def _user_version(db_path: Path) -> int:
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _inject_legacy_kinds(db_path: Path) -> str:
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        task_id = conn.execute("SELECT id FROM tasks LIMIT 1").fetchone()[0]
        now = int(time.time())
        for kind in ("ready", "priority", "spawn_auto_blocked"):
            conn.execute(
                "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, NULL, ?)",
                (task_id, kind, now),
            )
        return task_id
    finally:
        conn.close()


def _kinds(db_path: Path, task_id: str) -> set[str]:
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        return {row[0] for row in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ?", (task_id,))}
    finally:
        conn.close()


def test_init_db_stamps_the_migration_version(tmp_path: Path, monkeypatch) -> None:
    _fresh_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    kb.init_db(db_path=db_path)
    assert _user_version(db_path) == kbc._KANBAN_MIGRATION_VERSION


def test_a_stamped_board_skips_the_migration_pass_in_a_fresh_process(tmp_path: Path, monkeypatch) -> None:
    _fresh_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    kb.init_db(db_path=db_path)
    _forget_process_cache()

    calls = []
    real = kbc._migrate_add_optional_columns

    def spy(conn):
        calls.append(1)
        return real(conn)

    monkeypatch.setattr(kbc, "_migrate_add_optional_columns", spy)
    conn = kbc.connect(db_path=db_path)
    try:
        assert calls == [], "connect replayed the migration pass on an already-stamped board"
        assert kb.list_tasks(conn) == []
    finally:
        conn.close()


def test_a_legacy_board_migrates_once_and_is_then_skipped(tmp_path: Path, monkeypatch) -> None:
    _fresh_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    kb.init_db(db_path=db_path)
    conn = kbc.connect(db_path=db_path)
    try:
        kb.create_task(conn, title="legacy-board")
    finally:
        conn.close()

    # A pre-stamp board: no user_version, legacy event kinds in the table.
    raw = sqlite3.connect(db_path, isolation_level=None)
    try:
        raw.execute("PRAGMA user_version = 0")
    finally:
        raw.close()
    task_id = _inject_legacy_kinds(db_path)
    _forget_process_cache()

    calls = []
    real = kbc._migrate_add_optional_columns

    def spy(conn_):
        calls.append(1)
        return real(conn_)

    monkeypatch.setattr(kbc, "_migrate_add_optional_columns", spy)

    first = kbc.connect(db_path=db_path)
    first.close()
    assert calls == [1], "an unstamped board must run the migration pass"
    assert _user_version(db_path) == kbc._KANBAN_MIGRATION_VERSION
    kinds = _kinds(db_path, task_id)
    assert "ready" not in kinds and "priority" not in kinds and "spawn_auto_blocked" not in kinds
    assert {"promoted", "reprioritized", "gave_up"} <= kinds

    _forget_process_cache()
    second = kbc.connect(db_path=db_path)
    second.close()
    assert calls == [1], "the stamped board must not replay the migration pass"


def test_init_db_still_forces_the_pass_on_a_stamped_board(tmp_path: Path, monkeypatch) -> None:
    """`init_db()` keeps its documented contract: always re-run the migration pass."""
    _fresh_home(tmp_path, monkeypatch)
    db_path = tmp_path / "kanban.db"
    kb.init_db(db_path=db_path)
    conn = kbc.connect(db_path=db_path)
    try:
        kb.create_task(conn, title="legacy-board")
    finally:
        conn.close()
    task_id = _inject_legacy_kinds(db_path)
    assert _user_version(db_path) == kbc._KANBAN_MIGRATION_VERSION

    kb.init_db(db_path=db_path)
    kinds = _kinds(db_path, task_id)
    assert "ready" not in kinds and "priority" not in kinds and "spawn_auto_blocked" not in kinds
    assert {"promoted", "reprioritized", "gave_up"} <= kinds
