"""Logs — PRD 3.4.15. Read-only; tidak ada aksi hapus (retensi otomatis)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.user import User
from app.repositories import activity_log_repo
from app.schemas.activity_log import LogCategory, LogPage, LogRow, category_of

_WIB = ZoneInfo("Asia/Jakarta")


def normalize_log_datetime(value: datetime | None) -> datetime | None:
    """Tanggal polos dari klien berarti tanggal lokal WIB.

    Frontend mengirim `${since}T00:00:00` tanpa offset; asyncpg
    memperlakukan datetime naive sebagai UTC sehingga batas hari
    bergeser 7 jam. Datetime naive diberi zona Asia/Jakarta,
    datetime aware dibiarkan apa adanya. Campuran aware/naive
    menjadi sama-sama aware sehingga perbandingan rentang tidak
    melempar TypeError (500)."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=_WIB)


def _row(log, username, olt_name, onu_serial) -> LogRow:
    return LogRow(
        id=log.id, created_at=log.created_at, username=username, action=log.action,
        category=category_of(log.action), olt_id=log.olt_id, olt_name=olt_name,
        onu_id=log.onu_id, onu_serial=onu_serial, entity_type=log.entity_type,
        entity_id=log.entity_id, success=log.success,
        raw_command=log.raw_command, raw_output=log.raw_output,
    )


async def search_logs(db: AsyncSession, user: User, *, q: str | None, olt_id: int | None,
                      user_id: int | None, category: LogCategory | None,
                      since: datetime | None, until: datetime | None,
                      page: int, size: int, success: bool | None = None,
                      need_total: bool = True) -> LogPage:
    since = normalize_log_datetime(since)
    until = normalize_log_datetime(until)
    # Rentang terbalik sebelumnya menjawab daftar kosong diam-diam:
    # operator mengira tidak ada log, padahal filternya yang salah.
    if since is not None and until is not None and since > until:
        raise ValidationAppError("Rentang tanggal tidak valid: since sesudah until")
    rows, total = await activity_log_repo.search(
        db, scope_olt_ids(user), q=q, olt_id=olt_id, user_id=user_id,
        category=category, since=since, until=until, page=page, size=size,
        success=success,
        viewer_id=user.id,
        count_total=need_total,
    )
    return LogPage(items=[_row(*r) for r in rows], total=total, page=page, size=size)
