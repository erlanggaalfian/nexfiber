"""Putaran 94 (rotasi backend A API + B lapisan data).

- A1: LocationBody (PUT /api/onus/{id}/location) memakai float
  polos for latitude/longitude, satu-satunya skema request
  berkoordinat yang belum StrictFloat (putaran 85): bool True
  diterima sebagai 1.0 dan tersimpan sebagai koordinat diam-diam.
  Kini bool is rejected 422 seperti skema koordinat lain.
- A2: gateway pool IP sama dengan alamat network/broadcast CIDR
  lolos cek "di dalam network", lalu diabaikan diam-diam oleh
  perhitungan pool (di luar rentang host) sehingga operator
  mengira gateway installed. Gateway wajib alamat host; /31 dan
  /32 tetap sah for semua alamatnya (RFC 3021).
- B1: pindah zone/OLT/PON of splitter contains entitas Onu penuh
  (kredensial terenkripsi + JSONB) for seluruh ONU installed
  only for menghitung yang is not konsisten di Python. Kini
  satu count SQL berpredikat cermin syarat lama, index-only
  lewat uq_onu_splitter_port.
- B2: push_vlan contains entitas Job penuh for semua job
  create_vlan aktif satu OLT lalu memindainya di Python mencari
  vlan_db_id; payload string lama juga is not pernah cocok
  dengan perbandingan int-nya. Kini satu scalar SQL per kunci
  payload (pola _pending_push_ids), job aktif terbaru dipilih
  deterministik.
"""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.routers.onu_actions import LocationBody
from app.schemas.master_data import SplitterUpdate
from app.schemas.network_masters import IpPoolIn, check_gateway_in_cidr
from app.services import master_data_service, vlan_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- A1: koordinat bool ditolak ---------------------------------------------

def _location(**overrides):
    body = {"zone_id": None, "splitter_id": None, "splitter_port": None,
            "customer_name": None, "address": None, "contact": None,
            "latitude": None, "longitude": None}
    body.update(overrides)
    return body


def test_location_bool_latitude_ditolak():
    with pytest.raises(ValidationError):
        LocationBody.model_validate(
            _location(latitude=True, longitude=110.5))


def test_location_bool_longitude_ditolak():
    with pytest.raises(ValidationError):
        LocationBody.model_validate(
            _location(latitude=-7.5, longitude=False))


def test_location_koordinat_sah_tetap_diterima():
    body = LocationBody.model_validate(
        _location(latitude=-7, longitude="110.5"))
    assert body.latitude == -7.0
    assert body.longitude == 110.5


# --- A2: gateway wajib alamat host -------------------------------------------

def test_gateway_alamat_jaringan_ditolak():
    with pytest.raises(ValidationError):
        IpPoolIn(name="WAN", cidr="172.29.64.0/24", gateway="172.29.64.0")


def test_gateway_alamat_broadcast_ditolak():
    with pytest.raises(ValidationError):
        IpPoolIn(name="WAN", cidr="172.29.64.0/24",
                 gateway="172.29.64.255")


def test_gateway_host_sah_diterima():
    pool = IpPoolIn(name="WAN", cidr="172.29.64.0/24",
                    gateway="172.29.64.1")
    assert pool.gateway == "172.29.64.1"


def test_gateway_slash31_semua_alamat_sah():
    # /31: tidak ada network/broadcast terpisah, kedua alamat host.
    check_gateway_in_cidr("172.29.64.0/31", "172.29.64.0")
    check_gateway_in_cidr("172.29.64.0/31", "172.29.64.1")


def test_gateway_di_luar_cidr_tetap_ditolak():
    with pytest.raises(ValueError):
        check_gateway_in_cidr("172.29.64.0/24", "172.29.65.1")


# --- B1/B2: DB nyata ----------------------------------------------------------

@pytest.mark.asyncio
async def test_pindah_zone_splitter_ber_onu_ditolak_dengan_angka():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r94_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.flush()
        zone_a = Zone(owner_id=user.id, name=f"r94a-{tag}")
        zone_b = Zone(owner_id=user.id, name=f"r94b-{tag}")
        db.add_all([zone_a, zone_b])
        await db.flush()
        olt = Olt(name=f"r94-{tag}", host="192.0.2.94", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=22000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        splitter = Splitter(name=f"ODP-{tag}", type="odp",
                            zone_id=zone_a.id)
        db.add(splitter)
        await db.flush()
        db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                   serial_number=f"R94{tag}".upper(), status="online",
                   zone_id=zone_a.id, splitter_id=splitter.id,
                   splitter_port=1))
        await db.commit()
        ids = (user.id, zone_b.id, olt.id, pon.id, splitter.id)
    user_id, zone_b_id, olt_id, pon_id, splitter_id = ids
    try:
        async with SessionLocal() as db:
            user = User(id=user_id, username=f"r94_{tag}",
                        full_name=tag, password_hash="x",
                        role="superadmin")
            # ONU terpasang ber-zone lama: hitungan SQL menolak
            # dengan angka yang sama seperti hitungan Python lama.
            with pytest.raises(ConflictError, match="1 ONU"):
                await master_data_service.update_splitter(
                    db, splitter_id, SplitterUpdate(zone_id=zone_b_id),
                    user)
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == user_id))
            await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
            await db.execute(delete(Splitter).where(
                Splitter.id == splitter_id))
            await db.execute(delete(PonPort).where(PonPort.id == pon_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(Zone).where(
                Zone.id.in_([zone_b_id])))
            await db.execute(delete(Zone).where(
                Zone.owner_id == user_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


@pytest.mark.asyncio
async def test_push_vlan_mengembalikan_job_aktif_tanpa_job_baru():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r94v_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r94v-{tag}", host="192.0.2.95", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=22000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        vlan = Vlan(olt_id=olt.id, vlan_id=3900 + int(tag, 16) % 100,
                    name=f"r94v-{tag}", type="internet", is_active=False)
        db.add(vlan)
        await db.flush()
        # Payload string (bentuk lama): perbandingan int Python
        # lama tidak pernah cocok; kunci payload SQL menyamakannya.
        job = Job(job_type="create_vlan", olt_id=olt.id,
                  status="pending", payload={"vlan_db_id": str(vlan.id)},
                  created_by=user.id,
                  run_after=datetime.now(UTC))
        db.add(job)
        await db.commit()
        ids = (user.id, olt.id, vlan.id, job.id)
    user_id, olt_id, vlan_id, job_id = ids
    try:
        async with SessionLocal() as db:
            user = User(id=user_id, username=f"r94v_{tag}",
                        full_name=tag, password_hash="x",
                        role="superadmin")
            hasil = await vlan_service.push_vlan(db, vlan_id, user)
            assert hasil == job_id
            total = await db.scalar(
                select(func.count()).select_from(Job).where(
                    Job.olt_id == olt_id,
                    Job.job_type == "create_vlan"))
            assert total == 1
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == user_id))
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
