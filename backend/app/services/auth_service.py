import re
import time
from datetime import UTC, datetime

from sqlalchemy import func, literal, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError, ValidationAppError, UnauthorizedError, db_safe_text, seconds_phrase
from app.core.payload_int import safe_float
from app.core.rbac import SUPERADMIN
from app.core.serial import ascii_lower, ascii_lower_sql
from app.core.security import (
    create_access_token,
    hash_password_async,
    verify_password_async,
)
from app.models.setting import Setting
from app.models.user import User
from app.repositories.activity_log_repo import log_activity

# Penyimpanan status token di tabel `settings` yang sudah ada (tanpa kolom/model
# baru, tanpa Redis): satu baris per keperluan, nilainya {jti: exp_epoch}.
# Dipakai untuk dua hal yang bentuknya sama tapi artinya berbeda:
# - REVOKED_TOKENS: jti token akses yang dicabut lewat logout (deps menolaknya).
# - CONSUMED_SSE_TOKENS: jti token SSE yang sudah dipakai membuka satu koneksi
#   (koneksi kedua dengan token yang sama ditolak = sekali pakai).
# Entri kedaluwarsa dibuang saat baris ditulis; baris tidak pernah memuat token
# itu sendiri, hanya id-nya + waktu kedaluwarsa — bocornya baris ini tidak
# memungkinkan pemalsuan token.
REVOKED_TOKENS_KEY = "auth_revoked_tokens"
CONSUMED_SSE_TOKENS_KEY = "sse_consumed_tokens"
# Epoch pencabutan per pengguna (temuan T5): {user_id: epoch_logout}.
# Logout mencatat epoch ini; token akses/SSE dengan iat sebelum epoch
# ditolak di deps, gerbang SSE, dan validasi ulang stream. Daftar jti
# revoked saja tidak cukup karena jti token SSE berbeda dari jti token
# akses yang di-logout, sehingga stream selamat dari logout.
REVOKED_BEFORE_KEY = "auth_revoked_before"
# Entri epoch hanya perlu hidup selama token yang diterbitkan sebelum
# epoch masih mungkin berlaku: umur token akses (8 jam) plus buffer.
# 24 jam aman untuk keduanya (token SSE hanya 120 detik).
_REVOKED_BEFORE_KEEP_S = 24 * 3600


def _prune_token_state(value: dict, now_epoch: float) -> dict:
    return {jti: exp for jti, exp in value.items()
            if isinstance(exp, (int, float)) and exp > now_epoch}


def _dict_or_empty(value) -> dict:
    """Nilai baris settings token-state sebagai dict, {} bila rusak.

    Satu definisi koersi untuk semua jalur revokasi: nilai bukan
    dict (suntingan manual/korupsi JSONB) berarti tidak ada
    revokasi tercatat, bukan AttributeError/ValueError dari
    `(value or {}).get(...)` atau `dict(value)`. Jalur baca
    autentikasi sudah memakai penjaga yang sama lewat
    _revocation_from_values (putaran 108); jalur tulis logout dan
    gerbang SSE sebelumnya masih meledak 500 pada baris rusak yang
    sama, sehingga token yang seharusnya dicabut tetap berlaku
    (putaran 109). Jalur tulis menimpa baris rusak dengan keadaan
    sah pada penulisan berikutnya."""
    return value if isinstance(value, dict) else {}


async def _lock_token_row(db: AsyncSession, key: str) -> Setting | None:
    """Kunci baris token-state untuk baca-ubah-tulis yang atomik.

    Tanpa kunci, dua request bersamaan membaca dict yang sama lalu
    menulis bergantian: tulisan kedua menimpa yang pertama (revoke
    logout hilang, atau token SSE yang sama lolos dua koneksi karena
    cek "sudah terpakai" dan pencatatannya terpisah). Kunci advisory
    level transaksi per key menyerialkan penulisnya (pola yang sama
    dengan _single_active_xact_lock di job_service); baris yang sudah
    ada dikunci FOR UPDATE juga. Sesi non-Postgres (fake tes) melewati
    kunci advisory karena tidak ada transaksi bersamaan di sana.
    """
    bind = getattr(db, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if getattr(dialect, "name", None) == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"nexfiber:token-state:{key}"},
        )
    stmt = select(Setting).where(Setting.key == key)
    if getattr(dialect, "name", None) == "postgresql":
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def record_token_jti(db: AsyncSession, key: str, jti: str, exp_epoch: float) -> None:
    """Catat satu jti (revoked / consumed) + buang entri kedaluwarsa. Pemanggil
    yang melakukan commit (endpoint logout / pembuka stream)."""
    now = datetime.now(UTC).timestamp()
    row = await _lock_token_row(db, key)
    value = _prune_token_state(
        _dict_or_empty(row.value if row is not None else None), now)
    value[jti] = exp_epoch
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


