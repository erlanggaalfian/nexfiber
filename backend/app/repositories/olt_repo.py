"""Pure queries for olts / pon_ports (PRD repository convention: no business rules)."""

from sqlalchemy import String, case, cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.core.exceptions import OltDeletedDuringJob
from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.core.signal import RX_MIN_DBM
from app.models.job import Job
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu
from app.models.user import User

# Kolom yang dibaca OltOut (satu definisi untuk list_active dan
# list_rows): entitas penuh ikut menarik bytes kredensial
# terenkripsi dan JSONB capabilities/cards/uplink/settings per OLT
# pada tiap muat daftar, padahal tidak satu pun dibaca barisnya
# (putaran 72 E). Daftar ini wajib mengikuti field OltOut: field
# baru yang tidak dimuat memicu lazy-load sinkron saat
# model_validate dan MissingGreenlet pada sesi async (insiden
# dashboard 422 health_cli_at/health_snmp_at 2026-12-04).
_OLT_OUT_LOAD = (
    Olt.name, Olt.host, Olt.vendor, Olt.model, Olt.firmware_version,
    Olt.cli_protocol, Olt.cli_port, Olt.cli_username, Olt.snmp_port,
    Olt.snmp_version, Olt.pon_port_count, Olt.max_onu_per_port,
    Olt.location, Olt.status, Olt.last_sync_at, Olt.health_cli_at,
    Olt.health_snmp_at, Olt.last_error, Olt.is_active, Olt.owner_id,
)


async def get_active(db: AsyncSession, olt_id: int, scope: Scope) -> Olt | None:
    stmt = scoped(select(Olt).where(Olt.id == olt_id, Olt.deleted_at.is_(None)), Olt.id, scope)
    return await db.scalar(stmt)


