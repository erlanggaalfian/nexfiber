"""Pure queries for olts / pon_ports (PRD repository convention: no business rules)."""

from datetime import UTC, datetime

from sqlalchemy import Integer, String, case, cast, delete, func, literal, or_, select, true, update
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.core.exceptions import OltDeletedDuringJob
from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.core.signal import valid_rx_case
from app.models.job import Job
from app.models.olt import (
    Olt, OltAccess, PonPort, canonical_olt_status)
from app.models.onu import Onu, canonical_onu_status
from app.models.setting import Setting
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


async def exists_active_share(db: AsyncSession, olt_id: int,
                              scope: Scope) -> bool:
    """exists_active yang menahan baris OLT FOR SHARE sampai commit.

    Jalur tulis master (pool/ACL/VoIP, profil kecepatan, VLAN,
    splitter) menilai scope/aktif OLT lalu menulis baris yang
    merujuk OLT itu: cek tanpa kunci adalah TOCTOU (putaran
    298) — OLT bisa dihapus, dinonaktifkan, atau berpindah
    pemilik/akses di antara cek dan commit, dan master lahir
    di bawah OLT yang sudah bukan milik pemanggil. FOR SHARE
    bertabrakan dengan FOR UPDATE jalur hapus/transfer/akses
    OLT, jadi kedua urutan terserialisasi: tulis master yang
    menunggu menilai ulang saringan deleted_at+scope atas
    baris ter-commit terbaru (EvalPlanQual READ COMMITTED)
    dan menjawab 404, sedangkan tulis master yang lebih dulu
    menahan hapus/transfer sampai commit-nya. Sesi
    non-Postgres (fake tes) tidak punya transaksi bersamaan
    dan membaca seperti exists_active."""
    stmt = scoped(
        select(Olt.id).where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    if _is_postgres(db):
        stmt = stmt.with_for_update(read=True)
    return await db.scalar(stmt) is not None


async def lock_olt_ids(db: AsyncSession, olt_ids) -> None:
    """Kunci baris OLT FOR UPDATE terurut id (putaran 298).

    Pengaturan akses terbalik (set_user_access) mengubah
    keanggotaan scope banyak OLT tanpa menyentuh baris OLT-nya,
    jadi cek scope tulis master yang menahan FOR SHARE baris
    OLT tidak terserialisasi terhadap pencabutan akses lewat
    jalur itu. Mengunci baris OLT terdampak (lama + baru)
    sebelum menulis OltAccess membuat pencabutan menunggu
    tulis master yang sedang berjalan dan tulis master yang
    menunggu menilai ulang scope sesudah pencabutan commit.
    Urutan id menaik mencegah deadlock antar pengaturan akses
    bersamaan. Sesi non-Postgres melewati kunci."""
    ids = sorted({int(i) for i in olt_ids})
    if not ids or not _is_postgres(db):
        return
    await db.execute(
        select(Olt.id).where(Olt.id.in_(ids))
        .order_by(Olt.id).with_for_update())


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


async def get_active_identity_with_setting(
        db: AsyncSession, olt_id: int, scope: Scope,
        setting_key: str) -> tuple[int, object, object] | None:
    """(id, created_at, nilai settings) OLT ter-scope satu statement.

    sync_status dipolling 3 detik dan bentuk lama membayar
    statement identitas di atas lalu db.get(Setting) record
    rantainya (putaran 528): baris settings berkunci itu ikut
    lewat outer join, jadi poll-nya satu round trip dan satu
    snapshot. Nilai None berarti baris settings belum ada;
    scope, saringan deleted_at, dan 404-nya sama persis dengan
    get_active_identity. Kunci dipasok pemanggil supaya repo
    tidak tahu format kunci rantai milik service."""
    stmt = scoped(
        select(Olt.id, Olt.created_at, Setting.value)
        .outerjoin(Setting, Setting.key == setting_key)
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    row = (await db.execute(stmt)).first()
    return (row[0], row[1], row[2]) if row is not None else None


# Kolom gerbang aksi OLT (putaran 276 E): pemanggil
# get_olt_for_action hanya menilai keberadaan/is_active lalu
# membaca id, created_at (status_payload sync_all),
# max_onu_per_port (kapasitas PON), uplink_ports (validasi
# set_port_config), dan potret uplink (tab Uplink). Entitas
# penuh ikut men-detoast JSONB cards/settings/capabilities dan
# empat kolom kredensial terenkripsi pada tiap aksi itu,
# padahal tidak satu pun dibaca; kolom driver hanya dimuat
# get_driver_columns saat bacaan live benar-benar berjalan.
_OLT_ACTION_LOAD = (
    Olt.is_active, Olt.created_at, Olt.max_onu_per_port,
    Olt.uplink_ports, Olt.uplink_snapshot, Olt.uplink_snapshot_at,
)

# Kolom gerbang baca OLT (putaran 276 E): pemanggil get_olt_gate
# hanya menilai keberadaan ter-scope lalu membaca id dan
# max_onu_per_port (kapasitas PON); created_at ikut untuk
# pemanggil yang meneruskan cap barisnya.
_OLT_GATE_LOAD = (Olt.is_active, Olt.max_onu_per_port, Olt.created_at)

# Kolom gerbang kartu OLT (putaran 582 A/B): card_reboot hanya
# membaca id dan cards untuk menilai keberadaan slot sebelum
# menjawab 501; entitas penuh ikut menarik kredensial
# terenkripsi dan JSONB settings/capabilities yang tidak dibaca.
_OLT_CARDS_LOAD = (Olt.cards,)

# Kolom pembangun driver (factory.build_driver) + potret uplink
# yang ditulis balik bacaan live: satu-satunya kolom yang
# dibaca _list_interfaces_live dari baris OLT.
_OLT_DRIVER_LOAD = (
    Olt.vendor, Olt.model, Olt.host, Olt.cli_username,
    Olt.cli_password_enc, Olt.cli_protocol, Olt.cli_port,
    Olt.snmp_community_enc, Olt.snmp_port, Olt.snmp_version,
    Olt.cli_enable_password_enc, Olt.is_active,
    Olt.uplink_snapshot, Olt.uplink_snapshot_at,
)


async def get_active_action(db: AsyncSession, olt_id: int,
                            scope: Scope) -> Olt | None:
    """OLT aktif ter-scope bentuk gerbang aksi (_OLT_ACTION_LOAD).

    Scope, saringan deleted_at, dan jawaban 404-nya sama persis
    dengan get_active; pemanggil yang membaca field di luar
    daftar ini tetap memakai get_active."""
    stmt = scoped(
        select(Olt).options(load_only(*_OLT_ACTION_LOAD))
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    return await db.scalar(stmt)


async def get_active_gate(db: AsyncSession, olt_id: int,
                          scope: Scope) -> Olt | None:
    """OLT aktif ter-scope bentuk gerbang baca (_OLT_GATE_LOAD)."""
    stmt = scoped(
        select(Olt).options(load_only(*_OLT_GATE_LOAD))
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    return await db.scalar(stmt)


async def get_active_cards(db: AsyncSession, olt_id: int,
                           scope: Scope) -> Olt | None:
    """OLT aktif ter-scope bentuk gerbang kartu (_OLT_CARDS_LOAD)."""
    stmt = scoped(
        select(Olt).options(load_only(*_OLT_CARDS_LOAD))
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    return await db.scalar(stmt)


def _present(column, label: str):
    """Keberadaan nilai kredensial dinilai di SQL (putaran 584):
    length > 0 cermin bool() Python, jadi bytes/teks kosong dan
    NULL sama-sama tidak ada, tanpa nilai aslinya ikut terpilih."""
    return (func.coalesce(func.length(column), 0) > 0).label(label)


async def get_active_settings(db: AsyncSession, olt_id: int,
                              scope: Scope):
    """Kolom tampilan settings satu OLT aktif ter-scope (putaran 584).

    GET settings dipoll frontend tiap 15 detik; _settings_out
    hanya membaca kolom di bawah plus settings, dan kelima
    kredensialnya hanya untuk penanda has_*/masker. Entitas
    penuh get_active ikut menarik bytes kredensial terenkripsi
    dan JSONB cards/capabilities/uplink yang tidak dibaca.
    Scope, saringan deleted_at, dan 404 pemanggil sama persis
    dengan get_active; jalur tulis settings tetap memakai
    entitas terkunci. Mengembalikan namespace berfield sama
    dengan yang dibaca _settings_out (has_* menggantikan
    kolom kredensialnya)."""
    from types import SimpleNamespace

    stmt = scoped(
        select(
            Olt.id, Olt.name, Olt.host, Olt.vendor, Olt.model,
            Olt.cli_protocol, Olt.cli_port,
            _present(Olt.cli_username, "has_cli_username"),
            _present(Olt.cli_password_enc, "has_cli_password"),
            _present(Olt.cli_enable_password_enc,
                     "has_cli_enable_password"),
            Olt.snmp_version, Olt.snmp_port,
            _present(Olt.snmp_community_enc, "has_snmp_community"),
            _present(Olt.snmp_community_rw_enc,
                     "has_snmp_community_rw"),
            Olt.max_onu_per_port, Olt.software_version,
            Olt.firmware_version, Olt.settings)
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None)),
        Olt.id, scope)
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    return SimpleNamespace(
        id=row[0], name=row[1], host=row[2], vendor=row[3],
        model=row[4], cli_protocol=row[5], cli_port=row[6],
        has_cli_username=row[7], has_cli_password=row[8],
        has_cli_enable_password=row[9], snmp_version=row[10],
        snmp_port=row[11], has_snmp_community=row[12],
        has_snmp_community_rw=row[13], max_onu_per_port=row[14],
        software_version=row[15], firmware_version=row[16],
        settings=row[17])


async def get_driver_columns(db: AsyncSession, olt_id: int) -> Olt | None:
    """Kolom driver + potret uplink satu OLT untuk bacaan live.

    Tanpa scope: pemanggilnya jalur sistem (penyegaran latar
    tab Uplink) atau jalur yang scope-nya sudah dinilai
    get_active_action pada permintaan yang sama. Baris terhapus
    menjawab None seperti pemeriksaan deleted_at pemanggil
    lama; is_active ikut dimuat supaya pemanggil latar tetap
    bisa menolak OLT nonaktif tanpa bacaan kedua."""
    stmt = (select(Olt).options(load_only(*_OLT_DRIVER_LOAD))
            .where(Olt.id == olt_id, Olt.deleted_at.is_(None)))
    return (await db.execute(stmt)).scalar_one_or_none()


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
                                scope: Scope) -> tuple[Olt, str, list[int]] | None:
    """OLT aktif ter-scope + nama pemilik + penerima akses bersama
    dalam satu query (E-12, daftar akses putaran 525 E).

    Detail OLT sebelumnya menembak get_active lalu owner_name sebagai
    query kedua atas baris User yang sama persis lewat PK. Join di sini
    outerjoin tanpa saringan deleted_at, sama seperti owner_name lama:
    pemilik yang ter-soft-delete tetap bernama, dan baris pemilik yang
    benar-benar hilang (tidak mungkin lewat FK) jatuh ke "—".
    access_user_ids ikut di ekor baris lewat subquery array_agg
    berkorelasi yang sama dengan baris Dashboard (putaran 483) dan
    halaman OLT Management (putaran 522): bentuk lama membayar
    access_user_ids terpisah sesudah statement ini pada tiap muat
    Detail OLT Superadmin/pemilik, padahal baris OLT-nya sama.
    Visibilitas daftar per pemanggil tetap dinilai service."""
    stmt = scoped(
        select(Olt, User.full_name, _access_ids_expr())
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
    return row[0], row[1] or "—", list(row[2] or [])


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

    state_only (putaran 273 E, bentuk kolom putaran 296):
    pemanggil yang hanya menilai deleted_at/is_active
    (enqueue, gerbang fase tulis, rantai onboarding) tidak
    perlu menarik entitas Olt utuh — JSONB
    cards/settings/uplink_ports dan bytes kredensial
    terenkripsi ikut ter-detoast pada tiap enqueue berkala
    (beberapa tipe job per menit per OLT) dan tiap kunci fase
    tulis sinkron hanya untuk membaca kolom keadaan.
    SELECT-nya dibatasi ke (id, deleted_at, is_active,
    max_onu_per_port) dan hasilnya Olt transien lepas sesi;
    pemanggil state_only hanya boleh membaca kolom itu.
    Pemanggil yang mengandalkan populate_existing untuk
    menyegarkan instance `olt` yang sudah dimuat (PATCH
    OLT/settings) tetap bentuk penuh."""
    # state_only TIDAK memakai load_only+populate_existing pada
    # entitas (putaran 296): kombinasi itu meracuni instance Olt
    # penuh yang sudah ada di identity map sesi pemanggil —
    # kolom di luar load_only menjadi expired dan loader
    # options-nya menempel, sehingga db.refresh sesudahnya pun
    # hanya memuat tiga kolom itu. Akibat terbukti: authorize
    # ke PON tanpa override max_onus meledak MissingGreenlet
    # saat pon_capacity membaca olt.max_onu_per_port, dan
    # create_olt mengembalikan Olt yang vendor/modelnya tidak
    # bisa dibaca (500 saat serialisasi respons). Bentuk
    # state_only kini membaca kolom keadaan (+ max_onu_per_port
    # untuk pon_capacity authorize) FOR UPDATE lalu
    # mengembalikan Olt transien lepas sesi: identity map
    # pemanggil tidak disentuh sama sekali.
    if state_only:
        stmt = (select(Olt.id, Olt.deleted_at, Olt.is_active,
                       Olt.max_onu_per_port)
                .where(Olt.id == olt_id))

        async def _fetch_state(for_update: bool):
            q = stmt.with_for_update() if for_update else stmt
            row = (await db.execute(q)).first()
            if row is None:
                return None
            return Olt(id=row.id, deleted_at=row.deleted_at,
                       is_active=row.is_active,
                       max_onu_per_port=row.max_onu_per_port)
    else:
        stmt = (select(Olt).where(Olt.id == olt_id)
                .execution_options(populate_existing=True))

        async def _fetch_state(for_update: bool):
            q = stmt.with_for_update() if for_update else stmt
            return await db.scalar(q)
    if timeout_ms is None:
        return await _fetch_state(True), True
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    await db.execute(text(f"SET LOCAL lock_timeout = '{int(timeout_ms)}ms'"))
    try:
        for attempt in range(4):
            try:
                async with db.begin_nested():
                    result = await _fetch_state(True), True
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
            result = await _fetch_state(False), False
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


async def list_active_with_total(db: AsyncSession, scope: Scope, *,
                                 limit: int,
                                 offset: int) -> tuple[list[Olt], int]:
    """Halaman OLT aktif + total satu statement (putaran 321
    E321-3, sisa B319-1)."""
    ids = scoped(
        select(Olt.id).where(Olt.deleted_at.is_(None))
        .order_by(Olt.name, Olt.id), Olt.id, scope)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = (
        select(Olt, total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page, true())
        .outerjoin(Olt, Olt.id == page.c.id)
        .options(load_only(*_OLT_OUT_LOAD))
        .order_by(Olt.name, Olt.id)
    )
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [olt for olt, _t in rows if olt is not None], total


def _row_search_filter(search: str | None):
    """Saringan pencarian baris OLT (nama/host/model): satu
    definisi untuk baris, total, dan halaman+total (putaran
    321 E321-3; bentuk lama menyalinnya tiga kali)."""
    if not search:
        return None
    like = like_contains(search.strip())
    return or_(Olt.name.ilike(like, escape="\\"),
               cast(Olt.host, String).ilike(like, escape="\\"),
               Olt.model.ilike(like, escape="\\"))

def _access_ids_expr(access_viewer_id: int | None = None,
                     include_access: bool = True):
    """Daftar penerima akses bersama satu baris OLT sebagai
    subquery array_agg berkorelasi (putaran 483 E).

    Saringan dan urutannya sama persis dengan access_map:
    penerima aktif, belum terhapus, peran manager, urut
    user_id. Tanpa penerima hasilnya NULL (array_agg atas
    himpunan kosong), dibaca pemanggil sebagai daftar kosong.
    Visibilitas per pemanggil (Superadmin/pemilik saja) tetap
    dinilai service; ekspresi ini hanya membawa datanya dalam
    statement baris yang sama.

    Visibilitas itu juga menggerbangi penilaiannya (putaran
    601): daftar ini hanya ditampilkan ke Superadmin dan
    pemilik, jadi untuk pemanggil tanpa visibilitas apa pun
    (include_access=False, role User) subquery-nya tidak ikut
    statement dan ekor barisnya literal NULL yang dibaca
    daftar kosong yang sama seperti buangan service
    sebelumnya; untuk Admin (access_viewer_id terisi) subquery
    hanya dinilai cabang CASE baris miliknya, CASE Postgres
    malas menilai cabang yang tidak terpilih. Tanpa kedua
    argumen (Superadmin/pemanggil lama) perilaku lama utuh."""
    if not include_access:
        return literal(None, type_=ARRAY(Integer)).label("access_user_ids")
    recipient = aliased(User)
    subquery = (
        select(func.array_agg(
            aggregate_order_by(OltAccess.user_id, OltAccess.user_id)))
        .select_from(OltAccess)
        .join(recipient, recipient.id == OltAccess.user_id)
        .where(OltAccess.olt_id == Olt.id,
               recipient.deleted_at.is_(None),
               recipient.is_active.is_(True),
               recipient.role.in_(("superadmin", "admin")))
        .correlate(Olt)
        .scalar_subquery())
    if access_viewer_id is not None:
        return case(
            (Olt.owner_id == access_viewer_id, subquery),
            else_=None).label("access_user_ids")
    return subquery.label("access_user_ids")


async def list_rows(db: AsyncSession, scope: Scope, search: str | None = None,
                    onu_counts: dict[int, tuple[int, int, int]] | None = None,
                    limit: int | None = None, offset: int = 0,
                    access_viewer_id: int | None = None,
                    include_access: bool = True):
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
    Jalur Dashboard juga membawa access_user_ids di ekor baris
    (putaran 483 E): bentuk lama membayar query access_map
    terpisah pada tiap polling dashboard hanya untuk daftar
    itu, padahal subquery berkorelasinya menumpang statement
    baris yang sama. Halaman OLT Management menyusul di
    list_rows_with_total (putaran 522 E).
    """
    owner = aliased(User)
    if onu_counts is not None:
        stmt = (
            select(Olt, owner.full_name,
                   _access_ids_expr(access_viewer_id, include_access))
            .options(load_only(
                *_OLT_OUT_LOAD, Olt.cpu_pct, Olt.ram_pct, Olt.temperature_c))
            .join(owner, Olt.owner_id == owner.id)
            .where(Olt.deleted_at.is_(None))
            .order_by(Olt.name, Olt.id)
        )
        search_filter = _row_search_filter(search)
        if search_filter is not None:
            stmt = stmt.where(search_filter)
        if limit is not None:
            stmt = stmt.limit(limit).offset(offset)
        elif offset:
            stmt = stmt.offset(offset)
        return [(olt, owner_name, *onu_counts.get(olt.id, (0, 0, 0)),
                 list(access_ids or []))
                for olt, owner_name, access_ids
                in await db.execute(scoped(stmt, Olt.id, scope))]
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
    search_filter = _row_search_filter(search)
    if search_filter is not None:
        stmt = stmt.where(search_filter)
    if limit is not None:
        stmt = stmt.limit(limit).offset(offset)
    elif offset:
        stmt = stmt.offset(offset)
    return [tuple(row) for row in await db.execute(scoped(stmt, Olt.id, scope))]


async def count_rows(db: AsyncSession, scope: Scope,
                     search: str | None = None) -> int:
    """Total baris list_rows ter-scope+tercari (putaran 296):
    join owner yang sama dengan statement baris supaya total
    tidak pernah menyimpang dari halaman yang ditampilkan."""
    owner = aliased(User)
    stmt = (
        select(func.count()).select_from(Olt)
        .join(owner, Olt.owner_id == owner.id)
        .where(Olt.deleted_at.is_(None))
    )
    search_filter = _row_search_filter(search)
    if search_filter is not None:
        stmt = stmt.where(search_filter)
    return int(await db.scalar(scoped(stmt, Olt.id, scope)) or 0)


async def list_rows_with_total(db: AsyncSession, scope: Scope,
                               search: str | None = None, *,
                               limit: int,
                               offset: int,
                               access_viewer_id: int | None = None,
                               include_access: bool = True
                               ) -> tuple[list[tuple], int]:
    """Halaman baris OLT + total satu statement (putaran 321
    E321-3, sisa B319-1): join owner dan saringan pencarian
    yang sama dengan list_rows/count_rows; agregasi ONU hanya
    atas OLT halaman. access_user_ids ikut di ekor baris
    (putaran 522 E, pola Dashboard putaran 483): bentuk lama
    membayar access_map terpisah sesudah statement halaman
    untuk daftar itu, sehingga service juga menahan snapshot
    REPEATABLE READ hanya supaya kedua statement sejalan.
    Satu statement ini snapshotnya sendiri; visibilitas
    daftar per pemanggil tetap dinilai service."""
    owner = aliased(User)
    ids = scoped(
        select(Olt.id)
        .join(owner, Olt.owner_id == owner.id)
        .where(Olt.deleted_at.is_(None))
        .order_by(Olt.name, Olt.id), Olt.id, scope)
    search_filter = _row_search_filter(search)
    if search_filter is not None:
        ids = ids.where(search_filter)
    page = ids.limit(limit).offset(offset).cte("page")
    total_cte = (select(func.count().label("n"))
                 .select_from(ids.subquery()).cte("total"))
    stmt = (
        select(Olt, owner.full_name,
               func.count(Onu.olt_id),
               func.count().filter(Onu.status == "online"),
               func.count().filter(Onu.status == "los"),
               _access_ids_expr(access_viewer_id, include_access),
               total_cte.c.n)
        .select_from(total_cte)
        .outerjoin(page, true())
        .outerjoin(Olt, Olt.id == page.c.id)
        .options(load_only(
            *_OLT_OUT_LOAD, Olt.cpu_pct, Olt.ram_pct, Olt.temperature_c))
        .outerjoin(owner, Olt.owner_id == owner.id)
        .outerjoin(Onu, (Onu.olt_id == Olt.id) & Onu.deleted_at.is_(None))
        .group_by(Olt.id, owner.full_name, total_cte.c.n)
        .order_by(Olt.name, Olt.id)
    )
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    total = int(rows[0][-1] or 0)
    return [(tuple(r[:5]) + (list(r[5] or []),))
            for r in rows if r[0] is not None], total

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

def _pon_aggregate_columns():
    """Kolom agregat baris PON: satu definisi untuk daftar
    ter-scope, daftar polos, dan baca-balik satu PON supaya
    hitungan dan rata-rata tidak menyimpang antarpermukaan."""
    # Kapasitas efektif per PON untuk hitungan indeks terpakai:
    # coalesce yang sama dengan pon_capacity/_pon_index_full
    # (override max_onus menang atas default OLT).
    capacity = func.coalesce(PonPort.max_onus, Olt.max_onu_per_port)
    return (
        func.count(Onu.pon_port_id),
        func.count().filter(Onu.status == "online"),
        # Rata-rata hanya dari bacaan sah (-40..0): artefak lama
        # >= 0 atau di bawah lantai sentinel tidak boleh menarik
        # rata-rata PON (satu definisi core.signal.valid_rx_dbm).
        func.avg(valid_rx_case(Onu.rx_power_dbm)),
        # Indeks 1..capacity terpakai (putaran 280): hitungan
        # persis gerbang _pon_index_full, bukan onu_count
        # mentah yang ikut menghitung indeks di atas capacity
        # dan baris tanpa indeks.
        func.count().filter(
            (Onu.onu_index >= 1) & (Onu.onu_index <= capacity)))


def _pon_ports_stmt(olt_id: int, slot: int | None = None,
                    port: int | None = None):
    """Statement baris PON + hitungan ONU/online + rata-rata Rx.

    Satu definisi untuk list_pon_ports (semua PON satu OLT) dan
    pon_port_row (satu PON): hitungan dan rata-rata tidak boleh
    menyimpang antara daftar dan baca-balik satu baris."""
    stmt = (
        select(PonPort, *_pon_aggregate_columns())
        .join(Olt, Olt.id == PonPort.olt_id)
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


def _pon_row(pon, count, online, avg, used) -> tuple[PonPort, int, int, float | None, int]:
    return (pon, count, online, float(avg) if avg is not None else None,
            int(used or 0))


async def list_pon_ports(db: AsyncSession, olt_id: int) -> list[tuple[PonPort, int, int, float | None, int]]:
    """Baris PON satu OLT + hitungan ONU/online + rata-rata Rx.

    Satu LEFT JOIN + GROUP BY menggantikan tiga subquery skalar
    berkorelasi per baris PON (alasan sama dengan list_rows). avg()
    mengabaikan NULL, jadi rata-rata Rx sama dengan bentuk lama yang
    memfilter rx IS NOT NULL; PON tanpa ONU aktif tetap muncul dengan
    hitungan 0 dan rata-rata None.
    """
    return [_pon_row(*row) for row in await db.execute(_pon_ports_stmt(olt_id))]


async def list_pon_ports_scoped(
        db: AsyncSession, olt_id: int,
        scope: Scope) -> tuple[int, list] | None:
    """(max_onu_per_port, baris PON) OLT ter-scope, satu statement.

    Daftar PON endpoint sebelumnya membayar gerbang
    get_olt_gate terpisah (keberadaan/scope + max_onu_per_port
    saja yang dibaca) lalu agregat list_pon_ports, padahal
    agregatnya sudah men-join baris OLT yang sama untuk coalesce
    kapasitas (putaran 537 E). Outer join dari Olt membawa
    gerbangnya: tanpa baris = OLT hilang/di luar scope/
    ter-soft-delete (404 pemanggil, saringan sama persis dengan
    get_active_gate), baris ber-PonPort NULL = OLT sah tanpa PON
    (daftar kosong), sisanya baris PON beragregat yang sama
    dengan list_pon_ports. Satu snapshot juga menutup celah OLT
    terhapus/dicabut aksesnya di antara gerbang dan agregat lama
    yang tetap menyajikan daftarnya."""
    stmt = scoped(
        select(Olt.max_onu_per_port, PonPort,
               *_pon_aggregate_columns())
        .select_from(Olt)
        .outerjoin(PonPort, PonPort.olt_id == Olt.id)
        .outerjoin(Onu, (Onu.pon_port_id == PonPort.id)
                   & Onu.deleted_at.is_(None))
        .where(Olt.id == olt_id, Olt.deleted_at.is_(None))
        .group_by(Olt.id, Olt.max_onu_per_port, PonPort.id)
        .order_by(PonPort.slot, PonPort.port),
        Olt.id, scope)
    rows = list(await db.execute(stmt))
    if not rows:
        return None
    return rows[0][0], [_pon_row(*row[1:]) for row in rows
                         if row[1] is not None]


async def pon_port_row(db: AsyncSession, olt_id: int, slot: int,
                       port: int) -> tuple[PonPort, int, int, float | None, int] | None:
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


def _fold_pon_status_rows(rows) -> tuple[list[tuple[PonPort, int, int, float | None, int]], dict[str, int]]:
    """Lipat baris GROUP BY (PON, status) menjadi baris PON + hitungan status.

    Baris masukan: (pon, status, n, rx_sum, rx_n, used) — rx_sum/rx_n
    hanya dari bacaan Rx sah, jadi rata-rata PON = rx_sum/rx_n persis
    seperti avg() pada list_pon_ports; used adalah hitungan indeks
    1..capacity per kelompok status, dijumlahkan antarstatus sama
    seperti hitungan totalnya (putaran 280). PON tanpa ONU aktif
    muncul sekali dengan status None dan n=0 (LEFT JOIN): ia masuk
    daftar PON dengan hitungan 0 dan tidak menyumbang status apa
    pun. Urutan PON mengikuti kemunculan pertama barisnya (query
    mengurutkan slot/port)."""
    order: list[int] = []
    acc: dict[int, list] = {}
    by_status: dict[str, int] = {}
    for pon, status, n, rx_sum, rx_n, used in rows:
        entry = acc.get(pon.id)
        if entry is None:
            entry = acc[pon.id] = [pon, 0, 0, 0.0, 0, 0]
            order.append(pon.id)
        n = int(n or 0)
        entry[1] += n
        entry[5] += int(used or 0)
        if status == "online":
            entry[2] += n
        if rx_n:
            entry[3] += float(rx_sum or 0)
            entry[4] += int(rx_n)
        if status is not None and n:
            # Status asing menjadi unknown seperti dashboard
            # (putaran 353 B353-1): kunci mentahnya membuat
            # kategori sah Detail OLT tidak menjumlah ke
            # onu_count dan dua permukaan tidak sepakat.
            status = canonical_onu_status(status)
            by_status[status] = by_status.get(status, 0) + n
    pon_rows = [
        (acc[pid][0], acc[pid][1], acc[pid][2],
         acc[pid][3] / acc[pid][4] if acc[pid][4] else None,
         acc[pid][5])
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
    valid_rx = valid_rx_case(Onu.rx_power_dbm)
    # Hitungan indeks terpakai per kelompok status, definisi sama
    # dengan _pon_ports_stmt (putaran 280).
    capacity = func.coalesce(PonPort.max_onus, Olt.max_onu_per_port)
    stmt = (
        select(PonPort, Onu.status, func.count(Onu.pon_port_id),
               func.sum(valid_rx), func.count(valid_rx),
               func.count().filter(
                   (Onu.onu_index >= 1) & (Onu.onu_index <= capacity)))
        .join(Olt, Olt.id == PonPort.olt_id)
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
    by_status: dict[str, int] = {}
    for status, n in await db.execute(stmt):
        status = canonical_onu_status(status)
        by_status[status] = by_status.get(status, 0) + n
    return by_status

async def count_by_status(db: AsyncSession, scope: Scope) -> dict[str, int]:
    stmt = (
        select(Olt.status, func.count())
        .where(Olt.deleted_at.is_(None), Olt.is_active.is_(True))
        .group_by(Olt.status)
    )
    by_status: dict[str, int] = {}
    for status, n in await db.execute(scoped(stmt, Olt.id, scope)):
        status = canonical_olt_status(status)
        by_status[status] = by_status.get(status, 0) + n
    return by_status

def last_sync_stmt(scope: Scope):
    """Statement sinkron terakhir ter-scope, satu definisi untuk
    last_sync_at dan subquery skalar status sistem (putaran 96):
    predikatnya tidak boleh menyimpang antara kedua pembaca.

    Hanya OLT aktif (putaran 439): OLT nonaktif tidak dipoll lagi,
    jadi cap sinkron terakhirnya membeku dan tidak boleh membuat
    last_poll_at status sistem tampak segar sementara armada aktif
    sudah lama tidak tersinkron, selaras last_poll_at dashboard
    yang hanya menilai OLT aktif. Pemanggil ber-scope _active_scope
    tidak berubah hasilnya; pemanggil ber-scope_olt_ids polos
    (status sistem) kini menilai himpunan yang sama.

    Cap masa depan tidak ikut maksimum (putaran 487, pola
    heartbeat putaran 426): jam yang melompat mundur sesudah
    sinkron membuat satu cap selalu memenangkan agregat sampai
    cap itu lewat, mengklaim polling yang belum terjadi."""
    stmt = select(func.max(Olt.last_sync_at)).where(
        Olt.deleted_at.is_(None), Olt.is_active.is_(True),
        Olt.last_sync_at <= datetime.now(UTC))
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
    (keduanya menyaring is_active sendiri sejak putaran 439).
    Cap masa depan dikeluarkan dari maksimum grup (putaran 487,
    sama dengan last_sync_stmt) tanpa menyaring hitungan status:
    maksimum bersyarat, bukan WHERE, supaya grup ber-cap masa
    depan tetap terhitung dan cap sah grup yang sama tetap
    terbaca."""
    stmt = (
        select(Olt.status, func.count(),
               func.max(case(
                   (Olt.last_sync_at <= datetime.now(UTC),
                    Olt.last_sync_at))))
        .where(Olt.deleted_at.is_(None), Olt.is_active.is_(True))
        .group_by(Olt.status)
    )
    by_status: dict[str, int] = {}
    last_sync = None
    for status, n, group_max in await db.execute(scoped(stmt, Olt.id, scope)):
        status = canonical_olt_status(status)
        by_status[status] = by_status.get(status, 0) + n
        if group_max is not None and (last_sync is None or group_max > last_sync):
            last_sync = group_max
    return by_status, last_sync


async def get_pon_port(db: AsyncSession, olt_id: int, slot: int, port: int) -> PonPort | None:
    stmt = select(PonPort).where(PonPort.olt_id == olt_id, PonPort.slot == slot,
                                 PonPort.port == port)
    return (await db.execute(stmt)).scalar_one_or_none()
