import asyncio
import logging
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import BigInteger, Enum, any_, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, ENUM
from sqlalchemy.exc import TimeoutError as _SqlAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings
from app.core.exceptions import LockLostError
from app.core.payload_int import safe_float


# Pool dinaikkan karena setiap job CLI memegang satu koneksi tambahan untuk kunci
# per-OLT (olt_cli_lock) selain koneksi sesi kerjanya.
# pool_pre_ping + pool_recycle (putaran 274): restart Postgres
# tanpa restart aplikasi membuat koneksi pool basi menjawab
# OperationalError pada pemakaian pertama sampai pool berputar
# habis; pre-ping membuang koneksi mati saat checkout dan
# recycle membatasi umur koneksi di bawah timeout server
# lazim.
class TolerantEnum(Enum):
    """Enum native yang membaca nilai tak dikenal sebagai teks mentah.

    Nilai enum Postgres tidak bisa dicabut: deploy yang menambah
    nilai (mis. job_type baru) lalu rollback kode tanpa restore
    DB meninggalkan baris bernilai di luar daftar kode lama.
    Result processor Enum bawaan melempar LookupError pada
    baris itu, dan satu baris racun pending menghentikan
    seluruh klaim worker serta mem-500-kan daftar job
    (putaran 300 B). Bacaan toleran meneruskan string mentahnya:
    konsumen himpunan tertutup yang sudah ada (handler tak
    dikenal, gerbang peran/status) menutupnya secara
    deterministik. Penulisan tetap ketat lewat bind processor
    bawaan, jadi kode lama tidak pernah menulis nilai asing.
    """

    def result_processor(self, dialect, coltype):
        return lambda value: value

    def _gen_dialect_impl(self, dialect):
        # Dialek Postgres mengadaptasi Enum menjadi ENUM/AsyncPgEnum
        # lewat colspecs dan membuang override result_processor di
        # atas, jadi impl Postgres-nya harus kelas toleran sendiri.
        if dialect.name == "postgresql":
            return _TolerantPgEnum(
                *self.enums, name=self.name, native_enum=True,
                create_constraint=self.create_constraint,
                _create_events=False)
        return super()._gen_dialect_impl(dialect)


class _TolerantPgEnum(ENUM):
    render_bind_cast = True

    def _object_value_for_elem(self, elem):
        return self._object_lookup.get(elem, elem)


engine = create_async_engine(
    settings.database_url, pool_size=20, max_overflow=10,
    pool_pre_ping=True, pool_recycle=1800)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def release_db_if_clean(db) -> bool:
    """Akhiri transaksi baca sesi bila tidak ada tulisan
    tertunda, supaya koneksi pool tidak tertahan selama kerja
    perangkat/HTTP yang lama (putaran 271).

    Sesi dengan objek baru/kotor/terhapus tidak disentuh:
    commit di sana akan mempersist tulisan pemanggil sebelum
    kerja perangkatnya terbukti. Sesi fake tes tanpa
    sync_session juga tidak disentuh, perilaku lamanya utuh.
    Mengembalikan True bila transaksi dilepas."""
    sync = getattr(db, "sync_session", None)
    if sync is None or sync.new or sync.dirty or sync.deleted:
        return False
    commit = getattr(db, "commit", None)
    if commit is None:
        return False
    await commit()
    return True

# Pool kontrol khusus worker (C257-8, putaran 269 C10): heartbeat
# klaim, klaim, stale-release, heartbeat Setting, dan sesi
# pemulihan tidak boleh kelaparan di belakang koneksi handler +
# kunci yang bisa menahan hampir seluruh pool utama pada jendela
# purge/rollup. Heartbeat yang kelaparan >5 menit membuat job
# hidup tampak stale dan membuka jendela zombie yang fencing
# token harus tutup. Semua transaksi jalur kontrol mandiri (tidak
# ada transaksi lintas engine), jadi pool kecil terpisah aman;
# total koneksi Postgres naik 3, jauh di bawah max_connections.
control_engine = create_async_engine(
    settings.database_url, pool_size=3, max_overflow=0, pool_timeout=5,
    pool_pre_ping=True, pool_recycle=1800)
ControlSessionLocal = async_sessionmaker(control_engine, expire_on_commit=False)

# Batas tiap SQL kunci advisory (ambil/lepas/verifikasi):
# engine tanpa command_timeout, jadi koneksi yang stall
# per-koneksi (TCP stall tanpa RST) menggantungkan await SQL
# kunci selamanya — unlock yang menggantung sesudah handler
# selesai menahan slot worker permanen (jobnya sudah terminal,
# stale-release tidak menolong), dan delapan kejadian
# menghentikan klaim worker walau DB sehat untuk koneksi lain
# (putaran 179 C4). Melewati batas, SQL dibatalkan dan jalur
# galat yang sudah ada meng-invalidate koneksi supaya Postgres
# melepas kunci sesinya.
ADVISORY_SQL_TIMEOUT_S = 10.0

# Batas kueri verifikasi watcher saja (putaran 287 C3): kueri
# pg_locks trivial, stall di atas 2 detik sendiri bukti
# kepemilikan tidak terbukti. Deteksi terburuk menyusut dari
# interval+batas umum (±15 detik) menjadi ±7 detik. SQL
# ambil/lepas kunci tetap memakai batas umum 10 detik.
LOCK_VERIFY_SQL_TIMEOUT_S = 2.0


async def _bounded_advisory_sql(coro, timeout_s: float | None = None):
    # None berarti batas umum modul saat dipanggil (bukan
    # nilai default yang dibekukan saat definisi).
    return await asyncio.wait_for(
        coro, ADVISORY_SQL_TIMEOUT_S if timeout_s is None else timeout_s)


# Interval verifikasi kepemilikan kunci advisory sesi (269 C4).
LOCK_VERIFY_INTERVAL_S = 5.0


