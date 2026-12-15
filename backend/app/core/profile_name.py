"""Satu definisi pembersih nama speed profile (dipakai backend, jangan ulang regex-nya).

Profil hasil impor/sinkron dari OLT yang pernah dikelola SmartOLT membawa token vendor di
namanya (`SMARTOLT-5Mbps`, `5Mbps_SmartOLT`, `SmartOLT 10M`). Token itu bukan bagian paket
pelanggan, jadi dibuang untuk tampilan dan untuk nama baris master yang baru dibuat.

Dipakai di dua titik (DECISIONS: bersih saat DISIMPAN dan saat DITAMPILKAN, supaya data lama
di DB ikut bersih tanpa migrasi data):
  * simpan: speed_profile_service.get_or_create_from_device / sync_from_olt;
  * tampil: speed_profile_service._row, onu_service._row, master_data_service preset out.

`device_profile_id` TIDAK pernah dibersihkan — itu nama profil di device yang dipakai di
command CLI, harus persis.
"""

import re
from functools import lru_cache

from app.core.serial import ascii_upper
from typing import overload

# Token `smartolt` sebagai kata utuh. `\b` tidak dipakai karena `_` termasuk word char di
# Python, padahal `5Mbps_SmartOLT` harus ikut terbersihkan.
_SMARTOLT = re.compile(r"(?<![0-9A-Za-z])smartolt(?![0-9A-Za-z])", re.I)
# Pemisah dobel sisa pembuangan token: `A-_B` -> `A-B`.
_DOUBLE_SEP = re.compile(r"[-_\s]{2,}")


@overload
def clean_profile_name(name: str) -> str: ...
@overload
def clean_profile_name(name: None) -> None: ...


@lru_cache(maxsize=512)
def _clean_profile_name_cached(name: str) -> str:
    """Pembersihan nama profil, di-memo (putaran 358 E): nama
    yang sama dibersihkan dua kali per baris Configured dan
    berulang dalam perbandingan master, padahal nama berbeda
    hanya segelintir dan hasilnya fungsi murni dari nama."""
    out = _DOUBLE_SEP.sub(lambda m: m.group(0)[0], _SMARTOLT.sub("", name)).strip(" -_")
    return out or name


def clean_profile_name(name: str | None) -> str | None:
    """`SMARTOLT-5Mbps` -> `5Mbps`. Nama tanpa token (mis. `KhanzaNet`) tidak berubah.

    Hasil kosong (nama yang isinya cuma token, mis. `SMARTOLT`) -> nama asli, supaya tidak
    pernah tampil kosong. Nama > 128 karakter dibersihkan
    langsung tanpa memo supaya teks masukan raksasa tidak
    menahan memori memo.
    """
    if not name:
        return name
    if len(name) <= 128:
        return _clean_profile_name_cached(name)
    return _clean_profile_name_cached.__wrapped__(name)


# Suffix nama profil di device per arah. Satu definisi untuk
# speed_profile_service (push/sync) dan onu_service (pastikan profil
# ada di OLT sebelum authorize/apply): dua salinan akan menyimpang
# dan melahirkan nama device dobel seperti HFA_Lite-UP_UP.
DEVICE_SUFFIX = {"download": "_DN", "upload": "_UP"}

# Suffix yang dipakai perangkat nyata dan harus dilepas saat menamai
# baris master atau menyusun nama device baru, supaya
# "SMARTOLT-HFA_Lite-UP" + "SMARTOLT-HFA_Lite-DOWN" jadi satu nama
# profil "SMARTOLT-HFA_Lite" di dua arah dan push profil bernama
# HFA_Lite-UP tidak membuat HFA_Lite-UP_UP di OLT. Profil tanpa
# suffix dipakai apa adanya, nama tidak dikarang.
DEVICE_NAME_SUFFIXES = {
    "upload": ("-UP", "_UP"),
    "download": ("-DOWN", "_DOWN", "-DN", "_DN"),
}


def strip_device_suffix(device_name: str, direction: str) -> str:
    """`SMARTOLT-HFA_Lite-UP` + upload -> `SMARTOLT-HFA_Lite`.

    Suffix dilepas berulang: profil device warisan bug push lama
    bernama dobel (`SMARTOLT-HFA_Lite-DOWN_DN`, `...-UP_UP`) adalah
    profil yang sama dengan baris dasarnya, bukan paket kedua.
    Melepas sekali saja membuat sinkron dari OLT menghidupkan lagi
    baris duplikat `HFA_Lite-DOWN` di samping `HFA_Lite` sesudah
    duplikatnya dibersihkan dari master.
    """
    name = device_name
    while True:
        for suffix in DEVICE_NAME_SUFFIXES.get(direction, ()):
            if ascii_upper(name).endswith(suffix) and len(name) > len(suffix):
                name = name[: -len(suffix)]
                break
        else:
            return name
