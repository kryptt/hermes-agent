"""The Docker ownership-walk stamp, and its invalidation by a root-run CLI.

``docker/stage2-hook.sh`` heals non-hermes owners under six trees of ``$HERMES_HOME``
(``profiles cron installs cache/uv platforms/pairing pairing``) on every container start. That
walk is a full ``find`` of every entry in those trees — hundreds of thousands of entries on a
populated volume, minutes of startup on a network-backed home — so a clean walk records itself in
``$HERMES_HOME/.ownership-healed`` (owned by the hermes UID) and a hermes-owned stamp skips the
walk on the next start. The stamp asserts "a clean walk of these trees completed on this volume";
its owner is the validation, and a stamp owned by any other uid is ignored (the walk re-runs).

The only thing that plants non-hermes owners under those trees is a hermes command run as root:
`HERMES_DOCKER_EXEC_AS_ROOT=1 docker exec … hermes …`, a direct ``/opt/hermes/.venv/bin/hermes``
call, or ``sudo hermes …`` on a host that shares such a home. A root-run CLI therefore drops the
stamp before it dispatches (``hermes_cli.main``), so the next container start walks and re-stamps.
Non-root runs leave the stamp alone.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Written by docker/stage2-hook.sh after a clean ownership walk of the hermes-owned trees.
OWNERSHIP_STAMP_FILENAME = ".ownership-healed"


def _effective_uid() -> int | None:
    """This process's effective uid, or None where the platform has none (Windows)."""
    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else geteuid()


def ownership_stamp_path(hermes_home: str | Path) -> Path:
    """The ownership-walk stamp under *hermes_home*.

    *hermes_home* is the hermes ROOT (``/opt/data``, ``~/.hermes``), never a profile directory:
    the hook writes the stamp at the root and its walk covers the ``profiles`` tree below it.
    """
    return Path(hermes_home) / OWNERSHIP_STAMP_FILENAME


def invalidate_ownership_stamp(hermes_home: str | Path | None = None) -> bool:
    """Drop the ownership-walk stamp when this process runs as root (uid 0).

    Returns True only when a stamp was actually removed. Never raises: a missing stamp, an
    unreadable home or any other OSError is a no-op — a CLI run must not fail over the stamp.
    *hermes_home* defaults to this process's hermes root (a ``HERMES_HOME`` naming a profile
    directory resolves to its root, where the hook keeps the stamp).
    """
    if _effective_uid() != 0:
        return False
    if hermes_home is None:
        from hermes_constants import get_default_hermes_root

        hermes_home = get_default_hermes_root()
    stamp = ownership_stamp_path(hermes_home)
    try:
        stamp.unlink()
    except OSError:  # absent, a directory, or an unwritable home
        return False
    print(
        f"[ownership] Removed {stamp}: this hermes command ran as root, which can leave root-owned "
        "files under $HERMES_HOME. The next container start re-checks ownership of every entry.",
        file=sys.stderr,
    )
    return True
