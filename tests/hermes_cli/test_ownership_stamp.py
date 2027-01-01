"""The ownership-walk stamp is dropped by a root-run CLI, and left alone by every other run.

A clean stage2 ownership walk records itself in ``$HERMES_HOME/.ownership-healed`` and the next
container start skips the walk. Only a hermes command run as root can plant non-hermes owners
under the trees that walk heals (``HERMES_DOCKER_EXEC_AS_ROOT=1``, a direct venv binary call), so
that is the run that must drop the stamp — the next boot then walks and re-stamps.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from hermes_cli.ownership_stamp import (
    OWNERSHIP_STAMP_FILENAME,
    invalidate_ownership_stamp,
    ownership_stamp_path,
)


def test_the_stamp_lives_at_the_hermes_root(tmp_path: Path) -> None:
    assert ownership_stamp_path(tmp_path) == tmp_path / OWNERSHIP_STAMP_FILENAME
    assert OWNERSHIP_STAMP_FILENAME == ".ownership-healed"


@pytest.mark.platforms("posix")
def test_a_root_run_removes_the_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stamp = ownership_stamp_path(tmp_path)
    stamp.write_text("clean walk\n", encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    assert invalidate_ownership_stamp(tmp_path) is True

    assert not stamp.exists()


@pytest.mark.platforms("posix")
def test_a_non_root_run_leaves_the_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stamp = ownership_stamp_path(tmp_path)
    stamp.write_text("clean walk\n", encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: 10001)

    assert invalidate_ownership_stamp(tmp_path) is False

    assert stamp.read_text(encoding="utf-8") == "clean walk\n"


@pytest.mark.platforms("posix")
def test_a_root_run_with_no_stamp_is_a_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    assert invalidate_ownership_stamp(tmp_path) is False
    assert invalidate_ownership_stamp(tmp_path / "missing") is False


@pytest.mark.platforms("posix")
def test_a_root_run_resolves_a_profile_home_to_its_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`hermes -p work …` re-homes HERMES_HOME to <root>/profiles/work, but the hook keeps the
    stamp at the ROOT that holds the ``profiles`` tree the walk covers."""
    root = tmp_path / "data"
    (root / "profiles" / "work").mkdir(parents=True)
    stamp = ownership_stamp_path(root)
    stamp.write_text("clean walk\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(root / "profiles" / "work"))
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    assert invalidate_ownership_stamp() is True

    assert not stamp.exists()


@pytest.mark.platforms("posix")
def test_a_root_run_whose_stamp_cannot_be_removed_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory (or any unremovable entry) at the stamp path must not fail a CLI run."""
    ownership_stamp_path(tmp_path).mkdir()
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    assert invalidate_ownership_stamp(tmp_path) is False
