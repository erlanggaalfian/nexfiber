import asyncio
import base64
import hashlib
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.core.config import settings
from app.core.exceptions import ValidationAppError
from app.core.payload_int import BIGINT_MAX, strict_int

_hasher = PasswordHasher()

# Token SSE sekali pakai: cukup lama untuk EventSource sempat tersambung,
# cukup pendek sehingga token yang bocor ke log/proxy cepat tidak berguna.
SSE_TOKEN_SECONDS = 120


def hash_password(raw: str) -> str:
    # Surogat tunggal (escape JSON "\ud800" lolos skema password
    # 1-128 karakter) tidak bisa dikodekan UTF-8: argon2
    # melempar UnicodeEncodeError mentah sehingga setup/ganti/
    # buat password menjawab 500, bukan 422 berlabel (putaran
    # 655). Satu gerbang di definisi bersama ini menutup semua
    # jalur simpan password sekaligus.
    if not isinstance(raw, str):
        raise ValidationAppError("Password is invalid")
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationAppError("Password is invalid") from None
    return _hasher.hash(raw)


# Argon2 memakan ~240 ms CPU per verify/hash (terukur putaran
# 320 A3): menjalankannya sinkron di jalur async memblokir event
# loop selama itu, jadi banjir login tak terautentikasi dengan
# username bergilir (lockout per (IP, username) tidak menolong)
# menghentikan seluruh API. Varian async menjalankannya di
# thread terpisah dengan semaphore thread kecil supaya jumlah
# argon2 bersamaan tidak membanjiri CPU; semaphore thread (bukan
# asyncio) aman dipakai lintas event loop tes.
_ARGON2_SEM = threading.BoundedSemaphore(4)


def _hash_bounded(raw: str) -> str:
    with _ARGON2_SEM:
        return hash_password(raw)


def _verify_bounded(raw: str, hashed: str) -> bool:
    with _ARGON2_SEM:
        return verify_password(raw, hashed)


async def hash_password_async(raw: str) -> str:
    return await asyncio.to_thread(_hash_bounded, raw)


async def verify_password_async(raw: str, hashed: str) -> bool:
    return await asyncio.to_thread(_verify_bounded, raw, hashed)


def verify_password(raw: str, hashed: str) -> bool:
    # Nilai bukan teks/bytes (pemanggil non-router) adalah password
    # yang salah, bukan AttributeError 500 dari argon2 yang memanggil
    # .encode() atas None/int (putaran 121): jalur login sudah
    # menjaga bentuk ini di service-nya, definisi bersama ini
    # menutup jalur lain (ganti password) di titik yang sama.
    if not isinstance(raw, (str, bytes)) or not isinstance(hashed, str):
        return False
    try:
        return _hasher.verify(hashed, raw)
    except UnicodeEncodeError:
        # Kandidat ber-surogat tunggal (escape JSON "\ud800")
        # atau hash tersimpan korup ber-surogat: keduanya bukan
        # password yang benar, bukan 500 di login/ganti kata
        # sandi tanpa catatan lockout/audit (putaran 655,
        # pasangan hash_password di atas).
        return False
    except (VerificationError, InvalidHash):
        # Hash korup = bukan password yang benar, bukan 500.
        # VerificationError adalah induk VerifyMismatchError dan
        # juga menutup hash berformat argon2 yang salt/parameter/
        # encoding-nya rusak ("Salt is too short", "Decoding
        # failed", alokasi memori mustahil untuk m raksasa):
        # menangkap mismatch saja membiarkan bentuk korup itu
        # meledak 500 di login/ganti kata sandi (putaran 611).
        return False


def password_token_claim(password_hash: str) -> str:
    """Klaim revokasi tanpa kolom DB baru: digest dari password_hash saat ini.

    Token yang diterbitkan setelah perubahan ini membawa klaim "ph"; deps menolak
    token yang klaimnya tidak lagi cocok dengan hash saat ini, sehingga reset/ganti
    password otomatis mencabut semua token lama. Token lama tanpa klaim "ph" (yang
    diterbitkan sebelum perubahan ini) tetap diterima sampai kedaluwarsa — itu
    batasan kompatibilitas yang disengaja, bukan revokasi retroaktif penuh.
    Digest ini bukan password dan bukan hash yang bisa dipakai untuk login: ia
    hanya bisa diverifikasi oleh server yang sudah memegang password_hash.
    """
    return hashlib.sha256(password_hash.encode()).hexdigest()


