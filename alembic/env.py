from alembic import context
from infrastructure.config import get_settings
from infrastructure.persistence.postgres_prompts import database_engine

if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = database_engine(get_settings().database_url.get_secret_value())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
