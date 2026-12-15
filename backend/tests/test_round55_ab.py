"""Putaran 55 rotasi A (API) + B (lapisan data).

- Trio IPv4 statis (Management IP, Mode ONU OMCI, Mode ONU TR-069)
  diValue sebagai satu kesatuan: mask kontigu, gateway di subnet,
  IP not gateway/alamat network/broadcast, bentuk kanonis.
  Sebelumnya tiap field only diperiksa sebagai IPv4 sah terpisah,
  jadi trio mustahil lolos enqueue lalu gagal di device atau
  installed is not terjangkau sementara job sukses.
- IP statis is not boleh dipakai dua ONU: IP WAN statis bentrok
  is rejected on OLT+VLAN yang sama, Management IP statis bentrok
  is rejected on OLT+management VLAN yang sama (dicek di enqueue dan
  di jalur eksekusi worker).
- Kartu IP TR-069: field alamat divalidasi IPv4 (mask kontigu,
  DNS daftar koma per entri), not teks bebas ke ACS.
- push_vlan idempoten terhadap balapan: enqueue kedua yang ditolak
  anti-tumpuk payload mengembalikan job aktif yang sama, not 409.
- enqueue_olt_job pakai-ulang only for konflik anti-tumpuk:
  konflik OLT nonaktif is not lagi tertutup job sinkron lama.
- Ambang signal OLT: pasangan lama terbalik is not memblokir PATCH
  yang is not menyentuh ambang; patch yang menyentuh ambang tetap
  wajib berurutan benar.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_netmask,
    normalize_static_ipv4,
)
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import onu_repo
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import olt_service, vlan_service
from app.services.onu_action_service import (
    _prepare_mgmt_ip,
    _prepare_onu_mode,
    _reject_duplicate_static_wan_ip,
)
from app.services.tr069_service import (
    _validate_set_params,
    _validate_wan_mode_fields,
)


# ------------------------------------------------- trio IPv4 statis

def test_trio_statis_sah_dikanonisasi():
    ip, mask, gw = normalize_static_ipv4(
        " 198.51.100.10 ", "255.255.255.0", "198.51.100.1")
    assert (ip, mask, gw) == ("198.51.100.10", "255.255.255.0",
                              "198.51.100.1")


@pytest.mark.parametrize("ip,mask,gw", [
    ("198.51.100.10", "255.255.255.0", "198.51.101.1"),   # gateway luar subnet
    ("198.51.100.10", "255.0.255.0", "198.51.100.1"),     # mask tidak kontigu
    ("198.51.100.1", "255.255.255.0", "198.51.100.1"),    # IP sama gateway
    ("198.51.100.0", "255.255.255.0", "198.51.100.1"),    # alamat network
    ("198.51.100.255", "255.255.255.0", "198.51.100.1"),  # broadcast
    ("198.51.100.010", "255.255.255.0", "198.51.100.1"),  # nol di depan
    ("198.51.100.10", "255.255.255.0", None),             # gateway wajib
    ("bukan-ip", "255.255.255.0", "198.51.100.1"),
])
def test_trio_statis_mustahil_ditolak(ip, mask, gw):
    with pytest.raises(StaticIpv4Error):
        normalize_static_ipv4(ip, mask, gw)


def test_trio_statis_31_dan_32_sah():
    # /31: kedua alamat host sah (RFC 3021).
    assert normalize_static_ipv4(
        "198.51.100.0", "255.255.255.254", "198.51.100.1")[0] == "198.51.100.0"
    # /32: gateway on-link di luar subnet adalah bentuk sah.
    assert normalize_static_ipv4(
        "198.51.100.10", "255.255.255.255", "203.0.113.1")[2] == "203.0.113.1"


def test_trio_statis_tanpa_gateway_bila_tidak_wajib():
    assert normalize_static_ipv4(
        "192.0.2.10", "255.255.255.0", "",
        gateway_required=False) == ("192.0.2.10", "255.255.255.0", None)
    assert normalize_static_ipv4(
        "192.0.2.10", "255.255.255.0", "0.0.0.0",
        gateway_required=False)[2] is None


def test_netmask_tidak_kontigu_ditolak():
    with pytest.raises(StaticIpv4Error):
        normalize_netmask("255.255.0.255")
    assert normalize_netmask("255.255.255.128") == "255.255.255.128"


class _OnuStub:
    wan_vlan = 200


def test_prepare_onu_mode_statis_gateway_luar_subnet_ditolak():
    with pytest.raises(ValidationAppError):
        _prepare_onu_mode(_OnuStub(), {
            "onu_mode": "routing", "wan_mode": "static",
            "wan_ip": "198.51.100.10", "subnet_mask": "255.255.255.0",
            "gateway": "198.51.101.1"})


def test_prepare_onu_mode_statis_sah_dikanonisasi():
    payload = _prepare_onu_mode(_OnuStub(), {
        "onu_mode": "routing", "wan_mode": "static",
        "wan_ip": " 198.51.100.10 ", "subnet_mask": "255.255.255.0",
        "gateway": "198.51.100.1", "dns": " 203.0.113.53 ",
        "wan_remote": False})
    assert payload["wan_ip"] == "198.51.100.10"
    assert payload["dns"] == "203.0.113.53"


def test_validate_wan_mode_tr069_statis_mustahil_ditolak():
    with pytest.raises(ValidationAppError):
        _validate_wan_mode_fields({
            "onu_mode": "routing", "wan_mode": "static",
            "wan_ip": "198.51.100.255", "subnet_mask": "255.255.255.0",
            "gateway": "198.51.100.1"})
    normalized = _validate_wan_mode_fields({
        "onu_mode": "routing", "wan_mode": "static",
        "wan_ip": "198.51.100.10", "subnet_mask": "255.255.255.0",
        "gateway": "198.51.100.1"})
    assert normalized == {"wan_ip": "198.51.100.10",
                          "subnet_mask": "255.255.255.0",
                          "gateway": "198.51.100.1"}


def test_set_params_kartu_ip_menolak_alamat_bukan_ipv4():
    payload = {"section": "ip", "base_path":
               "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
               ".WANIPConnection.1",
               "fields": {"external_ip": "banana"}}
    with pytest.raises(ValidationAppError):
        _validate_set_params(payload)
    payload["fields"] = {"subnet_mask": "255.0.255.0"}
    with pytest.raises(ValidationAppError):
        _validate_set_params(payload)
    payload["fields"] = {"dns": "203.0.113.53, bukan-ip"}
    with pytest.raises(ValidationAppError):
        _validate_set_params(payload)


def test_set_params_kartu_ip_dikanonisasi():
    payload = {"section": "ip", "base_path":
               "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
               ".WANIPConnection.1",
               "fields": {"external_ip": " 198.51.100.10 ",
                          "dns": "203.0.113.53, 203.0.113.54"}}
    _validate_set_params(payload)
    assert payload["fields"]["external_ip"] == "198.51.100.10"
    assert payload["fields"]["dns"] == "203.0.113.53,203.0.113.54"


# ------------------------------------------------- fixture DB

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _fixture(db, tag: str):
    admin = User(username=f"r55_{tag}", full_name=tag,
                 password_hash="x", role="admin")
    db.add(admin)
    await db.flush()
    # Host/port unik per tes: constraint uq_olt_host_cliport membuat
    # host tetap bersama rapuh terhadap sisa commit tes lain.
    seed = int(tag, 16)
    olt = Olt(name=f"r55_{tag}", host=f"192.0.2.{seed % 250 + 1}",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=b"x", snmp_community_enc=b"x",
              owner_id=admin.id, pon_port_count=16, is_active=True,
              cli_port=21000 + seed % 4000)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()

    def _onu(index: int, **kw) -> Onu:
        return Onu(serial_number=f"ZTEG{tag.upper()[:6]}{index}",
                   olt_id=olt.id, pon_port_id=pon.id, onu_index=index,
                   status="online", config_state="success",
                   admin_state="enabled", **kw)

    onu = _onu(1)
    db.add(onu)
    await db.flush()
    return admin, olt, pon, onu, _onu


# ------------------------------------------------- duplikat IP statis

async def test_wan_statis_duplikat_ditolak_vlan_sama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, _olt, _pon, onu, make = await _fixture(db, tag)
        holder = make(2, wan_mode="static", wan_vlan=200,
                      wan_ip_address="198.51.100.10")
        db.add(holder)
        await db.flush()
        payload = {"wan_mode": "static", "wan_ip": "198.51.100.10",
                   "wan_vlan": 200}
        with pytest.raises(ValidationAppError):
            await _reject_duplicate_static_wan_ip(db, onu, payload)
        # VLAN berbeda adalah L2 berbeda: tidak bentrok.
        payload["wan_vlan"] = 201
        await _reject_duplicate_static_wan_ip(db, onu, payload)
        # Pemegang DHCP bukan kepemilikan statis: tidak bentrok.
        holder.wan_mode = "dhcp"
        await db.flush()
        payload["wan_vlan"] = 200
        await _reject_duplicate_static_wan_ip(db, onu, payload)
        # ONU itu sendiri tidak memblokir dirinya.
        holder.wan_mode = "static"
        await db.flush()
        await _reject_duplicate_static_wan_ip(db, holder, payload)
        await db.rollback()


async def test_mgmt_statis_duplikat_ditolak_vlan_manajemen_sama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, olt, _pon, onu, make = await _fixture(db, tag)
        vlan = Vlan(olt_id=olt.id, vlan_id=100, name=f"mgmt-{tag}",
                    type="management")
        holder = make(2, mgmt_ip_mode="static",
                      ip_address="192.0.2.10", service_vlan_ids=[100])
        db.add_all([vlan, holder,
                    SpeedProfile(name=f"mgmt-{tag}", direction="upload",
                                 speed_kbps=64, olt_id=olt.id,
                                 is_active=True)])
        await db.flush()
        with pytest.raises(ValidationAppError):
            await _prepare_mgmt_ip(db, onu, {
                "mode": "static", "vlan_id": vlan.id,
                "ip": "192.0.2.10", "netmask": "255.255.255.0",
                "gateway": "192.0.2.1"})
        # IP bebas lolos dan trio tersimpan kanonis.
        body = await _prepare_mgmt_ip(db, onu, {
            "mode": "static", "vlan_id": vlan.id,
            "ip": " 192.0.2.11 ", "netmask": "255.255.255.0",
            "gateway": "192.0.2.1", "wan_remote": False})
        assert body["ip"] == "192.0.2.11"
        # Gateway di luar subnet manajemen ditolak di pintu masuk.
        with pytest.raises(ValidationAppError):
            await _prepare_mgmt_ip(db, onu, {
                "mode": "static", "vlan_id": vlan.id,
                "ip": "192.0.2.12", "netmask": "255.255.255.0",
                "gateway": "192.0.3.1"})
        await db.rollback()


async def test_repo_pemegang_statis_mengabaikan_terhapus():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, olt, _pon, onu, make = await _fixture(db, tag)
        from datetime import UTC, datetime
        holder = make(2, wan_mode="static", wan_vlan=200,
                      wan_ip_address="198.51.100.10",
                      deleted_at=datetime.now(UTC))
        db.add(holder)
        await db.flush()
        assert await onu_repo.static_wan_ip_holder(
            db, olt.id, "198.51.100.10", 200, onu.id) is None
        await db.rollback()


# ------------------------------------------------- push_vlan balapan

async def test_push_vlan_balapan_mengembalikan_job_aktif(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin, olt, _pon, _onu, _make = await _fixture(db, tag)
        vlan = Vlan(olt_id=olt.id, vlan_id=300, name=f"v300-{tag}",
                    type="internet", is_active=False)
        db.add(vlan)
        await db.flush()
        # Belum ada job aktif saat bacaan awal push_vlan: balapan
        # terjadi di enqueue, bukan tertangkap bacaan awal.
        async def _conflict(*args, **kwargs):
            raise ConflictError("job aktif", extra={"active_job_id": 999999})

        monkeypatch.setattr(vlan_service.job_service, "enqueue", _conflict)
        # extra dari enqueue balapan dipakai apa adanya.
        assert await vlan_service.push_vlan(db, vlan.id, admin) == 999999

        active = Job(job_type="create_vlan", olt_id=olt.id,
                     status="pending", payload={"vlan_db_id": vlan.id},
                     created_by=admin.id, run_after=datetime.now(UTC))

        async def _conflict_no_extra(*args, **kwargs):
            # Pemenang balapan menyisipkan job aktif lalu enqueue
            # pemanggil ini ditolak anti-tumpuk tanpa extra.
            db.add(active)
            await db.flush()
            raise ConflictError("job aktif")

        monkeypatch.setattr(
            vlan_service.job_service, "enqueue", _conflict_no_extra)
        # Tanpa extra: job aktif dicari dari payload dan dikembalikan.
        assert await vlan_service.push_vlan(db, vlan.id, admin) == active.id

        active.status = "failed"
        await db.flush()

        async def _conflict_plain(*args, **kwargs):
            raise ConflictError("job aktif")

        monkeypatch.setattr(
            vlan_service.job_service, "enqueue", _conflict_plain)
        # Tidak ada job aktif: konflik asli diteruskan, bukan ditelan.
        with pytest.raises(ConflictError):
            await vlan_service.push_vlan(db, vlan.id, admin)
        await db.rollback()


# ------------------------------------------------- enqueue_olt_job pakai-ulang

async def test_enqueue_olt_job_konflik_nonaktif_tidak_dipakai_ulang(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin, olt, _pon, _onu, _make = await _fixture(db, tag)
        active = Job(job_type="sync_olt_metrics", olt_id=olt.id,
                     status="pending", payload={}, created_by=admin.id,
                     run_after=datetime.now(UTC))
        db.add(active)
        await db.flush()

        async def _inactive_conflict(*args, **kwargs):
            raise ConflictError(f"OLT {olt.id} nonaktif")

        monkeypatch.setattr(
            olt_service.job_service, "enqueue", _inactive_conflict)
        # Balapan penonaktifan: cek awal lolos, verifikasi ulang di
        # jalur pakai-ulang melihat OLT sudah nonaktif.
        real_gate = olt_service.get_olt_for_action
        gate_calls = {"n": 0}

        async def _gate_race(*args, **kwargs):
            gate_calls["n"] += 1
            if gate_calls["n"] == 1:
                return await real_gate(*args, **kwargs)
            raise ConflictError(f"OLT {olt.id} nonaktif")

        monkeypatch.setattr(olt_service, "get_olt_for_action", _gate_race)
        with pytest.raises(ConflictError):
            await olt_service.enqueue_olt_job(
                db, olt.id, "sync_olt_metrics", admin)
        monkeypatch.setattr(olt_service, "get_olt_for_action", real_gate)

        async def _pileup_conflict(*args, **kwargs):
            raise ConflictError("sudah ada job aktif",
                                extra={"active_job_id": active.id})

        monkeypatch.setattr(
            olt_service.job_service, "enqueue", _pileup_conflict)
        assert await olt_service.enqueue_olt_job(
            db, olt.id, "sync_olt_metrics", admin) == active.id
        await db.rollback()


# ------------------------------------------------- ambang signal settings

async def test_settings_ambang_lama_terbalik_tidak_mem_blokir_patch_lain():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin, olt, _pon, _onu, _make = await _fixture(db, tag)
        # Pasangan terbalik warisan edit manual DB.
        olt.settings = {"signal_warn_dbm": -32.0,
                        "signal_critical_dbm": -30.0}
        # Commit: jalur no-op update_olt_settings me-rollback sesi,
        # fixture flush saja akan ikut hilang.
        await db.commit()
        # ID sebagai int: rollback meng-expire objek ORM, akses
        # olt.id sesudahnya memicu lazy load sinkron (MissingGreenlet).
        olt_id, admin_id = olt.id, admin.id
        try:
            # PATCH no-op ambang (nilai sama) lolos sebagai no-op.
            out = await olt_service.update_olt_settings(
                db, olt_id,
                OltSettingsUpdate(signal_warn_dbm=-32.0,
                                  signal_critical_dbm=-30.0), admin)
            assert out.signal_warn_dbm == -32.0
            # PATCH yang menyentuh ambang dan tetap terbalik ditolak.
            with pytest.raises(ValidationAppError):
                await olt_service.update_olt_settings(
                    db, olt_id, OltSettingsUpdate(signal_warn_dbm=-31.0),
                    admin)
            await db.rollback()
            await db.refresh(admin)
            # Patch ambang yang memperbaiki urutan diterima.
            out = await olt_service.update_olt_settings(
                db, olt_id, OltSettingsUpdate(signal_critical_dbm=-34.0),
                admin)
            assert out.signal_critical_dbm == -34.0
        finally:
            await db.rollback()
            for stmt in (
                    "DELETE FROM activity_logs WHERE olt_id = :oid OR user_id = :uid",
                    "DELETE FROM jobs WHERE olt_id = :oid",
                    "DELETE FROM onus WHERE olt_id = :oid",
                    "DELETE FROM pon_ports WHERE olt_id = :oid",
                    "DELETE FROM olts WHERE id = :oid",
                    "DELETE FROM users WHERE id = :uid"):
                await db.execute(text(stmt),
                                 {"oid": olt_id, "uid": admin_id})
            await db.commit()
