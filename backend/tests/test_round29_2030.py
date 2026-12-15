"""Putaran 29: validator pengaturan VPN, pembersihan olt_access saat
demote, dan batas panjang parameter sort.

Tiga sisa temuan audit putaran 28 yang dikunci di sini:
- server_host dan subnet VPN tersimpan tanpa validasi padahal host
  mengalir ke skrip .rsc MikroTik;
- baris olt_access Admin yang didemote ke User tertinggal dan hidup
  lagi diam-diam saat dipromosikan kembali;
- parameter sort daftar ONU tanpa max_length.
"""

import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.security import create_access_token
from app.main import app
from app.models.olt import Olt, OltAccess
from app.models.onu import Onu
from app.models.user import User
from app.services import tr069_service as tr069
from app.services import vpn_service as vpn


# ------------------------------------------------------- validator VPN

def test_validate_settings_host_sah():
    out = vpn.validate_settings(
        {"server_host": "vpn.contoh.id", "subnet": "10.198.198.0/24"})
    assert out["server_host"] == "vpn.contoh.id"
    out = vpn.validate_settings(
        {"server_host": "192.0.2.1", "subnet": "10.0.0.5/24"})
    assert out["server_host"] == "192.0.2.1"
    # Subnet ternormalisasi ke alamat network.
    assert out["subnet"] == "10.0.0.0/24"
    # Host kosong sah: belum diatur, endpoint skrip yang menolak.
    out = vpn.validate_settings({"server_host": "  ", "subnet": "10.0.0.0/24"})
    assert out["server_host"] == ""


@pytest.mark.parametrize("host", [
    "https://vpn.contoh.id",
    "vpn contoh.id",
    'vpn"contoh.id',
    "vpn.contoh.id; /system reboot",
    "-vpn.contoh.id",
    "vpn..contoh.id",
])
def test_validate_settings_host_tidak_sah(host):
    with pytest.raises(ValidationAppError):
        vpn.validate_settings({"server_host": host, "subnet": "10.0.0.0/24"})


@pytest.mark.parametrize("subnet", ["bukan-cidr", "10.0.0.0/33", "", "10.0.0"])
def test_validate_settings_subnet_tidak_sah(subnet):
    with pytest.raises(ValidationAppError):
        vpn.validate_settings({"server_host": "", "subnet": subnet})


# ------------------------------------------- validasi set-params TR-069

_PPP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.2"
             ".WANPPPConnection.1")
_IP_BASE = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")


def test_set_params_sah_lolos():
    tr069._validate_set_params(
        {"section": "ppp", "fields": {"username": "pelanggan", "vlan": 100,
                                      "nat": True},
         "items": [], "base_path": _PPP_BASE})
    tr069._validate_set_params(
        {"section": "ip", "fields": {"addressing_type": "DHCP"},
         "items": [], "base_path": _IP_BASE})
    tr069._validate_set_params(
        {"section": "wlan", "fields": {"ssid": "WifiKu", "channel": 6},
         "items": [], "base_path": None})
    tr069._validate_set_params(
        {"section": "generic",
         "items": [{"path": "InternetGatewayDevice.DeviceInfo.SoftwareVersion",
                    "value": "x", "type": "xsd:string"}],
         "fields": {}, "base_path": None})


