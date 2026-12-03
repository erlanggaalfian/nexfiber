"""Bentuk kanonis serial ONU: satu definisi untuk service dan repository.

Serial perangkat selalu huruf besar tanpa spasi tepi. Semua jalur yang
membandingkan atau menyimpan serial (authorize, replace, sync, pencarian,
trafik) harus memakai bentuk ini, supaya 'zteg...' tidak jadi baris atau
hasil pencarian yang berbeda dari 'ZTEG...'.
"""


def normalize_serial(serial: str | None) -> str:
    return (serial or "").strip().upper()
