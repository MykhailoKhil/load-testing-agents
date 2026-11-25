from alembic import context
from sqlalchemy import create_engine

from app.config import settings
from app.db.models import Base

target_metadata = Base.metadata


def run_migrations_online() -> None:
    # An engine passed through the Alembic config (tests, startup) wins over the settings URL.
    engine = context.config.attributes.get("engine") or create_engine(settings.DATABASE_URL)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          render_as_batch=connection.dialect.name == "sqlite")
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
