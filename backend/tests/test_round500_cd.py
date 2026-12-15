"""Putaran 500 C/D: baris data walk SNMP persis base_oid bukan instance.

GETBULK/GETNEXT menjawab instance SESUDAH OID permintaan, jadi
baris data ber-OID persis base (OID kolom/skalar itu sendiri,
tanpa suffix instance) adalah agen rusak, sama seperti baris
sebelum subtree yang ditolak putaran 254 D1. Bentuk lama hanya
menolak tup < base, sehingga baris base diterima sebagai data:
pembaca suhu OLT menghitungnya klaim sensor (suhu karangan
bila sendirian, konflik yang menghapus bacaan sah bila
berdampingan), dan decoder tabel menerima baris tanpa suffix.
Varbind exception ber-OID base tetap akhir tabel yang sah, dan
instance .0 skalar tetap diterima.
"""

import pytest

from app.core.exceptions import DriverError
from app.drivers.transport import snmp as snmp_transport
from app.drivers.transport.snmp import SnmpTransport

BASE = "1.3.6.1.2.1.31.1.1.1.1"


class EndOfMibView:
    """Nama tipe persis exception varbind pysnmp."""


class _FakeBulkCmd:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def __call__(self, engine, auth, target, ctx,
                       non_repeaters, max_reps, obj,
                       lexicographicMode=False):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return None, None, 0, [[(oid, value)] for oid, value in page]


async def test_bulkwalk_baris_persis_base_ditolak(monkeypatch):
    fake = _FakeBulkCmd([[(BASE, "bukan instance"),
                          (f"{BASE}.1", "a")],
                         [(f"{BASE}0.1", "tabel sebelah")]])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    with pytest.raises(DriverError, match="requested subtree"):
        await SnmpTransport("192.0.2.50", "c").bulkwalk(BASE)


async def test_walk_v1_baris_persis_base_ditolak(monkeypatch):
    rows = [(BASE, "bukan instance"), (f"{BASE}.1", "a"),
            (f"{BASE}0.1", "tabel sebelah")]

    async def fake_next_cmd(engine, auth, target, ctx, obj):
        return None, None, 0, [rows.pop(0)]

    monkeypatch.setattr(snmp_transport, "nextCmd", fake_next_cmd)
    with pytest.raises(DriverError, match="requested subtree"):
        await SnmpTransport(
            "192.0.2.50", "c", version="1").bulkwalk(BASE)


async def test_bulkwalk_instance_nol_dan_exception_base_sah(monkeypatch):
    # Instance skalar .0 adalah baris data sah sesudah base.
    fake = _FakeBulkCmd([[(f"{BASE}.0", "skalar")],
                         [(f"{BASE}0.1", "tabel sebelah")]])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    rows = await SnmpTransport("192.0.2.50", "c").bulkwalk(BASE)
    assert rows == [(f"{BASE}.0", "skalar")]

    # Varbind exception ber-OID base adalah akhir tabel kosong
    # yang sah, bukan agen rusak.
    fake = _FakeBulkCmd([[(BASE, EndOfMibView())]])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    rows = await SnmpTransport("192.0.2.50", "c").bulkwalk(BASE)
    assert rows == []
