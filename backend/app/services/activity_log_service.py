"""Logs — PRD 3.4.15. Read-only; tidak ada aksi hapus (retensi otomatis)."""
from datetime import datetime
from typing import get_args
from zoneinfo import ZoneInfo

from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationAppError, short_repr
from app.core.like import clean_search_term
from app.core.pagination import require_page_size
from app.core.payload_int import payload_id
from app.core.rbac import scope_olt_ids, scoped
from app.drivers.errors import redact_secrets
from app.models.activity_log import ActivityLog
from app.models.olt import Olt
from app.models.user import User
from app.repositories import activity_log_repo
from app.schemas.activity_log import LogCategory, LogPage, LogRow, category_of

_WIB = ZoneInfo("Asia/Jakarta")


def normalize_log_datetime(value: datetime | None) -> datetime | None:
    """Tanggal polos dari klien berarti tanggal lokal WIB.

    Frontend mengirim `${since}T00:00:00` tanpa offset; asyncpg
    memperlakukan datetime naive sebagai UTC sehingga batas hari
    bergeser 7 jam. Datetime naive diberi zone Asia/Jakarta,
    datetime aware dibiarkan apa adanya. Campuran aware/naive
    menjadi sama-sama aware sehingga perbandingan rentang tidak
    melempar TypeError (500)."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=_WIB)


_TRUNCATED_MARKER = "\n…[truncated: full text available in log detail]"


def _bounded_raw(head: str | None, limit: int) -> tuple[str | None, bool]:
    """Kepala raw dari repo -> teks respons yang terbatas dan tersensor.

    Redaksi dijalankan lagi di jalur baca (pertahanan berlapis):
    baris lama yang tersimpan sebelum redaksi titik-simpan, atau jalur
    tulis mana pun yang lolos, tidak boleh mengembalikan kredensial ke
    respons. Redaksi mendahului pemotongan: nilai rahasia yang
    terpotong di batas kepala tetap tertangkap regex sebagai token
    parsial. Pemotongan tidak diam-diam: penanda ditambahkan ke teks
    dan flag raw_truncated diisi pemanggil."""
    if head is None:
        return None, False
    truncated = len(head) > limit
    text = redact_secrets(head)
    if truncated:
        text = text[:limit] + _TRUNCATED_MARKER
    return text, truncated


def _row(log, username, olt_name, onu_serial, cmd_head=None, out_head=None,
         has_raw=False, *, raw_limit: int = activity_log_repo.RAW_LIST_LIMIT,
         include_raw: bool = True) -> LogRow:
    if include_raw:
        raw_command, cmd_truncated = _bounded_raw(cmd_head, raw_limit)
        raw_output, out_truncated = _bounded_raw(out_head, raw_limit)
        truncated = cmd_truncated or out_truncated
    else:
        raw_command = raw_output = None
        truncated = False
    return LogRow(
        id=log.id, created_at=log.created_at, username=username, action=log.action,
        # Kategori dari kolom generated DB (satu sumber dengan filter
        # Logs); category_of hanya cadangan untuk baris yang belum
        # ter-flush (objek tes), nilainya cermin persis kolom itu.
        category=getattr(log, "category", None) or category_of(log.action),
        olt_id=log.olt_id, olt_name=olt_name,
        onu_id=log.onu_id, onu_serial=onu_serial, entity_type=log.entity_type,
        entity_id=log.entity_id, success=log.success,
        raw_command=raw_command, raw_output=raw_output,
        has_raw=bool(has_raw) or bool(cmd_head) or bool(out_head),
        raw_truncated=truncated,
    )


async def _validate_log_filters(db: AsyncSession, user: User, *,
                                olt_id: int | None,
                                user_id: int | None) -> None:
    """Filter olt_id/user_id eksplisit wajib nyata (404).

    Filter OLT eksplisit yang tidak ada/di luar scope menjawab
    404, bukan halaman kosong seolah OLT itu tidak punya log
    (pola A1 daftar VLAN/speed profile). Dashboard memanggil
    tanpa olt_id dan tidak terpengaruh.

    Filter pengguna eksplisit yang tidak pernah ada menjawab
    404 yang sama (putaran 163): sebelumnya id hantu
    diteruskan ke kesetaraan kolom dan menjawab daftar
    kosong seolah pengguna itu tidak punya log, satu-satunya
    filter id eksplisit tanpa cek keberadaan. Keberadaan
    dinilai atas baris apa adanya, termasuk ter-soft-delete:
    log historis pengguna yang sudah dihapus tetap nyata
    dan sah difilter (pola filter job atas OLT terhapus),
    dan log dalam scope OLT pemanggil bisa memuat aksi
    aktor mana pun sehingga visibilitas manajer bukan
    penentunya.
    Putaran 241: keberadaan dinilai di dalam semesta log
    pemanggil, bukan global. Bentuk global membocorkan
    oracle: pengguna nyata tenant lain (seluruh lognya di
    luar scope) menjawab 200 kosong sedangkan id hantu
    404, jadi pemanggil bisa memetakan id pengguna mana
    yang pernah ada di tenant yang daftar penggunanya
    tidak pernah ia lihat. Yang sah difilter: dirinya
    sendiri, aktor yang punya log pada OLT dalam scope
    (aktor ter-soft-delete tetap lolos lewat lognya),
    dan untuk Superadmin (scope tak terbatas) pengguna
    mana pun yang pernah ada. Di luar itu 404 yang sama
    persis dengan id hantu (pola luar-cakupan = 404).

    Kedua probe dinilai dalam satu statement UNION ALL
    berlabel (putaran 318 E, pola _validate_job_filters
    putaran 117): bentuk lama membayar dua round trip
    berurutan (probe OLT require_olt_filter lalu probe
    pengguna) pada tiap muat Logs berfilter ganda. Urutan
    galat tidak berubah: bentuk id sudah dinilai pemanggil
    (olt lalu user) sebelum probe apa pun, lalu keberadaan
    OLT (404), lalu keberadaan pengguna (404) — persis
    rangkaian lama. Cabang pengguna dirinya sendiri tidak
    butuh probe dan tidak menambah cabang."""
    scope = scope_olt_ids(user)
    branches = []
    if olt_id is not None:
        branches.append(scoped(
            select(literal("OLT").label("label"), Olt.id.label("id"))
            .where(Olt.id == olt_id), Olt.id, scope))
    user_probe = False
    if user_id is not None and user_id != user.id:
        user_probe = True
        if scope is None:
            branches.append(
                select(literal("USER").label("label"), User.id.label("id"))
                .where(User.id == user_id))
        else:
            branches.append(
                select(literal("USER").label("label"),
                       ActivityLog.user_id.label("id"))
                .where(ActivityLog.user_id == user_id,
                       ActivityLog.olt_id.in_(scope))
                .limit(1))
    found: set[str] = set()
    if branches:
        for label, _found_id in await db.execute(union_all(*branches)):
            found.add(str(label))
    if olt_id is not None and "OLT" not in found:
        raise NotFoundError("OLT not found")
    if user_probe and "USER" not in found:
        raise NotFoundError(f"User {user_id} not found")


async def search_logs(db: AsyncSession, user: User, *, q: str | None, olt_id: int | None,
                      user_id: int | None, category: LogCategory | None,
                      since: datetime | None, until: datetime | None,
                      page: int, size: int, success: bool | None = None,
                      need_total: bool = True,
                      include_raw: bool = True) -> LogPage:
    # Cermin router GET /api/logs (page 1..10000, size 1..200):
    # dashboard memanggil service ini langsung, jadi gerbangnya di
    # sini, bukan hanya di Query router.
    page, size = require_page_size(page, size, size_max=200)
    # Gerbang filter cermin router GET /api/logs sebelum query apa
    # pun: kategori di luar Literal sebelumnya menjadi kesetaraan
    # kolom generated yang tidak pernah cocok (daftar kosong
    # diam-diam, salah ketik terbaca "tidak ada log") dan string
    # kosong lolos sebagai tanpa saringan lewat `if category:` di
    # repository. success bukan-bool (mis. "false" dari pemanggil
    # non-router) sebelumnya dinilai truthy oleh is_() sehingga
    # menyaring log sukses saja, kebalikan maksud pemanggil.
    # since/until bukan-datetime meledak AttributeError di
    # normalize_log_datetime. Id filter dinilai payload_id:
    # user_id=0 sebelumnya dilewati `if user_id:` repository
    # sehingga menjawab semua log ter-scope, dan bool True
    # menyamar sebagai id 1 pada perbandingan kolom.
    if category is not None and category not in get_args(LogCategory):
        raise ValidationAppError(f"Unknown log category: {short_repr(category)}")
    if success is not None and not isinstance(success, bool):
        raise ValidationAppError("Filter success must be true or false")
    for label, value in (("since", since), ("until", until)):
        if value is not None and not isinstance(value, datetime):
            raise ValidationAppError(f"Filter {label} must be a date-time")
    if olt_id is not None:
        olt_id = payload_id(olt_id, "olt_id")
    if user_id is not None:
        user_id = payload_id(user_id, "user_id")
    q = clean_search_term(q)
    since = normalize_log_datetime(since)
    until = normalize_log_datetime(until)
    # Rentang terbalik sebelumnya menjawab daftar kosong diam-diam:
    # operator mengira tidak ada log, padahal filternya yang salah.
    if since is not None and until is not None and since > until:
        raise ValidationAppError("Invalid date range: since is after until")
    await _validate_log_filters(db, user, olt_id=olt_id, user_id=user_id)
    rows, total = await activity_log_repo.search(
        db, scope_olt_ids(user), q=q, olt_id=olt_id, user_id=user_id,
        category=category, since=since, until=until, page=page, size=size,
        success=success,
        viewer_id=user.id,
        count_total=need_total,
        include_raw=include_raw,
    )
    return LogPage(items=[_row(*r, include_raw=include_raw) for r in rows],
                   total=total, page=page, size=size)


async def get_log(db: AsyncSession, user: User, log_id: int) -> LogRow:
    """Detail satu log dengan raw utuh (sebatasi RAW_DETAIL_LIMIT).

    Scope sama dengan daftar: log OLT lain atau log non-OLT milik
    aktor lain menjawab 404, bukan membocorkan keberadaannya."""
    # Id ketat seperti filter daftar: bool/float/raksasa dijawab
    # 422 di service, bukan galat tipe di query (putaran 115).
    log_id = payload_id(log_id, "log_id")
    row = await activity_log_repo.get_by_id(
        db, scope_olt_ids(user), log_id, viewer_id=user.id)
    if row is None:
        raise NotFoundError(f"Log {log_id} not found")
    return _row(*row, raw_limit=activity_log_repo.RAW_DETAIL_LIMIT)
