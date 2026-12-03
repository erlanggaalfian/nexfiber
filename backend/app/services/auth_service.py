import time
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError, ValidationAppError, UnauthorizedError
from app.core.rbac import SUPERADMIN
from app.core.security import create_access_token, hash_password, verify_password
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
    value = _prune_token_state(dict(row.value) if row is not None else {}, now)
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
    value = _prune_token_state(dict(row.value) if row is not None else {}, now)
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
    value = {uid: ep for uid, ep in dict(row.value if row is not None else {}).items()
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
    epoch = (row.value or {}).get(str(user_id))
    return float(epoch) if isinstance(epoch, (int, float)) else None


def token_revoked_by_epoch(payload: dict, epoch: float | None) -> bool:
    """True bila token diterbitkan sebelum epoch logout pengguna.

    Token tanpa iat (diterbitkan sebelum klaim iat ada) tidak bisa
    membuktikan dirinya terbit sesudah logout, jadi bila epoch ada token
    semacam itu ikut ditolak; tanpa epoch (belum pernah logout) token
    lama tetap diterima sampai kedaluwarsa."""
    if epoch is None:
        return False
    iat = payload.get("iat")
    if not isinstance(iat, (int, float)):
        return True
    return float(iat) < epoch


async def is_token_jti_recorded(db: AsyncSession, key: str, jti: str) -> bool:
    """Cek baca-saja (tanpa tulis/prune): dipakai di jalur autentikasi tiap
    request, jadi tidak boleh menambah write di sana."""
    row = await db.get(Setting, key)
    # Guard tipe: db.get(Setting, ...) di DB nyata mengembalikan Setting/None,
    # tapi tes unit lama memakai FakeDb yang mengembalikan User untuk model
    # apa pun — baris yang bukan Setting tidak boleh dibaca sebagai daftar.
    if not isinstance(row, Setting):
        return False
    exp = (row.value or {}).get(jti)
    return isinstance(exp, (int, float)) and exp > datetime.now(UTC).timestamp()


async def token_revocation_state(
        db: AsyncSession, user_id: int, jti: str | None) -> tuple[bool, float | None]:
    """(jti tercabut, epoch logout) dalam SATU query untuk jalur autentikasi.

    deps sebelumnya menembak dua lookup PK terpisah per request
    (is_token_jti_recorded + revocation_epoch): dua round-trip untuk dua
    baris `settings` yang selalu dibaca bersamaan. Satu SELECT atas kedua
    kunci memberi jawaban yang sama; semantik tiap bagian tidak berubah
    (jti hanya tercabut bila exp-nya masih di masa depan, epoch hanya
    angka). jti None berarti token tanpa klaim jti: bagian jti selalu
    False, epoch tetap dibaca."""
    rows = (await db.execute(
        select(Setting.key, Setting.value).where(
            Setting.key.in_([REVOKED_TOKENS_KEY, REVOKED_BEFORE_KEY]))
    )).all()
    values = {key: value for key, value in rows}
    revoked = False
    if jti is not None:
        exp = (values.get(REVOKED_TOKENS_KEY) or {}).get(jti)
        revoked = isinstance(exp, (int, float)) \
            and exp > datetime.now(UTC).timestamp()
    epoch_raw = (values.get(REVOKED_BEFORE_KEY) or {}).get(str(user_id))
    epoch = float(epoch_raw) if isinstance(epoch_raw, (int, float)) else None
    return revoked, epoch

MAX_FAILS = 5
WINDOW_S = 15 * 60
# Batas darurat agar dict lockout tidak tumbuh tanpa batas bila ada yang mem-probe
# banyak username/IP: entri kedaluwarsa dibersihkan di setiap login. Bila dict
# sudah penuh, percobaan gagal BARU TIDAK dicatat (dilupakan), bukan mengusir
# entri lockout aktif demi kunci baru — mengusir entri aktif sama saja
# membatalkan lockout akun yang sedang dikunci. Konsekuensinya: saat dict penuh,
# penyerang yang mem-probe username baru tidak ikut terkunci, tetapi tidak ada
# lockout aktif yang bisa dibatalkan dari luar. Pindah ke tabel DB adalah
# perbaikan yang benar bila batas ini sering tercapai (lihat pilihan di laporan).
_MAX_FAIL_KEYS = 5000
# Hash argon2 format valid yang dipakai sebagai "pengganti" saat user tidak ada
# atau nonaktif: verify_password tetap dijalankan dengan biaya yang sama,
# supaya waktu respons tidak membocorkan ada/tidaknya akun (timing oracle).
# Dibuat sekali saat import, bukan per login, dan bukan hash akun nyata mana pun.
_DUMMY_HASH = hash_password("nexfiber-dummy-password-yang-bukan-akun-nyata")

# ponytail: in-memory, valid for the single uvicorn process install.sh runs; move to a DB
# table if the API ever runs multiple workers. Keterbatasan yang tersisa: lockout
# hilang saat restart, dan di balik satu proxy semua user berbagi IP yang sama
# (kunci (ip, username) tetap membatasi per username, tapi penyerang bisa mengunci
# akun korban yang berbagi IP egress). Ini bukan pengganti rate-limit per akun di DB.
_fails: dict[tuple[str, str], list[float]] = {}

class TooManyAttempts(AppError):
    status_code = 429

def _prune_fails() -> None:
    """Buang HANYA entri kedaluwarsa dari SEMUA kunci.

    Sengaja tidak lagi mengusir kunci tertua saat dict penuh: entri yang masih
    dalam jendela adalah lockout aktif, dan mengusirnya membatalkan lockout.
    Pembatasan ukuran kini ditangani di titik pencatatan (login gagal): kunci
    baru tidak dicatat bila dict sudah penuh.
    """
    cutoff = time.monotonic() - WINDOW_S
    for key in list(_fails):
        kept = [t for t in _fails[key] if t > cutoff]
        if kept:
            _fails[key] = kept
        else:
            del _fails[key]

def _recent_fails(key: tuple[str, str]) -> list[float]:
    _prune_fails()
    return _fails.get(key, [])


def _record_fail(key: tuple[str, str]) -> None:
    """Catat satu percobaan gagal ke lockout (IP, username). Dipakai login
    dan ganti password supaya kedua jalur berbagi penghitung yang sama."""
    if key not in _fails and len(_fails) >= _MAX_FAIL_KEYS:
        return  # Dict penuh: lupakan percobaan baru, jangan usir lockout aktif.
    _fails.setdefault(key, []).append(time.monotonic())

async def _log_login(db: AsyncSession, *, username: str, user: User | None,
                     success: bool, ip: str | None) -> None:
    """Login (berhasil/gagal) dicatat tanpa password. Commit dilakukan pemanggil
    sebelum raise/return supaya log tidak ikut rollback saat sesi ditutup."""
    await log_activity(
        db, action="user.login", entity_type="user",
        entity_id=str(user.id) if user else username, success=success,
        user_id=user.id if user else None, ip_address=ip,
        after={"username": username} if not success else None,
    )

async def login(db: AsyncSession, username: str, password: str, ip: str) -> str:
    key = (ip, username)
    if len(_recent_fails(key)) >= MAX_FAILS:
        await _log_login(db, username=username, user=None, success=False, ip=ip)
        await db.commit()
        raise TooManyAttempts("Terlalu banyak percobaan gagal. Coba lagi dalam 15 menit")
    user = await db.scalar(
        select(User).where(User.username == username, User.deleted_at.is_(None))
    )
    if user is None or not user.is_active:
        # Timing oracle: jalankan verify_password dengan biaya argon2 yang sama
        # terhadap hash dummy, supaya "user tidak ada / nonaktif" tidak lebih
        # cepat dari "password salah". Pesan gagalnya pun sama persis.
        verify_password(password, _DUMMY_HASH)
        _record_fail(key)
        await _log_login(db, username=username, user=user, success=False, ip=ip)
        await db.commit()
        raise UnauthorizedError("Username atau password salah")
    if not verify_password(password, user.password_hash):
        _record_fail(key)
        await _log_login(db, username=username, user=user, success=False, ip=ip)
        await db.commit()
        raise UnauthorizedError("Username atau password salah")
    _fails.pop(key, None)
    user.last_login_at = datetime.now(UTC)
    await _log_login(db, username=username, user=user, success=True, ip=ip)
    await db.commit()
    return create_access_token(user.id, user.role, user.password_hash)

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
    penuh menolak percobaan berikutnya dengan 429."""
    key = (ip, user.username)
    if len(_recent_fails(key)) >= MAX_FAILS:
        raise TooManyAttempts("Terlalu banyak percobaan gagal. Coba lagi dalam 15 menit")
    if not verify_password(old_password, user.password_hash):
        _record_fail(key)
        raise ValidationAppError("Password lama salah")
    if verify_password(new_password, user.password_hash):
        raise ValidationAppError("Password baru tidak boleh sama dengan password lama")
    _fails.pop(key, None)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    await log_activity(db, action="user.change_password", entity_type="user",
                       entity_id=str(user.id), success=True, user_id=user.id,
                       ip_address=ip if ip != "-" else None)
    await db.commit()

async def needs_setup(db: AsyncSession) -> bool:
    # Semua baris pengguna dihitung, termasuk yang ter-soft-delete
    # (temuan T9): /setup menjawab 404 sesudah pengguna pertama pernah
    # ada, sesuai DECISIONS.md. Pemulihan akses bila semua pengguna
    # terhapus dilakukan lewat prosedur DB, bukan endpoint publik ini.
    return not await db.scalar(select(func.count(User.id)))

async def setup(db: AsyncSession, username: str, full_name: str, password: str) -> str:
    """First Superadmin (PRD 3.4.1). Advisory lock so two racing requests can't both win."""
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('nexfiber_setup'))"))
    if not await needs_setup(db):
        raise NotFoundError("Not found")
    user = User(username=username, full_name=full_name, password_hash=hash_password(password),
                role=SUPERADMIN, last_login_at=datetime.now(UTC))
    db.add(user)
    await db.flush()
    await log_activity(db, action="user.setup", entity_type="user", entity_id=str(user.id),
                       success=True, user_id=user.id)
    await db.commit()
    return create_access_token(user.id, user.role, user.password_hash)
