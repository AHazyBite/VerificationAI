"""Migrations run as the owner role (OWNER_DATABASE_URL), never the app role."""
from alembic import context
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.db import Base
import app.models  # noqa: F401  (registers tables)

target_metadata = Base.metadata


def run_migrations_online() -> None:
    engine = create_engine(get_settings().resolved_owner_database_url(), hide_parameters=True)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
