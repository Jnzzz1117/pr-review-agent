from alembic import context

from app.core.config import Settings
from app.db.models import Base
from app.db.session import mysql_engine

engine = mysql_engine(Settings())
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
