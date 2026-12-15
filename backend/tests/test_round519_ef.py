"""Putaran 519 E/F: gerbang VLAN efektif bulk set_onu_vlan sekali per OLT.

Bulk Configured set_onu_vlan ber-VLAN global menilai gerbang
manajemen + egress per item (sampai 200): tiap item menyelesaikan
bayangan OLT yang sama (scalar id + kunci FOR SHARE) dan, bila
bayangannya tidak intrinsik, memprobe ONU pembukti egress yang
sama. Padahal putusannya per OLT tujuan, bukan per ONU, dan
potret bulk lain (profiles/vlan/egress_provers/pon_full) sudah
dimuat sekali sebelum loop. Worker set_onu_vlan tetap menilai
ulang dengan kunci FOR SHARE, jadi potret enqueue ini aman
seperti potret bulk lainnya.

Perbaikan: bayangan semua OLT tujuan dibaca satu statement,
pembukti egress satu statement window (primer dinilai dari id
bayangan per OLT), dan cabang set_onu_vlan menilai dari potret
itu tanpa query per item.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _global_vlan():
    return SimpleNamespace(
        id=10, is_active=True, olt_id=None, type="internet",
        vlan_id=100, uplink_ports=None)


def _shadow(**kw):
    base = dict(id=9, is_active=True, olt_id=7, type="internet",
                vlan_id=100, uplink_ports=None)
    base.update(kw)
    return SimpleNamespace(**base)


class _Res(list):
    def scalars(self):
        return self

    def all(self):
        return list(self)

    def first(self):
        return self[0] if self else None


class _BulkDb:
    """Fake DB bulk set_onu_vlan: menjawab menurut bentuk statement
    dan menghitung statement gerbang VLAN (vlans + probe onus)."""

    def __init__(self, shadow, provers=()):
        self.shadow = shadow
        self.provers = list(provers)
        self.gate_statements = 0

    async def get(self, _model, _id):
        return _global_vlan()

    async def execute(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        if "FROM olts" in sql:  # _olt_states
            return [(7, True, None)]
        if "row_number" in sql:  # _egress_provers
            self.gate_statements += 1
            return [(7, pid) for pid in self.provers]
        if "WHERE vlans.id" in sql:  # snapshot VLAN bulk (595)
            return _Res([_global_vlan()])
        if "FROM vlans" in sql:  # bayangan berkelompok
            self.gate_statements += 1
            return _Res([self.shadow] if self.shadow is not None else [])
        raise AssertionError(f"statement tak terduga: {sql}")

    async def scalar(self, stmt, *_a, **_kw):
        # Bentuk lama per item: scalar id bayangan, kunci FOR
        # SHARE bayangan, probe pembukti onus.
        sql = _sql(stmt)
        self.gate_statements += 1
        if sql.startswith("SELECT vlans.id"):
            return self.shadow.id if self.shadow else None
        if "FROM vlans" in sql:
            return self.shadow
        if "FROM onus" in sql:
            return self.provers[0] if self.provers else None
        raise AssertionError(f"statement tak terduga: {sql}")

    async def commit(self):
        pass

    async def rollback(self):
        pass

    def expunge_all(self):
        pass


async def _run_bulk(monkeypatch, db, n=3):
    serials = [f"ZTEG0000000{i}" for i in range(1, n + 1)]
    targets = {
        serial: SimpleNamespace(
            id=100 + i, olt_id=7, pon_port_id=9,
            config_state="success", onu_index=i, vlan_id=999,
            serial_number=serial)
        for i, serial in enumerate(serials, start=1)}

    async def fake_resolve(_db, ordered, _user):
        return {s: targets[s] for s in ordered}, set()

    monkeypatch.setattr(
        onu_service, "_resolve_enqueue_targets", fake_resolve)
    monkeypatch.setattr(
        onu_service.settings, "allow_write_commands", True)
    job_ids = iter(range(1000, 1000 + n))

    async def fake_enqueue(_db, *_a, **_kw):
        return SimpleNamespace(id=next(job_ids))

    monkeypatch.setattr(
        onu_service.job_service, "enqueue", fake_enqueue)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)
    return await onu_service.enqueue_bulk(
        db, serials, "set_onu_vlan", admin, {"vlan_id": 10})


@pytest.mark.asyncio
async def test_e519_bulk_global_bayangan_dan_pembukti_sekali(monkeypatch):
    # Bayangan tanpa uplink, pembukti ONU lain ada: semua item
    # lolos, gerbang dibayar dua statement total (bayangan +
    # pembukti), bukan per item.
    db = _BulkDb(_shadow(), provers=[999])
    results = await _run_bulk(monkeypatch, db)
    assert [r["error"] for r in results] == [None, None, None]
    assert all(r["job_id"] is not None for r in results)
    assert db.gate_statements == 2


@pytest.mark.asyncio
async def test_e519_bulk_global_tanpa_pembukti_tetap_ditolak(monkeypatch):
    db = _BulkDb(_shadow(), provers=[])
    results = await _run_bulk(monkeypatch, db)
    assert all("uplink" in (r["error"] or "") for r in results)
    assert all(r["job_id"] is None for r in results)
    assert db.gate_statements == 2


@pytest.mark.asyncio
async def test_e519_bulk_bayangan_management_tetap_ditolak(monkeypatch):
    db = _BulkDb(_shadow(type="management"), provers=[999])
    results = await _run_bulk(monkeypatch, db)
    assert all("management VLAN" in (r["error"] or "") for r in results)
    assert all(r["job_id"] is None for r in results)
    # Bayangan management ditolak sebelum egress: pembukti tidak
    # perlu dibaca sama sekali.
    assert db.gate_statements == 1


@pytest.mark.asyncio
async def test_e519_bulk_tanpa_bayangan_intrinsik_global(monkeypatch):
    # Tanpa bayangan baris global intrinsik: satu statement
    # bayangan berkelompok, tanpa probe pembukti per item.
    db = _BulkDb(None, provers=[])
    results = await _run_bulk(monkeypatch, db)
    assert [r["error"] for r in results] == [None, None, None]
    assert db.gate_statements == 1
