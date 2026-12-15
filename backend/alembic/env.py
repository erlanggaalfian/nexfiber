import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.db import Base
from app import models  # noqa: F401  registers all model classes on Base.metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# URL diteruskan ke opsi config Alembic yang di belakangnya
# configparser berinterpolasi (putaran 645): password database
# berkarakter khusus tersimpan percent-encoded di URL config.ini
# install.sh (mis. sandi%40kuat%21), dan % tunggal meledak
# ValueError "invalid interpolation syntax" yang pesannya memuat
# URL utuh termasuk password itu, sehingga alembic upgrade head
# install/update selalu gagal. Escape % menjadi %% adalah bentuk
# literal configparser; get_main_option di mode offline
# mengembalikannya ke URL asli satu %.
config.set_main_option(
    "sqlalchemy.url", settings.database_url.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = create_async_engine(settings.database_url)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
