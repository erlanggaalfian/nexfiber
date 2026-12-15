"""Bentuk kanonis serial ONU: satu definisi untuk service dan repository.

Serial device selalu huruf besar tanpa spasi tepi. Semua jalur yang
membandingkan atau menyimpan serial (authorize, replace, sync, pencarian,
traffic) harus memakai bentuk ini, supaya 'zteg...' tidak jadi baris atau
hasil pencarian yang berbeda dari 'ZTEG...'.
"""


import re

# Bentuk longgar serial yang sudah tersimpan/terbaca: alfanumerik
# 8-20 karakter. Dipakai jalur baca dan parser supaya baris lama di
# luar bentuk GPON ketat tetap bisa dicari dan dinilai jujur.
SERIAL_PATTERN = r"^[A-Za-z0-9]{8,20}$"
_SERIAL_RE = re.compile(SERIAL_PATTERN)

# Serial GPON baru yang boleh masuk sistem (authorize/replace):
# vendor 4 karakter alfanumerik (berdigit seperti TF2G sah, serba
# digit bukan vendor) + 8 digit heksadesimal, persis bentuk yang
# diterima OLT dan dikenali parser inventaris driver
# (_GPON_SERIAL_RE). Pola longgar di atas menerima FHTTTEST0042:
# replace menghapus entry ONU lama dulu lalu OLT menolak pembuatan
# pengganti ber-suffix non-heksadesimal, layanan pelanggan putus
# (item 26 antrean test ONU). Huruf kecil diterima di pintu masuk
# lalu dinormalisasi uppercase oleh normalize_serial.
# Tanpa lookahead (regex pydantic tidak mendukungnya): vendor
# serba digit ditolak dengan menuntut minimal satu huruf di
# empat karakter pertama.
GPON_SERIAL_PATTERN = (
    r"^(?:[A-Za-z][A-Za-z0-9]{3}|[0-9][A-Za-z][A-Za-z0-9]{2}"
    r"|[0-9]{2}[A-Za-z][A-Za-z0-9]|[0-9]{3}[A-Za-z])"
    r"[0-9A-Fa-f]{8}$")
_GPON_SERIAL_RE = re.compile(GPON_SERIAL_PATTERN)
GPON_SERIAL_HINT = (
    "Serial Number must be a GPON serial: 4 vendor characters "
    "followed by 8 hexadecimal digits (for example FHTT0123ABCD)")

# Token CLI umum (tipe ONU, nama profil): satu argumen perintah tanpa
# spasi dan tanpa karakter kontrol, pola sama dengan builder perangkat.
# ASCII saja (putaran 155 D1): \w menerima huruf/digit Unicode
# (mis. "Pröfil-Ü") yang diterima API lalu ditolak CLI perangkat
# ASCII atau menyimpang antara DB dan perangkat; charset tipe
# perangkat nyata (_BASEINFO_TYPE_RE driver) sudah ASCII.
CLI_TOKEN_PATTERN = r"^[A-Za-z0-9_.:/-]+$"
_CLI_TOKEN_RE = re.compile(CLI_TOKEN_PATTERN)


# Hanya a-z yang diangkat: str.upper() memetakan karakter non-ASCII
# menjadi huruf ASCII (ß -> SS, ﬀ -> FF, ſ -> S, ı -> I), sehingga
# "ßHT12345678" berubah menjadi serial GPON sah "SSHT12345678" dan
# lolos gerbang replace sebelum job destruktif dibuat, lalu serial
# berbeda dari yang diketik operator yang diauthorize. Serial device
# selalu ASCII; karakter lain tetap apa adanya supaya pola serial
# menolaknya dan perbandingan menjawab mismatch (putaran 654).
ASCII_LOWER_CHARS = "abcdefghijklmnopqrstuvwxyz"
ASCII_UPPER_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_UPPER = str.maketrans(ASCII_LOWER_CHARS, ASCII_UPPER_CHARS)


def ascii_upper(value: str) -> str:
    """Huruf besar ASCII saja: a-z diangkat, sisanya apa adanya.

    Satu definisi untuk identitas yang dikanonikkan huruf besar
    (serial, kode splitter): str.upper() memetakan karakter
    non-ASCII menjadi huruf ASCII dan mengarang identitas lain.
    """
    return value.translate(_ASCII_UPPER)


_ASCII_LOWER = str.maketrans(ASCII_UPPER_CHARS, ASCII_LOWER_CHARS)


def ascii_lower(value: str) -> str:
    """Huruf kecil ASCII saja: A-Z diturunkan, sisanya apa adanya.

    Cermin ascii_upper untuk identitas yang dikanonikkan huruf
    kecil (username): str.lower() memetakan K (U+212A, tanda
    Kelvin) menjadi k, sehingga "Kadmin" terbaca akun "kadmin"
    (putaran 669).
    """
    return value.translate(_ASCII_LOWER)