async def consume_sse_token(db: AsyncSession, jti: str, exp_epoch: float) -> bool:
    """Tandai jti token SSE terpakai; False bila sudah terpakai sebelumnya.

    Cek dan pencatatan dalam satu kunci yang sama: dua koneksi
    bersamaan dengan token yang sama tidak bisa sama-sama lolos, yang
    kalah menerima False dan ditolak 401 di gerbang stream. Pemanggil
    yang melakukan commit."""
    now = datetime.now(UTC).timestamp()
    row = await _lock_token_row(db, CONSUMED_SSE_TOKENS_KEY)
    value = _prune_token_state(
        _dict_or_empty(row.value if row is not None else None), now)
    if jti in value:
        return False
    value[jti] = exp_epoch
    if row is None:
        db.add(Setting(key=CONSUMED_SSE_TOKENS_KEY, value=value))
    else:
        row.value = value
    return True


async def record_revocation_epoch(db: AsyncSession, user_id: int,
                                  epoch: float | None = None) -> None:
    """Catat epoch logout pengguna: semua token ber-iat sebelum epoch ini
    berhenti berlaku (akses maupun SSE). Pemanggil yang commit."""
    now = epoch if epoch is not None else datetime.now(UTC).timestamp()
    row = await _lock_token_row(db, REVOKED_BEFORE_KEY)
    value = {uid: ep for uid, ep in
             _dict_or_empty(row.value if row is not None else None).items()
             if isinstance(ep, (int, float)) and ep + _REVOKED_BEFORE_KEEP_S > now}
    key = str(user_id)
    value[key] = max(now, value.get(key, 0))
    if row is None:
        db.add(Setting(key=REVOKED_BEFORE_KEY, value=value))
    else:
        row.value = value


async def revocation_epoch(db: AsyncSession, user_id: int) -> float | None:
    """Epoch logout terakhir pengguna, atau None bila belum pernah logout
    sejak mekanisme ini ada. Baca-saja, aman di jalur autentikasi."""
    row = await db.get(Setting, REVOKED_BEFORE_KEY)
    if not isinstance(row, Setting):
        return None
    epoch = _dict_or_empty(row.value).get(str(user_id))
    # safe_float: epoch int raksasa dari JSONB suntingan manual
    # melempar OverflowError pada float() polos dan membuat jalur
    # autentikasi tiap request menjawab 500 (putaran 148).
    return safe_float(epoch) if isinstance(epoch, (int, float)) else None


def token_revoked_by_epoch(payload: dict, epoch: float | None) -> bool:
    """True bila token diterbitkan sebelum epoch logout pengguna.

    Token tanpa iat (diterbitkan sebelum klaim iat ada) tidak bisa
    membuktikan dirinya terbit sesudah logout, jadi bila epoch ada token
    semacam itu ikut ditolak; tanpa epoch (belum pernah logout) token
    lama tetap diterima sampai kedaluwarsa."""
    if epoch is None:
        return False
    iat = payload.get("iat")
    # iat bukan angka finite (termasuk int raksasa yang meledakkan
    # float() polos) sama seperti iat absen: tidak bisa membuktikan
    # terbit sesudah logout (putaran 148).
    iat_value = safe_float(iat) if isinstance(iat, (int, float)) else None
    if iat_value is None:
        return True
    return iat_value < epoch


async def is_token_jti_recorded(db: AsyncSession, key: str, jti: str) -> bool:
    """Cek baca-saja (tanpa tulis/prune): dipakai di jalur autentikasi tiap
    request, jadi tidak boleh menambah write di sana."""
    row = await db.get(Setting, key)
    # Guard tipe: db.get(Setting, ...) di DB nyata mengembalikan Setting/None,
    # tapi tes unit lama memakai FakeDb yang mengembalikan User untuk model
    # apa pun — baris yang bukan Setting tidak boleh dibaca sebagai daftar.
    if not isinstance(row, Setting):
        return False
    exp = _dict_or_empty(row.value).get(jti)
    return isinstance(exp, (int, float)) and exp > datetime.now(UTC).timestamp()


