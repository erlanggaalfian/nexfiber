"""Dashboard numbers (PRD 3.4.2), scoped to the caller's OLTs. Every number is a real query."""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import scope_olt_ids
from app.models.olt import Olt
from app.models.user import User
from app.repositories import onu_repo
from app.services import activity_log_service, olt_service


def _active_scope(user: User):
    """Cakupan agregat dashboard: hanya OLT aktif.

    ONU milik OLT nonaktif tidak dipoll lagi, jadi status tersimpannya
    membeku (mis. "online" dari berminggu-minggu lalu). Menghitungnya di
    KPI membuat dashboard mengklaim pelanggan online padahal tidak ada
    yang memeriksa. Tabel OLT per baris tetap menampilkan OLT nonaktif
    dengan penanda Nonaktif; agregatnya hanya armada yang hidup.
    """
    scope = scope_olt_ids(user)
    stmt = select(Olt.id).where(Olt.deleted_at.is_(None), Olt.is_active.is_(True))
    if scope is not None:
        stmt = stmt.where(Olt.id.in_(scope))
    return stmt


def _olt_status_and_last_poll(olt_rows) -> tuple[dict[str, int], object]:
    """(hitungan status OLT aktif, sinkron terakhir OLT aktif) dari
    baris OLT dashboard itu sendiri.

    Baris list_rows membaca himpunan yang sama dengan GROUP BY
    status_counts_and_last_sync lama (OLT belum terhapus dalam
    scope viewer) ditambah OLT nonaktif, dan membawa status,
    is_active, serta last_sync_at per baris: hitungan aktif dan
    maksimum sinkronnya adalah turunan murni baris itu. Query
    GROUP BY terpisah atas himpunan yang sama dibuang (putaran
    111 E): dashboard kehilangan satu round trip per muat tanpa
    perubahan angka. Fungsi repo lama dipertahankan untuk
    pemanggil/tes paritas lain."""
    by_status: dict[str, int] = {}
    last_poll = None
    for row in olt_rows:
        if not row.is_active:
            continue
        by_status[row.status] = by_status.get(row.status, 0) + 1
        if row.last_sync_at is not None and (
                last_poll is None or row.last_sync_at > last_poll):
            last_poll = row.last_sync_at
    return by_status, last_poll


async def summary(db: AsyncSession, user: User) -> dict:
    # Satu snapshot REPEATABLE READ untuk seluruh respons: tanpa ini,
    # sinkron yang menulis di tengah pembacaan membuat hitungan status,
    # perhatian, dan daftar OLT pada respons yang sama tidak menjumlah
    # ke total yang sama. Transaksi sesi sudah dimulai jalur auth, jadi
    # akhiri dulu (rollback), lalu tetapkan karakteristik transaksi
    # sebelum query pertama summary. Viewer disalin sebagai objek lepas
    # karena rollback meng-expire objek sesi.
    viewer = User(id=user.id, username=user.username, full_name=user.full_name,
                  role=user.role, admin_id=user.admin_id)
    await db.rollback()
    await db.execute(text(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    scope = _active_scope(viewer)
    # Status OLT + sinkron terakhir diturunkan dari baris OLT di
    # bawah (_olt_status_and_last_poll), bukan GROUP BY terpisah
    # atas himpunan yang sama.
    # Dashboard hanya menampilkan 10 baris terbaru; total log tidak
    # ditampilkan di sini, jadi hitungan totalnya dilewati (memindai
    # seluruh activity_logs ter-scope pada tiap muat dashboard).
    recent = await activity_log_service.search_logs(
        db, viewer, q=None, olt_id=None, user_id=None, category=None,
        since=None, until=None, page=1, size=10, need_total=False,
        # ActivityFeed tidak pernah menampilkan raw: jangan angkut
        # transkrip CLI 10 baris pada tiap polling dashboard.
        include_raw=False,
    )
    # Satu GROUP BY (olt_id, status, bucket) atas cakupan viewer
    # melayani agregat global DAN hitungan per OLT baris OLT
    # (putaran 78 E): bentuk lama memindai onus dua kali per muat
    # dashboard, sekali untuk count_status_signal_attention
    # (cakupan aktif) dan sekali untuk GROUP BY list_rows
    # (cakupan penuh). Agregat global diturunkan dari baris
    # ber-OLT aktif saja, himpunan yang sama persis dengan
    # _active_scope (OLT belum terhapus + is_active + dalam scope
    # viewer, dibaca dari baris list_rows yang memang menyaring
    # deleted_at dan scope yang sama); hitungan per OLT diteruskan
    # ke list_rows supaya join onusnya dilewati. Jenis perhatian
    # tetap turunan (status, bucket) yang sama, dan attention_onus
    # tinggal mengambil baris teratasnya tanpa scan GROUP BY kind.
    count_rows = await onu_repo.dashboard_counts_by_olt(
        db, scope_olt_ids(viewer))
    olt_rows = await olt_service.list_rows(
        db, viewer, onu_counts=onu_repo.per_olt_onu_counts(count_rows))
    olts, last_poll_at = _olt_status_and_last_poll(olt_rows)
    active_ids = {row.id for row in olt_rows if row.is_active}
    onu_by_status, onu_by_signal, attention_by_kind = \
        onu_repo.active_dashboard_counts(count_rows, active_ids)
    attention, attention_total, attention_by_kind = await onu_repo.attention_onus(
        db, scope, by_kind=attention_by_kind)
    return {
        "olt_by_status": olts,
        "onu_by_status": onu_by_status,
        "onu_by_signal": onu_by_signal,
        "unconfigured": await onu_repo.count_pending(db, scope),
        "last_poll_at": last_poll_at,
        "olts": olt_rows,
        "recent_activity": recent.items,
        "attention": attention,
        "attention_total": attention_total,
        "attention_by_kind": attention_by_kind,
    }
