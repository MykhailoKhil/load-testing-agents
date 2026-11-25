from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db.models import Base

# shortcut: sync SQLAlchemy and create_all instead of async + Alembic; add both when schema changes or load needs it.
engine = create_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)


def get_session():
    with SessionLocal() as session:
        yield session


__all__ = ["Session", "SessionLocal", "engine", "get_session", "init_db"]