def create_access_token(user_id: int, role: str, password_hash: str | None = None) -> str:
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=settings.jwt_access_token_minutes)
    # "jti" = id unik per token, dipakai logout (daftar revokasi) — token lama
    # tanpa jti tetap diterima sampai kedaluwarsa, tapi tidak bisa dicabut
    # satu-per-satu (hanya lewat ganti password, klaim "ph").
    # "typ": "access" membedakan token ini dari token SSE ("sse"): jalur akses
    # menolak typ lain supaya token SSE yang bocor ke access log tidak bisa
    # dipakai sebagai token akses penuh (temuan T1 audit 2026-12-03 18:20).
    # "iat" float (presisi sub-detik) dipakai epoch pencabutan logout (T5):
    # token yang diterbitkan sebelum logout ditolak meski jti-nya berbeda.
    payload: dict[str, object] = {"sub": str(user_id), "role": role, "exp": expires,
                                  "typ": "access", "iat": now.timestamp(),
                                  "jti": uuid.uuid4().hex}
    if password_hash is not None:
        payload["ph"] = password_token_claim(password_hash)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    # Token lama (diterbitkan sebelum klaim typ ada) tidak membawa typ dan
    # tetap diterima sampai kedaluwarsa, pola kompatibilitas yang sama dengan
    # klaim ph/jti. Typ yang ADA wajib "access": token SSE (typ "sse") atau
    # typ asing mana pun ditolak di jalur akses.
    typ = payload.get("typ")
    if typ is not None and typ != "access":
        raise ValueError("Bukan token akses")
    return payload


def create_sse_token(user_id: int, role: str, password_hash: str | None = None) -> str:
    """Token SSE sekali pakai, terpisah dari token akses.

    EventSource tidak bisa mengirim header Authorization, jadi token harus lewat
    query string (masuk access log/proxy) — token akses 8 jam tidak boleh
    dipakai di sana. Token ini hanya berlaku SSE_TOKEN_SECONDS detik, membawa
    klaim "typ": "sse", dan ditandai terpakai saat koneksi pertama dibuka
    (lihat jobs.py + auth_service.record_token_jti), sehingga pemakaian kedua
    dengan token yang sama ditolak. Bukan token akses: decode_access_token
    biasa tidak memeriksa "typ", jadi stream WAJIB memakai decode_sse_token.
    """
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=SSE_TOKEN_SECONDS)
    # "iat" float: epoch pencabutan logout (T5) menolak token SSE yang
    # diterbitkan sebelum logout, di gerbang pembuka maupun validasi ulang
    # stream yang sedang berjalan.
    payload: dict[str, object] = {"sub": str(user_id), "role": role, "exp": expires,
                                  "typ": "sse", "iat": now.timestamp(),
                                  "jti": uuid.uuid4().hex}
    if password_hash is not None:
        payload["ph"] = password_token_claim(password_hash)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_sse_token(token: str, *, verify_exp: bool = True) -> dict:
    """Decode token SSE; menolak token akses biasa (tanpa klaim typ=sse).

    `verify_exp=True` (default) dipakai GERBANG pembuka koneksi di jobs.py:
    token hanya boleh membuka koneksi dalam 120 detik pertama. Validasi ulang
    DI DALAM stream (job_service._revalidate_stream_token) memakai
    `verify_exp=False` dengan sengaja: begitu koneksi terotentikasi dan token
    ditandai terpakai, umur token pembuka tidak boleh lagi membunuh stream —
    kalau tidak, setiap stream mati tiap 120 detik dan frontend menampilkan
    banner putus berulang. Tanda tangan tetap diverifikasi di kedua jalur, dan
    security stream yang berjalan dipegang pemeriksaan user-aktif + klaim ph
    (password diubah = stream berhenti), bukan exp token pembuka. Token curian
    tetap tidak bisa membuka koneksi kedua karena jti-nya sudah tercatat
    terpakai di gerbang.
    """
    payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm],
                         options={"verify_exp": verify_exp})
    if payload.get("typ") != "sse":
        raise ValueError("Bukan token SSE")
    return payload


