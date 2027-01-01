import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy import Engine, create_engine, make_url, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

# Set before any test imports app.main (which builds the app, and so the settings,
# at import time). Assigned, not setdefault, so tests never depend on your shell or .env.
os.environ["JWT_SECRET"] = "test-only-secret-at-least-32-characters-long"
os.environ["S3_BUCKET"] = "igeo-cards-test-photos"
os.environ["GEMINI_API_KEY"] = "test-only-not-a-real-key"
# Fake AWS credentials so boto3 can never pick up a real profile from your machine;
# S3 tests run against moto's in-memory S3.
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ.pop("AWS_PROFILE", None)

from app.db import get_db  # noqa: E402
from app.main import create_app  # noqa: E402

# A separate database from the dev one, so running tests never wipes your data.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://igeo:igeo@localhost:5432/igeo_test"
)
REPO_ROOT = Path(__file__).resolve().parent.parent


def alembic_config(database_url: str) -> Config:
    config = Config(REPO_ROOT / "alembic.ini")
    config.attributes["database_url"] = database_url
    config.attributes["configure_logger"] = False
    return config


def ensure_database_exists(url: str) -> None:
    target = make_url(url)
    # CREATE DATABASE can't run inside a transaction, hence AUTOCOMMIT, and it has
    # to be issued from another database, hence the "postgres" maintenance DB.
    admin = create_engine(target.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": target.database}
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{target.database}"'))
    except OperationalError as exc:
        # Fail, not skip: DB tests silently skipping would hide real breakage.
        pytest.fail(
            f"Postgres is not reachable at {target.render_as_string(hide_password=True)}.\n"
            "Start it with: docker compose -f infra/docker-compose.yml up -d db\n"
            f"{exc}",
            pytrace=False,
        )
    finally:
        admin.dispose()


@pytest.fixture
def s3() -> Iterator[Any]:
    """An in-memory S3 with the photo bucket."""
    region = "ap-northeast-2"
    with mock_aws():
        client = boto3.client("s3", region_name=region)
        client.create_bucket(
            Bucket=os.environ["S3_BUCKET"],
            CreateBucketConfiguration={"LocationConstraint": region},
        )
        yield client


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    """A real Postgres with the schema built by our Alembic migrations.

    Built with `alembic upgrade head`, not metadata.create_all(), so the tests run
    against exactly what production gets. The schema is dropped first so an edited
    migration can't leave a stale schema behind at the same revision number.
    """
    ensure_database_exists(TEST_DATABASE_URL)
    engine = create_engine(TEST_DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    command.upgrade(alembic_config(TEST_DATABASE_URL), "head")
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """A session whose work is rolled back after each test.

    The outer transaction is never committed; create_savepoint turns the session's
    own commits into SAVEPOINTs inside it. Each test starts from an empty schema
    without the cost of truncating tables.
    """
    with db_engine.connect() as conn:
        outer = conn.begin()
        session = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


@pytest.fixture
def client(db_session: Session) -> TestClient:
    """The real app, with routes using the test's rolled-back session.

    Sharing db_session also lets a test inspect rows a request just wrote.
    """
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)