@pytest.mark.parametrize("payload", [
    # Field salah ketik: sebelumnya diam-diam diabaikan worker.
    {"section": "ppp", "fields": {"usernmae": "x"}, "base_path": _PPP_BASE},
    # VLAN di luar rentang dan bukan angka.
    {"section": "ppp", "fields": {"vlan": 4095}, "base_path": _PPP_BASE},
    {"section": "ppp", "fields": {"vlan": "abc"}, "base_path": _PPP_BASE},
    # Bool/float menyamar angka: int(True)=1, int(6.9)=6.
    {"section": "ppp", "fields": {"vlan": True}, "base_path": _PPP_BASE},
    {"section": "wlan", "fields": {"channel": 6.9}},
    # Int negatif untuk xsd:unsignedInt.
    {"section": "wlan", "fields": {"channel": -1}},
    # Bool bukan boolean.
    {"section": "ppp", "fields": {"nat": "mungkin"}, "base_path": _PPP_BASE},
    # Payload kosong efektif.
    {"section": "ppp", "fields": {"username": ""}, "base_path": _PPP_BASE},
    {"section": "generic", "items": []},
    # base_path keluar seksi WAN / jenis koneksi tertukar / absen.
    {"section": "ppp", "fields": {"username": "x"},
     "base_path": "InternetGatewayDevice.LANDevice.1"},
    {"section": "ppp", "fields": {"username": "x"}, "base_path": None},
    {"section": "ip", "fields": {"addressing_type": "DHCP"},
     "base_path": _PPP_BASE},
    {"section": "ip", "fields": {"addressing_type": "DHCP"},
     "base_path": None},
    # Path generik tidak lengkap, duplikat, ManagementServer, negatif.
    {"section": "generic",
     "items": [{"path": "InternetGatewayDevice.WANDevice.1", "value": "x"}]},
    {"section": "generic",
     "items": [{"path": "InternetGatewayDevice.ManagementServer.URL",
                "value": "http://acs.lain:7547", "type": "xsd:string"}]},
    {"section": "generic",
     "items": [{"path": "InternetGatewayDevice.DeviceInfo.SoftwareVersion",
                "value": "a", "type": "xsd:string"},
               {"path": "InternetGatewayDevice.DeviceInfo.SoftwareVersion",
                "value": "b", "type": "xsd:string"}]},
    {"section": "generic",
     "items": [{"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.Channel",
                "value": -3, "type": "xsd:unsignedInt"}]},
])
def test_set_params_tidak_sah_ditolak(payload):
    payload.setdefault("items", [])
    payload.setdefault("fields", {})
    payload.setdefault("base_path", None)
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(payload)


# ------------------------------------------------- demote olt_access

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _auth(u: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u.id, u.role)}"}