def token_user_id(payload: dict) -> int | None:
    """Id pengguna dari klaim `sub` token, ketat seperti gerbang payload lain.

    Server menerbitkan `sub` sebagai string id (create_access_token /
    create_sse_token), tetapi int() polos pada klaim hasil decode menerima
    bool (True menjadi user 1) dan memotong float pecahan (1.9 menjadi
    user 1), serta meledak ValueError pada string digit raksasa. Satu
    definisi di sini untuk deps, gerbang SSE, dan validasi ulang stream:
    nilai bukan id BigInteger positif adalah None, dan pemanggil
    menjawabnya 401 / menghentikan stream seperti token tak sah lain.
    """
    number = strict_int(payload.get("sub"))
    if number is None or not 1 <= number <= BIGINT_MAX:
        return None
    return number


@lru_cache(maxsize=4)
def _fernet_legacy_for(secret: str) -> Fernet:
    digest = hashlib.sha256(secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _fernet_legacy() -> Fernet:
    # Derivasi LAMA (sebelum perbaikan ini): SHA-256 polos tanpa salt/KDF dari
    # app_secret_key. Dipertahankan HANYA untuk membaca kredensial yang sudah
    # tersimpan dengan skema itu — jangan dipakai untuk enkripsi baru.
    return _fernet_legacy_for(settings.app_secret_key)


# Cache kunci turunan per salt (kinerja, putaran 9): PBKDF2 600 ribu iterasi
# memakan ratusan milidetik CPU, dan decrypt_secret dipanggil di jalur panas
# (build_driver tiap job, LIVE tiap detik, Detail ONU tiap buka). Salt acak
# per ciphertext membuat jumlah salt berbeda sama dengan jumlah kredensial
# tersimpan (kecil), jadi cache terbatas ini meniadakan derivasi berulang
# tanpa mengubah format atau kekuatan KDF untuk ciphertext baru. Kunci
# turunan hanya hidup di memori proses yang memang mendekripsi; batas 256
# entri menjaga memori tetap kecil bila kredensial berganti-ganti.
@lru_cache(maxsize=256)
def _fernet_v2_for(salt: bytes, secret: str) -> Fernet:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=600_000)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(secret.encode())))


def _fernet_v2(salt: bytes) -> Fernet:
    # Derivasi BARU: PBKDF2-HMAC-SHA256, salt acak per nilai, 600.000 iterasi
    # (angka rekomendasi OWASP untuk PBKDF2-HMAC-SHA256). Salt disimpan bersama
    # ciphertext, jadi tidak ada secret tambahan yang harus dikelola.
    return _fernet_v2_for(salt, settings.app_secret_key)


@lru_cache(maxsize=1)
def _encryption_salt() -> bytes:
    # Salt enkripsi per proses (kinerja, 2026-12-05): salt acak per
    # nilai membuat cache derivasi tidak pernah kena pada jalur
    # enkripsi, dan adopsi inventaris mengenkripsi ulang password
    # PPPoE 113 ONU tiap siklus metrik: 113 x 0,63 detik PBKDF2 =
    # 71 detik dari 115 detik job. Salt hanya memberi makan KDF
    # dari app_secret_key yang berentropi tinggi; keunikan tiap
    # ciphertext tetap dari IV acak Fernet per token. Salt acak
    # baru tiap proses mulai, disimpan bersama ciphertext seperti
    # sebelumnya, jadi format dan jalur dekripsi tidak berubah.
    return os.urandom(16)