def _revocation_from_scalars(exp, epoch_raw) -> tuple[bool, float | None]:
    """(jti tercabut, epoch logout) dari dua skalar revokasi.

    Satu definisi parse untuk token_revocation_state dan
    user_and_revocation_state, yang kini mengekstrak skalarnya di
    SQL (putaran 459). jti hanya tercabut bila exp-nya angka dan
    masih di masa depan; epoch hanya angka. Skalar bukan angka
    (string/objek hasil suntingan manual, kunci absen) berarti
    tidak ada revokasi, bukan galat jalur autentikasi."""
    revoked = isinstance(exp, (int, float)) \
        and exp > datetime.now(UTC).timestamp()
    # safe_float seperti revocation_epoch: epoch raksasa bukan
    # galat server di jalur autentikasi (putaran 148).
    epoch = safe_float(epoch_raw) \
        if isinstance(epoch_raw, (int, float)) else None
    return revoked, epoch


def _revocation_from_values(values: dict, user_id: int,
                            jti: str | None) -> tuple[bool, float | None]:
    """(jti tercabut, epoch logout) dari nilai dua baris settings revokasi.

    Nilai baris yang bukan dict (suntingan manual/korupsi JSONB)
    diperlakukan sebagai tidak ada revokasi, bukan meledakkan
    jalur autentikasi tiap request: bentuk lama
    `(value or {}).get(...)` melempar AttributeError untuk nilai
    list/string sehingga satu baris rusak membuat semua request
    terautentikasi menjawab 500."""
    revoked_raw = values.get(REVOKED_TOKENS_KEY)
    revoked_map = revoked_raw if isinstance(revoked_raw, dict) else {}
    epoch_raw_map = values.get(REVOKED_BEFORE_KEY)
    epoch_map = epoch_raw_map if isinstance(epoch_raw_map, dict) else {}
    return _revocation_from_scalars(
        revoked_map.get(jti) if jti is not None else None,
        epoch_map.get(str(user_id)))


def _revoked_exp_expr(jti: str):
    """Subquery skalar exp jti tercabut: `value -> jti` saja.

    Bentuk lama memilih seluruh dict JSONB baris revokasi pada
    tiap request terautentikasi lalu membaca satu kunci di
    Python (putaran 459): dict itu tumbuh mengikuti jumlah
    logout dalam umur token 8 jam (prune hanya saat penulisan),
    jadi transfer dan parse JSONB-nya dibayar semua pengguna
    untuk dua kunci. Ekstraksi di SQL mengembalikan skalar
    JSONB-nya saja (angka/string/objek apa adanya, kunci absen
    atau baris absen = NULL), parse _revocation_from_scalars
    tidak berubah."""
    return (select(Setting.value.op("->")(jti))
            .where(Setting.key == REVOKED_TOKENS_KEY)
            .scalar_subquery())


def _epoch_expr(user_id: int):
    """Subquery skalar epoch logout pengguna: `value -> user_id`
    saja, alasan yang sama dengan _revoked_exp_expr."""
    return (select(Setting.value.op("->")(str(user_id)))
            .where(Setting.key == REVOKED_BEFORE_KEY)
            .scalar_subquery())


async def token_revocation_state(
        db: AsyncSession, user_id: int, jti: str | None) -> tuple[bool, float | None]:
    """(jti tercabut, epoch logout) dalam SATU query untuk jalur autentikasi.

    deps sebelumnya menembak dua lookup PK terpisah per request
    (is_token_jti_recorded + revocation_epoch): dua round-trip untuk dua
    baris `settings` yang selalu dibaca bersamaan. Satu SELECT atas kedua
    kunci memberi jawaban yang sama; semantik tiap bagian tidak berubah
    (jti hanya tercabut bila exp-nya masih di masa depan, epoch hanya
    angka). jti None berarti token tanpa klaim jti: bagian jti selalu
    False tanpa subquery barisnya, epoch tetap dibaca. Kedua nilai
    diekstrak sebagai skalar di SQL (putaran 459), bukan dict utuh."""
    exp_expr = _revoked_exp_expr(jti) if jti is not None else literal(None)
    exp, epoch_raw = (await db.execute(
        select(exp_expr, _epoch_expr(user_id)))).one()
    return _revocation_from_scalars(exp, epoch_raw)


