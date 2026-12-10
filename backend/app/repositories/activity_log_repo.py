"""activity_logs: insert helper + read query for Logs page (PRD 3.4.15).
raw_command/raw_output are mandatory for every OLT write (PRD 4.3/4.6) — this is the one
place that enforces that at the code level.
"""

import ipaddress
from datetime import UTC, datetime

from sqlalchemy import and_, any_, func, literal, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.like import like_contains
from app.core.rbac import Scope, scoped
from app.models.activity_log import ActivityLog
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.user import User

#: Aksi rutin otomatis yang keberhasilannya tidak disimpan
#: (keputusan pemilik 2026-12-08: log hanya menyimpan yang
#: penting). read_ip_host berjalan tiap Detail ONU dibuka,
#: refresh_detail dan tr069_refresh adalah muat ulang panel,
#: save_config adalah simpan berkala job terjadwal; keempatnya
#: membanjiri Riwayat ONU dengan baris tanpa nilai audit
#: (ONU 7000: 164 baris, semuanya read_ip_host). Kegagalan
#: aksi apa pun tetap disimpan, dan bacaan diagnostik eksplisit
#: operator (onu.read_status/running/software) tetap disimpan
#: sebagai jejak akses siapa membuka apa.
ROUTINE_SUCCESS_ACTIONS = frozenset({
    "onu.read_ip_host",
    "onu.refresh_detail",
    "onu.tr069_refresh",
    "olt.save_config",
})


def is_routine_success(action: str, success: bool) -> bool:
    """Sukses rutin yang tidak layak masuk activity_logs."""
    return bool(success) and action in ROUTINE_SUCCESS_ACTIONS


async def log_activity(
    db: AsyncSession,
    *,
    action: str,
    entity_type: str,
    success: bool,
    entity_id: str | None = None,
    user_id: int | None = None,
    job_id: int | None = None,
    olt_id: int | None = None,
    onu_id: int | None = None,
    raw_command: str | None = None,
    raw_output: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    ip_address: str | None = None,
    flush: bool = True,
) -> None:
    # Gerbang penting: sukses rutin otomatis tidak disimpan
    # (ROUTINE_SUCCESS_ACTIONS). Kegagalan selalu disimpan.
    if is_routine_success(action, success):
        return
    # Pertahanan berlapis (D15): redaksi di titik simpan juga, bukan
    # hanya di driver, supaya jalur mana pun yang meneruskan
    # raw_command/raw_output mentah tidak menyimpan kredensial ke
    # activity_logs (yang ikut backup 365 hari).
    from app.drivers.errors import redact_secrets
    from app.services.job_service import scrub_payload_secrets

    # before/after adalah dict bebas dari pemanggil: pemanggil
    # hari ini menyaring field rahasianya sendiri (SECRET_FIELDS
    # OLT, penanda [REDACTED] user), tetapi titik simpan yang
    # sama wajib menutup kelasnya supaya pemanggil masa depan
    # yang meneruskan dict mentah tidak menyimpan kredensial ke
    # activity_logs (ikut backup 365 hari). Sensor yang sama
    # dengan payload job: nilai kunci rahasia menjadi None,
    # struktur dan kunci lain utuh (putaran 131 D4).
    before = scrub_payload_secrets(before)
    after = scrub_payload_secrets(after)

    db.add(
        ActivityLog(
            created_at=datetime.now(UTC),
            action=action,
            entity_type=entity_type,
            entity_id=_bounded_entity_id(entity_id),
            success=success,
            user_id=user_id,
            job_id=job_id,
            olt_id=olt_id,
            onu_id=onu_id,
            raw_command=redact_secrets(raw_command) if raw_command else raw_command,
            raw_output=redact_secrets(raw_output) if raw_output else raw_output,
            before=before,
            after=after,
            ip_address=_valid_ip(ip_address),
        )
    )
    # flush=False untuk penulis massal (sapuan stale-release):
    # redaksi dan batas entity_id tetap per baris di sini, tetapi
    # INSERT-nya satu flush di akhir loop pemanggil (putaran 121).
    if flush:
        await db.flush()


