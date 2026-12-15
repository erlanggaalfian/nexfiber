"""Putaran 510 E/F — lookup bayangan VLAN tidak dibayar dua kali.

Validasi set_onu_vlan (bulk Configured per item, satuan, dan
worker) menilai dua gerbang berurutan atas baris efektif yang
sama: _reject_effective_management_vlan menyelesaikan baris
bayangan OLT untuk VLAN global (scalar id + kunci FOR SHARE),
lalu require_vlan_egress menyelesaikan bayangan yang sama lagi
dengan scalar entitas penuh sebelum menilai egress-nya. Pada
bulk 200 item ber-VLAN global itu satu query mubazir per item,
di atas query gerbang yang memang perlu. Baris efektif hasil
gerbang pertama kini diteruskan ke gerbang egress; putusan
kedua gerbang tidak berubah.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ValidationAppError
from app.services import onu_service


class _FakeDb:
    """scalar() menjawab menurut bentuk statement; menghitung
    statement ke tabel vlans."""

    def __init__(self, shadow):
        self.shadow = shadow
        self.vlan_statements = 0
        self.onu_statements = 0

    async def scalar(self, stmt):
        sql = str(stmt.compile(dialect=postgresql.dialect()))
        if "FROM vlans" in sql:
            self.vlan_statements += 1
            if sql.startswith("SELECT vlans.id"):
                return self.shadow.id
            return self.shadow
        if "FROM onus" in sql:
            self.onu_statements += 1
            return None
        raise AssertionError(f"statement tak terduga: {sql}")


def _global_vlan():
    return SimpleNamespace(
        id=10, is_active=True, olt_id=None, type="internet",
        vlan_id=100, uplink_ports=None)


def _shadow(**kw):
    base = dict(id=9, is_active=True, olt_id=7, type="internet",
                vlan_id=100, uplink_ports={"xgei_1/1/1": "tagged"})
    base.update(kw)
    return SimpleNamespace(**base)


def _onu():
    return SimpleNamespace(id=5, olt_id=7, vlan_id=999)


async def _validate(db):
    await onu_service._validate_job_payload(
        db, _onu(), "set_onu_vlan", {"vlan_id": 10},
        vlan=_global_vlan())


@pytest.mark.asyncio
async def test_e510_bayangan_diselesaikan_sekali():
    # Bayangan intrinsik (uplink terisi): gerbang manajemen
    # menyelesaikan bayangan (id + FOR SHARE = 2 statement),
    # gerbang egress menilai baris yang sama tanpa lookup lagi.
    db = _FakeDb(_shadow())
    await _validate(db)
    assert db.vlan_statements == 2
    assert db.onu_statements == 0


@pytest.mark.asyncio
async def test_e510_bayangan_management_tetap_ditolak():
    db = _FakeDb(_shadow(type="management"))
    with pytest.raises(ValidationAppError, match="management VLAN"):
        await _validate(db)
    assert db.vlan_statements == 2


@pytest.mark.asyncio
async def test_e510_bayangan_tanpa_egress_tetap_ditolak():
    # Bayangan tanpa uplink dan tanpa ONU pembukti: egress
    # tetap menolak sesudah dua probe pembukti, dan lookup
    # bayangannya tetap sekali.
    db = _FakeDb(_shadow(uplink_ports=None))
    with pytest.raises(ValidationAppError, match="uplink"):
        await _validate(db)
    assert db.vlan_statements == 2
    assert db.onu_statements == 2
