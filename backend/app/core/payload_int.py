"""Validasi int payload job untuk worker.

Payload job lama atau rusak tidak melewati validator enqueue masa
kini. Konversi int() polos di worker menerima bool (True menjadi 1)
dan memotong float pecahan diam-diam, atau meledak ValueError yang
di-retry sebagai galat internal. Satu definisi di sini dipakai
semua handler worker yang membaca id/indeks dari payload: nilai
tidak sah adalah ValidationAppError deterministik (permanen).
"""

import math
import re
from decimal import Decimal

from app.core.exceptions import ValidationAppError

# [0-9] eksplisit, bukan \d: \d cocok digit Unicode dan
# int() menerimanya, sehingga "١٢٣" lolos sebagai 123 di
# semua pemanggil strict_int (269 D8). Angka payload/id
# yang sah adalah digit ASCII.
_INT_RE = re.compile(r"[+-]?[0-9]+")
BIGINT_MAX = 9_223_372_036_854_775_807


def strict_int(value) -> int | None:
    """Int ketat: bool dan float ditolak, string angka bulat diterima.

    String digit di atas batas konversi int Python (4300 digit)
    membuat int() melempar ValueError: tanpa penjaga ini filter
    query/payload berisi digit raksasa menjawab 500, padahal nilai
    semacam itu di luar rentang sah mana pun dan pemanggil menilai
    rentangnya sendiri menjadi 422. Nilai raksasa dikembalikan
    sebagai None (bukan int sah), sama seperti teks bukan angka.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT_RE.fullmatch(value.strip()):
        try:
            return int(value)
        except ValueError:
            return None
    return None


# Desimal ASCII kanonis untuk jalur string safe_float: [0-9]
# eksplisit, bukan \d/float() polos yang menerima digit Unicode
# dan underscore pemisah ("1_0" menjadi 10.0, putaran 621,
# kelas strict_int 269 D8 di berkas ini). Bentuk yang selama ini
# sah dipertahankan: tanda opsional, ".5"/"5.", eksponen, dan
# spasi tepi dinilai lewat strip() sebelum pola ini.
_FLOAT_TEXT_RE = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def safe_float(value) -> float | None:
    """Float finite dari nilai tersimpan/eksternal, atau None.

    `float()` polos atas int raksasa (JSONB suntingan manual,
    pohon ACS) melempar OverflowError, bukan inf seperti float
    teks: pembaca ambang settings, epoch revokasi, dan daya
    optik ACS menjawab 500 untuk satu nilai korup berdigit
    ratusan (putaran 148). Bool ditolak (True bukan pengukuran
    1.0), non-finite (NaN/Infinity, termasuk Decimal raksasa
    yang float()-nya inf) menjadi None: pemanggil menilai None
    sebagai tidak terbaca/default/422 sesuai jalurnya. String
    angka diterima seperti float() lama (jalur astext JSONB
    membaca ambang sebagai teks), tetapi hanya desimal ASCII
    kanonis: underscore/digit Unicode bukan bacaan perangkat
    atau JSONB yang sah (putaran 621)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        try:
            out = float(value)
        except OverflowError:
            return None
    elif isinstance(value, Decimal):
        out = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if _FLOAT_TEXT_RE.fullmatch(text) is None:
            return None
        out = float(text)
    else:
        return None
    return out if math.isfinite(out) else None


def payload_int(value, label: str, lo: int, hi: int) -> int:
    number = strict_int(value)
    if number is None or not lo <= number <= hi:
        raise ValidationAppError(f"{label} must be an integer {lo}-{hi}")
    return number


def payload_int_or_default(value, label: str, lo: int, hi: int,
                           default: int = 1) -> int:
    return default if value is None else payload_int(value, label, lo, hi)


def payload_id(value, label: str) -> int:
    """Id baris DB dari payload: BigInteger positif, bukan bool/teks bebas."""
    return payload_int(value, label, 1, BIGINT_MAX)


def clean_vlan_numbers(value) -> list[int]:
    """Nomor VLAN sah dari nilai tersimpan JSONB `service_vlan_ids`.

    Satu definisi saringan untuk semua pembaca daftar itu (Detail
    ONU, jalur attached-vlans, resolusi VLAN manajemen TR-069,
    tulis balik VLAN primer dan Mgmt IP): bentuk bukan daftar
    (angka/teks/objek hasil suntingan manual) berarti tidak ada
    nomor terbaca, bukan TypeError saat diiterasi atau daftar
    karakter dari teks; anggota bukan int sah 1..4094 (bool, teks,
    null, daftar/objek tak-terhash) dilewati, bukan meledakkan
    dedup/keanggotaan set di pemanggil (putaran 145). Urutan dan
    duplikat dipertahankan: pemanggil yang butuh dedup melakukannya
    atas hasil bersih ini."""
    if not isinstance(value, (list, tuple)):
        return []
    return [n for n in value
            if isinstance(n, int) and not isinstance(n, bool)
            and 1 <= n <= 4094]


def recorded_service_port_indices(value) -> list[int] | None:
    """Indeks service-port tercatat sah dari JSONB tersimpan, atau None.

    Satu definisi untuk gerbang pengurangan Attached VLANs
    (onu_action_service) dan penanda index_recorded Detail ONU
    (onu_service): daftar tersimpan yang memuat entri di luar
    domain builder (1..512, MAX_SERVICE_PORT_INDEX driver)
    adalah daftar tidak terbaca, bukan daftar parsial hasil
    saringan diam-diam — menyaringnya membuat pengurangan VLAN
    meninggalkan service-port di luar domain tetap meneruskan
    VLAN lama (putaran 107 D7). Daftar kosong sah (tercatat,
    tidak ada service-port)."""
    if isinstance(value, list) and all(
            isinstance(n, int) and not isinstance(n, bool)
            and 1 <= n <= 512 for n in value):
        return list(value)
    return None


def job_payload(job) -> dict:
    payload = getattr(job, "payload", None)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValidationAppError("job payload must be an object")
    return payload
