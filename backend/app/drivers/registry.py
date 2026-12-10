"""vendor+model -> driver class (PRD 4.3). sysObjectID must never be used to pick a
driver (CDATA reports a GPON device under an EPON enterprise OID) — always keyed off the
operator-entered olts.vendor/olts.model fields.
"""

import re

from app.core.exceptions import NotSupportedError, short_repr
from app.drivers.base import OltDriver
from app.drivers.zte_c300 import ZteC300Driver
from app.drivers.zte_c320 import ZteC320Driver

_REGISTRY: dict[tuple[str, str], type[OltDriver]] = {
    ("zte", "C320"): ZteC320Driver,
    ("zte", "C300"): ZteC300Driver,
}

# Model ZTE yang didukung keluarga driver ZXA10 GPON. Tiap model
# punya kelas driver sendiri (turunan ZteGponBaseDriver) supaya
# divergensi firmware per model punya tempatnya dan model baru
# cukup menambah kelas turunan + satu baris registry. Perintah CLI
# dan OID SNMP C300/C320 sama (terverifikasi read-only di OLT SBI
# C300 dan OLT WNG C320); perbedaan yang sudah diketahui dinyatakan
# sebagai hook di kelas turunannya.
ZTE_MODELS = ("C320", "C300")


def canonical_model(vendor: str, model: str) -> str:
    """Bentuk kanonis model OLT dari isian operator.

    Operator mengetik bebas ("c300", "ZXA10 C300", "C-300"): tanpa
    kanonisasi, registry persis-gagal dan OLT ditolak 501 padahal
    modelnya didukung. Kanonis: huruf besar, tanpa spasi/tanda hubung,
    awalan seri ZXA10 dibuang. Model tak dikenal dikembalikan dalam
    bentuk kanonisnya supaya pesan 501 tetap menyebut yang diketik
    operator.
    """
    raw = str(model or "").strip().upper()
    text = re.sub(r"[\s\-_]+", "", raw)
    if vendor == "zte" and text.startswith("ZXA10"):
        text = text[len("ZXA10"):]
    # Model yang seluruhnya awalan/pemisah ("ZXA10", "---") tidak
    # boleh terkanonisasi menjadi string kosong: bentuk kosong
    # menghilangkan isian operator dari pesan 501 dan, pada jalur
    # yang menyimpan hasil kanonis, berisiko tersimpan sebagai
    # model kosong. Kembalikan bentuk mentah ternormalisasi supaya
    # penolakan 501 menyebut yang diketik operator.
    return text or raw


def get_driver_class(vendor: str, model: str) -> type[OltDriver]:
    canonical = canonical_model(vendor, model)
    try:
        return _REGISTRY[(vendor, canonical)]
    except KeyError:
        # Vendor/model tanpa driver = kemampuan belum terimplementasi (501),
        # bukan galat validasi klien dan bukan bug pemrograman. Worker
        # memperlakukannya permanen (retry tidak akan mendaftarkan driver).
        raise NotSupportedError(
            f"Driver for vendor={short_repr(vendor)} model={short_repr(model)} is not supported yet") from None
