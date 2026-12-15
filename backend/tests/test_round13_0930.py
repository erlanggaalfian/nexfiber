"""Audit area A (API) + B (lapisan data) putaran 13, jalan 2026-12-04 09:30.

Yang dijaga:
- log_activity is not lagi menerima kwarg `detail` yang is not ada di
  tanda tangannya: enam pemanggil (hapus zone/tipe/splitter/preset,
  replace, move) dulu selalu TypeError after perubahan device
  ter-commit. Tes AST memastikan semua kwarg panggilan di app/ adalah
  subset tanda tangan, dan hapus master tanpa rujukan aktif berhasil.
- Pola serial ketat alfanumerik 8-20: replace destruktif menolak
  "AB12", "....", serial Unicode, dan serial bertipe int sebelum job
  antre; serial huruf kecil sah tetap diterima skema.
- Reset password diri sendiri is rejected (respons mengembalikan temp
  password, sesi dicuri bisa mengambil alih akun); reset orang lain
  tetap sah dan memaksa must_change_password.
- VLAN management cannot be menjadi VLAN utama lewat authorize,
  set_onu_vlan satuan/bulk, preset, maupun job lama di worker.
- Field body aksi port bertipe salah menjawab 422, not 500 dan
  not perintah CLI berisi repr list.
- allowed_vlans didedup dan dibatasi 32 sebelum loop egress; egress
  terdeteksi lewat service_vlan_ids ONU lain via query contains.
- Hapus speed profile dan VLAN global is not lagi tersandera FK dari
  ONU ter-soft-delete; rujukan ONU aktif tetap 409.
- registered_at/registered_by is not ter-reset resync/move/replace.
- PATCH settings menolak null eksplisit (PatchModel); respons job
  membawa Cache-Control no-store; string digit filter raksasa 422.
- Lantai cakupan grafik memakai armada masa bucket, not armada
  hari ini; _service_vlans menyaring anggota JSONB korup.

Unit tanpa DB for skema/fungsi murni; integrasi DB nyata skip bila
Postgres mati (pola test_round6_api_data.py).
"""

import ast
import inspect
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.core.serial import is_valid_serial
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories.activity_log_repo import log_activity
from app.schemas.master_data import (
    OnuPresetCreate,
    OnuTypeCreate,
    SplitterCreate,
    ZoneCreate,
)
from app.schemas.olt_settings import AdvancedSettingsUpdate, OltSettingsUpdate
from app.schemas.onu import AuthorizeBody, ReplaceOnuBody
from app.schemas.speed_profile import SpeedProfileCreate
from app.services import (
    master_data_service,
    onu_action_service,
    onu_service,
    speed_profile_service,
    user_service,
    vlan_service,
)
from app.services import graph_data_service as graph_svc
from app.services.onu_action_service import ValidationError as ActionValidationError


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- unit

