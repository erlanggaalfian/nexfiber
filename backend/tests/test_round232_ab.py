"""Putaran 232 (rotasi A API + B lapisan data) — tes.

A232-1/B232-1: nomor VLAN yang sama bisa hidup sebagai baris
global (olt_id NULL) dan baris per-OLT. Semantik master yang
dinyatakan jalur tampil (_service_vlans), sinkron provisioning
(onboarding_sync), dan _installed_mgmt_vlan sendiri adalah
"baris OLT menang atas global bernomor sama". Tetapi himpunan
nomor management di jalur klasifikasi dibangun only dari baris
bertipe management (sync inventaris, refresh-ip, sinkron WAN
running-config, tulis balik mgmt-ip inactive, _installed_mgmt_
vlan, attached-vlans/eth-port): baris per-OLT non-management
tidak pernah bisa menimpa baris global management bernomor
sama, sehingga nomor itu diperlakukan sebagai management di
OLT yang master efektifnya internet. Akibatnya IP host pelanggan
di VLAN itu diklasifikasikan IP manajemen, IP WAN tidak
diderivasi, push TR-069 mode management memakai VLAN pelanggan,
dan penambahan attached/eth-port is rejected sebagai management.
Peta nomor->baris di attached/eth-port juga dibangun urutan id,
not presedensi, jadi baris global bisa menang atas baris OLT
for gerbang egress dan kunci FOR SHARE. Pengganti primer
(_replacement_primary_vlan_id) menyaring tipe di SQL lalu
mencoba global: nomor yang master OLT-nya management tetap bisa
menjadi primer lewat baris global internet-nya.

Perbaikan: satu definisi presedensi di onu_repo
(effective_vlan_types / effective_vlan_by_number /
management_vlan_numbers) dipakai semua situs klasifikasi
berkunci nomor; jalur berkunci id baris (authorize, mgmt-ip)
tidak berubah karena operator memilih barisnya secara eksplisit.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import onu_repo
from app.services import onu_action_service, tr069_service


# --- Unit: presedensi master VLAN (tanpa DB) ---------------------------

def test_b2321_per_olt_internet_overrides_global_management():
    pairs = [(100, None, "management"), (100, 7, "internet"),
             (200, 7, "management"), (300, None, "management")]
    assert onu_repo.management_numbers_from_types(pairs, 7) == {200, 300}


def test_b2321_per_olt_management_overrides_global_internet():
    pairs = [(100, None, "internet"), (100, 7, "management")]
    assert onu_repo.management_numbers_from_types(pairs, 7) == {100}


def test_b2321_precedence_order_independent_and_other_olt_ignored():
    pairs = [(100, 7, "internet"), (100, None, "management"),
             (100, 9, "management"), (400, 9, "management")]
    assert onu_repo.management_numbers_from_types(pairs, 7) == set()
    eff = onu_repo.effective_vlan_types(pairs, 7)
    assert eff[100] == (7, "internet")
    assert 400 not in eff


def _vrow(vlan_id, olt_id, type_="internet", row_id=0):
    return SimpleNamespace(id=row_id, vlan_id=vlan_id, olt_id=olt_id,
                           type=type_, is_active=True)


def test_b2321_effective_row_per_olt_wins_any_order():
    glob = _vrow(100, None, "management", row_id=50)
    own = _vrow(100, 7, "internet", row_id=3)
    other = _vrow(100, 9, "voip", row_id=99)
    for rows in ([glob, own, other], [own, glob, other],
                 [other, glob, own]):
        eff = onu_repo.effective_vlan_by_number(rows, 7)
        assert eff[100] is own


def test_a2321_pick_installed_mgmt_vlan_prefers_effective():
    eff = {100: (7, "internet"), 200: (7, "management"),
           300: (None, "management")}
    # 100 hanya management di baris global; master OLT-nya
    # internet, jadi bukan VLAN manajemen terpasang.
    assert tr069_service._pick_installed_mgmt_vlan([100], eff) is None
    # Baris OLT menang atas global; urutan layanan di dalam
    # kelompok yang sama.
    assert tr069_service._pick_installed_mgmt_vlan(
        [300, 200], eff) == 200
    assert tr069_service._pick_installed_mgmt_vlan(
        [300], eff) == 300
    assert tr069_service._pick_installed_mgmt_vlan([], eff) is None


# --- DB: klasifikasi atas baris nyata ----------------------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _seed(tag):
    async with SessionLocal() as db:
        adm = User(username=f"t232a_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t232_{tag}", host="192.0.2.64", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=29000 + int(tag, 16) % 6000,
                  pon_port_count=2, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        rows = [
            Vlan(olt_id=None, vlan_id=100, name=f"G100-{tag}",
                 type="management", is_active=True),
            Vlan(olt_id=olt.id, vlan_id=100, name=f"O100-{tag}",
                 type="internet", is_active=True),
            Vlan(olt_id=olt.id, vlan_id=200, name=f"O200-{tag}",
                 type="management", is_active=True),
            Vlan(olt_id=None, vlan_id=300, name=f"G300-{tag}",
                 type="management", is_active=True),
            Vlan(olt_id=olt.id, vlan_id=400, name=f"O400-{tag}",
                 type="management", is_active=True),
            Vlan(olt_id=None, vlan_id=400, name=f"G400-{tag}",
                 type="internet", is_active=True),
        ]
        db.add_all(rows)
        await db.flush()
        ids = SimpleNamespace(
            adm=adm.id, olt=olt.id,
            vlan_ids=[r.id for r in rows],
            o100=rows[1].id, g400=rows[5].id)
        await db.commit()
        return ids


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(Vlan).where(
            Vlan.id.in_(ids.vlan_ids)))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == ids.adm))
        await db.execute(delete(User).where(User.id == ids.adm))
        await db.commit()


async def test_b2321_management_numbers_db_precedence():
    await _require_db()
    ids = await _seed(_tag())
    try:
        async with SessionLocal() as db:
            numbers = await onu_repo.management_vlan_numbers(
                db, ids.olt)
        # 100: global management ditimpa internet OLT ini.
        # 200: management OLT. 300: global management tanpa
        # baris OLT. 400: management OLT menimpa internet global.
        assert numbers == {200, 300, 400}
    finally:
        await _cleanup(ids)


async def test_a2321_installed_mgmt_vlan_db_precedence():
    await _require_db()
    ids = await _seed(_tag())
    try:
        async with SessionLocal() as db:
            onu = SimpleNamespace(olt_id=ids.olt,
                                  service_vlan_ids=[100])
            # Hanya 100 terpasang dan master efektifnya internet:
            # bukan VLAN manajemen, push tidak boleh memakainya.
            assert await tr069_service._installed_mgmt_vlan(
                db, onu) is None
            onu.service_vlan_ids = [300, 200]
            assert await tr069_service._installed_mgmt_vlan(
                db, onu) == 200
    finally:
        await _cleanup(ids)


async def test_a2321_replacement_primary_db_precedence():
    await _require_db()
    ids = await _seed(_tag())
    try:
        async with SessionLocal() as db:
            onu = SimpleNamespace(olt_id=ids.olt)
            # 400: master OLT-nya management; baris global
            # internet tidak boleh menjadi primer pengganti.
            assert await onu_action_service._replacement_primary_vlan_id(
                db, onu, [400]) is None
            # Kontrol: 100 master efektifnya internet baris OLT.
            assert await onu_action_service._replacement_primary_vlan_id(
                db, onu, [100]) == ids.o100
    finally:
        await _cleanup(ids)