async def _watch_advisory_lock(conn, namespace: int, key: int,
                               label: str, lost: asyncio.Event,
                               owner: asyncio.Task | None) -> None:
    """Verifikasi berkala kunci sesi masih dipegang koneksi ini.

    Kunci level sesi lepas diam-diam bila koneksi kuncinya mati
    (restart DB, jaringan putus): pemegang lama terus mengirim
    perintah CLI selagi penulis berikutnya yang melihat kunci
    bebas membuka sesi config kedua (pola verifikasi pemimpin
    scheduler putaran 101, kini untuk kunci tulis). Kueri yang
    gagal berarti kepemilikan tidak terbukti: kunci dinyatakan
    hilang dan task pemegang dibatalkan; konteks kunci mengubah
    pembatalan itu menjadi LockLostError supaya pencatatan
    kegagalan mencap zombie dan memberi lantai retry, bukan
    requeue shutdown tanpa cap.
    """
    while True:
        await asyncio.sleep(LOCK_VERIFY_INTERVAL_S)
        try:
            found = await _bounded_advisory_sql(conn.scalar(
                text(
                    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                    "AND granted AND classid = :ns AND objid = :key "
                    "AND objsubid = 2 AND pid = pg_backend_pid() LIMIT 1"
                ),
                {"ns": namespace, "key": key},
            ), LOCK_VERIFY_SQL_TIMEOUT_S)
        except Exception:
            logging.getLogger("nexfiber.db").warning(
                "verifikasi kunci advisory %s gagal; kunci "
                "dinyatakan hilang", label, exc_info=True)
            found = None
        if found is None:
            logging.getLogger("nexfiber.db").warning(
                "kunci advisory %s hilang di tengah pegangan; "
                "pemegang dihentikan", label)
            lost.set()
            if owner is not None:
                owner.cancel()
            return


async def _bounded_invalidate(conn) -> None:
    """Invalidate koneksi berbatas, galatnya ditelan sesudah tercatat.

    Invalidate mengakhiri koneksi di sisi klien, tetapi pada
    koneksi yang stall (TCP tanpa RST) penutupan transportnya
    bisa ikut menggantung: jalur pelepas kunci yang memanggilnya
    tanpa batas menahan slot worker sesudah handler selesai,
    kelas yang sama dengan unlock yang stall (putaran 215 C3).
    Melewati batas, invalidate dibatalkan dan koneksi ditinggalkan
    ke penutupan pool; kunci sesi Postgres lepas saat koneksi
    benar-benar tutup."""
    try:
        await _bounded_advisory_sql(conn.invalidate())
    except Exception:
        logging.getLogger("nexfiber.db").warning(
            "invalidate koneksi kunci gagal/terbatas", exc_info=True)


def is_postgres_session(db) -> bool:
    """Sesi ini terhubung ke Postgres nyata (bukan fake tes)?"""
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", None) == "postgresql"