async def log_adopted_onus(
    db: AsyncSession,
    *,
    olt_id: int,
    adopted: list[tuple[int, str]],
    created_at: datetime,
) -> None:
    """Catat otorisasi adopsi massal: satu baris onu.authorize
    per ONU yang baru diadopsi sinkron device.

    Tanpa ini History ONU hasil adopsi onboarding kosong dari
    peristiwa terpentingnya (ONU 7000 terotorisasi 07 Des
    09:36 tanpa satu pun baris authorize, keputusan pemilik
    2026-12-08: log tampilkan, simpan yang penting saja).
    after.source membedakan adopsi device dari otorisasi
    operator lewat Authorize. INSERT massal per 500 baris
    seperti INSERT adopsi ONU-nya sendiri."""
    if not adopted:
        return
    from sqlalchemy import insert as _insert

    rows = [
        dict(
            created_at=created_at,
            action="onu.authorize",
            entity_type="onu",
            entity_id=_bounded_entity_id(str(onu_id)),
            success=True,
            olt_id=olt_id,
            onu_id=onu_id,
            after={"source": "adopsi", "serial_number": serial},
        )
        for onu_id, serial in adopted
    ]
    for _start in range(0, len(rows), 500):
        await db.execute(_insert(ActivityLog).values(rows[_start:_start + 500]))


def _bounded_entity_id(entity_id: str | None) -> str | None:
    """entity_id dibatasi lebar kolom String(50) di titik simpan.

    Satu-satunya sumber entity_id yang bisa lebih panjang adalah
    username percobaan login user tak dikenal (skema login sah
    sampai 64 karakter): tanpa batas ini insert log meledak
    StringDataRightTruncation dan login menjawab 500, bukan 401.
    Username utuh tetap tercatat pemanggil di after.username."""
    if entity_id is None:
        return None
    return str(entity_id)[:50]


def _valid_ip(ip_address: str | None) -> str | None:
    """Hanya IP yang benar-benar terparse yang masuk kolom INET.

    Request tanpa client diteruskan router sebagai "-" dan nilai
    mentah lain apa pun tidak boleh meledakkan insert log sebagai
    galat sintaks inet; IP tidak sah dicatat sebagai tidak ada."""
    if not ip_address:
        return None
    try:
        return str(ipaddress.ip_address(ip_address))
    except ValueError:
        return None


def _category_condition(category: str):
    """Filter kategori: equality pada kolom generated `category`.

    Kategori dihitung Postgres dari action (CATEGORY_CASE_SQL di
    models/activity_log, migrasi e2130a000016), cermin persis
    `category_of`, jadi aksi baru otomatis masuk kategori yang
    benar tanpa daftar statis, dan filter bisa seek indeks
    (category, created_at, id). Bentuk sebelumnya (kondisi LIKE
    '%.delete'/'olt.%' di sini) memindai tiap partisi lalu
    mengurutkan, dan menyimpang dari category_of untuk aksi tanpa
    titik persis "olt"/"user". Nilai kategori tidak dikenal tidak
    sampai ke sini: router membatasinya ke Literal LogCategory
    (422), dan equality atas nilai asing jujur menghasilkan nol
    baris alih-alih melempar ValueError 500."""
    return ActivityLog.category == category


