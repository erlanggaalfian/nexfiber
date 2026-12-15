"""Putaran 464 (audit C/D): cap waktu tersimpan ekstrem.

Penanda penolakan sesi pada payload job dan watermark scrub
pada Setting sama-sama dinilai parser yang menjanjikan bentuk
rusak menjawab None (penanda tidak terbaca / pindai penuh).
Cap ISO sah ber-offset yang konversi UTC-nya keluar rentang
datetime (tahun 0001 offset positif, tahun 9999 offset negatif)
sebelumnya meledakkan OverflowError dari astimezone, lolos dari
except ValueError: probe penundaan worker gagal terhitung dan
scrub sensitif per jam gagal sebelum memindai apa pun, jadi isi
sensitif hasil job tidak pernah ter-scrub.
"""

from types import SimpleNamespace

from app.services import housekeeping_service as hk
from app.worker import main as worker

EXTREME = (
    "0001-01-01T00:00:00+14:00",
    "9999-12-31T23:59:59-14:00",
)


def test_c464_1_penanda_penolakan_sesi_ekstrem_tidak_terbaca():
    for raw in EXTREME:
        job = SimpleNamespace(
            payload={worker.SESSION_REFUSED_AT_KEY: raw})
        assert worker._session_refused_at(job) is None


def test_c464_2_watermark_scrub_ekstrem_jatuh_ke_pindai_penuh():
    for raw in EXTREME:
        assert hk._parse_scrub_watermark(
            {"finished_before": raw}) is None


def test_c464_3_cap_sah_tetap_terbaca():
    job = SimpleNamespace(payload={
        worker.SESSION_REFUSED_AT_KEY: "2026-12-13T08:00:00+07:00"})
    marked = worker._session_refused_at(job)
    assert marked is not None
    assert marked.hour == 1  # 08:00 WIB = 01:00 UTC

    parsed = hk._parse_scrub_watermark(
        {"finished_before": "2020-01-01T07:00:00+07:00"})
    assert parsed is not None
    assert parsed.hour == 0
