"""Validasi int payload job untuk worker.

Payload job lama atau rusak tidak melewati validator enqueue masa
kini. Konversi int() polos di worker menerima bool (True menjadi 1)
dan memotong float pecahan diam-diam, atau meledak ValueError yang
di-retry sebagai galat internal. Satu definisi di sini dipakai
semua handler worker yang membaca id/indeks dari payload: nilai
tidak sah adalah ValidationAppError deterministik (permanen).
"""

import re

from app.core.exceptions import ValidationAppError

_INT_RE = re.compile(r"[+-]?\d+")
BIGINT_MAX = 9_223_372_036_854_775_807


def strict_int(value) -> int | None:
    """Int ketat: bool dan float ditolak, string angka bulat diterima."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT_RE.fullmatch(value.strip()):
        return int(value)
    return None


def payload_int(value, label: str, lo: int, hi: int) -> int:
    number = strict_int(value)
    if number is None or not lo <= number <= hi:
        raise ValidationAppError(f"{label} harus angka bulat {lo}-{hi}")
    return number


def payload_int_or_default(value, label: str, lo: int, hi: int,
                           default: int = 1) -> int:
    return default if value is None else payload_int(value, label, lo, hi)


def payload_id(value, label: str) -> int:
    """Id baris DB dari payload: BigInteger positif, bukan bool/teks bebas."""
    return payload_int(value, label, 1, BIGINT_MAX)


def job_payload(job) -> dict:
    payload = getattr(job, "payload", None)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValidationAppError("payload job harus objek")
    return payload
