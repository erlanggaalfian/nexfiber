"""Putaran 52 rotasi A (API) + B (lapisan data).

- find_device_id jujur saat NBI rusak: strategi yang gagal karena
  transport/5xx/bentuk balasan tak dikenal is not boleh berakhir
  sebagai None ("not registered"); cadangan yang sah (404 langsung,
  daftar kosong, suffix, IP manajemen) tetap bekerja.
- health() dengan port NBI tak sah is not memprobe port baku 7559:
  di server GenieACS asli menjawab di port itu sehingga layanan NBI
  yang dikonfigurasi rusak tampil "running" (kegagalan lingkungan
  test_acs_client_malformed_url_is_honest_error di server).
- Serial batch histori traffic yang only spasi is rejected 422 di skema,
  sesuai niat BatchSerial (string kosong not serial).
- Management IP (_prepare_mgmt_ip): management VLAN nonaktif ditolak
  seperti semua jalur pemakai VLAN lain, dan profil tcont manajemen
  only dari profil aktif dengan pilihan deterministik (arah upload,
  khusus OLT, id terkecil).
"""

import uuid

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.schemas.onu_traffic import OnuTrafficHistoryBatchRequest
from app.services import genieacs_service as acs
from app.services.onu_action_service import _prepare_mgmt_ip
from app.core.exceptions import ValidationAppError as DriverValidationError


def _client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


# ------------------------------------------------- find_device_id jujur

@pytest.mark.asyncio
async def test_find_device_id_nbi_500_jujur_bukan_none():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).find_device_id("ZTEGC18DB646")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_find_device_id_balasan_teks_jujur_bukan_none():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>proxy error</html>")

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).find_device_id("ZTEGC18DB646")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_find_device_id_daftar_bukan_objek_jujur():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["bukan-objek"])

    with pytest.raises(acs.AcsError):
        await _client(handler).find_device_id("ZTEGC18DB646")


@pytest.mark.asyncio
async def test_find_device_id_tidak_ditemukan_jujur_none():
    """404 jalur langsung + daftar query kosong adalah bukti sah
    is not terdaftar: jawabannya None, not galat."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/devices/") \
                and request.url.path != "/devices/":
            return httpx.Response(404, json={})
        return httpx.Response(200, json=[])

    assert await _client(handler).find_device_id("ZTEGC18DB646") is None


@pytest.mark.asyncio
async def test_find_device_id_query_rusak_tetapi_suffix_ketemu():
    """Satu strategi rusak is not menutup cadangan yang sah: device
    yang ditemukan suffix after verifikasi serial tetap kembali."""
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "SerialNumber" in url:
            return httpx.Response(500, json={"error": "boom"})
        if request.url.path == "/devices/" and "projection=_id" in url \
                and "query" not in url:
            return httpx.Response(
                200, json=[{"_id": "000AC2-HG6045F3-FHTTC19C67EA"}])
        if "000AC2" in url:
            return httpx.Response(200, json=[{
                "_id": "000AC2-HG6045F3-FHTTC19C67EA",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "FHTTC19C67EA"}},
                },
            }])
        return httpx.Response(200, json=[])

    found = await _client(handler).find_device_id("FHTTC19C67EA")
    assert found == "000AC2-HG6045F3-FHTTC19C67EA"


@pytest.mark.asyncio
async def test_find_device_id_serial_rusak_tetapi_ip_ketemu():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "ConnectionRequestURL" in url:
            return httpx.Response(
                200, json=[{"_id": "D476EA-F660-ZTENQCPG2G19054"}])
        if "D476EA" in url:
            return httpx.Response(200, json=[{
                "_id": "D476EA-F660-ZTENQCPG2G19054",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "ZTENQCPG2G19054"}},
                    "ManagementServer": {"ConnectionRequestURL": {
                        "_value": "http://10.111.193.110:58000"}},
                },
            }])
        return httpx.Response(500, json={"error": "boom"})

    found = await _client(handler).find_device_id(
        "ZTEGC18DB646", "10.111.193.110")
    assert found == "D476EA-F660-ZTENQCPG2G19054"


@pytest.mark.asyncio
async def test_find_device_id_404_langsung_query_500_jujur():
    """404 langsung saja not bukti lengkap: query serial yang rusak
    berarti pencarian belum tuntas, jawabannya galat sesaat."""
    def handler(request: httpx.Request) -> httpx.Response:
        if "query" in str(request.url):
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(404, json={})

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).find_device_id("ZTEGC18DB646")
    assert excinfo.value.transient is True


# ------------------------------------------------------- health port sah

@pytest.mark.asyncio
async def test_health_port_nbi_tidak_sah_tidak_memprobe_port_baku():
    """Transport menjawab 200 for HEAD apa pun (meniru GenieACS
    asli di server on 7559): port terkonfigurasi 99999 tetap
    must be down dan is not boleh ada probe ke 7559."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=[])

    client = acs.GenieAcsClient(
        "http://127.0.0.1:99999", transport=httpx.MockTransport(handler))
    health = await client.health()
    assert health["nbi_ok"] is False
    assert health["services"]["nbi"]["status"] == "down"
    assert not any(":7559" in url for url in seen)


