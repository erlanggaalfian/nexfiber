"""Sinkron keanggotaan port uplink per VLAN dari device.

Keluhan pemilik 2026-12-08: kolom Port Uplink tab VLAN kosong
for semua VLAN. Akar masalah: `vlan.uplink_ports` hanya
ditulis job set_vlan_ports Nexfiber, is not pernah disinkron
dari stanza device. Device kini sumber kebenaran lewat
dua jalur: inversi stanza inventaris (sync berkala) dan
bacaan live tab Uplink yang stanzanya utuh.
"""

import uuid

import pytest
from sqlalchemy import Update, select, text

from app.core.db import SessionLocal, engine
from app.drivers.types import InterfaceStatus
from app.models.olt import Olt
from app.models.user import User
from app.models.vlan import Vlan
from app.services import olt_service, vlan_service


class _FakeResult:
    def __init__(self, rows, row=None):
        self._rows = rows
        self._row = row

    def first(self):
        return self._row

    def scalars(self):
        return self

    def scalar_one_or_none(self):
        # Putaran 276: muat kolom driver OLT; None = objek gerbang.
        return None

    def all(self):
        return self._rows


class _FakeDb:
    """Sesi palsu: execute mengembalikan baris VLAN yang disiapkan."""

    def __init__(self, vlans, olt):
        self._vlans = vlans
        self._olt = olt
        self.flushes = 0

    async def execute(self, stmt):
        # Putaran 583: sinkron membaca dan menulis satu kolom
        # uplink_ports OLT, bukan entitas penuh lewat db.get.
        if isinstance(stmt, Update):
            if self._olt is not None:
                self._olt.uplink_ports = stmt.compile().params.get(
                    "uplink_ports")
            return _FakeResult([])
        if "olts.uplink_ports" in str(stmt) and "vlans" not in str(stmt):
            row = None if self._olt is None else (
                self._olt.id, self._olt.uplink_ports)
            return _FakeResult([], row=row)
        return _FakeResult(self._vlans)

    async def get(self, _model, _key):
        return self._olt

    async def scalar(self, _stmt):
        # Probe scope ulang sesudah CLI (putaran 320 A2):
        # OLT fake tetap dalam scope pemanggil.
        return 7

    async def flush(self):
        self.flushes += 1

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _vlan(vid, ports=None):
    return Vlan(id=vid, olt_id=7, vlan_id=vid, name=f"VLAN{vid}",
                uplink_ports=ports or {})


@pytest.mark.asyncio
async def test_sinkron_mengisi_dan_membersihkan_port_vlan():
    v100 = _vlan(100)
    v200 = _vlan(200, {"gei_1/3/1": "tagged"})
    olt = Olt(id=7, uplink_ports=[])
    db = _FakeDb([v100, v200], olt)
    changed = await vlan_service.sync_vlan_uplink_ports(
        db, 7, {100: {"xgei_1/3/2": "tagged", "gei_1/3/1": "untagged"}},
        ["gei_1/3/1", "xgei_1/3/2"])
    assert changed == 2
    assert v100.uplink_ports == {"xgei_1/3/2": "tagged",
                                 "gei_1/3/1": "untagged"}
    # VLAN yang tidak dibawa port mana pun dibersihkan (device
    # sumber kebenaran), bukan dibiarkan mengklaim port lama.
    assert v200.uplink_ports == {}
    assert olt.uplink_ports == ["gei_1/3/1", "xgei_1/3/2"]


@pytest.mark.asyncio
async def test_sinkron_tanpa_perubahan_tidak_menulis():
    v100 = _vlan(100, {"xgei_1/3/2": "tagged"})
    olt = Olt(id=7, uplink_ports=["xgei_1/3/2"])
    db = _FakeDb([v100], olt)
    changed = await vlan_service.sync_vlan_uplink_ports(
        db, 7, {100: {"xgei_1/3/2": "tagged"}}, ["xgei_1/3/2"])
    assert changed == 0
    assert v100.uplink_ports == {"xgei_1/3/2": "tagged"}


@pytest.mark.asyncio
async def test_bacaan_interfaces_utuh_menyinkronkan_vlan(monkeypatch):
    """Tab Uplink yang stanzanya utuh memicu sinkron dengan
    peta hasil inversi; stanza sebagian is not memicu."""
    calls = []

    async def fake_sync(db, olt_id, mapping, port_names=None):
        calls.append((olt_id, mapping, port_names))
        return 1

    monkeypatch.setattr(vlan_service, "sync_vlan_uplink_ports", fake_sync)

    class Driver:
        def __init__(self, rows):
            self._rows = rows

        async def fetch_interfaces(self, force=False):
            return self._rows

    def patch(rows):
        olt_service._interfaces_cache.clear()
        olt_service._interfaces_locks.clear()

        async def fake_get_olt(_db, olt_id, _user):
            from types import SimpleNamespace
            return SimpleNamespace(id=olt_id, name="OLT-TEST")

        monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
        monkeypatch.setattr(olt_service, "build_driver",
                            lambda _olt: Driver(rows))

    utuh = [InterfaceStatus(name="xgei_1/3/2", link="up",
                            tagged_vlans="1,100", stanza_read=True)]
    patch(utuh)
    await olt_service.list_interfaces(_FakeDb([], None), 8,
                                      User(id=1, role="admin"))
    assert calls == [(8, {1: {"xgei_1/3/2": "tagged"},
                          100: {"xgei_1/3/2": "tagged"}}, ["xgei_1/3/2"])]

    calls.clear()
    sebagian = [InterfaceStatus(name="xgei_1/3/2", link="up",
                                tagged_vlans="1,100", stanza_read=False)]
    patch(sebagian)
    await olt_service.list_interfaces(_FakeDb([], None), 8,
                                      User(id=1, role="admin"))
    assert calls == []


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_sinkron_port_vlan_di_db_nyata():
    if not await _db_up():
        pytest.skip("DB tes is not tersedia")
    suffix = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"vports-{suffix}", full_name="Uji",
                     password_hash="x", role="admin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"UJI-VPORTS-{suffix}", host="192.0.2.1",
                  vendor="zte", model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id,
                  cli_port=20000 + uuid.uuid4().int % 40000,
                  pon_port_count=2, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        vlan = Vlan(olt_id=olt.id, vlan_id=100, name="VLAN100")
        db.add(vlan)
        await db.commit()
        olt_id, vlan_row_id, owner_id = olt.id, vlan.id, owner.id
    try:
        async with SessionLocal() as db:
            changed = await vlan_service.sync_vlan_uplink_ports(
                db, olt_id, {100: {"xgei_1/3/2": "tagged"}},
                ["xgei_1/3/2"])
            await db.commit()
            assert changed == 1
        async with SessionLocal() as db:
            row = (await db.execute(select(Vlan).where(
                Vlan.id == vlan_row_id))).scalar_one()
            assert row.uplink_ports == {"xgei_1/3/2": "tagged"}
            olt_row = await db.get(Olt, olt_id)
            assert olt_row.uplink_ports == ["xgei_1/3/2"]
    finally:
        async with SessionLocal() as db:
            await db.execute(text(
                "DELETE FROM vlans WHERE id = :i"), {"i": vlan_row_id})
            await db.execute(text(
                "DELETE FROM olts WHERE id = :i"), {"i": olt_id})
            await db.execute(text(
                "DELETE FROM users WHERE id = :i"), {"i": owner_id})
            await db.commit()
