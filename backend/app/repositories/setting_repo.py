"""Akses baris `settings` yang aman balapan.

Satu definisi kunci advisory per kunci settings + upsert atomik
untuk jalur baca-ubah-tulis pengaturan (pola D7 pengaturan
lanjutan OLT, kini dipakai bersama TR-069 dan VPN): tanpa kunci,
dua penulis bersamaan membaca dict yang sama lalu menulis
bergantian dan tulisan kedua menimpa perubahan pertama
(lost-update), dan balapan buat-baris-pertama meledak unik 409/500.
Kunci advisory transaksi menyerialkan penulis kunci yang sama;
upsert on_conflict membuat pembuatan baris pertama atomik juga
bagi pemanggil yang tidak mengambil kunci."""

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.setting import Setting


async def lock_setting(db: AsyncSession, key: str) -> None:
    """Kunci advisory transaksi per kunci settings (Postgres saja).

    Sesi non-Postgres (fake tes unit) melewatinya: tidak ada
    transaksi bersamaan di sana. Kunci lepas saat transaksi
    pemanggil commit/rollback."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"nexfiber:setting:{key}"})


async def upsert_setting(db: AsyncSession, key: str, value: dict, *,
                         description: str | None = None,
                         updated_by: int | None = None) -> None:
    """Tulis nilai settings sebagai upsert atomik (tanpa commit).

    Sesi non-Postgres (fake tes) jatuh ke get+assign lama karena
    on_conflict adalah sintaks dialek Postgres."""
    bind = getattr(db, "bind", None)
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        stmt = insert(Setting).values(
            key=key, value=value, description=description,
            updated_by=updated_by)
        # updated_at eksplisit: onupdate ORM tidak berlaku untuk
        # klausa DO UPDATE, jadi tanpa ini cap terakhir diubah
        # membeku pada waktu baris pertama dibuat (putaran 362,
        # pola heartbeat/retensi graph yang sudah benar).
        await db.execute(stmt.on_conflict_do_update(
            index_elements=[Setting.key],
            set_={"value": value, "updated_by": updated_by,
                  "updated_at": func.now()}))
        return
    row = await db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value, description=description,
                       updated_by=updated_by))
    else:
        row.value = value
        row.updated_by = updated_by
