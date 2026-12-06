"""Atomic SQLite backup, verification, and restore utilities."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def create_sqlite_backup(source_db_path: str, backup_dir: str, *, label: str = "manual") -> dict[str, Any]:
    """Create a consistent hot backup using sqlite3.Connection.backup()."""
    if source_db_path == ":memory:":
        raise ValueError("Cannot create file backup of an in-memory SQLite database.")
    src_path = Path(source_db_path)
    if not src_path.exists():
        raise FileNotFoundError(f"Source database does not exist: {source_db_path}")

    b_dir = Path(backup_dir)
    b_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_label = "".join(c for c in label if c.isalnum() or c in ("-", "_"))[:24] or "manual"
    dest_path = b_dir / f"flowshield_{safe_label}_{ts}.db"

    src_conn = sqlite3.connect(str(src_path), timeout=15.0)
    dst_conn = sqlite3.connect(str(dest_path), timeout=15.0)
    try:
        src_conn.backup(dst_conn)
        integrity = dst_conn.execute("PRAGMA integrity_check;").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Backup integrity check failed: {integrity}")
    finally:
        dst_conn.close()
        src_conn.close()

    return {
        "backup_file": dest_path.name,
        "backup_path": str(dest_path),
        "size_bytes": dest_path.stat().st_size,
        "integrity": "ok",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def list_sqlite_backups(backup_dir: str) -> list[dict[str, Any]]:
    """List available SQLite backup files sorted newest first."""
    b_dir = Path(backup_dir)
    if not b_dir.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(b_dir.glob("*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
        stat = p.stat()
        items.append(
            {
                "backup_file": p.name,
                "backup_path": str(p),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items


def restore_sqlite_backup(backup_path: str, target_db_path: str) -> dict[str, Any]:
    """Validate backup integrity and atomically restore it to the target database path."""
    if target_db_path == ":memory:":
        raise ValueError("Cannot restore onto an in-memory SQLite database.")
    b_path = Path(backup_path)
    if not b_path.exists():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")

    # Verify backup file before overwriting live database
    check_conn = sqlite3.connect(str(b_path), timeout=10.0)
    try:
        integrity = check_conn.execute("PRAGMA integrity_check;").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"Refusing to restore corrupt backup ({integrity})")
    finally:
        check_conn.close()

    target = Path(target_db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.with_suffix(".restoring.db")
    shutil.copy2(b_path, tmp_target)
    shutil.move(str(tmp_target), str(target))

    return {
        "restored_from": b_path.name,
        "target_db_path": str(target),
        "integrity": "ok",
        "restored_at": datetime.now(timezone.utc).isoformat(),
    }
