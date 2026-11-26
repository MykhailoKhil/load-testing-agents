import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db.models import Base

# shortcut: sync SQLAlchemy and create_all instead of async + Alembic; add both when schema changes or load needs it.
engine = create_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def alembic_config(eng=None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.attributes["engine"] = eng or engine
    return cfg


def migrate(eng=None) -> None:
    """Bring the schema to the latest migration. A database made by the old create_all (tables, no
    alembic_version) is adopted by stamping it, not re-created."""
    eng = eng or engine
    cfg = alembic_config(eng)
    tables = set(inspect(eng).get_table_names())
    if "test_runs" in tables and "alembic_version" not in tables:
        command.stamp(cfg, "head")
    command.upgrade(cfg, "head")


def wait_for_db(seconds: int | None = None, sleep=time.sleep, clock=time.monotonic) -> None:
    """Postgres may not be up yet (Kubernetes starts pods in any order): retry instead of crashing into a restart loop."""
    deadline = clock() + (settings.DB_WAIT_SECONDS if seconds is None else seconds)
    while True:
        try:
            with engine.connect():
                return
        except Exception:
            if clock() > deadline:
                raise
            sleep(2)


def init_db() -> None:
    if engine.dialect.name != "sqlite":
        wait_for_db()
    if engine.dialect.name == "sqlite":  # dev and tests: throwaway databases, no migration history needed
        Base.metadata.create_all(engine)
    else:
        migrate()


def get_session():
    with SessionLocal() as session:
        yield session


__all__ = ["Session", "SessionLocal", "engine", "get_session", "init_db"]
