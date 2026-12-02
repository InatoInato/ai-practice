import os

import psycopg
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

DEFAULT_DATABASE_URL = "host=127.0.0.1 port=55432 dbname=products user=products"


def create_db_engine(database_url: str) -> Engine:
    if database_url.startswith("postgresql+psycopg://"):
        database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    return create_engine(
        "postgresql+psycopg://",
        creator=lambda: psycopg.connect(database_url, connect_timeout=5),
        hide_parameters=True,
        pool_pre_ping=True,
    )


engine = create_db_engine(os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL))


def database_error_message(exc: DBAPIError) -> str:
    diagnostics = getattr(exc.orig, "diag", None)
    return getattr(diagnostics, "message_primary", None) or type(exc.orig).__name__
