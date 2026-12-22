"""Shared SQLite failure handling: only a damaged file may ever be deleted."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from centralbank_data.errors import CentralBankError, ErrorCode

_DAMAGED_PRIMARY_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})

_WAL_ATTEMPTS = 100
_WAL_RETRY_SECONDS = 0.05


def is_locked(exc: sqlite3.Error) -> bool:
    """Whether another connection holds the lock (as opposed to a real fault)."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


def configure_connection(conn: sqlite3.Connection) -> None:
    """Apply the shared WAL settings, closing the connection if they cannot be applied.

    SQLite does not wait for a lock while switching a new file to WAL, so processes opening it
    together must retry here.
    """
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        for attempt in range(1, _WAL_ATTEMPTS + 1):
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if not is_locked(exc) or attempt == _WAL_ATTEMPTS:
                    raise
                time.sleep(_WAL_RETRY_SECONDS)
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.DatabaseError:
        conn.close()
        raise


def begin_schema_build(conn: sqlite3.Connection, version: int) -> bool:
    """Take the write lock for a schema build; False when another process just finished it."""
    conn.execute("BEGIN IMMEDIATE")
    if int(conn.execute("PRAGMA user_version").fetchone()[0]) == version:
        conn.execute("COMMIT")
        return False
    return True


def discard_if_damaged(db_path: Path, exc: sqlite3.DatabaseError) -> None:
    """Delete a corrupt database so it can be rebuilt; re-raise anything else.

    A lock, a full disk, or a permission problem is also a DatabaseError, and deleting the file
    then would destroy healthy data that another process may be using.
    """
    code = getattr(exc, "sqlite_errorcode", None)
    if code is None or (code & 0xFF) not in _DAMAGED_PRIMARY_CODES:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Cannot open {db_path.name}: {exc}",
            retryable=True,
        ) from exc
    # Processes that saw the damage together take turns, so a slower one finds the rebuilt file
    # instead of deleting it. SQLite's own lock is portable and is released if a process dies.
    gate = sqlite3.connect(db_path.with_name(f"{db_path.name}.recovery"), timeout=60.0)
    try:
        gate.execute("BEGIN EXCLUSIVE")
        if _is_still_damaged(db_path):
            for suffix in ("", "-wal", "-shm"):
                Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    finally:
        gate.close()


def _is_still_damaged(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
        return bool(conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok")
    except sqlite3.DatabaseError as exc:
        return (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in _DAMAGED_PRIMARY_CODES
    finally:
        conn.close()