async def user_and_revocation_state(
        db: AsyncSession, user_id: int,
        jti: str | None) -> tuple[User | None, bool, float | None]:
    """Baris User + keadaan revokasi tokennya dalam SATU statement.

    Jalur autentikasi tiap request sebelumnya membayar dua round
    trip berurutan: db.get(User) lalu token_revocation_state.
    Keduanya selalu dibaca bersamaan dan tidak saling bergantung,
    jadi satu SELECT membawa entitas User plus dua subquery skalar
    PK settings revokasi; semantiknya sama persis dengan dua
    pembacaan lama (pengguna hilang -> (None, False, None)).
    Subquery itu mengekstrak satu kunci JSONB di SQL (putaran
    459), bukan membawa dict revokasi utuh yang tumbuh mengikuti
    jumlah logout; pemanggil tanpa jti (gerbang/revalidasi SSE)
    tidak membayar subquery baris jti sama sekali. Urutan
    penilaian galat tetap milik pemanggil (deps)."""
    exp_expr = _revoked_exp_expr(jti) if jti is not None else literal(None)
    row = (await db.execute(
        select(User, exp_expr, _epoch_expr(user_id))
        .where(User.id == user_id))).one_or_none()
    if row is None:
        return None, False, None
    user, exp, epoch_raw = row
    revoked, epoch = _revocation_from_scalars(exp, epoch_raw)
    return user, revoked, epoch

MAX_FAILS = 5
WINDOW_S = 15 * 60
# Batas darurat agar dict lockout tidak tumbuh tanpa batas bila ada yang mem-probe
# banyak username/IP: entri kedaluwarsa dibersihkan di setiap login. Bila dict
# sudah penuh, kunci belum terkunci paling basi diusir supaya kunci baru tetap
# tercatat (putaran 265): bentuk lama yang melupakan percobaan baru bisa
# direkayasa penyerang dengan memenuhkan dict kunci sampah lalu menebak
# password satu akun korban tanpa lockout. Lockout aktif tidak pernah
# diusir; hanya bila semua kunci sedang terkunci percobaan baru dilupakan.
# Pindah ke tabel DB adalah perbaikan yang benar bila batas ini sering
# tercapai (lihat pilihan di laporan).
_MAX_FAIL_KEYS = 5000
# Hash argon2 format valid yang dipakai sebagai "pengganti" saat user tidak ada
# atau nonaktif: verify_password tetap dijalankan dengan biaya yang sama,
# supaya waktu respons tidak membocorkan ada/tidaknya akun (timing oracle).
# Konstanta, bukan hash_password() saat import (putaran 468 E):
# bentuk lama membayar satu argon2 penuh (self-time import
# auth_service terukur sekitar 220 ms) pada tiap proses API dan
# tiap koleksi tes untuk nilai yang tidak pernah berubah selama
# proses hidup. Parameternya (m=65536, t=3, p=4) sama persis
# dengan PasswordHasher aktif di core.security, jadi biaya
# verify dummy tetap setara verify akun nyata; tes putaran 468
# gagal bila default hasher berubah dan konstanta ini harus
# dibuat ulang. Plaintext-nya acak dan tidak disimpan di mana
# pun, jadi kandidat apa pun tidak pernah cocok dengannya dan
# ini bukan hash akun nyata mana pun.
_DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$6uafjmU+V7VvNUQcnJStBQ"
    "$VU+eEPURNzozaHOwTcgU9Aa1Kecu72xUGoA6qEXYId8")

# ponytail: in-memory, valid for the single uvicorn process install.sh runs; move to a DB
# table if the API ever runs multiple workers. Keterbatasan yang tersisa: lockout
# hilang saat restart, dan di balik satu proxy semua user berbagi IP yang sama
# (kunci (ip, username) tetap membatasi per username, tapi penyerang bisa mengunci
# akun korban yang berbagi IP egress). Ini bukan pengganti rate-limit per akun di DB.
_fails: dict[tuple[str, str], list[float]] = {}
# Percobaan yang sedang berjalan per kunci (putaran 626): cek
# lockout yang hanya menghitung kegagalan tercatat dilalui
# seluruh ledakan percobaan bersamaan sebelum satu pun
# kegagalan tercatat sesudah await verify, jadi MAX_FAILS
# tidak membatasi tebakan bersamaan sama sekali. Reservasi
# ini dihitung pada cek yang sama dan dilepas di finally;
# entri hanya hidup selama percobaannya berjalan.
_pending_attempts: dict[tuple[str, str], int] = {}

class TooManyAttempts(AppError):
    status_code = 429

