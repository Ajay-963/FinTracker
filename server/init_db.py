"""Apply the ordered SQL migrations to DATABASE_URL once each."""

import os
from pathlib import Path

import psycopg2
from dotenv import load_dotenv


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
MIGRATIONS = (
    ("001", "001_initial_schema.sql"),
    ("002", "002_seed_categories.sql"),
    ("003", "003_chat_rate_limits.sql"),
)


def database_connection():
    load_dotenv()
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required to run database migrations.")

    # Neon requires TLS. Local development can opt out explicitly with DB_SSLMODE.
    sslmode = os.getenv("DB_SSLMODE", "require")
    try:
        return psycopg2.connect(db_url, sslmode=sslmode)
    except Exception as exc:
        raise RuntimeError("Could not connect to the configured database.") from exc


def setup_db():
    """Apply unapplied migrations without replacing or deleting existing data."""
    conn = database_connection()
    applied_now = []
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version VARCHAR(32) PRIMARY KEY,
                    filename VARCHAR(255) NOT NULL,
                    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
        conn.commit()

        for version, filename in MIGRATIONS:
            migration_path = MIGRATIONS_DIR / filename
            if not migration_path.is_file():
                raise RuntimeError(f"Migration file is missing: {filename}")

            try:
                with conn.cursor() as cur:
                    # Serialize competing deploy instances running migrations.
                    cur.execute("SELECT pg_advisory_xact_lock(478231907)")
                    cur.execute(
                        "SELECT filename FROM schema_migrations WHERE version = %s",
                        (version,),
                    )
                    recorded = cur.fetchone()
                    if recorded:
                        if recorded[0] != filename:
                            raise RuntimeError(
                                f"Migration version {version} is recorded with a different filename."
                            )
                        conn.commit()
                        continue

                    cur.execute(migration_path.read_text(encoding="utf-8"))
                    cur.execute(
                        "INSERT INTO schema_migrations (version, filename) VALUES (%s, %s)",
                        (version, filename),
                    )
                conn.commit()
                applied_now.append(version)
            except Exception as exc:
                conn.rollback()
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError(
                    f"Migration {version} failed; its transaction was rolled back."
                ) from exc
        return applied_now
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        versions = setup_db()
        if versions:
            print("Applied migration versions: " + ", ".join(versions))
        else:
            print("Database schema is already up to date.")
    except Exception as exc:
        # Avoid printing connection exception details, which can contain deployment data.
        print(f"Database migration stopped safely: {exc}")
        raise SystemExit(1) from None
