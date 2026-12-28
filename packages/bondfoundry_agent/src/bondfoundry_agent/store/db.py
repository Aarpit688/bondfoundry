"""agent.db connection factory + transactional context."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_FILE = Path(__file__).parent / "schema.sql"


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    cx = sqlite3.connect(db_path, isolation_level=None)
    cx.row_factory = sqlite3.Row
    cx.execute("PRAGMA foreign_keys=ON;")
    cx.execute("PRAGMA journal_mode=WAL;")
    return cx


def apply_schema(cx: sqlite3.Connection) -> None:
    cx.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
    # ``CREATE TABLE IF NOT EXISTS`` leaves an older agent.db as it was, so
    # add columns introduced after the first release here.
    columns = {row["name"] for row in cx.execute("PRAGMA table_info(pending_approvals)")}
    if "result_json" not in columns:
        cx.execute("ALTER TABLE pending_approvals ADD COLUMN result_json TEXT")


@contextmanager
def tx(cx: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    cx.execute("BEGIN IMMEDIATE")
    try:
        yield cx
        cx.execute("COMMIT")
    except Exception:
        cx.execute("ROLLBACK")
        raise