_FULL_PRUNE_INTERVAL_S = 60.0
_last_full_prune = 0.0


def _prune_fails() -> None:
    """Buang HANYA entri kedaluwarsa dari SEMUA kunci.

    Sengaja tidak lagi mengusir kunci tertua saat dict penuh: entri yang masih
    dalam jendela adalah lockout aktif, dan mengusirnya membatalkan lockout.
    Pembatasan ukuran kini ditangani di titik pencatatan (login gagal): kunci
    baru tidak dicatat bila dict sudah penuh.
    """
    global _last_full_prune
    _last_full_prune = time.monotonic()
    cutoff = _last_full_prune - WINDOW_S
    for key in list(_fails):
        kept = [t for t in _fails[key] if t > cutoff]
        if kept:
            _fails[key] = kept
        else:
            del _fails[key]


def _prune_key(key: tuple[str, str], cutoff: float) -> None:
    kept = [t for t in _fails.get(key, []) if t > cutoff]
    if kept:
        _fails[key] = kept
    else:
        _fails.pop(key, None)


def _recent_fails(key: tuple[str, str]) -> list[float]:
    # Putaran 198 E: bentuk lama memindai dan membangun ulang daftar
    # SEMUA kunci (sampai _MAX_FAIL_KEYS) pada setiap percobaan login,
    # jadi biaya per percobaan tumbuh bersama jumlah username/IP yang
    # sedang di-probe penyerang. Semantik lockout per kunci hanya
    # butuh kunci itu sendiri ter-prune; kunci lain cukup dibersihkan
    # berkala (dan selalu sebelum keputusan dict-penuh di
    # _record_fail, supaya entri kedaluwarsa tidak menahan kunci baru).
    now = time.monotonic()
    if now - _last_full_prune >= _FULL_PRUNE_INTERVAL_S:
        _prune_fails()
    else:
        _prune_key(key, now - WINDOW_S)
    return _fails.get(key, [])


def _lockout_error(key: tuple[str, str]) -> TooManyAttempts:
    """429 lockout dengan sisa jendela yang jujur.

    Sisa kunci adalah WINDOW_S dikurangi umur kegagalan tertua di
    jendela geser, bukan selalu 15 menit: pesan tetap lama menyuruh
    menunggu 15 menit padahal kunci bisa lepas dalam hitungan detik,
    dan tanpa Retry-After klien tidak punya cara menampilkan hitung
    mundur. Kontrak TooManyRequestsError mewajibkan header itu."""
    fails = _recent_fails(key)
    if len(fails) >= MAX_FAILS:
        sisa = max(1, int(WINDOW_S - (time.monotonic() - min(fails))) + 1)
    else:
        # Tertahan reservasi percobaan berjalan, bukan jendela
        # kegagalan penuh: percobaan itu selesai hitungan detik,
        # jadi Retry-After jendela penuh berbohong (626).
        sisa = 1
    return TooManyAttempts(
        f"Too many failed attempts. Try again in {seconds_phrase(sisa)}",
        headers={"Retry-After": str(sisa)})


def _evict_stale_unlocked() -> bool:
    """Usir satu kunci belum terkunci dengan kegagalan terakhir
    paling tua. Mengusir kunci di bawah ambang tidak membatalkan
    lockout aktif mana pun (putaran 265): bentuk lama yang
    melupakan percobaan baru saat dict penuh bisa direkayasa
    penyerang dengan memenuhkan dict kunci sampah lalu
    menargetkan satu akun korban tanpa lockout."""
    candidates = [(max(times), key) for key, times in _fails.items()
                  if times and len(times) < MAX_FAILS]
    if not candidates:
        return False
    del _fails[min(candidates)[1]]
    return True


def _record_fail(key: tuple[str, str]) -> None:
    """Catat satu percobaan gagal ke lockout (IP, username). Dipakai login
    dan ganti password supaya kedua jalur berbagi penghitung yang sama."""
    if key not in _fails and len(_fails) >= _MAX_FAIL_KEYS:
        # Prune menyeluruh dulu: dict bisa "penuh" hanya oleh entri
        # kedaluwarsa yang belum sempat dibersihkan prune berkala.
        _prune_fails()
    if key not in _fails and len(_fails) >= _MAX_FAIL_KEYS:
        # Penuh oleh kunci aktif: usir kunci belum terkunci paling
        # basi supaya kunci korban baru tetap tercatat. Hanya
        # bila semua kunci sedang terkunci percobaan baru
        # dilupakan, karena mengusirnya membatalkan lockout aktif.
        if not _evict_stale_unlocked():
            return
    _fails.setdefault(key, []).append(time.monotonic())