async def exists_active(db: AsyncSession, olt_id: int, scope: Scope) -> bool:
    """Keberadaan OLT aktif ter-scope tanpa entitas penuh (putaran 264 E).

    Pemanggil yang hanya menilai ada/tidak (probe filter daftar,
    gerbang rujukan master/profile/VLAN, pra-cek authorize sebelum
    kunci baris) sebelumnya memuat entitas Olt utuh lewat
    get_active: seluruh kolom termasuk kredensial terenkripsi dan
    JSONB cards/settings/capabilities ikut di-detoast per probe,
    padahal tidak satu pun dibaca. Scope dan saringan
    deleted_at sama persis dengan get_active, jadi jawaban
    404-nya identik; pemanggil yang membaca field entitas tetap
    memakai get_active."""
    stmt = scoped(
        select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    return await db.scalar(stmt) is not None


async def get_active_identity(db: AsyncSession, olt_id: int,
                              scope: Scope) -> tuple[int, object] | None:
    """(id, created_at) OLT aktif ter-scope tanpa entitas penuh.

    sync_status dipolling 3 detik selama rantai sinkron aktif dan
    status_payload hanya membaca dua kolom itu; entitas penuh
    menarik kredensial + JSONB per poll (putaran 72 E). Scope dan
    404-nya sama dengan get_active."""
    stmt = scoped(
        select(Olt.id, Olt.created_at).where(
            Olt.id == olt_id, Olt.deleted_at.is_(None)), Olt.id, scope)
    row = (await db.execute(stmt)).first()
    return (row[0], row[1]) if row is not None else None


async def active_owners(db: AsyncSession,
                        olt_ids: list[int]) -> dict[int, int]:
    """Peta id -> owner_id untuk OLT belum terhapus dalam daftar.

    Validasi daftar akses per user (set_user_access) hanya butuh
    keberadaan + pemilik per OLT; bentuk lama memanggil get_active
    per id dan menarik entitas Olt penuh (kredensial terenkripsi +
    JSONB) sampai 200 kali per pengaturan akses (putaran 102 E).
    Id terhapus/tidak ada tidak muncul: pemanggil menjawab 404
    untuk id hilang pertama dalam urutan masukannya, sama seperti
    loop lama.
    """
    if not olt_ids:
        return {}
    stmt = select(Olt.id, Olt.owner_id).where(
        Olt.id.in_(olt_ids), Olt.deleted_at.is_(None))
    return {int(olt_id): owner_id
            for olt_id, owner_id in await db.execute(stmt)}


async def get_active_with_owner(db: AsyncSession, olt_id: int,
                                scope: Scope) -> tuple[Olt, str] | None:
    """OLT aktif ter-scope + nama pemiliknya dalam satu query (E-12).

    Detail OLT sebelumnya menembak get_active lalu owner_name sebagai
    query kedua atas baris User yang sama persis lewat PK. Join di sini
    outerjoin tanpa saringan deleted_at, sama seperti owner_name lama:
    pemilik yang ter-soft-delete tetap bernama, dan baris pemilik yang
    benar-benar hilang (tidak mungkin lewat FK) jatuh ke "—"."""
    stmt = scoped(
        select(Olt, User.full_name)
        # Hanya kolom yang dibaca OltDetail (OltOut + kesehatan +
        # kartu/uplink): entitas penuh ikut menarik kredensial
        # terenkripsi, capabilities, dan settings yang tidak
        # dibaca halaman Detail OLT (putaran 72 E).
        .options(load_only(
            *_OLT_OUT_LOAD, Olt.cpu_pct, Olt.ram_pct,
            Olt.temperature_c, Olt.uptime_seconds,
            Olt.software_version, Olt.sys_name, Olt.sys_location,
            Olt.cards, Olt.uplink_ports))
        .outerjoin(User, User.id == Olt.owner_id)
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    return row[0], row[1] or "—"


def _is_postgres(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", None) == "postgresql"


async def _lock_olt_row(db: AsyncSession, olt_id: int,
                        timeout_ms: int | None,
                        state_only: bool = False):
    """SELECT entitas OLT FOR UPDATE dalam satu pernyataan; dengan
    timeout_ms, percobaan dibatasi lock_timeout dan diulang, lalu
    jatuh ke baca tanpa kunci. Mengembalikan (baris, terkunci):
    terkunci False berarti baris hasil baca tanpa kunci sesudah
    percobaan habis, dan pemanggil yang butuh jaminan serialisasi
    (recheck worker job tulis) wajib membedakannya.

    populate_existing: nilai yang dibaca adalah nilai ter-commit
    terbaru di bawah kunci, bukan potret identity map dari sebelum
    kunci diambil. Bentuk lama mengunci id lalu db.get entitasnya:
    get yang mengenai identity map mengembalikan nilai pra-kunci,
    jadi cek is_active enqueue bisa membaca True basi dari OLT yang
    baru dinonaktifkan transaksi lain yang commit tepat sebelum
    kunci kita didapat (recheck worker tetap menjaga eksekusinya,
    tetapi 202-nya palsu). Satu pernyataan ini juga membuang satu
    SELECT entitas penuh per enqueue.

    state_only (putaran 273 E): pemanggil yang hanya menilai
    deleted_at/is_active (enqueue, gerbang fase tulis, rantai
    onboarding) tidak perlu menarik entitas Olt utuh — JSONB
    cards/settings/uplink_ports dan bytes kredensial terenkripsi
    ikut ter-detoast pada tiap enqueue berkala (beberapa tipe
    job per menit per OLT) dan tiap kunci fase tulis sinkron
    hanya untuk membaca dua kolom keadaan. load_only membatasi
    SELECT-nya ke (id, deleted_at, is_active); entitas yang
    kembali tetap Olt tetapi kolom lain deferred, jadi hanya
    pemanggil yang benar-benar tidak menyentuh kolom lain yang
    boleh memilihnya. Pemanggil yang mengandalkan
    populate_existing untuk menyegarkan instance `olt` yang
    sudah dimuat (PATCH OLT/settings) tetap bentuk penuh."""
    stmt = (select(Olt).where(Olt.id == olt_id)
            .execution_options(populate_existing=True))
    if state_only:
        stmt = stmt.options(load_only(
            Olt.id, Olt.deleted_at, Olt.is_active))
    if timeout_ms is None:
        return await db.scalar(stmt.with_for_update()), True
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    await db.execute(text(f"SET LOCAL lock_timeout = '{int(timeout_ms)}ms'"))
    try:
        for attempt in range(4):
            try:
                async with db.begin_nested():
                    result = await db.scalar(stmt.with_for_update()), True
                    break
            except DBAPIError as exc:
                if getattr(exc.orig, "sqlstate", None) != "55P03":
                    raise
                if attempt < 3:
                    await asyncio.sleep(0.25)
        else:
            # Kunci tetap sibuk: baca tanpa kunci. Enqueue boleh lanjut
            # (sapu klaim membatalkan job pending OLT nonaktif), tetapi
            # recheck worker untuk job tulis TIDAK boleh: transaksi
            # hapus/nonaktifkan yang sedang memegang kunci bisa commit
            # sesudah bacaan ini dan handler tulis tetap menyentuh
            # perangkat (putaran 109). try_lock_olt melaporkan keadaan
            # ini apa adanya.
            result = await db.scalar(stmt), False
    except BaseException:
        await _reset_lock_timeout(db, quiet=True)
        raise
    await _reset_lock_timeout(db, quiet=False)
    return result


async def _reset_lock_timeout(db: AsyncSession, *, quiet: bool) -> None:
    """Kembalikan lock_timeout transaksi ke tak terbatas.

    lock_timeout hanya untuk percobaan kunci ini; pernyataan
    berikutnya dalam transaksi pemanggil (mis. INSERT job yang
    menunggu indeks unik) tidak boleh ikut dibatasi. SET LOCAL
    mati bersama transaksinya sendiri, jadi sesi yang transaksinya
    sudah ter-deaktivasi (galat koneksi/pembatalan wait_for)
    tidak perlu dan tidak boleh disentuh: execute di sana
    melempar PendingRollbackError yang menimpa galat asli
    (putaran 257; pola finally core/db advisory unlock).
    quiet=True pada jalur galat: kegagalan pengembali tidak
    menimpa galat yang sedang menyebar, kecuali pembatalan
    sungguhan yang memang harus menang."""
    from sqlalchemy import text

    sync = getattr(db, "sync_session", None)
    active = getattr(sync, "is_active", None)
    if active is None:
        in_tx = getattr(db, "in_transaction", None)
        active = in_tx() if callable(in_tx) else True
    if not active:
        return
    if not quiet:
        await db.execute(text("SET LOCAL lock_timeout = '0'"))
        return
    import asyncio

    try:
        await db.execute(text("SET LOCAL lock_timeout = '0'"))
    except asyncio.CancelledError:
        raise
    except Exception:
        pass


async def lock_olt(db: AsyncSession, olt_id: int,
                   timeout_ms: int | None = None,
                   state_only: bool = False) -> Olt | None:
    """Kunci baris OLT FOR UPDATE sampai transaksi pemanggil commit.

    Serialisasi enqueue vs nonaktifkan/hapus OLT (K2): tanpa kunci ini
    enqueue bisa membaca is_active=True, nonaktifkan commit lebih dulu
    (cancel_pending tidak melihat job belum commit), lalu job pending
    ter-commit untuk OLT nonaktif. Sesi non-Postgres (fake tes unit)
    melewati FOR UPDATE karena tidak ada transaksi bersamaan.

    `timeout_ms` (jalur enqueue operator): kunci dicoba dengan batas
    waktu per percobaan dan diulang singkat, supaya enqueue tidak
    menggantung selama transaksi sinkron berkala memegang baris OLT
    (terukur 7,6 detik pada push TR-069 2026-12-04). Bila kunci tetap
    sibuk sesudah percobaan habis, baris dibaca tanpa kunci: job
    untuk OLT yang baru dinonaktifkan tetap dibatalkan jujur oleh
    recheck worker sebelum handler jalan, jadi tidak ada eksekusi
    palsu, hanya queue yang dibatalkan."""
    row, _locked = await try_lock_olt(
        db, olt_id, timeout_ms, state_only=state_only)
    return row


async def try_lock_olt(db: AsyncSession, olt_id: int,
                       timeout_ms: int | None = None,
                       state_only: bool = False) -> tuple[Olt | None, bool]:
    """lock_olt yang juga melaporkan apakah kunci benar-benar terpegang.

    (baris, True): baris terkunci FOR UPDATE sampai commit
    pemanggil. (baris, False): kunci sibuk sesudah percobaan habis
    dan baris adalah hasil baca tanpa kunci; keadaan ter-commit
    bisa berubah sesudahnya, jadi pemanggil yang menjalankan
    tulisan device wajib menunda, bukan lanjut (putaran 109).
    Sesi non-Postgres (fake tes) tidak punya transaksi bersamaan:
    baca biasa terhitung terkunci."""
    scalar = getattr(db, "scalar", None)
    get = getattr(db, "get", None)
    if _is_postgres(db) and scalar is not None:
        locked, held = await _lock_olt_row(
            db, olt_id, timeout_ms, state_only=state_only)
        if locked is None:
            return None, held
        if isinstance(locked, int):
            # Sesi palsu lama menjawab scalar kunci dengan id mentah:
            # perlakukan seperti bentuk lama (get, atau namespace
            # bila get tidak ada).
            if get is not None:
                return await get(Olt, olt_id), held
            from types import SimpleNamespace

            return SimpleNamespace(id=olt_id, deleted_at=None,
                                   is_active=True), held
        return locked, held
    if get is not None:
        return await get(Olt, olt_id), True
    from types import SimpleNamespace

    return SimpleNamespace(id=olt_id, deleted_at=None, is_active=True), True


async def lock_olt_for_write_phase(
        db: AsyncSession, olt_id: int,
        claim: tuple[int, object] | None = None) -> Olt:
    """Kunci baris OLT di awal fase tulis handler sinkron (putaran 59).

    delete_olt membatalkan job baca yang running, tetapi handlernya
    tetap berjalan: tanpa kunci ini fase tulis handler (adopsi
    inventaris yang INSERT baris ONU, commit per fase metrik) bisa
    commit sesudah penghapusan dan menghidupkan lagi baris di bawah
    OLT terhapus, dan urutan kunci handler (baris ONU dulu) melawan
    urutan hapus (baris OLT dulu) membuka deadlock. Dengan kunci
    ini urutannya tunggal (OLT lalu ONU): hapus menunggu fase
    commit lalu menghapus hasil fase itu juga, atau hapus commit
    lebih dulu dan fase berhenti di sini dengan OltDeletedDuringJob
    sebelum menulis apa pun. Kunci lepas pada commit fase pemanggil.

    `claim` (job_id, started_at) mem-fencing fase terhadap
    klaim job (putaran 257 C2): mark_success/mark_failed
    bersyarat token, tetapi commit fase di tengah handler
    sebelumnya tidak. Eksekusi zombie yang kehilangan
    heartbeat >5 menit di tengah baca inventaris panjang
    bisa mencapai fase tulis sesudah klaim pengganti
    meng-auto-hapus ONU dari snapshot lebih segar, lalu
    adopsi snapshot lamanya meng-INSERT ulang baris itu.
    Baris job dikunci FOR UPDATE sampai commit fase (urutan
    OLT lalu job; stale-release yang mau me-requeue job ini
    menunggu commit fase, bukan berpindah di tengahnya) dan
    status/token wajib masih klaim ini, selain itu fase
    berhenti dengan OltDeletedDuringJob yang sama seperti
    hapus OLT di tengah job. Pemanggil tanpa klaim (jalur
    non-job) tidak berubah.
    """
    from datetime import datetime

    # Gerbang ini hanya menilai deleted_at/is_active (dan
    # fencing klaim di bawah membaca baris Job, bukan Olt):
    # kunci ramping state_only, bukan entitas penuh (273 E).
    locked = await lock_olt(db, olt_id, state_only=True)
    if locked is None:
        # Baris OLT hilang sama sekali (bukan sekadar soft-delete):
        # getattr(None, ...) di bawah menjawab deleted_at None dan
        # is_active True, sehingga gerbang ini sebelumnya meloloskan
        # fase tulis di bawah OLT yang barisnya sudah tidak ada.
        # Gerbang fase tulis wajib gagal tertutup (putaran 104 C1).
        raise OltDeletedDuringJob(
            "OLT not found while the job was running; write phase cancelled")
    deleted_at = getattr(locked, "deleted_at", None)
    if isinstance(deleted_at, datetime):
        raise OltDeletedDuringJob(
            "OLT deleted while the job was running; write phase cancelled")
    if getattr(locked, "is_active", True) is False:
        # Nonaktifkan membatalkan job baca yang running dengan
        # gerbang yang sama: fase tulisnya berhenti di sini juga,
        # bukan menyelesaikan sinkron ke OLT yang sudah dimatikan.
        raise OltDeletedDuringJob(
            "OLT disabled while the job was running; write phase cancelled")
    if claim is not None:
        job_id, claim_token = claim
        job_row = (await db.execute(
            select(Job).where(Job.id == job_id)
            .with_for_update())).scalar_one_or_none()
        if (job_row is None or job_row.status != "running"
                or job_row.started_at != claim_token):
            raise OltDeletedDuringJob(
                "Job claim moved while the job was running; "
                "write phase cancelled")
        # Sentuh locked_at dalam transaksi gerbang yang sama
        # (putaran 260): kunci FOR UPDATE baris ini menahan
        # UPDATE heartbeat selama fase berjalan, jadi fase
        # >5 menit membuat locked_at basi walau worker hidup;
        # UPDATE stale-release yang menunggu kunci ini menilai
        # ulang predikatnya sesudah commit fase dan me-requeue
        # job hidup sebagai WorkerDied. Cap segar yang ikut
        # commit fase membuat penilaian ulang itu melihat
        # klaim hidup. updated_at ditahan seperti refresh_lock
        # (72 E) supaya SSE tidak mengirim ulang barisnya.
        from datetime import UTC, datetime

        _now = datetime.now(UTC)
        await db.execute(
            update(Job).where(Job.id == job_id).values(
                locked_at=_now, updated_at=Job.updated_at)
            .execution_options(synchronize_session=False))
        if isinstance(job_row, Job):
            from sqlalchemy.orm.attributes import set_committed_value

            set_committed_value(job_row, "locked_at", _now)
        else:  # baris fake tes bukan instans ORM
            job_row.locked_at = _now
    return locked

async def list_active(db: AsyncSession, scope: Scope) -> list[Olt]:
    # Pemanggil tunggalnya list_olts hanya merender OltOut:
    # load_only kolom OltOut (putaran 72 E), pola list_rows.
    stmt = scoped(
        select(Olt).options(load_only(*_OLT_OUT_LOAD))
        .where(Olt.deleted_at.is_(None)).order_by(Olt.name, Olt.id), Olt.id, scope)
    return list((await db.execute(stmt)).scalars().all())

async def list_rows(db: AsyncSession, scope: Scope, search: str | None = None,
                    onu_counts: dict[int, tuple[int, int, int]] | None = None):
    """Rows for OLT Management (PRD 3.4.8) + Dashboard baris 3 (PRD 3.4.2): OLT + owner
    name + jumlah ONU total/online + kesehatan (cpu/ram/temperature), satu query dipakai dua halaman.

    Hitungan ONU lewat satu LEFT JOIN + GROUP BY (filter per status),
    bukan tiga subquery skalar berkorelasi per baris OLT: subquery itu
    dieksekusi ulang Postgres untuk tiap OLT pada tiap muat dashboard
    dan halaman OLT. Hitungan tetap lewat Onu.olt_id (kolom scope yang
    sama dengan seluruh query ONU lain), bukan join PonPort: satu
    definisi kepemilikan OLT di semua hitungan. Predikat deleted_at di
    klausa ON join supaya OLT tanpa ONU aktif tetap muncul dengan
    hitungan 0. count(Onu.olt_id), bukan count() filter id IS NOT
    NULL: filter id menggugurkan index-only scan karena indeks
    parsial (olt_id, status, rx) tidak memuat id, sedangkan olt_id
    adalah kolom pertama indeks itu (E putaran 36).

    onu_counts terisi (jalur Dashboard, putaran 78 E): hitungan
    per OLT sudah dihitung pemanggil dari GROUP BY (olt_id, status,
    bucket) yang sama dengan agregat globalnya, jadi join+GROUP BY
    onus di sini dilewati dan query tinggal membaca olts+owner.
    OLT tanpa entri berarti 0 ONU aktif, sama seperti LEFT JOIN
    lama. Tanpa onu_counts perilaku lama utuh (halaman OLT).
    """
    owner = aliased(User)
    if onu_counts is not None:
        stmt = (
            select(Olt, owner.full_name)
            .options(load_only(
                *_OLT_OUT_LOAD, Olt.cpu_pct, Olt.ram_pct, Olt.temperature_c))
            .join(owner, Olt.owner_id == owner.id)
            .where(Olt.deleted_at.is_(None))
            .order_by(Olt.name, Olt.id)
        )
        if search:
            like = like_contains(search.strip())
            stmt = stmt.where(
                or_(Olt.name.ilike(like, escape="\\"),
                    cast(Olt.host, String).ilike(like, escape="\\"),
                    Olt.model.ilike(like, escape="\\"))
            )
        return [(olt, owner_name, *onu_counts.get(olt.id, (0, 0, 0)))
                for olt, owner_name in await db.execute(scoped(stmt, Olt.id, scope))]
    stmt = (
        select(Olt, owner.full_name,
               func.count(Onu.olt_id),
               func.count().filter(Onu.status == "online"),
               func.count().filter(Onu.status == "los"))
        # Hanya kolom yang dibaca OltRow (OltOut + cpu/ram/suhu):
        # daftar kolom OltOut satu definisi di _OLT_OUT_LOAD.
        .options(load_only(
            *_OLT_OUT_LOAD, Olt.cpu_pct, Olt.ram_pct, Olt.temperature_c))
        .join(owner, Olt.owner_id == owner.id)
        .outerjoin(Onu, (Onu.olt_id == Olt.id) & Onu.deleted_at.is_(None))
        .where(Olt.deleted_at.is_(None))
        .group_by(Olt.id, owner.full_name)
        .order_by(Olt.name, Olt.id)
    )
    if search:
        like = like_contains(search.strip())
        stmt = stmt.where(
            or_(Olt.name.ilike(like, escape="\\"),
                cast(Olt.host, String).ilike(like, escape="\\"),
                Olt.model.ilike(like, escape="\\"))
        )
    return [tuple(row) for row in await db.execute(scoped(stmt, Olt.id, scope))]

async def quick_search(db: AsyncSession, scope: Scope, q: str, limit: int = 8):
    """Pencarian cepat OLT untuk Quick Search: id, nama, host, model,
    status saja, tanpa GROUP BY hitungan ONU yang dibayar list_rows
    pada tiap jeda ketik (E-09 putaran 40). Scope sama dengan daftar
    OLT lain; OLT di luar scope tidak pernah muncul."""
    like = like_contains(q.strip())
    stmt = (
        select(Olt.id, Olt.name, Olt.host, Olt.model, Olt.status)
        .where(Olt.deleted_at.is_(None),
               or_(Olt.name.ilike(like, escape="\\"),
                   cast(Olt.host, String).ilike(like, escape="\\"),
                   Olt.model.ilike(like, escape="\\")))
        .order_by(Olt.name, Olt.id)
        .limit(limit)
    )
    return [tuple(row) for row in await db.execute(scoped(stmt, Olt.id, scope))]


async def count_onus(db: AsyncSession, olt_id: int) -> int:
    # count() bukan count(id): PK non-null, hasil sama, index-only
    # lebih mudah (indeks (olt_id, ...) parsial tidak memuat id).
    stmt = select(func.count()).where(
        Onu.olt_id == olt_id, Onu.deleted_at.is_(None))
    return await db.scalar(stmt) or 0

async def soft_delete_onus(db: AsyncSession, olt_id: int, when) -> int:
    """ONU ikut soft-delete bersama OLT-nya; device tidak disentuh (PRD 3.4.8).

    Predikatnya olt_id ATAU pon_port milik OLT ini: hitungan memakai
    olt_id, tetapi baris yang pon_port-nya menunjuk OLT ini tidak boleh
    selamat dari penghapusan OLT-nya hanya karena olt_id-nya menyimpang.
    """
    pon_ids = select(PonPort.id).where(PonPort.olt_id == olt_id)
    result = await db.execute(
        update(Onu)
        .where(or_(Onu.olt_id == olt_id, Onu.pon_port_id.in_(pon_ids)),
               Onu.deleted_at.is_(None))
        .values(deleted_at=when)
    )
    return result.rowcount or 0

def _pon_ports_stmt(olt_id: int, slot: int | None = None,
                    port: int | None = None):
    """Statement baris PON + hitungan ONU/online + rata-rata Rx.

    Satu definisi untuk list_pon_ports (semua PON satu OLT) dan
    pon_port_row (satu PON): hitungan dan rata-rata tidak boleh
    menyimpang antara daftar dan baca-balik satu baris."""
    stmt = (
        select(PonPort,
               func.count(Onu.pon_port_id),
               func.count().filter(Onu.status == "online"),
               # Rata-rata hanya dari bacaan sah (-40..0): artefak lama
               # >= 0 atau di bawah lantai sentinel tidak boleh menarik
               # rata-rata PON (satu definisi core.signal.valid_rx_dbm).
               func.avg(case(((Onu.rx_power_dbm >= RX_MIN_DBM)
                              & (Onu.rx_power_dbm < 0), Onu.rx_power_dbm))))
        .outerjoin(Onu, (Onu.pon_port_id == PonPort.id) & Onu.deleted_at.is_(None))
        .where(PonPort.olt_id == olt_id)
        .group_by(PonPort.id)
        .order_by(PonPort.slot, PonPort.port)
    )
    if slot is not None:
        stmt = stmt.where(PonPort.slot == slot)
    if port is not None:
        stmt = stmt.where(PonPort.port == port)
    return stmt


def _pon_row(pon, count, online, avg) -> tuple[PonPort, int, int, float | None]:
    return (pon, count, online, float(avg) if avg is not None else None)


async def list_pon_ports(db: AsyncSession, olt_id: int) -> list[tuple[PonPort, int, int, float | None]]:
    """Baris PON satu OLT + hitungan ONU/online + rata-rata Rx.

    Satu LEFT JOIN + GROUP BY menggantikan tiga subquery skalar
    berkorelasi per baris PON (alasan sama dengan list_rows). avg()
    mengabaikan NULL, jadi rata-rata Rx sama dengan bentuk lama yang
    memfilter rx IS NOT NULL; PON tanpa ONU aktif tetap muncul dengan
    hitungan 0 dan rata-rata None.
    """
    return [_pon_row(*row) for row in await db.execute(_pon_ports_stmt(olt_id))]


async def pon_port_row(db: AsyncSession, olt_id: int, slot: int,
                       port: int) -> tuple[PonPort, int, int, float | None] | None:
    """Satu baris PON + agregatnya (baca-balik update_pon_port).

    Bentuk lama menjalankan list_pon_ports (GROUP BY semua PON OLT)
    lalu memilih satu baris di Python untuk mengembalikan satu
    PonPortOut (putaran 72 E); statement yang sama dengan saringan
    slot/port mengagregat satu PON saja."""
    row = (await db.execute(_pon_ports_stmt(olt_id, slot, port))).first()
    return _pon_row(*row) if row is not None else None


async def pon_capacity_rows(db: AsyncSession, olt_id: int) -> list[tuple[PonPort, int, int | None]]:
    """(PonPort, jumlah ONU aktif, ONU ID terbesar) per PON satu OLT,
    satu query GROUP BY (E-12 sisa putaran 48).

    Menggantikan pasangan list_pon_ports + _pon_max_indexes pada cek
    lantai kapasitas default, yang memindai himpunan ONU OLT yang
    sama dua kali. Semantik kedua query lama dipertahankan persis:
    hitungan mengikuti join pon_port_id seperti list_pon_ports,
    sedangkan ONU ID terbesar hanya dari ONU yang olt_id-nya OLT
    ini seperti _pon_max_indexes lama (CASE di dalam max), jadi
    baris tak konsisten pon_port/olt_id tidak mengubah hasil cek.
    PON tanpa ONU aktif tetap muncul (0, None) dan urutan slot/port
    sama dengan list_pon_ports, supaya PON pertama yang melanggar
    lantai yang dilaporkan."""
    stmt = (
        select(PonPort,
               func.count(Onu.pon_port_id),
               func.max(case((Onu.olt_id == olt_id, Onu.onu_index))))
        .outerjoin(Onu, (Onu.pon_port_id == PonPort.id) & Onu.deleted_at.is_(None))
        .where(PonPort.olt_id == olt_id)
        .group_by(PonPort.id)
        .order_by(PonPort.slot, PonPort.port)
    )
    return [
        (pon, int(count or 0), int(mx) if mx is not None else None)
        for pon, count, mx in await db.execute(stmt)
    ]


def _fold_pon_status_rows(rows) -> tuple[list[tuple[PonPort, int, int, float | None]], dict[str, int]]:
    """Lipat baris GROUP BY (PON, status) menjadi baris PON + hitungan status.

    Baris masukan: (pon, status, n, rx_sum, rx_n) — rx_sum/rx_n hanya
    dari bacaan Rx sah, jadi rata-rata PON = rx_sum/rx_n persis seperti
    avg() pada list_pon_ports. PON tanpa ONU aktif muncul sekali
    dengan status None dan n=0 (LEFT JOIN): ia masuk daftar PON dengan
    hitungan 0 dan tidak menyumbang status apa pun. Urutan PON mengikuti
    kemunculan pertama barisnya (query mengurutkan slot/port)."""
    order: list[int] = []
    acc: dict[int, list] = {}
    by_status: dict[str, int] = {}
    for pon, status, n, rx_sum, rx_n in rows:
        entry = acc.get(pon.id)
        if entry is None:
            entry = acc[pon.id] = [pon, 0, 0, 0.0, 0]
            order.append(pon.id)
        n = int(n or 0)
        entry[1] += n
        if status == "online":
            entry[2] += n
        if rx_n:
            entry[3] += float(rx_sum or 0)
            entry[4] += int(rx_n)
        if status is not None and n:
            by_status[status] = by_status.get(status, 0) + n
    pon_rows = [
        (acc[pid][0], acc[pid][1], acc[pid][2],
         acc[pid][3] / acc[pid][4] if acc[pid][4] else None)
        for pid in order
    ]
    return pon_rows, by_status


async def pon_ports_with_status(db: AsyncSession, olt_id: int):
    """Baris PON + hitungan ONU per status satu OLT dalam SATU query (E-12).

    Detail OLT sebelumnya menembak onu_count_by_status dan
    list_pon_ports sebagai dua pemindaian GROUP BY atas himpunan ONU
    OLT yang sama persis. GROUP BY (PonPort.id, Onu.status) di sini
    membawa keduanya sekaligus: hitungan per PON, hitungan online,
    dan jumlah+jumblah bacaan Rx sah untuk rata-rata PON, lalu
    _fold_pon_status_rows melipatnya. Bentuk baris PON sama persis
    dengan list_pon_ports dan by_status sama dengan
    onu_count_by_status (tes paritas F14 putaran 46)."""
    valid_rx = case(((Onu.rx_power_dbm >= RX_MIN_DBM)
                      & (Onu.rx_power_dbm < 0), Onu.rx_power_dbm))
    stmt = (
        select(PonPort, Onu.status, func.count(Onu.pon_port_id),
               func.sum(valid_rx), func.count(valid_rx))
        .outerjoin(Onu, (Onu.pon_port_id == PonPort.id) & Onu.deleted_at.is_(None))
        .where(PonPort.olt_id == olt_id)
        .group_by(PonPort.id, Onu.status)
        .order_by(PonPort.slot, PonPort.port)
    )
    return _fold_pon_status_rows(await db.execute(stmt))

async def access_user_ids(db: AsyncSession, olt_id: int) -> list[int]:
    """Admin/Superadmin aktif dengan akses tambahan ke satu OLT (bukan
    pemilik utama). Baris akses user yang dinonaktifkan, terhapus,
    atau turun peran tidak lagi ditampilkan: daftar ini adalah data
    pengelolaan akses kini, bukan history."""
    stmt = (select(OltAccess.user_id)
            .join(User, User.id == OltAccess.user_id)
            .where(OltAccess.olt_id == olt_id, User.deleted_at.is_(None),
                   User.is_active.is_(True), User.role.in_(("superadmin", "admin")))
            .order_by(OltAccess.user_id))
    return list((await db.execute(stmt)).scalars().all())

async def access_map(db: AsyncSession, olt_ids: list[int]) -> dict[int, list[int]]:
    """Satu query untuk banyak OLT (dipakai baris OLT Management, hindari N+1)."""
    if not olt_ids:
        return {}
    stmt = (select(OltAccess.olt_id, OltAccess.user_id)
            .join(User, User.id == OltAccess.user_id)
            .where(OltAccess.olt_id.in_(olt_ids), User.deleted_at.is_(None),
                   User.is_active.is_(True), User.role.in_(("superadmin", "admin")))
            .order_by(OltAccess.user_id))
    out: dict[int, list[int]] = {}
    for olt_id, user_id in await db.execute(stmt):
        out.setdefault(olt_id, []).append(user_id)
    return out

async def set_access(db: AsyncSession, olt_id: int, user_ids: list[int]) -> None:
    await db.execute(delete(OltAccess).where(OltAccess.olt_id == olt_id))
    for user_id in dict.fromkeys(user_ids):
        db.add(OltAccess(olt_id=olt_id, user_id=user_id))

async def access_olt_ids(db: AsyncSession, user_id: int,
                         scope: Scope = None) -> list[int]:
    """Arah balik `access_user_ids`: OLT mana saja yang dibagikan ke satu user.

    Dipakai checklist OLT di User Management; tabel dan aturannya sama persis
    (`olt_access`), cuma sisi query-nya dibalik. `scope` membatasi hasil
    ke OLT yang boleh dilihat aktor: tanpa itu Admin menerima id OLT
    tenant lain (yang di endpoint lain menjawab 404 untuknya) hanya
    karena user-nya diberi akses ke sana oleh Superadmin.
    """
    stmt = (select(OltAccess.olt_id)
            .join(Olt, Olt.id == OltAccess.olt_id)
            .where(OltAccess.user_id == user_id, Olt.deleted_at.is_(None))
            .order_by(OltAccess.olt_id))
    if scope is not None:
        stmt = stmt.where(OltAccess.olt_id.in_(scope))
    return list((await db.execute(stmt)).scalars().all())

async def set_user_access(db: AsyncSession, user_id: int, olt_ids: list[int]) -> None:
    """Daftar utuh per user (pasangan `set_access` yang per OLT)."""
    await db.execute(delete(OltAccess).where(OltAccess.user_id == user_id))
    for olt_id in dict.fromkeys(olt_ids):
        db.add(OltAccess(olt_id=olt_id, user_id=user_id))

async def owner_name(db: AsyncSession, olt: Olt) -> str:
    return await db.scalar(select(User.full_name).where(User.id == olt.owner_id)) or "—"

async def onu_count_by_status(db: AsyncSession, olt_id: int) -> dict[str, int]:
    """Ringkasan status ONU satu OLT untuk header Detail OLT (PRD 3.4.7)."""
    stmt = (
        select(Onu.status, func.count())
        .where(Onu.olt_id == olt_id, Onu.deleted_at.is_(None))
        .group_by(Onu.status)
    )
    return {status: n for status, n in await db.execute(stmt)}

async def count_by_status(db: AsyncSession, scope: Scope) -> dict[str, int]:
    stmt = (
        select(Olt.status, func.count())
        .where(Olt.deleted_at.is_(None), Olt.is_active.is_(True))
        .group_by(Olt.status)
    )
    return {status: n for status, n in await db.execute(scoped(stmt, Olt.id, scope))}

def last_sync_stmt(scope: Scope):
    """Statement sinkron terakhir ter-scope, satu definisi untuk
    last_sync_at dan subquery skalar status sistem (putaran 96):
    predikatnya tidak boleh menyimpang antara kedua pembaca."""
    stmt = select(func.max(Olt.last_sync_at)).where(Olt.deleted_at.is_(None))
    return scoped(stmt, Olt.id, scope)


async def last_sync_at(db: AsyncSession, scope: Scope):
    return await db.scalar(last_sync_stmt(scope))


async def status_counts_and_last_sync(db: AsyncSession, scope: Scope):
    """(hitungan per status, last_sync_at terbaru) dalam satu query.

    Dashboard menembak count_by_status dan last_sync_at sebagai dua
    query atas himpunan OLT aktif ter-scope yang sama persis. Satu
    GROUP BY status membawa max(last_sync_at) per grup; maksimum
    keseluruhan adalah maksimum dari maksimum grup itu. Himpunannya
    sama dengan gabungan kedua query lama pada scope dashboard
    (_active_scope sudah menyaring is_active; last_sync_at lama tidak
    menambah saringan is_active sendiri)."""
    stmt = (
        select(Olt.status, func.count(), func.max(Olt.last_sync_at))
        .where(Olt.deleted_at.is_(None), Olt.is_active.is_(True))
        .group_by(Olt.status)
    )
    by_status: dict[str, int] = {}
    last_sync = None
    for status, n, group_max in await db.execute(scoped(stmt, Olt.id, scope)):
        by_status[status] = n
        if group_max is not None and (last_sync is None or group_max > last_sync):
            last_sync = group_max
    return by_status, last_sync


async def get_pon_port(db: AsyncSession, olt_id: int, slot: int, port: int) -> PonPort | None:
    stmt = select(PonPort).where(PonPort.olt_id == olt_id, PonPort.slot == slot,
                                 PonPort.port == port)
    return (await db.execute(stmt)).scalar_one_or_none()
