"""Bentuk kanonis serial ONU: satu definisi untuk service dan repository.

Serial device selalu huruf besar tanpa spasi tepi. Semua jalur yang
membandingkan atau menyimpan serial (authorize, replace, sync, pencarian,
traffic) harus memakai bentuk ini, supaya 'zteg...' tidak jadi baris atau
hasil pencarian yang berbeda dari 'ZTEG...'.
"""


import re

# Serial GPON yang sah: alfanumerik 8-20 karakter (vendor 4 huruf +
# heksadesimal, bentuk yang terbukti diterima perangkat dan dipakai
# builder replace-sn). Pola lama [\w.:/-]{4,32} menerima "AB12",
# "....", dan huruf Unicode: replace menghapus entry ONU lama dulu
# baru authorize ditolak perangkat, layanan pelanggan putus. Bentuk
# ini ditolak di skema, di validasi payload, dan di worker sebelum
# perintah destruktif pertama. Huruf kecil diterima di pintu masuk
# lalu dinormalisasi uppercase oleh normalize_serial.
SERIAL_PATTERN = r"^[A-Za-z0-9]{8,20}$"
_SERIAL_RE = re.compile(SERIAL_PATTERN)

# Token CLI umum (tipe ONU, nama profil): satu argumen perintah tanpa
# spasi dan tanpa karakter kontrol, pola sama dengan builder perangkat.
# ASCII saja (putaran 155 D1): \w menerima huruf/digit Unicode
# (mis. "Pröfil-Ü") yang diterima API lalu ditolak CLI perangkat
# ASCII atau menyimpang antara DB dan perangkat; charset tipe
# perangkat nyata (_BASEINFO_TYPE_RE driver) sudah ASCII.
CLI_TOKEN_PATTERN = r"^[A-Za-z0-9_.:/-]+$"
_CLI_TOKEN_RE = re.compile(CLI_TOKEN_PATTERN)


def normalize_serial(serial: str | None) -> str:
    return (serial or "").strip().upper()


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
    return bool(serial) and bool(_SERIAL_RE.match(normalize_serial(serial)))


def is_valid_cli_token(value: str | None, max_length: int = 50) -> bool:
    return bool(value) and len(value) <= max_length and bool(_CLI_TOKEN_RE.match(value))