def _apply_filters(stmt, *, q, olt_id, user_id, actions, category, since, until, success=None):
    if q:
        like = like_contains(q)
        # Cabang username/serial sebagai subquery atas kolom FK
        # activity_logs sendiri, bukan ILIKE atas tabel hasil join:
        # bentuk join memaksa join users/onus ke SETIAP baris log
        # sebelum filter bisa menilai. Bentuknya = ANY (ARRAY
        # (SELECT ...)) (putaran 252 E), bukan IN (SELECT ...) dan
        # bukan ANY (SELECT ...) polos: activity_logs berpartisi
        # bulanan dan Postgres menempelkan hashed SubPlan ke SETIAP
        # pemindaian partisi untuk kedua bentuk polos itu, sehingga
        # subquery serial (Bitmap Heap Scan onus 1.180 baris untuk
        # '%HWTC%') dieksekusi ulang 13 partisi x 2 CTE
        # (halaman+total) per pencarian. EXPLAIN produksi
        # 2026-12-10 putaran 252 membuktikan bentuk ANY polos
        # putaran 249 masih hashed SubPlan loops=13 (142,7 ms jit
        # mati, 679 ms jit hidup dengan JIT 494 ms karena biaya
        # rencana melewati jit_above_cost); ARRAY (SELECT ...)
        # menjadi InitPlan loops=1 per CTE dan bentuk yang sama
        # menjawab 26-43 ms tanpa JIT, total dan halaman identik
        # (512 cocok, selisih halaman 0). Semantik sama persis
        # dengan IN: himpunan kosong berarti tidak cocok,
        # user_id/onu_id NULL menghasilkan NULL (bukan cocok), dan
        # baris ONU ter-soft-delete tetap ikut (subquery tidak
        # menyaring deleted_at, seperti join lama).
        stmt = stmt.where(or_(
            ActivityLog.action.ilike(like, escape="\\"),
            ActivityLog.entity_id.ilike(like, escape="\\"),
            ActivityLog.user_id == any_(func.array(
                select(User.id).where(
                    User.username.ilike(like, escape="\\")).scalar_subquery())),
            ActivityLog.onu_id == any_(func.array(
                select(Onu.id).where(
                    Onu.serial_number.ilike(like, escape="\\")).scalar_subquery())),
        ))
    # is not None, bukan truthiness: id 0/negatif dari pemanggil
    # repository langsung sebelumnya dilewati diam-diam sehingga
    # filter yang diminta tidak diterapkan (service kini menolaknya
    # 422 lebih dulu; repository tetap jujur berdiri sendiri).
    if olt_id is not None:
        stmt = stmt.where(ActivityLog.olt_id == olt_id)
    if user_id is not None:
        stmt = stmt.where(ActivityLog.user_id == user_id)
    if actions:
        stmt = stmt.where(ActivityLog.action.in_(actions))
    if category is not None:
        stmt = stmt.where(_category_condition(category))
    if since is not None:
        stmt = stmt.where(ActivityLog.created_at >= since)
    if until is not None:
        stmt = stmt.where(ActivityLog.created_at <= until)
    if success is not None:
        stmt = stmt.where(ActivityLog.success.is_(success))
    return stmt


#: Batas karakter raw per field pada daftar log (halaman Logs): daftar
#: hanya menampilkan raw pada dialog satu log terpilih, jadi membawa
#: transkrip utuh (TEXT tanpa batas, bisa berukuran KB sampai MB per
#: baris) untuk 200 baris adalah payload mubazir. Daftar membawa
#: kepala teks sebatas ini (+1 untuk mendeteksi pemotongan); teks
#: utuh diambil per id lewat get_by_id.
RAW_LIST_LIMIT = 4000
#: Batas karakter raw per field pada detail satu log: cukup untuk
#: transkrip running-config interface terpanjang yang tercatat,
#: tetap terbatas supaya satu baris rusak tidak membanjiri respons.
RAW_DETAIL_LIMIT = 100_000


def _display_columns(raw_limit: int):
    # raw_limit <= 0 = mode ramping (dashboard): kolom raw tidak
    # disentuh sama sekali selain penanda has_raw, karena ActivityFeed
    # tidak pernah menampilkan raw. Mode daftar/detail mengambil
    # substr sebatas raw_limit+1 di SQL, bukan teks utuh lalu dipotong
    # di Python, supaya transfer DB->API ikut terbatas.
    if raw_limit and raw_limit > 0:
        cmd_head = func.substr(
            ActivityLog.raw_command, 1, raw_limit + 1).label("raw_command_head")
        out_head = func.substr(
            ActivityLog.raw_output, 1, raw_limit + 1).label("raw_output_head")
    else:
        cmd_head = literal(None).label("raw_command_head")
        out_head = literal(None).label("raw_output_head")
    has_raw = or_(
        func.coalesce(func.length(ActivityLog.raw_command), 0) > 0,
        func.coalesce(func.length(ActivityLog.raw_output), 0) > 0,
    ).label("has_raw")
    return (ActivityLog, User.username, Olt.name, Onu.serial_number,
            cmd_head, out_head, has_raw)