# ------------------------------------------------- serial batch spasi saja

def test_batch_serial_spasi_saja_ditolak():
    with pytest.raises(ValidationError):
        OnuTrafficHistoryBatchRequest(serials=["   "])
    with pytest.raises(ValidationError):
        OnuTrafficHistoryBatchRequest(serials=["ZTEGC18DB646", " "])
    ok = OnuTrafficHistoryBatchRequest(serials=[" ZTEGC18DB646 "])
    # Ejaan pemanggil dipertahankan untuk pemetaan hasil batch.
    assert ok.serials == [" ZTEGC18DB646 "]


# ------------------------------------------------- Management IP: VLAN/profil

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _mgmt_fixture(db, tag: str):
    admin = User(username=f"r52_{tag}", full_name=tag,
                 password_hash="x", role="admin")
    db.add(admin)
    await db.flush()
    olt = Olt(name=f"r52_{tag}", host="192.0.2.52", vendor="zte",
              model="C320", cli_username="x", cli_password_enc=b"x",
              snmp_community_enc=b"x", owner_id=admin.id,
              pon_port_count=16, is_active=True, cli_port=21052)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    onu = Onu(serial_number=f"ZTEG{tag.upper()[:8]}", olt_id=olt.id,
              pon_port_id=pon.id, onu_index=1, status="online",
              config_state="success", admin_state="enabled")
    vlan = Vlan(olt_id=olt.id, vlan_id=100, name=f"mgmt-{tag}",
                type="management")
    db.add_all([onu, vlan])
    await db.flush()
    return admin, olt, onu, vlan


async def test_mgmt_ip_vlan_nonaktif_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, olt, onu, vlan = await _mgmt_fixture(db, tag)
        # Profil aktif ada supaya penolakan benar-benar berasal dari
        # VLAN nonaktif, bukan dari profil yang not found.
        db.add(SpeedProfile(name=f"mgmt-aktif-{tag}", direction="upload",
                            speed_kbps=64, olt_id=olt.id, is_active=True))
        vlan.is_active = False
        await db.flush()
        with pytest.raises(DriverValidationError):
            await _prepare_mgmt_ip(
                db, onu, {"mode": "dhcp", "vlan_id": vlan.id, "wan_remote": False})
        await db.rollback()


async def test_mgmt_ip_profil_nonaktif_tidak_dipilih():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, olt, onu, vlan = await _mgmt_fixture(db, tag)
        # Urutan sisip: nonaktif lebih dulu supaya pilihan tak
        # berurutan lama mengembalikannya.
        db.add_all([
            SpeedProfile(name=f"mgmt-off-{tag}", direction="upload",
                         speed_kbps=64, olt_id=olt.id, is_active=False),
            SpeedProfile(name=f"mgmt-global-{tag}", direction="upload",
                         speed_kbps=64, olt_id=None, is_active=True),
            SpeedProfile(name=f"mgmt-olt-{tag}", direction="upload",
                         speed_kbps=64, olt_id=olt.id, is_active=True),
        ])
        await db.flush()
        body = await _prepare_mgmt_ip(
            db, onu, {"mode": "dhcp", "vlan_id": vlan.id, "wan_remote": False})
        assert body["_mgmt_profile"] == f"mgmt-olt-{tag}"
        await db.rollback()


async def test_mgmt_ip_hanya_profil_nonaktif_ditolak_jujur():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        _admin, olt, onu, vlan = await _mgmt_fixture(db, tag)
        db.add(SpeedProfile(name=f"mgmt-off-{tag}", direction="upload",
                            speed_kbps=64, olt_id=olt.id, is_active=False))
        await db.flush()
        with pytest.raises(DriverValidationError):
            await _prepare_mgmt_ip(
                db, onu, {"mode": "dhcp", "vlan_id": vlan.id, "wan_remote": False})
        await db.rollback()
