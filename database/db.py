"""
Database engine setup and migration helpers.

- SQLite is used locally (no DATABASE_URL set).
- PostgreSQL (Supabase) is used in production (DATABASE_URL env var).

Migrations are handled manually here for SQLite compatibility.
For Postgres in production, tables are created fresh with the correct schema.
"""

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker, Session

from config import DATABASE_URL
from database.models import Base

_is_sqlite = DATABASE_URL.startswith("sqlite")


def _with_psycopg2_driver(url: str) -> str:
    """Pin the Postgres driver to psycopg2 (what requirements.txt installs).
    SQLAlchemy 2.1+ maps a bare postgresql:// URL to psycopg v3 instead."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url


engine = create_engine(
    _with_psycopg2_driver(DATABASE_URL),
    connect_args={"check_same_thread": False} if _is_sqlite else {},
    pool_pre_ping=True,  # verify connections before checkout (important for Postgres)
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    if _is_sqlite:
        _migrate_sqlite()
    _init_storage_buckets()


def _init_storage_buckets() -> None:
    """Create Supabase Storage buckets on first run if service key is configured."""
    import config
    if not config.SUPABASE_SERVICE_KEY or not config.SUPABASE_URL:
        return
    try:
        import requests
        headers = {
            "apikey": config.SUPABASE_SERVICE_KEY,
            "Authorization": "Bearer " + config.SUPABASE_SERVICE_KEY,
            "Content-Type": "application/json",
        }
        for bucket in ("resumes", "cover-letters"):
            r = requests.post(
                config.SUPABASE_URL + "/storage/v1/bucket",
                headers=headers,
                json={"id": bucket, "name": bucket, "public": False},
                timeout=5,
            )
            if r.status_code in (200, 201):
                import logging
                logging.getLogger(__name__).info("Created Storage bucket: %s", bucket)
            elif r.status_code == 409:
                pass  # already exists
    except Exception:
        pass  # storage setup is non-fatal


def get_session() -> Session:
    return SessionLocal()


def _migrate_sqlite() -> None:
    """
    Safely add new columns to existing SQLite tables without dropping data.
    Only runs when using SQLite (dev mode). Postgres tables are always fresh.
    """
    insp = inspect(engine)
    with engine.connect() as conn:
        _add_missing_columns(conn, insp, "jobs", {
            "ats_score":         "FLOAT DEFAULT 0.0",
            "sponsorship_score": "INTEGER DEFAULT 0",
            "easy_apply":        "BOOLEAN DEFAULT NULL",
            "user_id":           "TEXT NOT NULL DEFAULT ''",
        })
        _add_missing_columns(conn, insp, "applications", {
            "user_id": "TEXT NOT NULL DEFAULT ''",
        })
        _add_missing_columns(conn, insp, "application_logs", {
            "user_id": "TEXT NOT NULL DEFAULT ''",
        })
        conn.commit()


def _add_missing_columns(conn, insp, table: str, columns: dict[str, str]) -> None:
    """Add each column from `columns` to `table` if it doesn't already exist."""
    if table not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns(table)}
    for col_name, col_def in columns.items():
        if col_name not in existing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}"))
