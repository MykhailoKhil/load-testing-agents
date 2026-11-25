from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app.db.models import Base
from app.db.session import migrate


def test_migrations_build_exactly_the_schema_of_the_models(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path}/m.db")
    migrate(eng)
    with eng.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], f"models changed without a migration: {diff}"  # run: alembic revision --autogenerate


def test_a_database_made_by_create_all_is_adopted_not_recreated(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path}/old.db")
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(text("insert into audit_log (run_id, actor, action, at) values ('r','a','x','2026-01-01')"))
    migrate(eng)  # must not fail with "table already exists"
    assert "alembic_version" in inspect(eng).get_table_names()
    with eng.connect() as conn:
        assert conn.execute(text("select count(*) from audit_log")).scalar() == 1  # data kept
    migrate(eng)  # idempotent