def test_log_activity_call_kwargs_match_signature():
    params = set(inspect.signature(log_activity).parameters)
    app_dir = Path(__file__).resolve().parent.parent / "app"
    offenders = []
    for path in app_dir.rglob("*.py"):
        tree = ast.parse(path.read_bytes().decode("utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name != "log_activity":
                continue
            for kw in node.keywords:
                if kw.arg is not None and kw.arg not in params:
                    offenders.append(f"{path.name}:{node.lineno} {kw.arg}")
    assert offenders == []


def test_serial_pattern_strict_gpon_shape():
    assert is_valid_serial("ZTEG1234ABCD")
    assert is_valid_serial("zteg1234abcd")  # dinormalisasi uppercase
    assert not is_valid_serial("AB12")
    assert not is_valid_serial("....")
    assert is_valid_serial("ZTEG1234ABC")  # 11 karakter dalam rentang 8..20
    assert not is_valid_serial("ZTEG-1234ABCD")
    assert not is_valid_serial("ZTEG1234ABCé")
    assert not is_valid_serial("")


def test_replace_schema_rejects_bad_serial_accepts_lowercase():
    for bad in ("AB12", "....", "ZTEG1234ABCé", "ZTEG 1234ABCD"):
        with pytest.raises(ValidationError):
            ReplaceOnuBody(serial_number=bad)
    body = ReplaceOnuBody(serial_number="zteg1234abcd")
    assert body.serial_number == "zteg1234abcd"


def test_settings_patch_rejects_explicit_null():
    with pytest.raises(ValidationError):
        AdvancedSettingsUpdate(polling_status_seconds=None)
    with pytest.raises(ValidationError):
        OltSettingsUpdate(name=None)
    AdvancedSettingsUpdate(polling_status_seconds=120)
    OltSettingsUpdate(name="WNG")


def test_covered_buckets_uses_fleet_of_bucket_era():
    old_ts = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    new_ts = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    rows = [(old_ts, -21.0, -25.0, 3, 3), (new_ts, -21.0, -25.0, 3, 3)]
    # Armada hari ini 100: bucket lama penuh pada masanya (armada 4,
    # terukur 3) tetap tampil; bucket baru berukuran 3 dari 100 gugur.
    covered = graph_svc._covered_buckets(
        rows, fleet_total=100, fleet_by_bucket={old_ts: 4, new_ts: 100})
    assert [r[0] for r in covered] == [old_ts]
    points = graph_svc._points(
        "signal", rows, fleet_total=100,
        fleet_by_bucket={old_ts: 4, new_ts: 100})
    assert points[0].onu_total == 4


def _fake_onu_pon():
    onu = SimpleNamespace(onu_index=1, serial_number="ZTEG1234ABCD",
                          onu_type="ALL-ONT")
    pon = SimpleNamespace(slot=1, port=1)
    return onu, pon


def test_port_action_wrong_types_raise_validation_not_500():
    onu, pon = _fake_onu_pon()
    base = {"port": 1, "enabled": True, "mode": "tag", "vlan_id": 100}
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "wifi-port", onu, pon, {**base, "ssid": 123, "password": "rahasia123"})
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "wifi-port", onu, pon, {**base, "password": 12345678})
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "wifi-port", onu, pon, {**base, "password": ["rahasia123"]})
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "eth-port", onu, pon, {**base, "dhcp": []})
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "eth-port", onu, pon, {**base, "dhcp": {}})
    with pytest.raises(ActionValidationError):
        onu_action_service._build_commands(
            "voip-enable", onu, pon, {"phone_number": 123})
    # Bentuk sah tetap membangun perintah.
    cmds = onu_action_service._build_commands(
        "wifi-port", onu, pon,
        {**base, "mode": "access", "ssid": "Rumah",
         "password": "rahasia123", "auth_mode": "wpa2"})
    assert any("ssid" in c for c in cmds)


@pytest.mark.asyncio
async def test_search_filter_huge_digit_string_is_422_not_500():
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, user, q=None, sort="serial_number", page=1, size=10,
            vlan_ids=["9" * 5000])


# ---------------------------------------------------------------- DB

async def _seed(tag: str):
    async with SessionLocal() as db:
        root = User(username=f"r13_root_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        admin = User(username=f"r13_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add_all([root, admin])
        await db.flush()
        olt = Olt(name=f"r13_{tag}", host="192.0.2.90", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=31000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return SimpleNamespace(root=root, admin=admin, olt=olt, pon=pon)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        user_ids = [ids.root.id, ids.admin.id]
        # ActivityLog dulu: log replace kini ter-commit di tengah
        # handler (182 C1), jadi FK activity_logs.job_id menahan
        # hapus Job bila urutannya dibalik.
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id.in_(user_ids)
            | (ActivityLog.olt_id == ids.olt.id)))
        await db.execute(delete(Job).where(Job.olt_id == ids.olt.id))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id == ids.olt.id))
        await db.execute(delete(Splitter).where(Splitter.olt_id == ids.olt.id))
        await db.execute(delete(SpeedProfile).where(
            SpeedProfile.olt_id == ids.olt.id))
        await db.execute(delete(Vlan).where(Vlan.olt_id == ids.olt.id))
        await db.execute(delete(Vlan).where(Vlan.name.like("R13G-%")))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt.id))
        await db.execute(delete(Zone).where(Zone.owner_id.in_(user_ids)))
        await db.execute(delete(OnuPreset).where(
            OnuPreset.owner_id.in_(user_ids)))
        await db.execute(delete(OnuType).where(
            OnuType.name.like("R13T-%")))
        await db.execute(delete(Olt).where(Olt.id == ids.olt.id))
        await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()


async def _mk_onu(db, ids, serial="ZTEG1234ABCD", onu_index=1, **kw):
    onu = Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id, onu_index=onu_index,
              serial_number=serial, config_state="success",
              customer_id=f"C-{serial}", customer_name="Customer", **kw)
    db.add(onu)
    await db.flush()
    return onu