def _reserve_attempt(key: tuple[str, str]) -> bool:
    """Pesan satu slot percobaan, atau False bila lockout penuh.

    Kegagalan tercatat plus percobaan berjalan dinilai bersama
    (626): tanpa reservasi, ledakan bersamaan semuanya lolos
    cek sebelum kegagalan pertama tercatat sesudah verify.
    Pemanggil wajib _release_attempt di finally."""
    if len(_recent_fails(key)) + _pending_attempts.get(key, 0) \
            >= MAX_FAILS:
        return False
    _pending_attempts[key] = _pending_attempts.get(key, 0) + 1
    return True


def _release_attempt(key: tuple[str, str]) -> None:
    sisa = _pending_attempts.get(key, 0) - 1
    if sisa > 0:
        _pending_attempts[key] = sisa
    else:
        _pending_attempts.pop(key, None)

async def _log_login(db: AsyncSession, *, username: str, user: User | None,
                     success: bool, ip: str | None) -> None:
    """Login (berhasil/gagal) dicatat tanpa password. Commit dilakukan pemanggil
    sebelum raise/return supaya log tidak ikut rollback saat sesi ditutup."""
    await log_activity(
        db, action="user.login", entity_type="user",
        entity_id=str(user.id) if user else username, success=success,
        user_id=user.id if user else None,
        ip_address=None if ip == "-" else ip,
        after={"username": username} if not success else None,
    )

def _normalize_username(value: object) -> str:
    """Bentuk kanonis username untuk lookup dan kunci lockout.

    Skema login/setup menormalisasi (strip + lower) dan user_service
    menyimpan bentuk yang sama, tetapi service adalah gerbang terakhir:
    pemanggil non-router dengan "Budi" sebelumnya tidak menemukan akun
    "budi" dan penghitung lockout-nya terpisah per ejaan huruf. Nilai
    bukan teks menjadi string kosong (tidak pernah cocok akun mana pun),
    bukan AttributeError 500.
    """
    # ascii_lower, bukan str.lower() (putaran 669, pola skema
    # login): K tidak boleh menjadi k pada lookup/lockout.
    return ascii_lower(value.strip()) if isinstance(value, str) else ""


async def login(db: AsyncSession, username: str, password: str, ip: str) -> str:
    username = _normalize_username(username)
    # Password bukan teks (pemanggil non-router): verifikasi tetap
    # dijalankan terhadap string kosong supaya biaya argon2 dan pesan
    # gagalnya sama seperti password salah, bukan TypeError 500 dari
    # argon2. Hasil verifikasi string kosong tidak pernah diterima
    # sebagai login sah (password akun tidak bisa kosong).
    password_is_text = isinstance(password, str)
    candidate = password if password_is_text else ""
    if not isinstance(ip, str):
        # ip bukan teks (list) membuat kunci lockout unhashable
        # dan login meledak TypeError 500 (putaran 139).
        ip = "-"
    key = (ip, username)
    if not _reserve_attempt(key):
        await _log_login(db, username=username, user=None, success=False, ip=ip)
        await db.commit()
        raise _lockout_error(key)
    try:
        # Lipatan ASCII cermin indeks unik parsial
        # uq_users_username_active (putaran 526, bentuk ASCII
        # putaran 670): baris warisan berhuruf besar dari setup lama
        # yang menyimpan apa adanya tidak pernah cocok perbandingan
        # persis melawan masukan yang sudah dinormalisasi huruf
        # kecil, jadi pemiliknya terkunci di luar selamanya.
        # Bukan func.lower: lower() Postgres memetakan K menjadi
        # k sehingga baris warisan "Kadmin" cocok login "kadmin".
        # Username ber-NUL/surogat tunggal (escape JSON \u0000
        # lolos skema login) tidak mungkin cocok akun mana pun
        # dan parameter teksnya ditolak Postgres (22021) atau
        # gagal dikodekan driver: lookup-nya dilewati dan jalur
        # user-tidak-ada di bawah menjawab 401 yang sama sesudah
        # verify dummy, bukan 500 tanpa catatan lockout/audit
        # (putaran 642; sisi log sudah dibersihkan putaran 287).
        # db_safe_text mengembalikan objek yang sama hanya untuk
        # teks yang pasti bisa disimpan/dicari di Postgres.
        user = await db.scalar(
            select(User).where(ascii_lower_sql(User.username) == username,
                               User.deleted_at.is_(None))
        ) if db_safe_text(username) is username else None
        if user is None or not user.is_active:
            # Timing oracle: jalankan verify_password dengan biaya argon2 yang sama
            # terhadap hash dummy, supaya "user tidak ada / nonaktif" tidak lebih
            # cepat dari "password salah". Pesan gagalnya pun sama persis.
            await verify_password_async(candidate, _DUMMY_HASH)
            _record_fail(key)
            await _log_login(db, username=username, user=user, success=False, ip=ip)
            await db.commit()
            raise UnauthorizedError("Incorrect username or password")
        verified = await verify_password_async(candidate, user.password_hash)
        if not password_is_text or not verified:
            _record_fail(key)
            await _log_login(db, username=username, user=user, success=False, ip=ip)
            await db.commit()
            raise UnauthorizedError("Incorrect username or password")
        _fails.pop(key, None)
        user.last_login_at = datetime.now(UTC)
        await _log_login(db, username=username, user=user, success=True, ip=ip)
        await db.commit()
        return create_access_token(user.id, user.role, user.password_hash)
    finally:
        _release_attempt(key)

