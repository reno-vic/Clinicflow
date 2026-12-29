import os
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from clinicflow.api import create_app, utc_now

NOW = datetime(2027, 1, 4, 6, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def test_database():
    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.fail("Set TEST_DATABASE_URL to a disposable PostgreSQL database.")

    schema_name = f"clinicflow_test_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield make_conninfo(database_url, options=f"-c search_path={schema_name}")
        finally:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture(scope="session")
def running_client(test_database):
    app = create_app(test_database)
    app.dependency_overrides[utc_now] = lambda: NOW
    with TestClient(app) as client:
        yield client


@pytest.fixture
def client(running_client, test_database):
    with psycopg.connect(test_database) as connection:
        connection.execute("TRUNCATE appointments")
    running_client.app.dependency_overrides[utc_now] = lambda: NOW
    return running_client