@pytest.mark.asyncio
async def test_master_deletes_succeed_without_active_refs():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            zone = await master_data_service.create_zone(
                db, ZoneCreate(name=f"R13Z-{tag}"), ids.admin)
            splitter = await master_data_service.create_splitter(
                db, SplitterCreate(name=f"R13S-{tag}", zone_id=zone.id,
                                   olt_id=ids.olt.id), ids.admin)
            # Katalog tipe ONU global hanya ditulis Superadmin
            # (gerbang service putaran 115): buat/hapus memakai root.
            otype = await master_data_service.create_onu_type(
                db, OnuTypeCreate(name=f"R13T-{tag}"), ids.root)
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(name=f"R13P-{tag}",
                                    onu_type_id=otype.id), ids.admin)
            # Keempat hapus ini dulu selalu TypeError (kwarg detail).
            await master_data_service.delete_preset(db, preset.id, ids.admin)
            await master_data_service.delete_splitter(db, splitter.id, ids.admin)
            await master_data_service.delete_onu_type(db, otype.id, ids.root)
            await master_data_service.delete_zone(db, zone.id, ids.admin)
            assert await db.get(Zone, zone.id) is None
            assert await db.get(OnuType, otype.id) is None
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_reset_password_self_rejected_other_ok():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError):
                await user_service.reset_password(db, ids.root.id, ids.root)
            temp = await user_service.reset_password(db, ids.admin.id, ids.root)
            assert temp
            other = await db.get(User, ids.admin.id)
            assert other.must_change_password is True
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_management_vlan_never_primary():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            mgmt = Vlan(olt_id=ids.olt.id, vlan_id=900, name="MGMT",
                        type="management", uplink_ports={"gei_1/19/1": "tagged"})
            db.add(mgmt)
            await db.flush()
            now = datetime.now(UTC)
            db.add(UnconfiguredOnu(
                olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                serial_number="ZTEG1234ABCD", first_seen_at=now,
                last_seen_at=now))
            await db.commit()

            # Authorize ke VLAN management ditolak tanpa baris/job.
            with pytest.raises(ValidationAppError):
                await onu_service.create_and_enqueue_authorize(
                    db, AuthorizeBody(
                        olt_id=ids.olt.id, serial_number="ZTEG1234ABCD",
                        customer_id="C-1", customer_name="Customer",
                        vlan_id=mgmt.id), ids.admin)
            assert await db.scalar(select(Onu.id).where(
                Onu.olt_id == ids.olt.id)) is None

            # set_onu_vlan satuan dan bulk ditolak.
            onu = await _mk_onu(db, ids)
            await db.commit()
            with pytest.raises(ValidationAppError):
                await onu_service.enqueue_onu_job(
                    db, onu.serial_number, "set_onu_vlan", ids.admin,
                    {"vlan_id": mgmt.id})
            # Cek cepat bulk menolak seluruh permintaan sebelum job
            # apa pun antre (422, bukan hasil per-serial).
            with pytest.raises(ValidationAppError):
                await onu_service.enqueue_bulk(
                    db, [onu.serial_number], "set_onu_vlan", ids.admin,
                    {"vlan_id": mgmt.id})

            # Job lama di worker: tipe berubah jadi management sesudah
            # antre, worker gagal sebelum perintah dikirim.
            job = Job(job_type="set_onu_vlan", olt_id=ids.olt.id,
                      onu_id=onu.id, payload={"vlan_id": mgmt.id},
                      created_by=ids.admin.id, run_after=datetime.now(UTC))
            db.add(job)
            await db.flush()

            class _Driver:
                called = False

                async def set_onu_vlan(self, *a, **kw):
                    self.called = True
                    raise AssertionError("perintah is not boleh dikirim")

            driver = _Driver()
            with pytest.raises(ValidationAppError):
                await onu_service.set_onu_vlan(db, job, driver)
            assert driver.called is False

            # Preset menunjuk nomor management saja juga ditolak.
            # Tipe ONU dibuat Superadmin (gerbang service putaran 115).
            otype = await master_data_service.create_onu_type(
                db, OnuTypeCreate(name=f"R13T-{tag}"), ids.root)
            with pytest.raises(ValidationAppError):
                await master_data_service.create_preset(
                    db, OnuPresetCreate(name=f"R13P-{tag}",
                                        onu_type_id=otype.id, vlan=900),
                    ids.admin)
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_replace_payload_rejects_bad_serial_and_type():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu = await _mk_onu(db, ids)
            await db.commit()
            for payload in ({"serial_number": "AB12"},
                            {"serial_number": "...."},
                            {"serial_number": 12345678},
                            {"serial_number": "ZTEGNEW00001",
                             "onu_type": 123}):
                with pytest.raises(ValidationAppError):
                    await onu_service.enqueue_onu_job(
                        db, onu.serial_number, "replace_onu", ids.admin,
                        payload)
            assert await db.scalar(select(Job.id).where(
                Job.olt_id == ids.olt.id)) is None
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_egress_via_service_vlan_ids_and_allowed_bound():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            vlan = Vlan(olt_id=ids.olt.id, vlan_id=200, name="NET",
                        type="internet", uplink_ports={})
            db.add(vlan)
            await db.flush()
            # Tanpa bukti pemakaian: egress ditolak.
            with pytest.raises(ValidationAppError):
                await onu_service.require_vlan_egress(db, vlan, ids.olt.id)
            # ONU lain memakai nomor ini di service_vlan_ids: lolos.
            other = await _mk_onu(db, ids, service_vlan_ids=[200])
            await db.commit()
            await onu_service.require_vlan_egress(db, vlan, ids.olt.id)
            # ONU yang dikecualikan tidak dihitung sebagai bukti.
            with pytest.raises(ValidationAppError):
                await onu_service.require_vlan_egress(
                    db, vlan, ids.olt.id, exclude_onu_id=other.id)

            # allowed_vlans 33 berbeda ditolak sebelum egress; 1000
            # duplikat satu VLAN sah sesudah dedup.
            onu = await _mk_onu(db, ids, serial="ZTEG5678EFGH", onu_index=2)
            await db.commit()
            with pytest.raises(ActionValidationError):
                await onu_action_service.run_action(
                    db, onu.id, "eth-port",
                    {"port": 1, "mode": "trunk", "enabled": True, "dhcp": "none", "confirm": True,
                     "allowed_vlans": list(range(200, 233))}, ids.admin)
            # 1000 duplikat satu VLAN: dedup membuat egress terpanggil
            # sekali, bukan seribu kali.
            from app.drivers import factory as driver_factory
            from app.drivers.types import DriverResult

            calls = {"egress": 0}
            # Jalur aksi kini membaca bukti egress batch
            # (require_vlans_egress -> egress_proven_numbers,
            # putaran 290): hitung pembacaan buktinya.
            real_egress = onu_service.egress_proven_numbers

            async def counting_egress(*a, **kw):
                calls["egress"] += 1
                return await real_egress(*a, **kw)

            class _FakeDriver:
                async def run_onu_commands(self, commands, *,
                                           tolerated=frozenset()):
                    return DriverResult(success=True, raw_command="x",
                                        raw_output="ok", message="ok")

            orig_egress = onu_service.egress_proven_numbers
            orig_factory = driver_factory.build_driver
            onu_service.egress_proven_numbers = counting_egress
            driver_factory.build_driver = lambda olt: _FakeDriver()
            try:
                out = await onu_action_service.run_action(
                    db, onu.id, "eth-port",
                    {"port": 1, "mode": "trunk", "enabled": True, "dhcp": "none", "confirm": True,
                     "allowed_vlans": [200] * 1000}, ids.admin)
            finally:
                onu_service.egress_proven_numbers = orig_egress
                driver_factory.build_driver = orig_factory
            assert out["ok"] is True
            assert calls["egress"] == 1
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_delete_profile_and_global_vlan_detach_soft_deleted_refs():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(name=f"R13-{tag}", direction="download",
                                       speed_kbps=20480, olt_id=ids.olt.id),
                ids.admin)
            gvlan = Vlan(olt_id=None, vlan_id=1000 + int(tag, 16) % 2000,
                         name=f"R13G-{tag}", type="internet")
            db.add(gvlan)
            await db.flush()
            dead = await _mk_onu(
                db, ids, download_speed_profile_id=profile.id,
                vlan_id=gvlan.id, deleted_at=datetime.now(UTC))
            await db.commit()
            # Hanya dirujuk ONU ter-soft-delete: hapus berhasil.
            await speed_profile_service.delete_profile(
                db, profile.id, ids.admin)
            await vlan_service.delete_vlan(db, gvlan.id, ids.root)
            row = await db.get(Onu, dead.id)
            assert row.download_speed_profile_id is None
            assert row.vlan_id is None

            # Rujukan ONU aktif tetap 409.
            profile2 = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(name=f"R13B-{tag}",
                                       direction="download",
                                       speed_kbps=10240, olt_id=ids.olt.id),
                ids.admin)
            await _mk_onu(db, ids, serial="ZTEG5678EFGH", onu_index=2,
                          download_speed_profile_id=profile2.id)
            await db.commit()
            with pytest.raises(ConflictError):
                await speed_profile_service.delete_profile(
                    db, profile2.id, ids.admin)
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_service_vlans_filters_corrupt_members():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu = await _mk_onu(db, ids, service_vlan_ids=[200])
            await db.commit()
            onu_id = onu.id
            # Anggota korup tidak bisa lagi tersimpan: CHECK
            # ck_onus_service_vlan_ids (putaran 241) menolaknya
            # di titik tulis.
            onu.service_vlan_ids = [200, "rusak", None, True, 9999]
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
            # Pembaca tetap menyaring anggota korup dari nilai
            # dalam memori (baris pra-constraint dari DB lain):
            # saringan tidak meledakkan Detail ONU jadi 500.
            onu = await db.get(Onu, onu_id)
            onu.service_vlan_ids = [200, "rusak", None, True, 9999]
            with db.no_autoflush:
                out = await onu_service._service_vlans(db, onu)
            assert [v.vlan_id for v in out] == [200]
            await db.rollback()
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_registered_at_preserved_on_resync_path():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            registered = datetime.now(UTC) - timedelta(days=30)
            onu = await _mk_onu(db, ids, registered_at=registered,
                                registered_by=ids.root.id)
            await db.commit()
            # authorize_onu dipakai resync/move/replace: jalankan jalur
            # resync dengan driver palsu yang sukses tanpa device.
            from app.drivers.types import DriverResult

            class _Driver:
                async def authorize(self, req):
                    return DriverResult(success=True, raw_command="x",
                                        raw_output="ok", message="ok")

            job = Job(job_type="resync_onu", olt_id=ids.olt.id,
                      onu_id=onu.id, payload={}, created_by=ids.admin.id,
                      run_after=datetime.now(UTC))
            db.add(job)
            await db.flush()
            await onu_service.resync_onu(db, job, _Driver())
            row = await db.get(Onu, onu.id)
            assert row.registered_at == registered
            assert row.registered_by == ids.root.id
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_replace_success_clears_config_and_keeps_registration():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            registered = datetime.now(UTC) - timedelta(days=30)
            onu = await _mk_onu(
                db, ids, registered_at=registered,
                registered_by=ids.root.id, wan_mode="pppoe",
                pppoe_username="pelanggan", service_vlan_ids=[200])
            await db.commit()
            from app.drivers.types import DriverResult

            class _Driver:
                async def delete(self, slot, port, onu_index):
                    return DriverResult(success=True, raw_command="no onu",
                                        raw_output="ok")

                async def authorize(self, req):
                    return DriverResult(success=True, raw_command="onu",
                                        raw_output="ok")

            job = Job(job_type="replace_onu", olt_id=ids.olt.id,
                      onu_id=onu.id,
                      payload={"serial_number": "ZTEGNEW00001"},
                      created_by=ids.admin.id, run_after=datetime.now(UTC))
            db.add(job)
            await db.flush()
            # Jalur ini dulu TypeError di log_activity(detail=...)
            # sesudah device berubah.
            await onu_service.replace_onu(db, job, _Driver())
            row = await db.get(Onu, onu.id)
            assert row.serial_number == "ZTEGNEW00001"
            assert row.config_state == "success"
            # Item 26: niat WAN dipertahankan supaya rantai
            # onu_mode dan replace berikutnya bisa memulihkannya.
            assert row.wan_mode == "pppoe"
            assert row.pppoe_username == "pelanggan"
            # Putaran 394: entry baru tanpa VLAN internet terbukti
            # tanpa service-port, daftar kosong jujur (bukan None
            # tidak diketahui, bukan daftar lama [200]).
            assert row.service_vlan_ids == []
            # Registrasi pelanggan tidak berubah oleh ganti device.
            assert row.registered_at == registered
            assert row.registered_by == ids.root.id
            log = await db.scalar(select(ActivityLog).where(
                ActivityLog.onu_id == onu.id,
                ActivityLog.action == "onu.replace.config_cleared"))
            assert log is not None
            assert "old device configuration" in log.after["detail"]
    finally:
        await _cleanup(ids)
