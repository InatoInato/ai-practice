import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo

from ai_practice.db import connection as db_connection


@pytest.fixture
def postgres_engine():
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Run 'make test' or 'make test-integration' to enable PostgreSQL tests")

    schema = f"test_products_{uuid4().hex}"
    schema_name = sql.Identifier(schema)
    isolated_url = make_conninfo(database_url, options=f"-c search_path={schema}")
    engine = db_connection.create_db_engine(isolated_url)
    with psycopg.connect(database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema_name))
        try:
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema_name))


@pytest.fixture
def migration_config(postgres_engine):
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with postgres_engine.connect() as connection:
        config.attributes["connection"] = connection
        yield config


@pytest.fixture
def postgres(postgres_engine, migration_config, monkeypatch):
    command.upgrade(migration_config, "head")
    monkeypatch.setattr(db_connection, "engine", postgres_engine)
    with postgres_engine.connect() as connection:
        yield connection
