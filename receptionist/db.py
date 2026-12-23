"""Database connection helpers using psycopg v3."""
import os

import psycopg

DEFAULT_DB_URL = "postgresql://receptionist@127.0.0.1:5432/receptionist"


def get_connection(db_url: str | None = None) -> psycopg.Connection:
    # Opens a new psycopg v3 connection using DATABASE_URL or fallback to local docker postgres.
    url = db_url or os.environ.get("DATABASE_URL") or DEFAULT_DB_URL
    return psycopg.connect(url)