async def _log_change_password_failure(db: AsyncSession, user: User,
                                       ip: str, reason: str) -> None:
    """Kegagalan ganti password dicatat tanpa password apa pun.

    Alasan dibedakan (lockout / password lama salah / password baru
    sama) supaya audit bisa membedakan tebakan kredensial dari
    penolakan kebijakan; commit dilakukan pemanggil sebelum raise
    supaya log tidak ikut rollback, pola yang sama dengan _log_login.
    """
    await log_activity(
        db, action="user.change_password", entity_type="user",
        entity_id=str(user.id), success=False, user_id=user.id,
        ip_address=ip if ip != "-" else None, after={"reason": reason},
    )


async def change_password(db: AsyncSession, user: User, old_password: str,
                          new_password: str, ip: str = "-") -> None:
    """Ganti password mandiri: password lama wajib benar, lalu flag
    must_change_password dibersihkan. Mengubah password_hash otomatis mencabut
    semua token lama lewat klaim "ph" di deps (lihat security.py).

    Password baru yang sama dengan password lama ditolak 422 dan flag
    must_change_password tetap menyala (temuan T6): tanpa penolakan ini,
    password sementara hasil reset admin bisa "diganti" dengan dirinya
    sendiri dan berlaku selamanya. Password lama yang salah dicatat ke
    lockout (IP, username) yang sama dengan login, dan lockout yang sudah
    penuh menolak percobaan berikutnya dengan 429.

    Setiap kegagalan dicatat ke audit sebagai user.change_password
    success=False beserta alasannya dan di-commit sebelum galat
    dilempar, sejajar _log_login (putaran 82): sebelumnya sesi curian
    yang menebak password lama hanya menaikkan penghitung lockout
    in-memory tanpa jejak audit apa pun."""
    # Gerbang bentuk cermin skema router (ChangePasswordRequest:
    # baru 1-128 karakter), sebelum lockout dan verifikasi seperti
    # urutan HTTP (422 skema mendahului service): pemanggil
    # non-router sebelumnya bisa menyimpan password kosong yang
    # lalu lolos login sebagai password sah, dan password baru
    # bukan teks meledak AttributeError di verify_password
    # (putaran 121). Password lama bukan teks tidak digerbang di
    # sini: verify_password menjawab False dan jalur
    # wrong_old_password di bawah mencatatnya seperti tebakan
    # salah biasa.
    if not isinstance(new_password, str) or not 1 <= len(new_password) <= 128:
        raise ValidationAppError("New password must be 1-128 characters")
    if not isinstance(ip, str):
        # Cermin gerbang login (putaran 139): ip bukan teks membuat
        # kunci lockout unhashable dan meledak TypeError 500, dan
        # nilai yang sama akan masuk kolom INET log audit
        # (putaran 145).
        ip = "-"
    # Kunci lockout bentuk kanonis yang sama dengan login
    # (putaran 526): username warisan berhuruf besar sebelumnya
    # membagi penghitung gagal antara login dan ganti password.
    key = (ip, _normalize_username(user.username))
    if not _reserve_attempt(key):
        await _log_change_password_failure(db, user, ip, "lockout")
        await db.commit()
        raise _lockout_error(key)
    try:
        # Kunci baris user FOR UPDATE sebelum verifikasi (putaran
        # 274): reset kata sandi manager mengunci baris yang sama
        # (_lock_user_rows), jadi tepat satu dari keduanya menang.
        # Tanpa kunci, ganti kata sandi yang lolos verifikasi atas
        # hash lama menulis hash barunya sesudah reset manager
        # commit dan membatalkan kata sandi sementara manager
        # diam-diam. populate_existing menyegarkan objek deps ke
        # hash terkini sesudah kunci dipegang. Sesi non-Postgres
        # (fake tes) memakai objek yang diteruskan.
        bind = getattr(db, "bind", None)
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            locked = await db.scalar(
                select(User).where(User.id == user.id)
                .with_for_update()
                .execution_options(populate_existing=True))
            if locked is None or locked.deleted_at is not None\
                    or not locked.is_active:
                raise UnauthorizedError("Current password is incorrect")
            user = locked
        if not await verify_password_async(old_password, user.password_hash):
            _record_fail(key)
            await _log_change_password_failure(db, user, ip, "wrong_old_password")
            await db.commit()
            # A wrong current password is a credential failure, not a
            # malformed request: 401 like login (UnauthorizedError),
            # not 422 (round 247). The frontend exempts this endpoint
            # from the 401 login redirect because the session is still
            # valid; the form shows this message in place.
            raise UnauthorizedError("Current password is incorrect")
        if await verify_password_async(new_password, user.password_hash):
            await _log_change_password_failure(db, user, ip, "same_password")
            await db.commit()
            raise ValidationAppError("New password must not be the same as the current password")
        _fails.pop(key, None)
        user.password_hash = await hash_password_async(new_password)
        user.must_change_password = False
        await log_activity(db, action="user.change_password", entity_type="user",
                           entity_id=str(user.id), success=True, user_id=user.id,
                           ip_address=ip if ip != "-" else None)
        await db.commit()
    finally:
        _release_attempt(key)