def ascii_lower_sql(column):
    """Cermin SQL ascii_lower untuk kolom Postgres.

    lower() Postgres (locale ICU/glibc) juga memetakan K menjadi
    k, jadi lookup func.lower(username) tetap menyamakan baris
    warisan "Kadmin" dengan "kadmin" walau sisi Python sudah
    ascii_lower (putaran 670, sisa 669). translate() hanya
    menurunkan A-Z, persis ascii_lower, dan cocok dengan indeks
    unik ekspresi yang sama (ascii_lower_sql_text).
    """
    from sqlalchemy import func

    return func.translate(column, ASCII_UPPER_CHARS, ASCII_LOWER_CHARS)


def ascii_lower_sql_text(column_name: str = "username") -> str:
    """Ekspresi teks ascii_lower_sql untuk definisi indeks model."""
    return (f"translate({column_name}, '{ASCII_UPPER_CHARS}', "
            f"'{ASCII_LOWER_CHARS}')")


def normalize_serial(serial: str | None) -> str:
    return ascii_upper((serial or "").strip())


def require_serial(serial) -> str:
    """Gerbang serial pemanggil non-router: kembalikan bentuk kanonis.

    Router membatasi serial jalur ke teks 1..50 karakter
    (SerialPath), tetapi service yang dipanggil langsung dengan
    nilai bukan-teks sebelumnya meledak AttributeError di
    normalize_serial (500), serial raksasa mengalir utuh ke query
    dan gema pesan 404, dan karakter kontrol (NUL dari %00) lolos
    ke Postgres sebagai galat 22021. Ketiganya 422 di sini.
    Serial kosong sesudah strip tetap mengembalikan "" supaya
    pemanggil menjawab 404 jujur seperti sebelumnya; pola
    SERIAL_PATTERN sengaja tidak ditegakkan di jalur baca karena
    baris lama bisa ber-serial di luar pola itu.
    """
    from app.core.exceptions import ValidationAppError, short_repr

    if not isinstance(serial, str):
        raise ValidationAppError(
            f"Serial Number must be text: {short_repr(serial)}")
    if len(serial) > 50:
        raise ValidationAppError(
            f"Serial Number must be at most 50 characters: {short_repr(serial)}")
    if any(ord(c) < 32 or ord(c) == 127 for c in serial):
        raise ValidationAppError(
            f"Serial Number must not contain control characters: {short_repr(serial)}")
    return normalize_serial(serial)


def serial_verdict(sample_serial: str | None, onu_serial: str | None) -> str:
    """Putusan verifikasi serial sampel berbasis posisi (putaran 66,
    dipindah ke sini putaran 90 supaya cermin provisioning memakai
    definisi yang sama dengan sinkron status/optik).

    "legacy": driver tidak menyediakan serial (None) — perilaku
    berbasis posisi lama, untuk driver/fake tanpa walk serial.
    "unverified": serial posisi tidak terbaca/ambigu ("") — sampel
    dilewati. "mismatch": serial device pada posisi ini bukan
    serial baris DB-nya — posisi sedang dipakai ONU lain, sampel
    dilewati supaya data tidak tertulis ke baris pasangan yang
    salah. "ok": serial cocok (kanonis).
    """
    if sample_serial is None:
        return "legacy"
    if not sample_serial:
        return "unverified"
    if normalize_serial(sample_serial) != normalize_serial(onu_serial or ""):
        return "mismatch"
    return "ok"


def is_valid_serial(serial: str | None) -> bool:
    return bool(serial) and bool(_SERIAL_RE.fullmatch(normalize_serial(serial)))


def serial_out(value):
    """Serial tersimpan -> bentuk kanonis jalur tulis untuk nilai
    yang sah (strip + uppercase, pola longgar SERIAL_PATTERN);
    di luar domain tampil apa adanya: identitas wajib tidak
    dikarang dan barisnya tidak hilang dari daftar (pola
    required_text_out/username_out skema respons, putaran 557).
    None tetap None."""
    if not isinstance(value, str):
        return value
    return normalize_serial(value) if is_valid_serial(value) else value


def is_valid_gpon_serial(serial: str | None) -> bool:
    """Gerbang serial BARU (authorize/replace), bukan jalur baca."""
    return bool(serial) and bool(
        _GPON_SERIAL_RE.fullmatch(normalize_serial(serial)))


def is_valid_cli_token(value: str | None, max_length: int = 50) -> bool:
    # fullmatch, bukan match: `$` pola cocok sebelum newline
    # penutup, jadi "TYPE\n" lolos match lalu tersimpan/terkirim
    # mentah (putaran 353 A353-1, kelas yang sama di core.pppoe,
    # username VPN, dan path TR-069).
    return bool(value) and len(value) <= max_length and bool(_CLI_TOKEN_RE.fullmatch(value))