def _display_options():
    # Hanya kolom yang dibaca _row (LogRow): entitas penuh ikut
    # menarik JSONB before/after (potret perubahan, bisa besar)
    # serta ip_address/user_agent per baris pada tiap halaman Logs
    # dan aktivitas terbaru Dashboard, tanpa satu pun dibaca.
    # raw_command/raw_output TIDAK di-load_only: nilainya datang
    # sebagai kolom substr di atas, entitasnya tetap ramping.
    return load_only(
        ActivityLog.created_at, ActivityLog.action, ActivityLog.category,
        ActivityLog.olt_id, ActivityLog.onu_id, ActivityLog.entity_type,
        ActivityLog.entity_id, ActivityLog.success)


def _join_display(stmt):
    """Join nama tampilan (aktor, OLT, serial ONU) ke ActivityLog
    yang sudah ter-join di stmt: satu definisi untuk daftar,
    detail, dan bentuk CTE halaman+total."""
    return (stmt.outerjoin(User, User.id == ActivityLog.user_id)
            .outerjoin(Olt, Olt.id == ActivityLog.olt_id)
            .outerjoin(Onu, Onu.id == ActivityLog.onu_id))


def _base(raw_limit: int = RAW_LIST_LIMIT):
    return _join_display(
        select(*_display_columns(raw_limit)).options(_display_options()))


def _scoped_logs(stmt, scope: Scope, viewer_id: int | None):
    """Scope log dengan pengecualian non-OLT yang aman.

    Sebelumnya `scoped()` memakai `olt_id IN scope`, sehingga semua baris
    `olt_id IS NULL` (user.*, master data, graph_data) hilang untuk
    non-Superadmin — Admin bahkan tidak melihat log aksinya sendiri di sana.
    Aturan baru, bila viewer_id diketahui: baris OLT tetap harus dalam scope,
    TAPI baris tanpa OLT hanya terlihat bila aktornya adalah viewer sendiri.
    Itu tidak membocorkan log tenant lain (nama zone/user Admin lain tetap
    tersembunyi), karena kepemilikan master data tidak tersimpan di baris log
    sehingga satu-satunya klaim kepemilikan yang bisa dibuktikan adalah
    user_id aktor itu sendiri. Bila viewer_id tidak diberikan (pemanggil lama),
    perilaku lama dipertahankan supaya tidak ada perubahan diam-diam.
    CATATAN PENGKABELAN (diperbarui): activity_log_service.py SUDAH meneruskan
    viewer_id=user.id sejak verifikasi gabungan putaran sebelumnya, jadi aturan
    baru ini AKTIF di API — komentar lama yang menyebutnya belum aktif sudah
    tidak berlaku.
    """
    if scope is None:
        return stmt
    in_scope = ActivityLog.olt_id.in_(scope)
    if viewer_id is not None:
        return stmt.where(or_(in_scope, and_(ActivityLog.olt_id.is_(None),
                                             ActivityLog.user_id == viewer_id)))
    return stmt.where(in_scope)