async def begin_read_snapshot(db, user):
    """Satu snapshot REPEATABLE READ untuk seluruh bacaan
    respons (putaran 328 E328-1): satu definisi untuk
    dashboard, antrean pending, pratinjau hapus Graph Data,
    dan halaman master berpengayaan.

    Tanpa ini, statement halaman dan statement pengayaan
    sesudahnya membaca snapshot READ COMMITTED yang berbeda:
    baris yang dibuat/dihapus/diubah di antaranya membuat
    pengayaan (push_state VLAN, pemakaian pool, preset_count,
    access_user_ids) menilai himpunan lain dari baris yang
    disajikan. Transaksi sesi sudah dimulai jalur auth, jadi
    akhiri dulu (rollback) lalu tetapkan karakteristiknya
    sebelum query pertama pemanggil; viewer dikembalikan
    sebagai salinan lepas karena rollback meng-expire objek
    sesi (field yang dibutuhkan scope/peran saja). Hanya
    sesi Postgres nyata: fake tes tidak punya transaksi dan
    menerima user apa adanya. Pemanggil wajib memakai
    viewer kembalian untuk semua bacaan sesudahnya dan
    tidak menulis pada sesi ini (READ ONLY)."""
    if not is_postgres_session(db) \
            or not callable(getattr(db, "rollback", None)) \
            or not callable(getattr(db, "execute", None)) \
            or getattr(db, "sync_session", None) is None:
        # Fake berdialek Postgres tanpa transaksi nyata
        # (putaran 328): snapshot adalah no-op baginya.
        return user
    if user is None:
        # Pemanggil tanpa viewer (snapshot hitungan seri
        # Graph Data putaran 328): karakteristik transaksi
        # yang sama, tanpa salinan viewer.
        await db.rollback()
        await db.execute(text(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        return None
    from sqlalchemy import inspect as sa_inspect

    from app.models.user import User

    # Salinan lepas dibaca dari atribut yang sudah termuat;
    # user yang kedaluwarsa sesudah commit pemanggil dimuat
    # ulang sekali di sini, bukan memicu lazy-load sinkron
    # (MissingGreenlet) saat atributnya dibaca.
    fields = ("id", "username", "full_name", "role", "admin_id")
    try:
        state = sa_inspect(user)
    except Exception:
        # Objek bukan instans terpetakan (namespace tes):
        # perlakukan sebagai salinan lepas apa adanya.
        state = None
    if state is not None and state.session is not None and any(
            field not in state.dict for field in fields):
        await db.refresh(user, attribute_names=list(fields))
    viewer = User(id=user.id, username=getattr(user, "username", ""),
                  full_name=getattr(user, "full_name", ""),
                  role=user.role, admin_id=user.admin_id)
    # Lepaskan objek user asal dari sesi sebelum rollback:
    # rollback meng-expire semua objek sesi, dan pemanggil
    # yang memakai ulang objek user-nya sesudah respons
    # snapshot (mis. seri PON lalu seri berikutnya pada sesi
    # yang sama) akan memicu lazy-load sinkron
    # (MissingGreenlet). Atribut yang sudah termuat tetap
    # terbaca pada objek lepas; bacaan snapshot memakai
    # viewer salinan di atas.
    if state is not None and state.session is not None:
        sync = getattr(db, "sync_session", None)
        if sync is not None:
            sync.expunge(user)
    await db.rollback()
    await db.execute(text(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    return viewer


def id_in(db, column, ids, param_name: str = "ids_any"):
    """Filter kolom id atas daftar id termaterialisasi.

    Di Postgres daftar menjadi `= ANY(array)` dengan SATU bind
    parameter: bentuk IN (daftar) mengembang menjadi ribuan bind
    parameter yang di-parse ulang tiap panggilan dan mengubah
    bentuk statement mengikuti panjang daftar, sehingga cache
    statement terencana tidak pernah mengenai bentuk yang sama
    (terukur putaran 66: 105 ms IN melawan 47 ms ANY pada data
    yang sama; jalur sinkron per menit membayar parse itu untuk
    daftar sebesar armada satu OLT). Daftar kosong di Postgres
    tetap ANY(array kosong): tidak ada baris yang cocok
    (semantik IN kosong yang sama) dan bentuk statement-nya
    tidak berubah — false() membuat SQLAlchemy menyederhanakan
    WHERE dan membuang predikat lain dari statement. Subquery
    dan sesi non-Postgres (fake tes) diteruskan sebagai IN apa
    adanya. Satu definisi untuk filter cakupan graph, cap
    sinkron massal, dan probe sampler (putaran 123)."""
    if isinstance(ids, (list, tuple, set)):
        ids = list(ids)
        if db is not None and is_postgres_session(db):
            return column == any_(
                bindparam(param_name, value=ids, type_=ARRAY(BigInteger)))
    return column.in_(ids)


async def set_parallel_scan_tuning(db) -> None:
    """Penalaan paralel lokal transaksi untuk count pemindaian besar.

    count(*) eksak atas tabel histori/jobs adalah pemindaian
    index-only atau seq scan ratusan ribu sampai jutaan baris;
    planner bawaan memilih dua worker dan biaya paralel bawaan
    (setup 1.000, tuple 0,1) menaksir rencana paralel lebih mahal
    daripada kenyataannya pada server ini (terukur produksi
    2026-12-07: count gabungan stats graph 538 ms menjadi
    269-295 ms, count jobs tanpa filter 61,6 ms menjadi 26,0 ms,
    count ter-scope OLT terbesar 1.162 ms menjadi 440 ms).
    Menurunkan kedua biaya lokal transaksi (set_config(..., true)
    = SET LOCAL) membuat planner memilih Partial Aggregate
    4 worker untuk pemindaian besar, sedangkan pemindaian kecil
    (filter per ONU/OLT sempit) tetap serial karena biaya gather
    hasil penalaan masih di atas biaya probe indeksnya. Satu
    definisi untuk count stats graph dan count jobs (putaran
    144); seri graph memakai penalaan bergerbang cakupannya
    sendiri karena agregasinya bisa terseret ke parallel seq
    scan pada cakupan kecil. Sesi non-Postgres (fake tes)
    melewatinya."""
    if is_postgres_session(db):
        await db.execute(text(
            "SELECT set_config('max_parallel_workers_per_gather', '4', true), "
            "set_config('parallel_setup_cost', '100', true), "
            "set_config('parallel_tuple_cost', '0.01', true)"))

# Namespace tetap advisory lock per OLT; harus sama di semua proses.
CLI_LOCK_NAMESPACE = 0x6E78  # 'nx'
# Namespace pendaftaran sesi CLI BACA live proses API (kunci shared):
# worker membacanya di pg_locks saat menilai penolakan sesi, supaya
# sesi baca API yang menghabiskan batas sesi perangkat tidak membuat
# job worker dihitung gagal sungguhan.
CLI_READ_LOCK_NAMESPACE = 0x6E79  # 'ny'
# Namespace kunci pemimpin scheduler worker: hanya satu proses yang
# menjalankan jadwal berkala (purge/scrub/advance rantai), proses
# worker lain tetap mengklaim job lewat SKIP LOCKED.
SCHEDULER_LOCK_NAMESPACE = 0x6E7A  # 'nz'
# Namespace kunci SNMP per perangkat lintas proses: serialisasi
# walk SNMP antar tipe job (status/metadata/optik/trafik/metrik)
# tidak cukup dijaga kunci memori satu proses dan indeks partial
# unique per tipe (tipe berbeda boleh running bersamaan di proses
# berbeda), jadi kunci advisory sesi Postgres yang memutuskannya.
SNMP_LOCK_NAMESPACE = 0x6E7B  # 'n{'
# Namespace kunci tulis perangkat per ONU: job pengubah perangkat
# untuk ONU yang sama (CLI maupun ACS/NBI) tidak boleh berjalan
# bersamaan. Kunci CLI per perangkat hanya menserialkan job CLI;
# job ACS berjalan tanpa kunci apa pun, jadi set-params ACS bisa
# menyisip di tengah job tulis CLI ONU yang sama (dua kanal
# mengubah WAN yang sama, tulisan DB-nya balapan). Indeks partial
# unique per ONU hanya mencegah tipe yang sama.
ONU_WRITE_LOCK_NAMESPACE = 0x6E7C  # 'n|'

# Kunci SNMP per perangkat dalam satu proses worker: job SNMP mandiri
# dan fase SNMP sync_olt_metrics tidak boleh berjalan bersamaan untuk
# perangkat yang sama (histori sinyal ganda, beban agen berlipat;
# putaran 20). Indeks partial unique hanya mencegah tipe yang sama
# antar proses; antar tipe (metrik vs optik mandiri) kunci memori
# ini menutup celah di proses yang sama dan snmp_device_lock
# (advisory Postgres) menutup celah antar prosesnya.
#
# Kunci berbasis host perangkat, bukan id baris OLT (2026-12-05):
# dua baris OLT bisa menunjuk perangkat fisik yang sama (kasus TGR
# dan WNG satu host), dan kunci per id membuat walk SNMP serta sesi
# CLI tulis keduanya berjalan paralel ke agen yang sama sehingga
# semua job melambat berlipat. Host yang sama = perangkat yang sama
# = satu kunci.
_snmp_locks: dict[str, asyncio.Lock] = {}

# Plafon entri kunci SNMP per perangkat (putaran 195): kunci
# lahir untuk tiap OLT yang pernah disinkron dan tidak pernah
# dibuang, jadi OLT terhapus/berganti host meninggalkan entri
# selamanya. Plafon sama dengan batas koalesensi lain (5000).
_SNMP_LOCKS_MAX = 5000


def device_key(host: str | None, olt_id: int | None,
               cli_port: int | None = None,
               snmp_port: int | None = None) -> str:
    """Kunci device untuk kunci sesi: host+port ternormalisasi, atau id.

    Host dari kolom INET terbaca sebagai IPv4Address, bukan str:
    konversi str wajib sebelum normalisasi. Port ikut membedakan:
    beberapa device fisik bisa berbagi satu IP publik lewat NAT
    dengan port CLI/SNMP berbeda (kasus WNG dan TGR, 2026-12-05),
    dan kunci host-saja akan menserialkan device yang berbeda.
    """
    normalized = str(host or "").strip().lower()
    if not normalized:
        return f"id:{olt_id}"
    return f"{normalized}:{cli_port or ''}/{snmp_port or ''}"


def _advisory_key(dkey: str | int) -> int:
    if isinstance(dkey, int):
        return dkey % 2**31
    return zlib.crc32(dkey.encode()) % 2**31


def lock_in_use(lock: asyncio.Lock) -> bool:
    """Kunci koalesensi ini masih dipakai atau ditunggu?

    locked() saja tidak cukup (putaran 375 C1): pemilik yang baru
    release membangunkan penunggu pertama, tetapi penunggu itu
    belum berjalan lagi untuk memasang _locked, jadi locked()
    menjawab False selagi seksi kritis berikutnya sudah pasti
    milik penunggu tersebut. Registry kunci yang memangkas entri
    pada jendela itu membuang kunci dari registry dan pemanggil
    berikutnya membuat kunci baru, sehingga dua seksi kritis
    berjalan bersamaan persis seperti yang koalesensi cegah.
    Penunggu yang tidak dibatalkan adalah pemakai, termasuk yang
    future-nya sudah selesai dibangunkan tetapi task-nya belum
    berjalan; penunggu batal bukan pemakai. Satu definisi untuk
    pemangkasan semua registry kunci (SNMP di sini, traffic,
    refresh-ip, koalesensi probe OLT, cache devices/faults
    GenieACS putaran 421).
    """
    if lock.locked():
        return True
    waiters = getattr(lock, "_waiters", None) or ()
    return any(not waiter.cancelled() for waiter in waiters)


def snmp_lock_for(dkey: str) -> asyncio.Lock:
    lock = _snmp_locks.get(dkey)
    if lock is None:
        if len(_snmp_locks) >= _SNMP_LOCKS_MAX:
            # Pangkas kunci yang tidak sedang dipakai/ditunggu
            # (pola _onu_lock trafik dan _bounded_lock putaran
            # 190): kunci yang sedang dipegang atau ditunggu
            # tidak pernah dibuang, membuangnya selagi pemanggil
            # lain menunggu di kunci yang sama membuat pemanggil
            # berikutnya membuat kunci baru dan berjalan
            # bersamaan. Penilaian penunggu lewat lock_in_use
            # (putaran 375 C1), bukan locked() polos.
            for stale in [k for k, v in _snmp_locks.items()
                          if not lock_in_use(v)][:64]:
                del _snmp_locks[stale]
        lock = _snmp_locks[dkey] = asyncio.Lock()
    return lock


@asynccontextmanager
async def _session_advisory_lock(namespace: int, key: int,
                                 label: str,
                                 wait: bool = False,
                                 best_effort: bool = False) -> AsyncIterator[bool]:
    """Kunci advisory level sesi pada koneksi khusus.

    Level sesi, bukan transaksi: handler job commit di tengah job,
    dan kunci level transaksi akan ikut terlepas di situ. `try_`
    (tanpa menunggu) = tidak mungkin deadlock; kalau proses mati,
    Postgres melepas kunci saat koneksinya tutup. `wait=True`
    mengulang try tiap detik sampai dapat (pembatalan asyncio
    menutup koneksi lewat konteks engine.connect, jadi tidak ada
    kunci yang tertinggal). Hasil False berarti kunci sedang
    dipegang proses lain.

    `best_effort=True` (hanya kunci SNMP): DB tidak terjangkau saat
    mengakuisisi berarti pekerjaan DB job itu sendiri akan gagal
    jujur di langkah berikutnya, jadi kunci dilewati dengan
    peringatan alih-alih menggagalkan bacaan device yang masih
    bisa berjalan; kunci tulis CLI tidak pernah best-effort.
    """
    held = False
    proceed = False
    # Pembukaan koneksi ikut di dalam best-effort: kegagalan connect
    # (DB restart, pool habis, jaringan putus) adalah bentuk paling
    # umum "DB tidak terjangkau saat mengakuisisi", dan bentuk lama
    # membiarkannya lolos sebagai OSError sebelum try best-effort
    # sempat berjalan, sehingga fase SNMP metrik dan job SNMP worker
    # runtuh alih-alih jalan tanpa kunci seperti rancangannya
    # (pola yang sama sudah benar di cli_read_session). Kunci
    # non-best-effort tetap melempar: kunci tulis CLI tidak boleh
    # dilewati diam-diam.
    # Koneksi ditutup eksplisit berbatas di finally, bukan lewat
    # AsyncExitStack: penutupan stack tidak berbatas, dan koneksi
    # yang stall saat ditutup menahan pemanggil (slot worker
    # sesudah handler selesai) tanpa batas apa pun (putaran
    # 215 C3, pola penutupan cli_read_session).
    conn = None
    conn_cm = None
    try:
        try:
            # engine.connect() nyata adalah AsyncConnection
            # (context manager yang mengembalikan dirinya);
            # engine palsu tes mengembalikan context manager
            # pembungkus koneksi. Keduanya dimasuki lewat
            # __aenter__ supaya bentuknya sama.
            conn_cm = engine.connect()
            if hasattr(conn_cm, "__aenter__"):
                conn = await conn_cm.__aenter__()
            else:
                conn = await conn_cm
                conn_cm = None
        except asyncio.CancelledError:
            raise
        except _SqlAlchemyTimeoutError as exc:
            # Checkout pool yang kehabisan koneksi melempar
            # sqlalchemy.exc.TimeoutError, BUKAN builtin
            # TimeoutError (putaran 287 C1): cabang penundaan
            # tanpa penalti worker (269 C7) hanya menangkap
            # builtin, jadi timeout pool lolos menjadi
            # kegagalan terhitung dan menutup kelas
            # sekali-percobaan terminal padahal perintah belum
            # terkirim. Normalisasi di sumbernya: timeout
            # akuisisi kunci adalah TimeoutError builtin.
            if not best_effort:
                raise TimeoutError(
                    f"advisory lock {label}: pool koneksi habis "
                    "saat mengakuisisi kunci") from exc
            logging.getLogger("nexfiber.db").warning(
                "advisory lock %s tidak bisa diambil; jalan tanpa kunci "
                "lintas proses", label, exc_info=True)
            yield True
            return
        except Exception:
            if not best_effort:
                raise
            logging.getLogger("nexfiber.db").warning(
                "advisory lock %s tidak bisa diambil; jalan tanpa kunci "
                "lintas proses", label, exc_info=True)
            yield True
            return
        try:
            while True:
                held = bool(await _bounded_advisory_sql(conn.scalar(
                    text("SELECT pg_try_advisory_lock(:ns, :key)"),
                    {"ns": namespace, "key": key},
                )))
                if held or not wait:
                    break
                await asyncio.sleep(1.0)
            proceed = held
        except asyncio.CancelledError:
            # Pembatalan job tidak boleh tertelan best-effort:
            # konteks engine.connect menutup koneksi (melepas kunci
            # sesi bila sempat terpegang) dan pembatalan diteruskan.
            raise
        except Exception:
            if not best_effort:
                raise
            logging.getLogger("nexfiber.db").warning(
                "advisory lock %s tidak bisa diambil; jalan tanpa kunci "
                "lintas proses", label, exc_info=True)
            proceed = True
        # Watcher kepemilikan untuk kunci non-best-effort yang
        # terpegang (269 C4): kunci tulis yang koneksinya mati di
        # tengah handler lepas di Postgres tanpa sepengetahuan
        # pemegang, dan penulis berikutnya membuka sesi config
        # kedua. Watcher membatalkan task ini; pembatalannya
        # diubah menjadi LockLostError di bawah (uncancel supaya
        # penangan pembatalan worker tidak salah membacanya
        # sebagai shutdown). Kunci best-effort (SNMP) tidak
        # diawasi: ia memang boleh jalan tanpa kunci.
        lost = asyncio.Event()
        watcher = None
        if held and not best_effort:
            watcher = asyncio.create_task(_watch_advisory_lock(
                conn, namespace, key, label, lost,
                asyncio.current_task()))

        def _lock_lost_error() -> LockLostError:
            task = asyncio.current_task()
            if task is not None:
                # Dua kunci bersarang (ONU + CLI) bisa sama-sama
                # hilang pada restart DB yang sama dan masing-
                # masing watcher membatalkan task ini: cabut
                # semua hitungan pembatalan watcher supaya
                # LockLostError dinilai sebagai kegagalan, bukan
                # shutdown. Balapan dengan pembatalan shutdown
                # sungguhan pada detik yang sama berakhir sebagai
                # kegagalan terhitung ber-cap zombie — sisi aman.
                while task.cancelling() > 0:
                    task.uncancel()
            return LockLostError(
                "The write session lock was lost (the database "
                "connection dropped); the action was stopped to "
                "avoid two concurrent write sessions")

        body_exc: BaseException | None = None
        try:
            try:
                yield proceed
            except asyncio.CancelledError:
                if lost.is_set():
                    raise _lock_lost_error() from None
                raise
            if lost.is_set():
                # Badan selesai normal tetapi kunci terbukti
                # hilang selama badan berjalan: perintahnya bisa
                # sudah menyisip di tengah sesi penulis lain,
                # jadi hasil "sukses" tidak boleh diklaim.
                raise _lock_lost_error()
        except BaseException as exc:
            body_exc = exc
            raise
        finally:
            if watcher is not None:
                watcher.cancel()
                try:
                    await asyncio.wait({watcher}, timeout=2.0)
                except asyncio.CancelledError:
                    if not lost.is_set():
                        raise
                    # Pembatalan watcher kunci bersarang kedua
                    # mendarat di penungguan ini: unlock tetap
                    # dicoba dan konversi LockLostError di bawah
                    # yang meneruskannya.
            if held:
                # Wajib: koneksi kembali ke pool, kunci sesi tidak lepas sendiri.
                try:
                    await _bounded_advisory_sql(conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock({namespace}, {key})"
                    ))
                except asyncio.CancelledError:
                    if lost.is_set() and body_exc is None:
                        raise _lock_lost_error() from None
                    raise
                except Exception:
                    # Unlock gagal (koneksi DB putus di akhir job) tidak
                    # boleh menggantikan hasil handler: exception di
                    # finally ini menimpa galat perangkat yang sedang
                    # menyebar (penolakan deterministik berubah jadi
                    # galat DB sesaat yang di-retry) atau menggagalkan
                    # job yang sudah sukses. Koneksi di-invalidate
                    # supaya pool menutupnya dan Postgres melepas
                    # kunci sesi; mengembalikannya apa adanya
                    # membocorkan kunci ke pemakai pool berikutnya.
                    logging.getLogger("nexfiber.db").warning(
                        "advisory unlock %s gagal; koneksi ditutup",
                        label, exc_info=True)
                    await _bounded_invalidate(conn)
            if lost.is_set() and body_exc is None:
                # Kunci hilang tepat sesudah badan selesai (cancel
                # watcher mendarat di unlock/penungguan watcher
                # dan tertelan konversi di atas): hasil badan
                # tetap tidak boleh diklaim sukses.
                raise _lock_lost_error()
    finally:
        if conn is not None:
            # Penutupan ikut berbatas (215 C3): close koneksi yang
            # stall menggantungkan pemanggil sama seperti unlock
            # yang stall.
            close = getattr(conn, "close", None)
            if close is not None:
                try:
                    await _bounded_advisory_sql(close())
                except Exception:
                    await _bounded_invalidate(conn)
            if conn_cm is not None and conn is not conn_cm:
                try:
                    await _bounded_advisory_sql(
                        conn_cm.__aexit__(None, None, None))
                except Exception:
                    pass


@asynccontextmanager
async def olt_cli_lock(dkey: str) -> AsyncIterator[bool]:
    """Kunci "satu OLT = satu sesi CLI" lintas proses/worker (PRD 4.3)."""
    async with _session_advisory_lock(
            CLI_LOCK_NAMESPACE, _advisory_key(dkey),
            f"perangkat {dkey}") as got:
        yield got


@asynccontextmanager
async def snmp_device_lock(dkey: str,
                           wait: bool = False) -> AsyncIterator[bool]:
    """Kunci walk SNMP satu device lintas proses dan antar tipe job.

    Pasangan kunci memori snmp_lock_for: kunci memori menserialkan
    tipe berbeda di satu proses, kunci ini menserialkannya antar
    proses (indeks partial unique hanya per tipe). Job SNMP mandiri
    memakainya tanpa menunggu (gagal = antre ulang tanpa penalti,
    pola kunci memori); fase SNMP sync_olt_metrics memakainya
    dengan wait=True (menunggu seperti kunci memorinya, dibatasi
    batas keras job pemanggil).
    """
    async with _session_advisory_lock(
            SNMP_LOCK_NAMESPACE, _advisory_key(dkey),
            f"SNMP perangkat {dkey}", wait=wait,
            best_effort=True) as got:
        yield got


@asynccontextmanager
async def onu_write_lock(onu_id: int) -> AsyncIterator[bool]:
    """Kunci "satu ONU = satu job pengubah device" lintas proses.

    Tanpa menunggu (try): pemanggil menunda job tanpa penalti bila
    kunci dipegang, pola yang sama dengan kunci tulis CLI. Tidak
    best-effort: kunci tulis tidak boleh dilewati diam-diam saat DB
    tidak terjangkau, jobnya gagal jujur dan di-retry.
    """
    async with _session_advisory_lock(
            ONU_WRITE_LOCK_NAMESPACE, _advisory_key(onu_id),
            f"ONU {onu_id}") as got:
        yield got


# Namespace kunci transaksi per device GenieACS (269 C6).
ACS_DEVICE_LOCK_NAMESPACE = 0x6E7D  # 'n}'


async def lock_acs_device(db, device_id: str, *,
                          attempts: int = 20,
                          interval_s: float = 0.25) -> bool:
    """Kunci advisory transaksi per device GenieACS.

    Cleanup device yatim dan penyimpanan binding
    `genieacs_device_id` (push adopsi ulang, resolusi panel/job)
    tidak berbagi kunci ONU yang sama: cleanup berkunci ONU
    asal, push berkunci ONU baru, sehingga pemeriksaan ulang
    cleanup bisa lolos tepat sebelum push commit binding dan
    DELETE menghapus device yang baru terikat (269 C6). Kunci
    transaksi per device_id menserialkan kedua sisi: cleanup
    mengambilnya sebelum pemeriksaan ulang terakhir sampai
    commit sesudah DELETE, penyimpan binding mengambilnya
    sebelum commit binding dan memverifikasi ulang keberadaan
    device sesudah kunci didapat.

    Try-lock berulang berbatas (bukan lock_timeout): pemegang
    lawan adalah transaksi pendek (commit binding/DELETE +
    commit), jadi menunggu singkat cukup; menjawab False bila
    tetap terpegang supaya pemanggil memutuskan (job: galat
    sesaat untuk retry; panel baca: lewati penyimpanan).
    Sesi non-Postgres (fake tes) menjawab True: tidak ada
    transaksi bersamaan yang perlu diserialkan.
    """
    if not is_postgres_session(db):
        return True
    key = _advisory_key(str(device_id))
    for attempt in range(attempts):
        got = await db.scalar(
            text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
            {"ns": ACS_DEVICE_LOCK_NAMESPACE, "key": key})
        if got:
            return True
        if attempt + 1 < attempts:
            await asyncio.sleep(interval_s)
    return False


# Cap berakhir sesi baca live per perangkat (putaran 215 C2):
# pg_locks hanya memperlihatkan sesi baca yang MASIH berjalan.
# Sesi baca API yang berakhir di tengah jendela eksekusi job
# worker bisa menjadi penyebab penolakan sesi yang dinilai
# sesudahnya (batas sesi perangkat terpakai sesi itu saat job
# mencoba login), tetapi pada saat penilaian kunci shared-nya
# sudah lepas dan probe job-selesai worker tidak mencakup sesi
# API, sehingga penolakan itu dihitung kegagalan sungguhan
# alih-alih ditunda tanpa penalti. Cap berakhir per perangkat
# di tabel settings (satu baris per perangkat, ditimpa sesi
# berikutnya) menutup jendela itu tanpa tabel baru: worker
# membandingkan capnya dengan awal klaim job penilai.
CLI_READ_ENDED_PREFIX = "cli_read_ended:"


def _cli_read_ended_key(dkey: str) -> str:
    # Kunci settings dibatasi 100 karakter dan dkey memuat host
    # bebas: hash stabil memadatkannya tanpa memotong identitas.
    import hashlib

    digest = hashlib.sha256(dkey.encode()).hexdigest()[:32]
    return f"{CLI_READ_ENDED_PREFIX}{digest}"


# Cap zombie fase tulis sinkron per perangkat (putaran 239 C1):
# aksi tulis langsung API (run_action non-job, probe community)
# tidak punya baris job, jadi pembatalan coroutine di tengah CLI
# (klien putus, batas request) melepas kunci advisory tulis
# selagi thread transport-nya masih bisa mengirim perintah —
# jalur job menutup jendela yang sama lewat baris JobTimeoutError
# (179 C1), jalur sinkron sebelumnya tidak punya bukti apa pun
# sehingga klaim job tulis berikutnya dan aksi langsung lain
# membuka sesi config kedua di tengah thread zombie. Cap ini
# adalah bukti itu: ditulis saat fase CLI tulis sinkron berakhir
# abnormal (dibatalkan/timeout mentah), dinilai predikat klaim
# dan probe tulis langsung selama jendela thread yang sama.
CLI_WRITE_ZOMBIE_PREFIX = "cli_write_zombie:"
# Jendela cap = jendela thread zombie job (job_repo.
# TIMEOUT_THREAD_WINDOW, 300 detik: batas thread write 240 +
# batas perintah baca 30 + margin disconnect, putaran 257 C2).
# Nilai 180 lama tertinggal saat jendela job naik: probe tulis
# langsung menilai cap aktif hanya 180 detik sehingga sesi
# config kedua bisa dibuka ~80 detik selagi thread pertama
# masih mungkin menulis (putaran 260). Tes putaran 260
# mengikat konstanta ini ke TIMEOUT_THREAD_WINDOW supaya
# tidak menyimpang lagi.
CLI_WRITE_ZOMBIE_WINDOW_S = 300.0


def _cli_write_zombie_key(dkey: str) -> str:
    import hashlib

    digest = hashlib.sha256(dkey.encode()).hexdigest()[:32]
    return f"{CLI_WRITE_ZOMBIE_PREFIX}{digest}"


def _stored_epoch_float(value) -> float | None:
    """Epoch cap settings yang terbaca, atau None (cap korup).

    Satu definisi untuk cap zombie tulis dan cap berakhir sesi
    baca: hanya angka JSON (epoch berbentuk string hasil edit
    manual adalah cap korup, paritas penjaga SQL putaran 262),
    dan int berdigit ratusan dari JSONB korup menjadi None lewat
    safe_float, bukan OverflowError float() mentah (putaran 536:
    galat itu merambat ke probe worker yang menilai probe gagal
    sebagai tidak diketahui dan menunda penolakan sesi tanpa
    penalti, padahal cap korup bukan bukti sesi lain aktif)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return safe_float(value)


def cli_write_zombie_epoch_active(epoch, now_epoch: float,
                                  window_s: float = CLI_WRITE_ZOMBIE_WINDOW_S
                                  ) -> bool:
    """Cap zombie masih di dalam jendela thread? Dua sisi seperti
    jendela klaim 203 C3: cap masa depan jauh bukan bukti thread
    hidup, cap korup/bukan angka menjawab False."""
    epoch_f = _stored_epoch_float(epoch)
    if epoch_f is None:
        return False
    return now_epoch - window_s < epoch_f < now_epoch + window_s


async def stamp_cli_write_zombie(dkey: str) -> None:
    """Catat cap zombie tulis sinkron device ini; best-effort.

    Dipanggil dari jalur pembatalan: penulisan berjalan sebagai
    task latar ter-shield berbatas supaya pembatalan pemanggil
    tidak ikut membunuhnya — task itu tetap selesai di loop API
    walau request-nya sudah dibatalkan. Kegagalan mencatat tidak
    boleh menimpa galat asli pemanggil."""
    import json as _json
    import time as _time

    async def _write() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO settings (key, value) VALUES (:k, "
                    "CAST(:v AS jsonb)) ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value"),
                {"k": _cli_write_zombie_key(dkey),
                 "v": _json.dumps({"zombie_epoch": _time.time()})})

    task = asyncio.ensure_future(_write())
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
    except asyncio.CancelledError:
        # Pemanggil dibatalkan lagi selagi menunggu: task latar
        # tetap berjalan sampai selesai, pembatalan diteruskan.
        raise
    except Exception:
        logging.getLogger("nexfiber.db").warning(
            "cap zombie tulis device %s gagal dicatat",
            dkey, exc_info=True)


async def cli_write_zombie_active(session: AsyncSession, dkey: str,
                                  now_epoch: float | None = None) -> bool:
    """True bila cap zombie tulis sinkron device ini masih aktif.

    Cap absen/rusak menjawab False (bukan bukti), pola
    cli_read_ended_since. Galat probe merambat: pemanggil
    menilai probe gagal sebagai tidak diketahui."""
    import time as _time

    value = await session.scalar(
        text("SELECT value FROM settings WHERE key = :k"),
        {"k": _cli_write_zombie_key(dkey)})
    if not isinstance(value, dict):
        return False
    return cli_write_zombie_epoch_active(
        value.get("zombie_epoch"),
        _time.time() if now_epoch is None else now_epoch)


async def _stamp_cli_read_ended(dkey: str) -> None:
    """Catat cap berakhir sesi baca device ini; best-effort.

    Kegagalan mencatat tidak boleh menggagalkan bacaan yang
    sudah selesai: penilaian penolakan kembali seperti sebelum
    cap ini ada (pg_locks + probe job selesai)."""
    import json as _json
    import time as _time

    async def _write() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO settings (key, value) VALUES (:k, "
                    "CAST(:v AS jsonb)) ON CONFLICT (key) DO UPDATE "
                    "SET value = EXCLUDED.value"),
                {"k": _cli_read_ended_key(dkey),
                 "v": _json.dumps({"ended_epoch": _time.time()})})

    try:
        await _bounded_advisory_sql(_write())
    except asyncio.CancelledError:
        raise
    except Exception:
        logging.getLogger("nexfiber.db").warning(
            "cap berakhir sesi baca device %s gagal dicatat",
            dkey, exc_info=True)


async def cli_read_ended_since(session: AsyncSession, dkey: str,
                               since) -> bool:
    """True bila sesi baca live device ini berakhir sejak `since`.

    Pasangan cap _stamp_cli_read_ended: sesi yang berakhir di
    dalam jendela klaim job penilai aktif selama jendela itu dan
    bisa menjadi penyebab penolakan sesi yang sedang dinilai.
    Cap absen/rusak menjawab False (bukan bukti), cap masa depan
    melewati toleransi jam kecil juga False (cap korup tidak
    boleh menunda penolakan selamanya; batas absolut penundaan
    tetap jaring terakhirnya). Galat probe merambat: pemanggil
    worker menilai probe gagal sebagai tidak diketahui."""
    if since is None:
        return False
    import time as _time

    value = await session.scalar(
        text("SELECT value FROM settings WHERE key = :k"),
        {"k": _cli_read_ended_key(dkey)})
    if not isinstance(value, dict):
        return False
    ended_f = _stored_epoch_float(value.get("ended_epoch"))
    if ended_f is None:
        return False
    try:
        since_epoch = since.timestamp()
    except Exception:
        return False
    return since_epoch <= ended_f <= _time.time() + 60.0


@asynccontextmanager
async def cli_read_session(dkey: str | None) -> AsyncIterator[None]:
    """Daftarkan satu sesi CLI baca live selama konteks berjalan.

    Kunci advisory SHARED level sesi pada koneksi khusus: banyak
    pembaca boleh memegangnya bersamaan (bacaan paralel memang
    diizinkan), yang penting keberadaannya terlihat worker lewat
    pg_locks saat menilai penolakan sesi. Pendaftaran bersifat
    best-effort: gagal mendaftar (DB sesaat bermasalah) tidak boleh
    menggagalkan bacaan itu sendiri — perilaku kembali seperti
    sebelum pendaftaran ada, dan bacaan tetap menjawab jujur."""
    if dkey is None:
        yield
        return
    key = _advisory_key(dkey)
    conn = None
    locked = False
    entered = False
    try:
        try:
            conn = await engine.connect()
            await _bounded_advisory_sql(conn.exec_driver_sql(
                f"SELECT pg_advisory_lock_shared({CLI_READ_LOCK_NAMESPACE}, {key})"))
            locked = True
        except asyncio.CancelledError:
            # Pembatalan pemanggil (klien putus, batas waktu
            # permintaan) bukan kegagalan pendaftaran (putaran
            # 155 C1): CancelledError lolos dari except
            # Exception di bawah, dan bentuk lama menaruh
            # penutupan koneksi di try/finally kedua yang tidak
            # pernah dimasuki pada jalur ini, sehingga koneksi
            # pool yang sempat terbuka bocor. Finally di bawah
            # kini menutupnya pada semua jalur keluar.
            raise
        except Exception:
            logging.getLogger("nexfiber.db").warning(
                "pendaftaran sesi baca CLI device %s gagal; bacaan jalan tanpa "
                "terdaftar", dkey, exc_info=True)
        entered = True
        yield
    finally:
        if conn is not None:
            if locked:
                try:
                    await _bounded_advisory_sql(conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock_shared("
                        f"{CLI_READ_LOCK_NAMESPACE}, {key})"))
                except Exception:
                    # Sama seperti olt_cli_lock: koneksi di-invalidate
                    # supaya kunci sesi tidak bocor ke pemakai pool
                    # berikutnya; Postgres melepasnya saat koneksi tutup.
                    await _bounded_invalidate(conn)
            # Penutupan ikut berbatas: close koneksi yang stall
            # menggantungkan pemanggil (permintaan API baca)
            # sama seperti unlock yang stall (putaran 179 C4).
            try:
                await _bounded_advisory_sql(conn.close())
            except Exception:
                await _bounded_invalidate(conn)
        if entered:
            # Cap berakhir sesudah kunci lepas (215 C2): sesi ini
            # memakai sesi perangkat selama konteks berjalan,
            # terdaftar atau tidak, jadi capnya tetap bukti untuk
            # penilaian penolakan worker.
            await _stamp_cli_read_ended(dkey)


async def cli_read_lock_held(session: AsyncSession, dkey: str) -> bool:
    """True bila ada sesi CLI baca live terdaftar untuk device ini.

    Pasangan cli_read_session: kunci dua-int shared tercatat di
    pg_locks sebagai locktype advisory, classid=namespace baca,
    objid=key, objsubid=2, mode ShareLock."""
    key = _advisory_key(dkey)
    found = await session.scalar(
        text(
            "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
            "AND classid = :ns AND objid = :key AND objsubid = 2 LIMIT 1"
        ),
        {"ns": CLI_READ_LOCK_NAMESPACE, "key": key},
    )
    return found is not None


@asynccontextmanager
async def scheduler_leadership_session():
    """Kepemimpinan scheduler + fungsi verifikasi berkala.

    Yield (pemimpin, verify): verify() menjawab True hanya bila
    koneksi pemimpin ini masih memegang kunci advisory-nya di
    Postgres. Kunci level sesi lepas diam-diam bila koneksinya mati
    (restart DB, network putus): tanpa verifikasi, pemimpin lama
    terus menjalankan scheduler selagi penantang yang melihat kunci
    bebas ikut menjadi pemimpin — dua scheduler menulis ringkasan
    purge ganda dan mengantrekan pekerjaan berkala ganda (putaran
    101). Kueri verifikasi yang gagal berarti kepemilikan tidak
    terbukti: jawab False supaya pemimpin turun dan bertanding
    ulang lewat koneksi segar."""
    async with engine.connect() as conn:
        got = bool(await _bounded_advisory_sql(conn.scalar(
            text("SELECT pg_try_advisory_lock(:ns, 1)"),
            {"ns": SCHEDULER_LOCK_NAMESPACE},
        )))

        async def verify() -> bool:
            if not got:
                return False
            try:
                found = await _bounded_advisory_sql(conn.scalar(
                    text(
                        "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                        "AND granted AND classid = :ns AND objid = 1 "
                        "AND objsubid = 2 AND pid = pg_backend_pid() LIMIT 1"
                    ),
                    {"ns": SCHEDULER_LOCK_NAMESPACE},
                ))
            except Exception:
                logging.getLogger("nexfiber.db").warning(
                    "verifikasi kepemimpinan scheduler gagal; "
                    "kepemimpinan dilepas", exc_info=True)
                return False
            return found is not None

        try:
            yield got, verify
        finally:
            if got:
                try:
                    await _bounded_advisory_sql(conn.exec_driver_sql(
                        f"SELECT pg_advisory_unlock({SCHEDULER_LOCK_NAMESPACE}, 1)"))
                except Exception:
                    await _bounded_invalidate(conn)


@asynccontextmanager
async def scheduler_leadership() -> AsyncIterator[bool]:
    """Coba pegang kepemimpinan scheduler selama konteks berjalan.

    Yield True bila proses ini pemimpin (boleh menjalankan jadwal
    berkala), False bila proses lain sudah memimpin. Kunci level
    sesi pada koneksi khusus yang dipegang selama konteks: pemimpin
    yang mati melepas kunci lewat penutupan koneksi, dan penantang
    yang mencoba lagi berkala mengambil alih tanpa campur tangan.
    Pemanggil yang berjalan lama wajib memakai
    scheduler_leadership_session dan memverifikasi kepemilikan
    berkala; bentuk bool ini hanya untuk pegangan singkat."""
    async with scheduler_leadership_session() as (got, _verify):
        yield got


async def olt_write_lock_held(session: AsyncSession, dkey: str) -> bool:
    """True bila kunci sesi tulis device sedang dipegang proses mana pun.

    Dipakai worker menilai penolakan sesi: sesi tulis dari proses API
    (aksi langsung modal ONU) atau worker lain tidak terlihat hitungan
    sesi di memori proses ini, tetapi kunci advisory-nya terlihat di
    pg_locks. Kunci dua-int pg_try_advisory_lock(ns, key) tercatat
    sebagai locktype advisory, classid=ns, objid=key, objsubid=2."""
    key = _advisory_key(dkey)
    found = await session.scalar(
        text(
            "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
            "AND classid = :ns AND objid = :key AND objsubid = 2 LIMIT 1"
        ),
        {"ns": CLI_LOCK_NAMESPACE, "key": key},
    )
    return found is not None


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