def encrypt_secret(plain: str) -> bytes:
    """Encrypt OLT CLI/SNMP credentials before storing (PRD 4.1: Fernet, APP_SECRET_KEY).

    Format baru (v2): b"v2:" + base64url(salt 16 byte) + b":" + token Fernet.
    Migrasi dua tahap yang aman (tanpa downtime, tanpa kehilangan kredensial):
    tahap 1 (kode ini) — tulis baru memakai v2, baca mendukung v2 DAN skema
    lama; tahap 2 — baris lama berubah menjadi v2 secara oportunis tiap kali
    kredensial OLT itu disimpan ulang lewat form (olt_service memakai
    encrypt_secret yang sama), jadi tidak ada migrasi data massal yang bisa
    merusak kredensial bila secret salah. Baris lama yang belum pernah
    disimpan ulang tetap terbaca lewat jalur legacy sampai kapan pun.
    """
    salt = _encryption_salt()
    token = _fernet_v2(salt).encrypt(plain.encode())
    return b"v2:" + base64.urlsafe_b64encode(salt) + b":" + token


def encrypt_secret_if_changed(current: bytes | None, plain: str | None) -> bytes | None:
    """Enkripsi hanya bila plaintext berubah dari yang tersimpan.

    Jalur sinkron berkala menulis ulang kredensial yang sama tiap
    siklus; mengenkripsi ulang membuang CPU KDF dan membuat baris
    tampak berubah padahal isinya sama. Ciphertext lama yang rusak
    atau berkunci lain tidak bisa dibandingkan: enkripsi ulang
    (perilaku lama), bukan kegagalan.
    """
    if not plain:
        return None
    if current:
        try:
            if decrypt_secret(current) == plain:
                # Konvergensikan salt lama ke salt proses: ciphertext
                # lama bersalt unik per nilai memaksa satu derivasi
                # PBKDF2 per nilai pada tiap proses baru; sesudah
                # satu siklus semua ciphertext berbagi satu salt dan
                # dekripsi cukup satu derivasi per proses.
                if isinstance(current, str):
                    current = current.encode()
                if not current.startswith(b"v2:"):
                    # Ciphertext skema lama (SHA-256 tanpa salt/KDF):
                    # enkripsi ulang ke v2 sekarang juga. Tanpa ini
                    # jalur sinkron mempertahankan derivasi lemah itu
                    # selamanya karena plaintext tidak pernah berubah.
                    return encrypt_secret(plain)
                salt_b64 = current.split(b":", 2)[1]
                if base64.urlsafe_b64decode(salt_b64) != _encryption_salt():
                    return encrypt_secret(plain)
                return current
        except Exception:
            pass
    return encrypt_secret(plain)


def decrypt_secret(ciphertext: bytes) -> str:
    """Dekripsi kredensial: v2 (salt + PBKDF2) bila berawalan b"v2:", kalau
    tidak, skema lama SHA-256 (kompatibilitas baris lama). Token yang rusak
    atau kunci yang salah tetap gagal (InvalidToken) — tidak pernah ditebak
    menjadi plaintext."""
    if isinstance(ciphertext, str):
        ciphertext = ciphertext.encode()
    if ciphertext.startswith(b"v2:"):
        try:
            _, salt_b64, token = ciphertext.split(b":", 2)
            salt = base64.urlsafe_b64decode(salt_b64)
        except ValueError as exc:
            raise InvalidToken("Invalid v2 format") from exc
        return _fernet_v2(salt).decrypt(token).decode()
    return _fernet_legacy().decrypt(ciphertext).decode()


def decrypt_credential(ciphertext: bytes, label: str) -> str:
    """Dekripsi kredensial tersimpan untuk jalur device/worker.

    Ciphertext korup atau kunci aplikasi berubah adalah keadaan
    konfigurasi deterministik: retry job tidak akan memperbaikinya,
    dan InvalidToken mentah terbaca worker sebagai galat internal
    yang di-retry. ValidationAppError permanen dengan pesan jujur
    (tanpa nilai ciphertext) membuat operator menyimpan ulang
    kredensial atau memeriksa kunci aplikasi."""
    try:
        return decrypt_secret(ciphertext)
    except (InvalidToken, ValueError, TypeError, AttributeError) as exc:
        raise ValidationAppError(
            f"{label} could not be decrypted; save the credentials again "
            "or check the application key") from exc