async def search(db: AsyncSession, scope: Scope, *, q: str | None, olt_id: int | None,
                 user_id: int | None, actions: list[str] | None = None,
                 category: str | None = None, since: datetime | None = None,
                 until: datetime | None = None, page: int = 1, size: int = 50,
                 viewer_id: int | None = None, success: bool | None = None,
                 count_total: bool = True,
                 include_raw: bool = True) -> tuple[list, int]:
    filters = dict(q=q, olt_id=olt_id, user_id=user_id, actions=actions, category=category,
                   since=since, until=until, success=success)

    def _filtered(stmt):
        # Filter dan scope satu definisi untuk CTE halaman dan CTE
        # total: keduanya menilai himpunan yang sama persis, jadi
        # total tidak pernah menyimpang dari halaman yang ditampilkan.
        return _scoped_logs(_apply_filters(stmt, **filters), scope, viewer_id)

    # Halaman+total bentuk CTE satu statement (pola jobs putaran
    # 117 dan Configured putaran 150), bukan window count.
    # WindowAgg di atas Merge Append partisi activity_logs membaca
    # SELURUH himpunan terfilter secara serial sebelum LIMIT bisa
    # berhenti: terukur produksi 2026-12-08, /api/logs?size=50
    # panggilan pertama sesudah deploy 4.674 ms lalu 40 ms hangat,
    # karena sentuhan seluruh himpunan itu membayar buffer dingin
    # semua partisi. CTE halaman berhenti di LIMIT pada partisi
    # terbaru (hanya kolom indeks id + created_at), CTE total
    # count() murni bisa dijawab Partial Aggregate paralel atas
    # partisi dengan penalaan yang sama seperti count jobs/stats,
    # dan join tampilan hanya menyentuh <= size baris lewat PK
    # komposit (id, created_at). Halaman kosong pada offset berapa
    # pun tetap membawa total lewat LEFT JOIN dari CTE total (satu
    # baris berlog NULL), jadi tidak ada statement count cadangan.
    # count_total=False: pemanggil hanya butuh baris halaman ini
    # (dashboard: 10 aktivitas terbaru), jadi CTE total dan
    # penalaannya dilewati dan CTE halaman berhenti tepat di
    # LIMIT. Total yang dikembalikan 0 berarti "tidak dihitung" —
    # pemanggil yang menampilkan total wajib membiarkan
    # count_total=True.
    page_cte = (_filtered(
        select(ActivityLog.id, ActivityLog.created_at)
        .select_from(ActivityLog))
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
        .offset((page - 1) * size).limit(size)
        .cte("page"))
    raw_limit = RAW_LIST_LIMIT if include_raw else 0
    if not count_total:
        stmt = (_join_display(
                    select(*_display_columns(raw_limit))
                    .options(_display_options())
                    .join(page_cte, and_(
                        ActivityLog.id == page_cte.c.id,
                        ActivityLog.created_at == page_cte.c.created_at)))
                .order_by(ActivityLog.created_at.desc(),
                          ActivityLog.id.desc()))
        rows = list(await db.execute(stmt))
        return [tuple(r[:7]) for r in rows], 0
    # CTE total adalah count eksak atas tabel berpartisi retensi
    # 365 hari: penalaan paralel lokal transaksi yang sama dengan
    # count jobs dan stats graph (core.db) membuat planner
    # memilih Partial Aggregate paralel untuk pemindaian besar,
    # sedangkan CTE halaman tetap pemindaian indeks LIMIT serial
    # karena planner tidak memparalelkan jalur LIMIT pendek itu.
    from app.core.db import set_parallel_scan_tuning

    await set_parallel_scan_tuning(db)
    total_cte = (_filtered(
        select(func.count().label("n")).select_from(ActivityLog))
        .cte("total"))
    stmt = (_join_display(
                select(*_display_columns(raw_limit), total_cte.c.n)
                .options(_display_options())
                .select_from(total_cte)
                .outerjoin(page_cte, true())
                .outerjoin(ActivityLog, and_(
                    ActivityLog.id == page_cte.c.id,
                    ActivityLog.created_at == page_cte.c.created_at)))
            .order_by(page_cte.c.created_at.desc(), page_cte.c.id.desc()))
    rows = list(await db.execute(stmt))
    if not rows:
        return [], 0
    # Kolom total dipotong: pemanggil mengurai baris 7 kolom
    # (log, username, nama OLT, nomor seri, kepala raw_command,
    # kepala raw_output, has_raw). Baris berlog NULL adalah
    # pembawa total halaman kosong, bukan baris tampilan.
    total = int(rows[0][7] or 0)
    return [tuple(r[:7]) for r in rows if r[0] is not None], total


async def get_by_id(db: AsyncSession, scope: Scope, log_id: int,
                    viewer_id: int | None = None):
    """Satu log dengan raw utuh (sebatasi RAW_DETAIL_LIMIT) untuk dialog
    detail. Scope sama persis dengan daftar (_scoped_logs): log di luar
    cakupan OLT/aktor pemanggil tidak ditemukan, bukan bocor. Bentuk
    baris sama dengan search(): 7 kolom."""
    stmt = _scoped_logs(
        _base(RAW_DETAIL_LIMIT).where(ActivityLog.id == log_id),
        scope, viewer_id)
    row = (await db.execute(stmt)).first()
    return tuple(row[:7]) if row is not None else None
