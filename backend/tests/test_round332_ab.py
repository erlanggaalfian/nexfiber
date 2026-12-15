"""Putaran 332 backend A/B.

- A332-1: token host FQDN bertitik akar (sip.example.id.) adalah
  nama host sah yang ditolak normalize_host_token, padahal bentuk
  itu lazim dari salin-tempel DNS. Kanonisasi titik akar wajib
  mendahului penilaian IPv4/loopback: localhost. dan 127.0.0.1.
  tidak boleh menjadi celah loopback bagi pemanggil
  allow_loopback=False (SIP/NTP/VPN/URL ACS dihubungi device
  lain).
- B332-1: pool warisan IPv6 (cidr kolom CIDR menerima, jalur
  tulis kini menolak) dengan gateway IPv4 terkunci dari suntingan
  tak terkait: PATCH nama saja menilai check_gateway_in_cidr atas
  keadaan akhir warisan dan menolak 422, padahal suntingan itu
  tidak menyentuh cidr/gateway. Prinsip yang sama sudah dipakai
  cek overlap pool (warisan tumpang tindih tidak mengunci
  suntingan tak terkait). Menyentuh cidr/gateway tetap dinilai
  penuh.
"""

import uuid

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.ipv4 import StaticIpv4Error, normalize_host_token
from app.models.activity_log import ActivityLog
from app.models.network_masters import IpPool
from app.models.user import User
from app.schemas.network_masters import IpPoolPatch, VoipProfileIn
from app.services import network_master_service as svc


# ---------------------------------------------------------------- A332-1

@pytest.mark.parametrize("raw,canonical", [
    ("sip.example.id.", "sip.example.id"),
    ("pool.ntp.org.", "pool.ntp.org"),
    ("acs.", "acs"),
    ("10.0.0.50.", "10.0.0.50"),
])
def test_a332_1_fqdn_titik_akar_dikanonisasi(raw, canonical):
    assert normalize_host_token(
        raw, "Server uji", allow_loopback=False) == canonical


@pytest.mark.parametrize("host", [
    "localhost.", "acs.localhost.", "127.0.0.1.",
])
def test_a332_1_titik_akar_bukan_celah_loopback(host):
    with pytest.raises(StaticIpv4Error):
        normalize_host_token(host, "Server uji", allow_loopback=False)
    # Pemanggil yang mengizinkan loopback menerima bentuk kanonisnya.
    assert normalize_host_token(
        host, "Server uji", allow_loopback=True) == host[:-1]


@pytest.mark.parametrize("host", [
    ".", "..", "sip.example.id..", ".sip.example.id",
    "999.999.999.999.", "224.0.0.5.",
])
def test_a332_1_titik_akar_tidak_melonggarkan_bentuk_lain(host):
    with pytest.raises(StaticIpv4Error):
        normalize_host_token(host, "Server uji", allow_loopback=False)


def test_a332_1_sip_server_fqdn_titik_akar():
    ok = VoipProfileIn(name="SIP", sip_server="sip.example.id.")
    assert ok.sip_server == "sip.example.id"
    with pytest.raises(Exception):
        VoipProfileIn(name="SIP", sip_server="localhost.")


# ---------------------------------------------------------------- B332-1

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_b332_1_pool_warisan_ipv6_tidak_terkunci_suntingan_nama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        actor = User(username=f"t332_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(actor)
        await db.flush()
        pool = IpPool(name=f"t332-{tag}", cidr="fd00::/64", kind="wan",
                      olt_id=None, gateway="10.0.0.1", note=None)
        db.add(pool)
        await db.commit()
        actor_id, pool_id = actor.id, pool.id
    try:
        async with SessionLocal() as db:
            actor = await db.get(User, actor_id)
            # Suntingan tak terkait (nama saja) tidak menilai ulang
            # pasangan cidr/gateway warisan.
            out = await svc.update_ip_pool(
                db, pool_id, IpPoolPatch(name=f"t332b-{tag}"), actor)
            assert out.name == f"t332b-{tag}"
            assert out.cidr == "fd00::/64"
        async with SessionLocal() as db:
            actor = await db.get(User, actor_id)
            # Menyentuh gateway tetap dinilai terhadap cidr warisan:
            # gateway IPv4 tidak pernah di dalam network IPv6.
            with pytest.raises(ValidationAppError):
                await svc.update_ip_pool(
                    db, pool_id, IpPoolPatch(gateway="10.0.0.2"), actor)
            await db.rollback()
        async with SessionLocal() as db:
            actor = await db.get(User, actor_id)
            # Menyentuh cidr ke IPv4 dengan gateway warisan di luar
            # cidr baru tetap ditolak.
            with pytest.raises(ValidationAppError):
                await svc.update_ip_pool(
                    db, pool_id, IpPoolPatch(cidr="192.0.2.0/24"), actor)
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id == actor_id))
            await db.execute(delete(IpPool).where(IpPool.id == pool_id))
            await db.execute(delete(User).where(User.id == actor_id))
            await db.commit()
