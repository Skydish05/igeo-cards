from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text

from app.models import Base
from tests.conftest import TEST_DATABASE_URL, alembic_config

TABLES = {
    "users",
    "words",
    "photos",
    "user_cards",
    "feedback",
    "llm_calls",
    "daily_hunt_words",
    "reviews",
}
# The revision before pgvector, where words.source was still 'hf'.
BEFORE_PGVECTOR = "6fa27512c2d6"


def test_upgrade_head_creates_all_tables(db_engine: Engine):
    assert TABLES <= set(inspect(db_engine).get_table_names())


def test_upgrade_head_installs_pgvector(db_engine: Engine):
    with db_engine.connect() as conn:
        installed = conn.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))

    assert installed == 1


def test_pgvector_upgrade_keeps_existing_words_as_verified_seed_words(db_engine: Engine):
    # Words cached before the upgrade must survive it as normal vocabulary rows.
    config = alembic_config(TEST_DATABASE_URL)
    command.downgrade(config, BEFORE_PGVECTOR)
    try:
        with db_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO words (label_en, korean, romanization, topik_level, source) "
                    "VALUES ('cup', '컵', 'keop', 1, 'hf')"
                )
            )
        command.upgrade(config, "head")

        with db_engine.connect() as conn:
            row = conn.execute(
                text("SELECT source, status, embedding FROM words WHERE label_en = 'cup'")
            ).one()
        assert tuple(row) == ("seed", "verified", None)
    finally:
        # Committed outside the per-test rollback, so clean up by hand and leave
        # the schema at head for the tests that run after this one.
        command.upgrade(config, "head")
        with db_engine.begin() as conn:
            conn.execute(text("DELETE FROM words WHERE label_en = 'cup'"))


def test_models_match_migrations(db_engine: Engine):
    # Catches "changed a model, forgot to generate a migration". Autogenerate
    # doesn't compare CHECK constraints, so test_models covers those directly.
    with db_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diff = compare_metadata(context, Base.metadata)

    assert diff == []


def test_downgrade_to_base_then_upgrade_again(db_engine: Engine):
    config = alembic_config(TEST_DATABASE_URL)

    command.downgrade(config, "base")
    assert not TABLES & set(inspect(db_engine).get_table_names())

    # Ends at head, so tests that run after this one still have the schema.
    command.upgrade(config, "head")
    assert TABLES <= set(inspect(db_engine).get_table_names())
