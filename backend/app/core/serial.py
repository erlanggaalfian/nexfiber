"""Bentuk kanonis serial ONU: satu definisi untuk service dan repository.

Serial perangkat selalu huruf besar tanpa spasi tepi. Semua jalur yang
membandingkan atau menyimpan serial (authorize, replace, sync, pencarian,
trafik) harus memakai bentuk ini, supaya 'zteg...' tidak jadi baris atau
hasil pencarian yang berbeda dari 'ZTEG...'.
"""


import re

# Token serial yang sah masuk perintah CLI perangkat: tanpa spasi dan
# tanpa karakter kontrol, pola sama dengan nama profil perangkat.
# Serial ber-spasi atau ber-newline yang lolos sampai worker replace
# menghapus entry ONU lama dulu baru gagal di builder authorize,
# jadi bentuk ini ditolak di skema, di validasi payload, dan di
# worker sebelum perintah destruktif pertama.
SERIAL_PATTERN = r"^[\w.:/-]{4,32}$"
_SERIAL_RE = re.compile(SERIAL_PATTERN)

# Token CLI umum (tipe ONU, nama profil): satu argumen perintah tanpa
# spasi dan tanpa karakter kontrol, pola sama dengan builder perangkat.
CLI_TOKEN_PATTERN = r"^[\w.:/-]+$"
_CLI_TOKEN_RE = re.compile(CLI_TOKEN_PATTERN)


def normalize_serial(serial: str | None) -> str:
    return (serial or "").strip().upper()


def is_valid_serial(serial: str | None) -> bool:
    return bool(serial) and bool(_SERIAL_RE.match(normalize_serial(serial)))


def is_valid_cli_token(value: str | None, max_length: int = 50) -> bool:
    return bool(value) and len(value) <= max_length and bool(_CLI_TOKEN_RE.match(value))