async def test_demote_ke_user_menghapus_olt_access() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"t_{tag}s", full_name="sup", password_hash="x",
                   role="superadmin")
        induk = User(username=f"t_{tag}a", full_name="induk", password_hash="x",
                     role="admin")
        target = User(username=f"t_{tag}b", full_name="target", password_hash="x",
                      role="admin")
        db.add_all([sup, induk, target])
        await db.flush()
        olt = Olt(name=f"t_{tag}", host="192.0.2.4", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=induk.id, pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        db.add(OltAccess(olt_id=olt.id, user_id=target.id))
        await db.commit()
        sup_id, induk_id, target_id, olt_id = sup.id, induk.id, target.id, olt.id
    try:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            r = await c.patch(
                f"/api/users/{target_id}",
                json={"role": "user", "admin_id": induk_id},
                headers=_auth(sup))
            assert r.status_code == 200, r.text
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(OltAccess).where(
                    OltAccess.user_id == target_id))).scalars().all()
            assert rows == []
    finally:
        async with SessionLocal() as db:
            await db.execute(text(
                "DELETE FROM activity_logs WHERE user_id = ANY(:i) "
                "OR olt_id = :o"),
                {"i": [sup_id, induk_id, target_id], "o": olt_id})
            await db.execute(delete(OltAccess).where(OltAccess.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(
                User.id.in_([sup_id, induk_id, target_id])))
            await db.commit()


# -------------------------------------- lebar kolom profil + parser aman

def test_lebar_kolom_rujukan_profil_onus():
    from app.models.onu import Onu as OnuModel
    assert OnuModel.line_profile_id.type.length == 64
    assert OnuModel.srv_profile_id.type.length == 64


def test_ifindex_di_luar_int32_ditolak():
    from app.drivers.zte_c320 import _ifindex_of
    # OID kolom ifIndex; suffix persis satu komponen (605).
    assert _ifindex_of("1.3.6.1.2.1.2.2.1.1.9999999999",
                       "1.3.6.1.2.1.2.2.1.1") is None
    assert _ifindex_of("1.3.6.1.2.1.2.2.1.1.2147483647",
                       "1.3.6.1.2.1.2.2.1.1") == 2147483647
    assert _ifindex_of("1.3.6.1.2.1.2.2.1.1.0",
                       "1.3.6.1.2.1.2.2.1.1") is None


def test_running_state_token_raksasa_tidak_meledak():
    from app.drivers.zte_c320 import parse_onu_running_state
    big = "9" * 5000
    output = (
        "interface gpon-onu_1/2/3:4\n"
        f" tcont {big} profile PROFIL\n"
        " tcont 1 profile PROFIL\n"
        " gemport 1 tcont 1\n"
        f" service-port {big} vport 1 user-vlan 100 vlan 100\n"
        " service-port 1 vport 1 user-vlan 100 vlan 100\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/2/3:4\n"
        " flow 1 pri 0 vlan 100\n"
        " gemport 1 flow 1\n"
        "!\n"
    )
    iface, mng = parse_onu_running_state(output)
    assert iface is not None
    assert iface["tcont"] == {1: "PROFIL"}
    assert iface["service_port"] == {
        1: {"vport": 1, "user_vlan": 100, "vlan": 100}}
    assert mng is not None
    assert mng["flow_pri_vlan"] == {1: [(0, 100)]}


def test_mgmt_ip_job_pemetaan_galat(monkeypatch):
    """Penolakan deterministik device = CommandRejectedError
    permanen; penolakan sesi naik apa adanya supaya worker menunda
    job (keputusan pemilik 2026-12-02)."""
    import asyncio

    from app.core.exceptions import CommandRejectedError, SessionRefusedError
    from app.services import onu_action_service as act

    job = type("J", (), {"onu_id": 1, "created_by": 1,
                         "payload": {"mode": "dhcp"}})()
    user = User(id=1, username="t", role="superadmin", password_hash="x")

    class FakeDb:
        async def get(self, model, pk):
            return user

        async def execute(self, *_a, **_kw):
            # Aktor lima kolom load_actor (putaran 593).
            row = (1, "superadmin", None, None, True)
            return SimpleNamespace(first=lambda: row)

    async def rejected(db, onu_id, kind, body, user, *, via_job=False,
                       job=None):
        return {"ok": False, "detail": "OLT rejected the command"}

    monkeypatch.setattr(act, "run_action", rejected)
    with pytest.raises(CommandRejectedError):
        asyncio.run(act.run_mgmt_ip_job(FakeDb(), job, None))

    async def refused(db, onu_id, kind, body, user, *, via_job=False, job=None):
        raise SessionRefusedError("sesi ditolak")

    monkeypatch.setattr(act, "run_action", refused)
    with pytest.raises(SessionRefusedError):
        asyncio.run(act.run_mgmt_ip_job(FakeDb(), job, None))


def test_delete_device_sudah_hilang_sukses(monkeypatch):
    """Retry after DELETE ACS berhasil tetapi commit gagal:
    device sudah hilang berarti tujuan tercapai, not gagal."""
    import asyncio

    onu = Onu(id=7, olt_id=1, serial_number="ZTEGC0000007",
              status="online", genieacs_device_id="dev-1")
    job = type("J", (), {"onu_id": 7, "job_type": "tr069_delete_device",
                         "created_by": 1, "id": 3, "payload": {}})()

    class FakeDb:
        async def get(self, model, pk):
            return onu

    async def fake_client(db):
        return object()

    async def fake_verified(client, onu_, mgmt_ip=None, **_kw):
        return None, None

    recorded = {}

    async def fake_record(db, job_, onu_, action, success, message):
        recorded["success"] = success

    monkeypatch.setattr(tr069, "_client", fake_client)
    monkeypatch.setattr(tr069, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069, "_record_acs", fake_record)
    result = asyncio.run(tr069.run_acs_action(FakeDb(), job))
    assert result["queued"] is False
    assert recorded["success"] is True
    assert onu.genieacs_device_id is None


# ------------------------------------------------------------- sort

async def test_sort_terlalu_panjang_ditolak() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        sup = User(username=f"t_{tag}s", full_name="sup", password_hash="x",
                   role="superadmin")
        db.add(sup)
        await db.commit()
        sup_id = sup.id
    try:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            r = await c.get("/api/onus", params={"sort": "x" * 33},
                            headers=_auth(sup))
            assert r.status_code == 422
            r = await c.get("/api/onus", params={"sort": "serial"},
                            headers=_auth(sup))
            assert r.status_code == 200
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == sup_id))
            await db.commit()
