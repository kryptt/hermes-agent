"""The stage2 ownership walk is stamp-guarded, and a root-run CLI drops the stamp.

``docker/stage2-hook.sh`` heals non-hermes owners under six trees of ``$HERMES_HOME``
(``profiles cron installs cache/uv platforms/pairing pairing``) on every container start. On a
populated volume that is a full stat of hundreds of thousands of entries, so a clean walk records
itself in ``$HERMES_HOME/.ownership-healed`` (owned by the hermes UID) and a hermes-owned stamp
skips the walk on the next start; a missing or foreign-uid stamp walks and re-stamps.

These tests run the hook's own ownership section under ``sh`` with planted ``id``/``find``/
``chown``/``stat`` helpers, so they need no docker daemon, no root and no hermes account.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGE2_HOOK = REPO_ROOT / "docker" / "stage2-hook.sh"
STAMP_NAME = ".ownership-healed"
WALKED_TREES = (
    "profiles",
    "cron",
    "installs",
    "cache/uv",
    "platforms/pairing",
    "pairing",
)
SKIP_LINE = "[stage2] Ownership walk skipped"


@pytest.fixture(scope="module")
def ownership_section() -> str:
    """The hook's ownership helpers plus the guarded walk, as the hook itself runs them."""
    if not STAGE2_HOOK.exists():
        pytest.skip("docker/stage2-hook.sh not present in this checkout")
    text = STAGE2_HOOK.read_text(encoding="utf-8")
    start = text.index("path_has_symlink_component() {")
    end = text.index("\n\n# Always ensure logs/gateways is hermes-owned")
    return text[start:end]


def _runner_uid() -> int:
    geteuid = getattr(os, "geteuid", None)
    return 0 if geteuid is None else geteuid()


def _boot(
    section: str,
    tmp_path: Path,
    *,
    stamp: str | None,
    stamp_uid: int | None = None,
    cli_uid: int = 0,
    violating_tree: str = "installs",
    stamp_symlink: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """One run of the ownership section. Returns (process, chown log, hermes home).

    ``stamp`` is the stamp file's content (None: no stamp file); ``stamp_symlink`` plants the
    stamp as a symlink to that path instead. ``stamp_uid`` is the uid the stamp reports — the
    runner's uid (a hermes-owned stamp) when None. ``cli_uid`` is what ``id -u`` answers.
    ``violating_tree`` is the one tree ``find`` reports a non-hermes owner in.
    """
    shell, real_stat = shutil.which("sh"), shutil.which("stat")
    if shell is None or real_stat is None:
        pytest.skip("sh and stat are not available")
    assert shell is not None and real_stat is not None  # pytest.skip never returns
    home = tmp_path / "data"
    home.mkdir()
    for tree in WALKED_TREES:
        (home / tree).mkdir(parents=True, exist_ok=True)
    if stamp_symlink is not None:
        (home / STAMP_NAME).symlink_to(stamp_symlink)
    elif stamp is not None:
        (home / STAMP_NAME).write_text(stamp, encoding="utf-8")
    chown_log = tmp_path / "chown.log"
    chown_log.write_text("", encoding="utf-8")
    reported_uid = _runner_uid() if stamp_uid is None else stamp_uid
    script = (
        "set -eu\n"
        f'HERMES_HOME="{home}"\n'
        f'CHOWN_LOG="{chown_log}"\n'
        f'VIOLATING="{home / violating_tree}"\n'
        f"STAMP_UID={reported_uid}\n"
        f"ID_UID={cli_uid}\n"
        f"actual_hermes_uid={_runner_uid()}\n"
        # The hook's own `id -u` seat (the stamp is only written by a root walk).
        'id() { printf "%s\\n" "$ID_UID"; }\n'
        # Only the stamp's owner is synthesized; every other stat is the real one.
        f'stat() {{ case "$*" in *"{STAMP_NAME}"*) printf "%s\\n" "$STAMP_UID";; '
        f'*) "{real_stat}" "$@";; esac; }}\n'
        'find() { if [ "$1" = "$VIOLATING" ]; then printf "%s\\n" "$1"; fi; }\n'
        'chown() { printf "%s\\n" "$*" >> "$CHOWN_LOG"; }\n'
        f"{section}\n"
    )
    proc = subprocess.run(
        [shell, "-c", script], capture_output=True, text=True, check=False
    )
    return proc, chown_log, home


def test_a_hermes_owned_stamp_skips_the_walk(
    ownership_section: str, tmp_path: Path
) -> None:
    proc, chown_log, home = _boot(ownership_section, tmp_path, stamp="clean walk\n")

    assert proc.returncode == 0, proc.stderr
    assert SKIP_LINE in proc.stdout, proc.stdout
    assert chown_log.read_text() == ""
    assert (home / STAMP_NAME).read_text() == "clean walk\n"


def test_a_missing_stamp_walks_and_records_one(
    ownership_section: str, tmp_path: Path
) -> None:
    proc, chown_log, home = _boot(
        ownership_section, tmp_path, stamp=None, violating_tree="profiles"
    )

    assert proc.returncode == 0, proc.stderr
    assert SKIP_LINE not in proc.stdout, proc.stdout
    assert chown_log.read_text().splitlines() == [
        f"-R hermes:hermes {home / 'profiles'}",
        f"hermes:hermes {home / STAMP_NAME}",
    ]
    assert (home / STAMP_NAME).is_file()


def test_a_stamp_owned_by_another_uid_walks_again(
    ownership_section: str, tmp_path: Path
) -> None:
    proc, chown_log, home = _boot(
        ownership_section,
        tmp_path,
        stamp="root-owned stamp\n",
        stamp_uid=_runner_uid() + 1,
    )

    assert proc.returncode == 0, proc.stderr
    assert SKIP_LINE not in proc.stdout, proc.stdout
    assert chown_log.read_text().splitlines() == [
        f"-R hermes:hermes {home / 'installs'}",
        f"hermes:hermes {home / STAMP_NAME}",
    ]


def test_a_walk_that_cannot_chown_leaves_no_stamp(
    ownership_section: str, tmp_path: Path
) -> None:
    """A rootless walk (``id -u`` is not 0) cannot make the stamp hermes-owned: it must not
    record one, or the next start would skip a walk that never healed anything."""
    proc, chown_log, home = _boot(ownership_section, tmp_path, stamp=None, cli_uid=1000)

    assert proc.returncode == 0, proc.stderr
    assert chown_log.read_text().splitlines() == [
        f"-R hermes:hermes {home / 'installs'}"
    ]
    assert not (home / STAMP_NAME).exists()


def test_a_symlink_at_the_stamp_path_is_replaced_not_followed(
    ownership_section: str, tmp_path: Path
) -> None:
    """The stamp is written by a root walk, so a symlink planted at that path must be unlinked,
    not followed and truncated (the hook refuses symlinked chown targets for the same reason)."""
    precious = tmp_path / "precious"
    precious.write_text("keep\n", encoding="utf-8")

    proc, _chown_log, home = _boot(
        ownership_section,
        tmp_path,
        stamp=None,
        stamp_uid=_runner_uid() + 1,
        violating_tree="cron",
        stamp_symlink=precious,
    )

    assert proc.returncode == 0, proc.stderr
    assert precious.read_text() == "keep\n"
    assert (home / STAMP_NAME).is_file() and not (home / STAMP_NAME).is_symlink()
