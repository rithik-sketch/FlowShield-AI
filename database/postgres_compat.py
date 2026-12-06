"""PostgreSQL compatibility utilities and DDL translation helpers."""

from __future__ import annotations

from dataclasses import dataclass

from database.migrations import CORE_SCHEMA_SQL


@dataclass(frozen=True)
class DatabaseBackendInfo:
    """Describes active database dialect and connection compatibility."""

    dialect: str  # sqlite | postgresql
    dsn_masked: str
    pooling_supported: bool
    notes: str


def to_postgres_ddl(sqlite_ddl: str = CORE_SCHEMA_SQL) -> str:
    """Translate FlowShield SQLite DDL into PostgreSQL-compatible DDL."""
    pg = sqlite_ddl
    pg = pg.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    pg = pg.replace("INTEGER NOT NULL DEFAULT 0", "INTEGER NOT NULL DEFAULT 0")
    pg = pg.replace("REAL", "DOUBLE PRECISION")
    return pg


def inspect_database_backend(db_path: str, database_url: str = "") -> DatabaseBackendInfo:
    """Return active backend info without exposing credentials in database_url."""
    if database_url and database_url.startswith(("postgres://", "postgresql://")):
        # Mask credentials if present
        scheme, _, rest = database_url.partition("://")
        host_part = rest.split("@")[-1] if "@" in rest else rest
        return DatabaseBackendInfo(
            dialect="postgresql",
            dsn_masked=f"{scheme}://***@{host_part}",
            pooling_supported=True,
            notes="PostgreSQL DSN configured; SQLite remains active fallback when psycopg is absent.",
        )
    return DatabaseBackendInfo(
        dialect="sqlite",
        dsn_masked=db_path,
        pooling_supported=False,
        notes="SQLite WAL-ready local persistence with PostgreSQL-compatible schema design.",
    )