async def needs_setup(db: AsyncSession) -> bool:
    # Semua baris pengguna dihitung, termasuk yang ter-soft-delete
    # (temuan T9): /setup menjawab 404 sesudah pengguna pertama pernah
    # ada, sesuai DECISIONS.md. Pemulihan akses bila semua pengguna
    # terhapus dilakukan lewat prosedur DB, bukan endpoint publik ini.
    return not await db.scalar(select(func.count(User.id)))

# Cermin pola SetupRequest sesudah normalisasi huruf kecil: service
# menegakkannya lagi supaya pemanggil non-router tidak menyimpan
# username di luar bentuk yang bisa dipakai login.
_SETUP_USERNAME_RE = re.compile(r"[a-z0-9_.-]{3,64}")


async def setup(db: AsyncSession, username: str, full_name: str, password: str) -> str:
    """First Superadmin (PRD 3.4.1). Advisory lock so two racing requests can't both win."""
    # Validasi di service seperti skema router (422 mendahului 404
    # setup-sudah-selesai, urutan yang sama dengan jalur HTTP): bentuk
    # lama menyimpan username apa adanya sehingga "Budi" hasil setup
    # tidak bisa login sebagai "budi", dan nilai bukan teks meledak
    # di flush/hash sebagai 500.
    username = _normalize_username(username)
    if not _SETUP_USERNAME_RE.fullmatch(username):
        raise ValidationAppError(
            "Username must be 3-64 characters: letters, digits, dots, hyphens, or underscores")
    if not isinstance(full_name, str) or not full_name.strip() \
            or len(full_name.strip()) > 255 \
            or any(ord(c) < 32 or ord(c) == 127 for c in full_name):
        raise ValidationAppError("Invalid full name")
    full_name = full_name.strip()
    if not isinstance(password, str) or not 1 <= len(password) <= 128:
        raise ValidationAppError("Password must be 1-128 characters")
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('nexfiber_setup'))"))
    if not await needs_setup(db):
        raise NotFoundError("Not found")
    user = User(username=username, full_name=full_name, password_hash=await hash_password_async(password),
                role=SUPERADMIN, last_login_at=datetime.now(UTC))
    db.add(user)
    await db.flush()
    await log_activity(db, action="user.setup", entity_type="user", entity_id=str(user.id),
                       success=True, user_id=user.id)
    await db.commit()
    return create_access_token(user.id, user.role, user.password_hash)
