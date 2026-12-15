"""Audit area A (API) + B (lapisan data) putaran keenam, jalan 2026-12-03 22:20.

Yang dijaga:
- Ambang dBm per OLT (signal_warn/critical, reject_below) hidup di
  domain Rx sah -40 <= dBm < 0: Value >= 0 yang dulu diterima skema
  (le=10) membuat semua ONU masuk perhatian rx_warn dan
  reject_below memperingatkan setiap authorize. Skema, koersi Python
  (_coerce_dbm), dan ekspresi SQL _olt_warn_expr kini sepakat jatuh
  ke default for Value di luar domain, dan pasangan kritis >=
  peringatan is rejected terhadap keadaan akhir PATCH.
- Ganti password sendiri lewat PATCH /api/users/{id} ditolak:
  jalur itu is not memverifikasi password lama, jadi sesi yang dicuri
  bisa mengganti password permanen tanpa tahu password saat ini.
  Manager menyetel password orang lain tetap sah dan memaksa
  must_change_password.
- Preset merujuk speed profile lewat nama (not FK): ganti nama
  profile meneruskan rujukan preset, hapus dan nonaktifkan profile
  yang dirujuk preset is rejected 409 (pola _ensure_unused VLAN).

Unit tanpa DB for skema/fungsi murni; integrasi DB nyata skip bila
Postgres mati (pola test_round5_api_leftovers.py).
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.core.security import create_access_token
from app.core.signal import (
    SIGNAL_CRITICAL_DEFAULT_DBM,
    SIGNAL_WARN_DEFAULT_DBM,
    olt_reject_below_dbm,
    olt_signal_critical_dbm,
    olt_signal_warn_dbm,
)
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.zone import Zone
from app.repositories import olt_repo
from app.routers.onu_actions import LocationBody
from app.schemas.master_data import OnuPresetCreate, ZoneCreate, ZoneUpdate
from app.schemas.olt_settings import OltSettingsUpdate
from app.schemas.onu import AuthorizeBody, OnuInfoBody
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.schemas.user import UserUpdate
from app.services import (
    master_data_service,
    olt_service,
    onu_service,
    speed_profile_service,
    user_service,
)
from app.services.onu_action_service import _id_field, port_config_entry


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- unit

def test_dbm_threshold_schema_domain():
    for field in ("signal_warn_dbm", "signal_critical_dbm", "reject_below_dbm"):
        for bad in (0, 5, 10, -40.5):
            with pytest.raises(ValidationError):
                OltSettingsUpdate(**{field: bad})
        OltSettingsUpdate(**{field: -40})
        OltSettingsUpdate(**{field: -0.5})


def test_coordinate_pair_must_be_complete():
    # Badan penuh: separuh pasangan ditolak skema.
    with pytest.raises(ValidationError):
        ZoneCreate(name="Z", latitude=-7.8)
    with pytest.raises(ValidationError):
        ZoneCreate(name="Z", longitude=110.8)
    ZoneCreate(name="Z", latitude=-7.8, longitude=110.8)
    ZoneCreate(name="Z")
    with pytest.raises(ValidationError):
        AuthorizeBody(olt_id=1, serial_number="ABCD1234", customer_id="C1",
                      customer_name="Customer", latitude=-7.8)


def test_dbm_threshold_coerce_falls_back_outside_domain():
    assert olt_signal_warn_dbm({"signal_warn_dbm": 5}) == SIGNAL_WARN_DEFAULT_DBM
    assert olt_signal_warn_dbm({"signal_warn_dbm": -50}) == SIGNAL_WARN_DEFAULT_DBM
    assert olt_signal_warn_dbm({"signal_warn_dbm": -29}) == -29
    assert olt_signal_critical_dbm(
        {"signal_critical_dbm": 0}) == SIGNAL_CRITICAL_DEFAULT_DBM
    assert olt_reject_below_dbm({"reject_below_dbm": 5}) is None
    assert olt_reject_below_dbm({"reject_below_dbm": -31}) == -31


# ---------------------------------------------------------------- DB

async def _seed(tag: str):
    async with SessionLocal() as db:
        root = User(username=f"r6_root_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        admin = User(username=f"r6_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add_all([root, admin])
        await db.flush()
        olt = Olt(name=f"r6_{tag}", host="192.0.2.80", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        await db.commit()
    return SimpleNamespace(root=root, admin=admin, olt=olt)


async def _cleanup(ids) -> None:
    # Urutan mengikuti FK: job dan log menunjuk ONU, ONU menunjuk
    # splitter/PON/zone, splitter menunjuk zone, semuanya menunjuk OLT.
    # Tes yang gagal di tengah tetap bersih lewat jalur ini.
    from app.models.splitter import Splitter
    from app.models.zone import Zone

    async with SessionLocal() as db:
        user_ids = [ids.root.id, ids.admin.id]
        await db.execute(delete(Job).where(Job.olt_id == ids.olt.id))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_(user_ids)
            | (ActivityLog.olt_id == ids.olt.id)))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
        await db.execute(delete(Splitter).where(
            Splitter.olt_id == ids.olt.id))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id == ids.olt.id))
        await db.execute(delete(Zone).where(Zone.owner_id.in_(user_ids)))
        await db.execute(delete(OnuPreset).where(
            OnuPreset.owner_id.in_(user_ids)))
        await db.execute(delete(SpeedProfile).where(
            SpeedProfile.olt_id == ids.olt.id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt.id))
        # Admin menunjuk root lewat admin_id: hapus anak dulu,
        # satu DELETE IN bisa menghapus induk lebih dulu dan
        # menabrak FK users_admin_id_fkey di skema bermigrasi.
        await db.execute(delete(User).where(User.id == ids.admin.id))
        await db.execute(delete(User).where(User.id == ids.root.id))
        await db.commit()


@pytest.mark.asyncio
async def test_dbm_threshold_pair_order_enforced_on_final_state():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            # Pasangan terbalik dalam satu PATCH ditolak.
            with pytest.raises(ValidationAppError):
                await olt_service.update_olt_settings(
                    db, ids.olt.id,
                    OltSettingsUpdate(signal_warn_dbm=-32,
                                      signal_critical_dbm=-30),
                    ids.admin)
            # Pasangan sah tersimpan.
            out = await olt_service.update_olt_settings(
                db, ids.olt.id,
                OltSettingsUpdate(signal_warn_dbm=-30,
                                  signal_critical_dbm=-32),
                ids.admin)
            assert out.signal_warn_dbm == -30
            # PATCH parsial yang membuat keadaan akhir terbalik ditolak:
            # critical -29 >= warn tersimpan -30.
            with pytest.raises(ValidationAppError):
                await olt_service.update_olt_settings(
                    db, ids.olt.id,
                    OltSettingsUpdate(signal_critical_dbm=-29),
                    ids.admin)
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_self_password_via_user_patch_rejected():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            # Password sendiri lewat PATCH pengguna: ditolak, hash tidak
            # berubah. Aktor Superadmin karena visibilitas Admin tidak
            # mencakup barisnya sendiri (404 lebih dulu di sana).
            with pytest.raises(ValidationAppError):
                await user_service.update_user(
                    db, ids.root.id,
                    UserUpdate(password="password-baru-123"), ids.root)
            root = await db.get(User, ids.root.id)
            assert root.password_hash == "x"
            # Manager menyetel password orang lain tetap sah + wajib ganti.
            out = await user_service.update_user(
                db, ids.admin.id,
                UserUpdate(password="password-baru-123"), ids.root)
            assert out.must_change_password is True
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_coordinate_pair_patch_final_state():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            zone = await master_data_service.create_zone(
                db, ZoneCreate(name=f"R6Z-{tag}", latitude=-7.8,
                               longitude=110.8), ids.admin)
            # Mengosongkan satu sisi saja ditolak terhadap keadaan akhir.
            with pytest.raises(ValidationAppError):
                await master_data_service.update_zone(
                    db, zone.id, ZoneUpdate(latitude=None), ids.admin)
            # Mengosongkan keduanya sah.
            out = await master_data_service.update_zone(
                db, zone.id, ZoneUpdate(latitude=None, longitude=None),
                ids.admin)
            assert out.latitude is None and out.longitude is None
            # Mengisi satu sisi saja dari kosong juga ditolak.
            with pytest.raises(ValidationAppError):
                await master_data_service.update_zone(
                    db, zone.id, ZoneUpdate(longitude=110.8), ids.admin)
            await master_data_service.delete_zone(db, zone.id, ids.admin)
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_speed_profile_preset_name_references_guarded():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(name=f"R6-{tag}", direction="download",
                                       speed_kbps=20480, olt_id=ids.olt.id),
                ids.admin)
            onu_type = OnuType(name=f"R6T-{tag}")
            db.add(onu_type)
            await db.commit()
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(name=f"R6P-{tag}", onu_type_id=onu_type.id,
                                    download_profile=f"R6-{tag}"),
                ids.admin)

            # Hapus dan nonaktifkan ditolak selama preset merujuk nama ini.
            with pytest.raises(ConflictError):
                await speed_profile_service.delete_profile(
                    db, profile.id, ids.admin)
            with pytest.raises(ConflictError):
                await speed_profile_service.update_profile(
                    db, profile.id, SpeedProfileUpdate(is_active=False),
                    ids.admin)

            # Ganti nama meneruskan rujukan preset ke nama baru.
            renamed = await speed_profile_service.update_profile(
                db, profile.id, SpeedProfileUpdate(name=f"R6B-{tag}"),
                ids.admin)
            assert renamed.name == f"R6B-{tag}"
            row = await db.get(OnuPreset, preset.id)
            assert row.download_profile == f"R6B-{tag}"

            # Sesudah preset dilepas, hapus sah.
            await master_data_service.delete_preset(db, preset.id, ids.admin)
            await speed_profile_service.delete_profile(
                db, profile.id, ids.admin)
            await db.execute(delete(OnuType).where(OnuType.id == onu_type.id))
            await db.commit()
    finally:
        await _cleanup(ids)


# ------------------------------------------------- temuan auditor API

def test_splitter_port_int4_bound():
    # Kolom onus.splitter_port adalah Integer (int4): nilai di atas
    # int4 harus 422 skema, bukan DataError 500 saat flush.
    with pytest.raises(ValidationError):
        AuthorizeBody(olt_id=1, serial_number="ABCD1234", customer_id="C1",
                      customer_name="Customer", splitter_port=9999999999)
    with pytest.raises(ValidationError):
        OnuInfoBody(splitter_port=2147483648)
    with pytest.raises(ValidationError):
        LocationBody(splitter_port=2147483648)
    OnuInfoBody(splitter_port=2147483647)


def test_id_field_bigint_bound():
    # Body dict actions melewati IdInt: id di atas bigint harus
    # ValidationAppError (422), bukan DataError 500 di db.get.
    with pytest.raises(ValidationAppError):
        _id_field({"onu_type_id": 10**25}, "onu_type_id")
    with pytest.raises(ValidationAppError):
        _id_field({"onu_type_id": 0}, "onu_type_id")
    assert _id_field({"onu_type_id": 7}, "onu_type_id") == 7
    assert _id_field({}, "onu_type_id") is None


def test_port_config_entry_stores_only_applied_values():
    # allowed_vlans hanya diterapkan builder untuk trunk/hybrid dan
    # vlan_id hanya untuk tag/hybrid: nilai di luar mode itu tidak
    # boleh tersimpan seolah terpasang di device.
    _, _, access = port_config_entry("eth-port", {
        "port": 1, "mode": "access", "vlan_id": 100,
        "allowed_vlans": [100, 200]})
    assert access["vlan_id"] == 100 and access["allowed_vlans"] == []
    _, _, trunk = port_config_entry("eth-port", {
        "port": 1, "mode": "trunk", "vlan_id": 100,
        "allowed_vlans": [100, 200]})
    assert trunk["vlan_id"] is None and trunk["allowed_vlans"] == [100, 200]
    _, _, hybrid = port_config_entry("wifi-port", {
        "port": 1, "mode": "hybrid", "vlan_id": 100,
        "allowed_vlans": [200]})
    assert hybrid["vlan_id"] == 100 and hybrid["allowed_vlans"] == [200]


def test_owner_scope_id_orphan_user():
    from app.core.rbac import NO_OWNER, owner_scope_id

    orphan = SimpleNamespace(role="user", id=9, admin_id=None)
    assert owner_scope_id(orphan) == NO_OWNER
    assert owner_scope_id(
        SimpleNamespace(role="superadmin", id=1, admin_id=None)) is None
    assert owner_scope_id(
        SimpleNamespace(role="admin", id=3, admin_id=None)) == 3
    assert owner_scope_id(
        SimpleNamespace(role="user", id=9, admin_id=3)) == 3


@pytest.mark.asyncio
async def test_authorize_orphan_splitter_port_rejected():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            pon = PonPort(olt_id=ids.olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            serial = f"R6{tag.upper()}01"
            db.add(UnconfiguredOnu(olt_id=ids.olt.id, pon_port_id=pon.id,
                                   serial_number=serial,
                                   first_seen_at=now, last_seen_at=now))
            await db.commit()
            admin = await db.get(User, ids.admin.id)
            # Port tanpa splitter: port yatim, ditolak seperti jalur edit.
            with pytest.raises(ValidationAppError):
                await onu_service.create_and_enqueue_authorize(
                    db, AuthorizeBody(
                        olt_id=ids.olt.id, serial_number=serial,
                        customer_id=f"CUST-{tag}", customer_name="Customer",
                        splitter_port=3), admin)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id == ids.olt.id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids.olt.id))
            await db.commit()
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_include_inactive_speed_profiles_manager_only():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            plain = User(username=f"r6u_{tag}", full_name=tag,
                         password_hash="x", role="user",
                         admin_id=ids.admin.id)
            profile = SpeedProfile(name=f"INAKTIF-{tag}",
                                   direction="download", speed_kbps=1024,
                                   is_active=False)
            db.add_all([plain, profile])
            await db.commit()
            plain = await db.get(User, plain.id)
            admin = await db.get(User, ids.admin.id)
            # Kontrak kini: include_inactive untuk peran user
            # ditolak 422 jujur, bukan diam-diam diabaikan.
            with pytest.raises(ValidationAppError):
                (await speed_profile_service.list_profiles_page(
                    db, None, plain, include_inactive=True))[0]
            as_admin = (await speed_profile_service.list_profiles_page(
                db, None, admin, include_inactive=True))[0]
            assert profile.id in [p.id for p in as_admin]
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id == profile.id))
            await db.execute(delete(User).where(User.id == plain.id))
            await db.commit()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_access_olt_ids_and_orphan_master_scope():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    extra_ids: list[int] = []
    try:
        async with SessionLocal() as db:
            admin2 = User(username=f"r6b_{tag}", full_name=tag,
                          password_hash="x", role="admin")
            db.add(admin2)
            await db.flush()
            olt2 = Olt(name=f"r6b_{tag}", host="192.0.2.81", vendor="zte",
                       model="C320", cli_username="x",
                       cli_password_enc=b"x", snmp_community_enc=b"x",
                       owner_id=admin2.id, pon_port_count=16,
                       cli_port=30000 + (int(tag, 16) + 7) % 20000)
            plain = User(username=f"r6u_{tag}", full_name=tag,
                         password_hash="x", role="user",
                         admin_id=ids.admin.id)
            zone = Zone(owner_id=ids.admin.id, name=f"Zone-{tag}")
            db.add_all([olt2, plain, zone])
            await db.flush()
            db.add(OltAccess(olt_id=olt2.id, user_id=plain.id))
            await db.commit()
            extra_ids = [admin2.id, plain.id]
            admin = await db.get(User, ids.admin.id)
            # Admin tidak menerima id OLT tenant lain lewat checklist.
            assert await olt_repo.access_olt_ids(
                db, plain.id, scope_olt_ids(admin)) == []
            assert await olt_repo.access_olt_ids(db, plain.id, None) == [olt2.id]
            # User yatim (admin_id NULL) tidak membaca master tenant
            # mana pun. Baris seperti itu kini ditolak ck_users_admin_id,
            # jadi aktornya objek transien: service hanya membaca
            # role/id/admin_id, dan penjaganya harus tetap menutup
            # jalur baca bila constraint suatu hari berubah.
            orphan = User(id=999999999, username=f"r6o_{tag}",
                          full_name=tag, password_hash="x", role="user",
                          admin_id=None)
            zones = (await master_data_service.list_zones_page(db, orphan, None))[0]
            assert zone.id not in [z.id for z in zones]
            with pytest.raises(NotFoundError):
                await master_data_service.get_zone(db, zone.id, orphan)
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id == olt2.id))
            await db.execute(delete(Zone).where(Zone.id == zone.id))
            await db.execute(delete(Olt).where(Olt.id == olt2.id))
            await db.commit()
    finally:
        async with SessionLocal() as db:
            if extra_ids:
                await db.execute(delete(User).where(User.id.in_(extra_ids)))
                await db.commit()
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_delete_onu_details_forwarded_and_bounded():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    serial = f"R6{tag.upper()}02"
    try:
        async with SessionLocal() as db:
            pon = PonPort(olt_id=ids.olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(serial_number=serial, olt_id=ids.olt.id,
                      pon_port_id=pon.id, onu_index=1,
                      customer_id=f"CUST-{tag}", customer_name="Customer",
                      config_state="success", status="online")
            db.add(onu)
            await db.commit()
            onu_id = onu.id
        token = create_access_token(ids.admin.id, "admin", "x")
        headers = {"Authorization": f"Bearer {token}"}
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            # details di atas 500 karakter: 422, bukan tersimpan tak terbatas.
            r = await c.delete(f"/api/onus/{serial}", headers=headers,
                               params={"details": "x" * 501})
            assert r.status_code == 422, r.text
            # details tanpa reason diteruskan ke payload job (dulu dibuang).
            r = await c.delete(f"/api/onus/{serial}", headers=headers,
                               params={"details": "pindah rumah",
                                       "confirm": "true"})
            assert r.status_code == 202, r.text
            job_id = r.json()["job_id"]
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.payload.get("details") == "pindah rumah"
            await db.execute(delete(Job).where(Job.onu_id == onu_id))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id == onu_id))
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids.olt.id))
            await db.commit()
    finally:
        await _cleanup(ids)


# ------------------------------------------------- temuan auditor data

@pytest.mark.asyncio
async def test_get_or_create_splitter_prefers_olt_row():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    from app.models.splitter import Splitter

    code = f"WNG-01B{1000 + int(tag, 16) % 9000}"
    name = f"{code}-Barat"
    try:
        async with SessionLocal() as db:
            # Global dibuat lebih dulu (id lebih kecil): pilihan lama
            # mengikuti urutan fisik dan mengambil baris global ini.
            global_row = Splitter(name=name, code=code, type="odp",
                                  olt_id=None)
            db.add(global_row)
            await db.flush()
            olt_row = Splitter(name=name, code=code, type="odp",
                               olt_id=ids.olt.id)
            db.add(olt_row)
            await db.commit()
            found = await master_data_service.get_or_create_splitter(
                db, name, zone_id=None, olt_id=ids.olt.id)
            assert found is not None and found.id == olt_row.id
            await db.execute(delete(Splitter).where(
                Splitter.id.in_([global_row.id, olt_row.id])))
            await db.commit()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_bulk_enqueue_unexpected_error_per_item(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    serials = [f"R6{tag.upper()}1{i}" for i in (1, 2)]
    try:
        async with SessionLocal() as db:
            pon = PonPort(olt_id=ids.olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onus = [Onu(serial_number=s, olt_id=ids.olt.id,
                        pon_port_id=pon.id, onu_index=i,
                        customer_id=f"CUST-{tag}-{i}",
                        customer_name="Customer",
                        config_state="success", status="online")
                    for i, s in enumerate(serials, start=1)]
            db.add_all(onus)
            await db.commit()
            # Tangkap id sekarang: handler galat enqueue_bulk melakukan
            # expunge_all, sesudah itu atribut objek kedaluwarsa dan
            # tidak bisa dibaca lagi untuk pembersihan di bawah.
            onu_ids = [o.id for o in onus]
            admin = await db.get(User, ids.admin.id)
            real_enqueue = onu_service.job_service.enqueue

            async def flaky_enqueue(db_, job_type, **kw):
                if kw.get("onu_id") == onu_ids[1]:
                    raise RuntimeError("FK balapan simulasi")
                return await real_enqueue(db_, job_type, **kw)

            monkeypatch.setattr(onu_service.job_service, "enqueue",
                                flaky_enqueue)
            results = await onu_service.enqueue_bulk(
                db, serials, "reboot_onu", admin)
            assert len(results) == 2
            assert results[0]["job_id"] is not None
            assert results[0]["error"] is None
            assert results[1]["job_id"] is None
            assert results[1]["error"]
            await db.execute(delete(Job).where(
                Job.onu_id.in_(onu_ids)))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(
                Onu.id.in_(onu_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids.olt.id))
            await db.commit()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_delete_onu_idempotent_when_already_deleted():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            pon = PonPort(olt_id=ids.olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(serial_number=f"R6{tag.upper()}03",
                      olt_id=ids.olt.id, pon_port_id=pon.id, onu_index=1,
                      customer_id=f"CUST-{tag}", customer_name="Customer",
                      config_state="success", status="online",
                      deleted_at=datetime.now(UTC))
            db.add(onu)
            await db.commit()
            # Klaim kedua sesudah percobaan pertama meng-soft-delete:
            # tujuan hapus tercapai, job harus sukses idempoten, bukan
            # failed NotFound.
            job = Job(job_type="delete_onu", onu_id=onu.id,
                      olt_id=ids.olt.id, payload={})
            result = await onu_service.delete_onu(db, job, driver=None)
            assert result.get("idempotent") is True
            await db.execute(delete(Onu).where(Onu.id == onu.id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids.olt.id))
            await db.commit()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_splitter_assign_takes_row_lock():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    from sqlalchemy.exc import DBAPIError

    from app.models.splitter import Splitter
    from app.models.zone import Zone

    serial = f"R6{tag.upper()}04"
    try:
        async with SessionLocal() as db:
            pon = PonPort(olt_id=ids.olt.id, slot=1, port=1)
            # Splitter wajib berzona milik aktor: splitter tanpa zone
            # tidak terlihat non-Superadmin (kepemilikan diwariskan
            # lewat zone), jadi get_splitter di jalur edit menjawab
            # 404 sebelum kunci baris sempat diambil.
            zone = Zone(name=f"r6_{tag}", owner_id=ids.admin.id)
            db.add(zone)
            await db.flush()
            splitter = Splitter(name=f"ODP-{tag}", type="odp",
                                olt_id=ids.olt.id, zone_id=zone.id,
                                ratio="1:8", capacity=8)
            db.add_all([pon, splitter])
            await db.flush()
            onu = Onu(serial_number=serial, olt_id=ids.olt.id,
                      pon_port_id=pon.id, onu_index=1,
                      customer_id=f"CUST-{tag}", customer_name="Customer",
                      config_state="success", status="online")
            db.add(onu)
            await db.commit()
            splitter_id, onu_id = splitter.id, onu.id
        # Sesi pertama memegang kunci baris splitter (seperti penurunan
        # ratio yang sedang berjalan); sesi kedua yang memasang port
        # harus menunggu kunci yang sama, bukan membaca kapasitas basi.
        async with SessionLocal() as holder:
            await holder.execute(select(Splitter.id).where(
                Splitter.id == splitter_id).with_for_update())
            async with SessionLocal() as db:
                await db.execute(text("SET LOCAL lock_timeout = '300ms'"))
                admin = await db.get(User, ids.admin.id)
                # Dialect asyncpg memetakan LockNotAvailableError ke
                # DBAPIError umum; pgcode 55P03 membuktikan sebabnya
                # memang lock timeout, bukan galat DB lain.
                with pytest.raises(DBAPIError) as excinfo:
                    await onu_service.update_info(
                        db, serial,
                        OnuInfoBody(splitter_id=splitter_id, splitter_port=1),
                        admin)
                assert getattr(excinfo.value.orig, "pgcode", None) == "55P03"
                await db.rollback()
            await holder.rollback()
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(Splitter).where(
                Splitter.id == splitter_id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == ids.olt.id))
            await db.commit()
    finally:
        await _cleanup(ids)
