"""Audit lapisan data 2026-12-03: pindah zone PON, hitungan pending,
N+1 preset, master VLAN layanan, resolusi serial grafik, balapan
get_or_create, hitungan OLT, dan indeks migrasi f3a4b5c6d7e8.

DB nyata, skip bila Postgres mati (pola test_dashboard_sql.py). Semua
baris bertanda UUID dan dibersihkan sendiri.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, event, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import olt_repo, onu_repo
from app.schemas.olt import PonZoneChange
from app.services import graph_data_service, master_data_service, network_master_service
from app.services import olt_service, onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _olt(tag: str, owner_id: int, port: int) -> Olt:
    return Olt(name=f"dl_{tag}_{port}", host="192.0.2.40", vendor="zte", model="C320",
               cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, pon_port_count=16,
               cli_port=20000 + int(tag, 16) % 20000 + port)


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"dl_{tag}", full_name=tag, password_hash="x", role="admin")
        other = User(username=f"dl_{tag}x", full_name=tag, password_hash="x", role="admin")
        db.add_all([admin, other])
        await db.flush()
        olt, olt2 = _olt(tag, admin.id, 1), _olt(tag, admin.id, 2)
        db.add_all([olt, olt2])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon2 = PonPort(olt_id=olt2.id, slot=1, port=1)
        db.add_all([pon, pon2])
        await db.flush()
        zone = Zone(owner_id=admin.id, name=f"Zone {tag}")
        zone_other = Zone(owner_id=other.id, name=f"Zone {tag} lain")
        db.add_all([zone, zone_other])
        await db.flush()
        await db.commit()
    return admin, other, olt, olt2, pon, pon2, zone, zone_other


async def _cleanup(tag: str, admin, other, olts, pons, zones, extra_onu_ids=()):
    async with SessionLocal() as db:
        olt_ids = [o.id for o in olts]
        onu_ids = list(extra_onu_ids) + list((await db.execute(
            select(Onu.id).where(Onu.olt_id.in_(olt_ids)))).scalars().all())
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_(olt_ids)))
        if onu_ids:
            await db.execute(delete(ActivityLog).where(ActivityLog.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id.in_(olt_ids)))
        await db.execute(delete(Vlan).where(Vlan.olt_id.in_(olt_ids)))
        await db.execute(delete(IpPool).where(IpPool.olt_id.in_(olt_ids)))
        await db.execute(delete(OnuPreset).where(
            OnuPreset.owner_id.in_([admin.id, other.id])))
        await db.execute(delete(OnuType).where(OnuType.name.ilike(f"%{tag}%")))
        await db.execute(delete(PonPort).where(PonPort.id.in_([p.id for p in pons])))
        await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        await db.execute(delete(Zone).where(Zone.id.in_([z.id for z in zones])))
        await db.execute(delete(User).where(User.id.in_([admin.id, other.id])))
        await db.commit()


async def test_pon_change_zone_moves_onus_and_enforces_zone_scope():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"DL{tag}1")
            db.add(onu)
            await db.commit()
            onu_id = onu.id
        async with SessionLocal() as db:
            # Zone milik Admin lain: 404, bukan pindah diam-diam (dan bukan
            # 500 AttributeError zone.deleted_at seperti sebelum perbaikan).
            with pytest.raises(NotFoundError):
                await olt_service.pon_change_zone(
                    db, olt.id, 1, 1, PonZoneChange(zone_id=zone_other.id), admin)
            await db.rollback()
        async with SessionLocal() as db:
            result = await olt_service.pon_change_zone(
                db, olt.id, 1, 1, PonZoneChange(zone_id=zone.id), admin)
            assert result.affected == 1
        async with SessionLocal() as db:
            moved = await db.get(Onu, onu_id)
            assert moved.zone_id == zone.id
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_count_pending_matches_list_pending():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            # Serial sudah terdaftar sukses: pending-nya tidak ditawarkan.
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"DL{tag}REG", config_state="success"))
            # Serial terdaftar gagal: pending TIDAK ditawarkan (audit
            # putaran 5). Otorisasi dari Unconfigured untuk serial itu
            # selalu 409 exists_serial dan sync_unconfigured menghapus
            # pending-nya; baris failed ditangani dari Configured.
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"DL{tag}FAIL", config_state="failed"))
            for serial in (f"DL{tag}REG", f"DL{tag}FAIL", f"DL{tag}NEW"):
                db.add(UnconfiguredOnu(
                    olt_id=olt.id, pon_port_id=pon.id, serial_number=serial,
                    first_seen_at=now, last_seen_at=now))
            await db.commit()
        async with SessionLocal() as db:
            rows, total = await onu_repo.list_pending_with_total(
                db, None, scope_olt_ids(admin), limit=1000)
            count = await onu_repo.count_pending(db, scope_olt_ids(admin))
        serials = {r[0].serial_number for r in rows}
        assert serials == {f"DL{tag}NEW"}
        assert count == total == len(rows) == 1
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_list_presets_counts_without_n_plus_1():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            otype = OnuType(name=f"DLTYPE{tag}")
            db.add(otype)
            await db.flush()
            presets = [OnuPreset(owner_id=admin.id, name=f"P{tag}-{i}",
                                 onu_type_id=otype.id) for i in range(3)]
            db.add_all(presets)
            await db.flush()
            for i in range(2):
                db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                           serial_number=f"DL{tag}P{i}", preset_id=presets[0].id))
            await db.commit()
        statements: list[str] = []

        def _count(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        try:
            async with SessionLocal() as db:
                out = (await master_data_service.list_presets_page(db, admin))[0]
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _count)
        by_name = {p.name: p.onu_count for p in out}
        assert by_name[f"P{tag}-0"] == 2
        assert by_name[f"P{tag}-1"] == 0
        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        assert len(selects) <= 2, selects
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_service_vlans_prefers_olt_master_over_global():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    vlan_number = 1000 + int(tag, 16) % 3000
    global_id = None
    try:
        async with SessionLocal() as db:
            glob = Vlan(olt_id=None, vlan_id=vlan_number, name=f"Global {tag}",
                        type="internet")
            local = Vlan(olt_id=olt.id, vlan_id=vlan_number, name=f"Lokal {tag}",
                         type="management")
            db.add_all([glob, local])
            await db.flush()
            global_id = glob.id
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"DL{tag}V", service_vlan_ids=[vlan_number])
            db.add(onu)
            await db.commit()
            onu_id = onu.id
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            out = await onu_service._service_vlans(db, onu)
        assert out is not None and len(out) == 1
        assert out[0].name == f"Lokal {tag}"
        assert out[0].is_management is True
    finally:
        async with SessionLocal() as db:
            if global_id is not None:
                await db.execute(delete(Vlan).where(Vlan.id == global_id))
                await db.commit()
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_graph_serial_resolution_ambiguous_and_scoped():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        serial = f"DL{tag.upper()}AMB"
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=serial))
            db.add(Onu(olt_id=olt2.id, pon_port_id=pon2.id, onu_index=1,
                       serial_number=serial))
            await db.commit()
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError):
                await graph_data_service._onu_ids(db, admin, None, serial.lower())
            resolved = await graph_data_service._onu_ids(db, admin, olt2.id, serial.lower())
            ids = resolved  # daftar konkret cabang serial (putaran 513)
            assert len(ids) == 1  # normalisasi serial + scope per OLT
            # get_row_by_serial tanpa penentu OLT menolak serial kembar
            # dalam scope (perilaku serial kembar 422), bukan memilih
            # baris sembarang.
            with pytest.raises(ValidationAppError):
                await onu_repo.get_row_by_serial(
                    db, serial.lower(), scope_olt_ids(admin))
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_get_or_create_zone_survives_insert_race():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            existing = await master_data_service.get_or_create_zone(
                db, admin.id, f"Race {tag}")
            await db.commit()
            existing_id = existing.id
        async with SessionLocal() as db:
            orig_scalar = db.scalar
            calls = {"n": 0}

            async def stale_scalar(stmt, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return None  # bacaan basi: baris pemenang belum terlihat
                return await orig_scalar(stmt, *args, **kwargs)

            db.scalar = stale_scalar  # type: ignore[method-assign]
            found = await master_data_service.get_or_create_zone(
                db, admin.id, f"Race {tag}")
            assert found is not None and found.id == existing_id
            await db.commit()
        async with SessionLocal() as db:
            rows = list((await db.execute(select(Zone).where(
                Zone.owner_id == admin.id, Zone.name == f"Race {tag}"))).scalars().all())
            assert len(rows) == 1
            await db.execute(delete(Zone).where(Zone.id == existing_id))
            await db.commit()
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_olt_counts_and_soft_delete_share_ownership():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"DL{tag}C1", status="online"))
            # Baris menyimpang (olt_id OLT lain, PON milik olt)
            # tidak bisa lagi disemai: FK gabungan
            # fk_onus_pon_port_olt (putaran 241) menolaknya.
            # Query kepemilikan bersama tetap dipertahankan
            # sebagai pertahanan untuk DB pra-migrasi.
            db.add(Onu(olt_id=olt2.id, pon_port_id=pon2.id, onu_index=2,
                       serial_number=f"DL{tag}C2", status="los"))
            await db.commit()
        async with SessionLocal() as db:
            assert await olt_repo.count_onus(db, olt.id) == 1
            assert await olt_repo.onu_count_by_status(db, olt.id) == {"online": 1}
            deleted = await olt_repo.soft_delete_onus(db, olt.id, datetime.now(UTC))
            assert deleted == 1
            await db.commit()
            remaining = list((await db.execute(select(Onu).where(
                Onu.serial_number.in_([f"DL{tag}C1", f"DL{tag}C2"]),
                Onu.deleted_at.is_(None)))).scalars().all())
            # Hanya ONU OLT ini yang ikut terhapus; ONU OLT lain
            # (C2) utuh.
            assert [o.serial_number for o in remaining] == [f"DL{tag}C2"]
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_ip_pools_bulk_counts():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"DL{tag}IP1", ip_address="10.99.0.5",
                       wan_ip_address="10.98.0.5"))
            db.add(Onu(olt_id=olt2.id, pon_port_id=pon2.id, onu_index=1,
                       serial_number=f"DL{tag}IP2", ip_address="10.99.0.6"))
            db.add(IpPool(name=f"mgmt-{tag}", cidr="10.99.0.0/24",
                          kind="management", olt_id=olt.id))
            db.add(IpPool(name=f"wan-{tag}", cidr="10.98.0.0/24",
                          kind="wan", olt_id=None))
            await db.commit()
        async with SessionLocal() as db:
            pools = (await network_master_service.list_ip_pools_page(db, admin))[0]
        by_name = {p.name: p for p in pools}
        # Pool management terikat olt: hanya IP ONU OLT itu yang dihitung.
        assert by_name[f"mgmt-{tag}"].used_addresses == 1
        assert by_name[f"wan-{tag}"].used_addresses == 1
        async with SessionLocal() as db:
            await db.execute(delete(IpPool).where(
                IpPool.name.in_([f"mgmt-{tag}", f"wan-{tag}"])))
            await db.commit()
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_data_layer_indexes_exist_and_type_name_unique_lower():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with engine.connect() as conn:
        names = {r[0] for r in await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"))}
    for expected in (
        "ix_onus_serial_olt_active", "uq_onus_customer_id_active",
        "ix_onus_olt_status_rx_active", "ix_onus_rx_active",
        "ix_onus_zone_active", "ix_onus_type_active", "ix_onus_vlan_active",
        "ix_onus_dl_profile_active",
        "ix_onus_ul_profile_active", "ix_olt_config_backups_olt_taken",
        "ix_splitters_zone", "ix_splitters_parent", "ix_users_admin_active",
        "uq_onu_type_name_lower", "uq_onu_preset_owner_name_lower",
    ):
        assert expected in names, expected
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        db.add(OnuType(name=f"DLCI{tag}"))
        await db.flush()
        db.add(OnuType(name=f"dlci{tag}"))
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()
    async with SessionLocal() as db:
        await db.execute(delete(OnuType).where(OnuType.name.ilike(f"%{tag}%")))
        await db.commit()


def test_like_contains_escapes_wildcards():
    from app.core.like import like_contains

    assert like_contains("abc") == "%abc%"
    assert like_contains("a%b_c\\d") == "%a\\%b\\_c\\\\d%"


async def test_search_q_underscore_is_literal():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, other, olt, olt2, pon, pon2, zone, zone_other = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"DL{tag}U1", customer_name=f"A_{tag}"))
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"DL{tag}U2", customer_name=f"AX{tag}"))
            await db.commit()
        async with SessionLocal() as db:
            items, total = await onu_service.search_onus(
                db, admin, q=f"A_{tag}", sort="serial", page=1, size=50)
        # "_" pada kata pencarian adalah karakter harfiah, bukan wildcard:
        # hanya nama berunderscore yang cocok.
        assert total == 1
        assert items[0].customer_name == f"A_{tag}"
    finally:
        await _cleanup(tag, admin, other, [olt, olt2], [pon, pon2], [zone, zone_other])


async def test_search_onus_size_none_is_capped(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kwargs):
        captured.update(kwargs)
        return [], 0

    monkeypatch.setattr(onu_repo, "search", fake_search)
    user = User(username="cap", full_name="cap", password_hash="x", role="superadmin")
    items, total = await onu_service.search_onus(
        object(), user, q=None, sort="serial", page=1, size=None)
    assert items == [] and total == 0
    assert captured["size"] == onu_service.CSV_MAX
