from alembic import context

from lncrawl.context import ctx
from lncrawl.dao import SQLModel

if context.is_offline_mode():
    raise Exception("Offline mode is not supported")


def _migrate(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=SQLModel.metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


# another library's database (taken in from another computer) comes with its own connection
given = context.config.attributes.get("connection")
if given is not None:
    _migrate(given)
else:
    with ctx.db.engine.connect() as connection:
        _migrate(connection)
