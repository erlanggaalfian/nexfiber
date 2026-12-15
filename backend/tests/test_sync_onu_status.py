"""Regresi insiden produksi 2026-12-01 19:23-22:23 WIB: poll status ONU
(sync_onu_status) gagal tiap-minute time limit dengan "'<' not supported between
instances of 'int' and 'NoneType'".

Akar: baris ONU tanpa onu_index (authorize menunggu ID / posisi dipakai
ulang serial baru) masuk peta _onus_by_position dengan kunci
(slot, port, None); sorted() on kunci-kunci itu membandingkan None
dengan int dan meledak. Baris tanpa posisi is not akan pernah cocok
dengan sampel device, jadi _onus_by_position kini menyaringnya
(pola sama dengan onboarding_sync._onus_by_position).
"""

from types import SimpleNamespace

from app.drivers.types import OnuStatusSample
from app.services import sync_service


def _onu(id_, index, status):
    return SimpleNamespace(
        id=id_, onu_index=index, status=status,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None,
    )


class _Result:
    rowcount = 1


class _StatusDb:
    """Fake session yang meniru semantik WHERE on query _onus_by_position:
    baris ber-onu_index None only tersaring bila predikatnya memang ada di
    statement — kalau predikatnya hilang, baris None lolos dan sorted()
    di sync_onu_status meledak seperti di produksi."""

    def __init__(self, rows):
        self.rows = rows  # list[(slot, port, onu)]
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "JOIN onus" in text:
            rows = self.rows
            if "onu_index IS NOT NULL" in text:
                rows = [r for r in rows if r[2].onu_index is not None]
            return iter(rows)
        if "FROM pon_ports" in text:
            return iter([(1, 1, 9)])
        return _Result()

    def add(self, obj):
        self.added.append(obj)


class _StatusDriver:
    async def fetch_onu_status(self):
        return [OnuStatusSample(slot=1, port=1, onu_id=1, status="online")]


async def test_status_poll_survives_onu_without_index():
    seen = _onu(1, 1, "online")       # ada di sampel, tetap online
    absent = _onu(2, 2, "online")     # hilang dari sampel -> ditandai offline
    no_index = _onu(3, None, "offline")  # tanpa posisi: pemicu crash lama
    db = _StatusDb([(1, 1, seen), (1, 1, absent), (1, 1, no_index)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)

    out = await sync_service.sync_onu_status(db, olt, _StatusDriver())

    assert out["absent_marked_offline"] == 1
    assert absent.status == "offline"
    assert absent.last_down_reason == "absent_from_device_sample"
    assert seen.status == "online"
    # Baris tanpa posisi tidak disentuh poll status.
    assert no_index.status == "offline" and no_index.last_down_reason is None
