"""Putaran 28: token download VPN terikat tunnel, scope TR-069 untuk
Admin, dan redaksi bentuk PreSharedKey.

Tiga cacat audit A/B yang dikunci di sini:
- satu token VPN global membuka .key dan skrip semua tunnel;
- daftar device, faults, dan hitungan status TR-069 bocor lintas
  scope Admin;
- Value PreSharedKey lolos sensor payload job dan redaksi teks.
"""

import pytest

from sqlalchemy import select

from app.drivers.errors import redact_secrets
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.services import tr069_service as tr069
from app.services import vpn_service as vpn
from app.services.job_service import scrub_payload_secrets


# --------------------------------------------------------------- redaksi

def test_redact_secrets_bentuk_presharedkey():
    assert redact_secrets("KeyPassphrase: abc123") == \
        "KeyPassphrase <REDACTED>"
    assert redact_secrets("PreSharedKey: abc123") == \
        "PreSharedKey <REDACTED>"
    assert redact_secrets("passphrase=abc123") == "passphrase <REDACTED>"
    # Bentuk lama tetap tertangkap dan teks biasa tidak berubah.
    assert redact_secrets("password Rahasia") == "password <REDACTED>"
    assert redact_secrets("show gpon onu state") == "show gpon onu state"


def test_scrub_payload_presharedkey():
    payload = {
        "section": "generic",
        "items": [{
            "path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1."
                    "PreSharedKey.1.PreSharedKey",
            "value": "psk-rahasia",
            "type": "xsd:string",
        }, {
            "path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID",
            "value": "NamaWifi",
            "type": "xsd:string",
        }],
    }
    out = scrub_payload_secrets(payload)
    assert out["items"][0]["value"] is None
    assert out["items"][1]["value"] == "NamaWifi"
    # Payload asli tidak diubah.
    assert payload["items"][0]["value"] == "psk-rahasia"


# --------------------------------------------------------------- token VPN

class _TunnelDb:
    def __init__(self, tunnels):
        self._tunnels = tunnels

    async def get(self, _model, tunnel_id):
        return self._tunnels.get(tunnel_id)

    async def scalar(self, stmt):
        # token_ok_cert menilai token dari baris tunnel pemilik
        # berkas (putaran 322): cari username dari parameter
        # statement lipatan ASCII (putaran 670: parameter alfabet
        # translate bukan username).
        params = stmt.compile().params
        name = next((v for v in params.values() if isinstance(v, str)
                     and v not in ("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                                   "abcdefghijklmnopqrstuvwxyz")), None)
        for t in self._tunnels.values():
            if name is not None and t.username.lower() == name.lower():
                return t
        return None


@pytest.fixture
def master_token(monkeypatch):
    async def fake_api_token(_db, _cfg=None):
        return "token-induk-uji"
    monkeypatch.setattr(vpn, "api_token", fake_api_token)


@pytest.mark.asyncio
async def test_token_vpn_terikat_tunnel(master_token):
    db = _TunnelDb({
        1: VpnTunnel(id=1, username="mikrotik-1"),
        2: VpnTunnel(id=2, username="mikrotik-2"),
    })
    tok_a = await vpn.tunnel_token(db, db._tunnels[1])
    tok_b = await vpn.tunnel_token(db, db._tunnels[2])
    assert tok_a != tok_b
    # Token tunnel A tidak membuka berkas tunnel B.
    assert await vpn.token_ok_cert(db, "mikrotik-1.key", tok_a)
    assert not await vpn.token_ok_cert(db, "mikrotik-2.key", tok_a)
    assert not await vpn.token_ok_cert(db, "mikrotik-2.crt", tok_a)
    assert await vpn.token_ok_cert(db, "mikrotik-2.key", tok_b)
    # CA memakai token CA sendiri, bukan token tunnel.
    assert await vpn.token_ok_cert(db, vpn.CA_FILE, await vpn.ca_token(db))
    assert not await vpn.token_ok_cert(db, vpn.CA_FILE, tok_a)
    # Token induk tidak pernah sah sebagai token download.
    assert not await vpn.token_ok_cert(db, "mikrotik-1.key", "token-induk-uji")
    # Skrip tunnel: token tunnel lain ditolak.
    assert await vpn.token_ok_tunnel(db, 1, tok_a)
    assert not await vpn.token_ok_tunnel(db, 2, tok_a)
    assert not await vpn.token_ok_tunnel(db, 99, tok_a)
    assert not await vpn.token_ok_tunnel(db, 1, None)


# --------------------------------------------------------------- scope TR-069

def _device(device_id, serial):
    return {
        "_id": device_id,
        "_lastInform": "2026-12-04T12:00:00Z",
        "InternetGatewayDevice": {"DeviceInfo": {
            "SerialNumber": {"_value": serial},
            "Manufacturer": {"_value": "ZTE"},
            "ModelName": {"_value": "F609"},
            "SoftwareVersion": {"_value": "V1"},
        }},
    }


DEVICES = [_device("dev-a", "SERIALA"), _device("dev-b", "SERIALB"),
           _device("dev-x", "SERIALX")]
FAULTS = [
    {"_id": "f1", "device": "dev-a", "code": "9007", "message": "a",
     "detail": None, "timestamp": None, "retries": 0},
    {"_id": "f2", "device": "dev-b", "code": "9007", "message": "b",
     "detail": None, "timestamp": None, "retries": 0},
]


class _FakeAcsClient:
    def __init__(self, *_args, **_kwargs):
        pass

    async def list_devices(self):
        return DEVICES

    async def faults(self, _limit, device_ids=None):
        # Meniru query NBI $in per device (putaran 121).
        if device_ids is None:
            return FAULTS
        return [f for f in FAULTS if f.get("device") in set(device_ids)]

    async def health(self):
        return {"nbi_ok": True, "services": {}, "device_count": len(DEVICES),
                "devices": DEVICES}


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _ScopeDb:
    """DB palsu: query pencocokan serial mengembalikan ONU A saja,
    meniru SQL yang sudah tersaring scope."""

    async def execute(self, stmt):
        # Putaran 578: kandidat ONU global satu statement dengan
        # kolom in_scope (ONU A di OLT 1 dalam scope pemanggil).
        onu = Onu(id=10, serial_number="SERIALA", name="Pelanggan A",
                  config_method="tr069", olt_id=1)
        if "in_scope" in str(stmt).lower():
            return _Result([(onu, True)])
        return _Result([onu])

    async def scalar(self, _stmt):
        return 1

    async def commit(self):
        pass


@pytest.fixture
def fake_acs(monkeypatch):
    monkeypatch.setattr(tr069.acs, "GenieAcsClient", _FakeAcsClient)

    async def fake_settings(_db):
        return {"enabled": True, "cwmp_url": "http://acs:7547",
                "nbi_url": "http://acs:7559"}
    monkeypatch.setattr(tr069, "get_settings", fake_settings)


def _admin():
    return User(id=2, username="admin-a", role="admin", admin_id=2)


def _superadmin():
    return User(id=1, username="admin", role="superadmin")


@pytest.mark.asyncio
async def test_list_devices_admin_hanya_scope(fake_acs, monkeypatch):
    monkeypatch.setattr(tr069, "scope_olt_ids",
                        lambda _u: select(Olt.id).where(Olt.id == 1) if _u.role != "superadmin" else None)
    rows = (await tr069.list_devices_page(_ScopeDb(), _admin()))[0]
    assert [r["device_id"] for r in rows] == ["dev-a"]
    assert rows[0]["onu_id"] == 10


@pytest.mark.asyncio
async def test_list_devices_superadmin_semua(fake_acs, monkeypatch):
    monkeypatch.setattr(tr069, "scope_olt_ids",
                        lambda _u: select(Olt.id).where(Olt.id == 1) if _u.role != "superadmin" else None)
    rows = (await tr069.list_devices_page(_ScopeDb(), _superadmin()))[0]
    assert {r["device_id"] for r in rows} == {"dev-a", "dev-b", "dev-x"}


@pytest.mark.asyncio
async def test_faults_dan_status_admin_tersaring(fake_acs, monkeypatch):
    monkeypatch.setattr(tr069, "scope_olt_ids",
                        lambda _u: select(Olt.id).where(Olt.id == 1) if _u.role != "superadmin" else None)
    faults = (await tr069.list_faults_page(_ScopeDb(), _admin(), 50))[0]
    assert [f["device_id"] for f in faults] == ["dev-a"]

    st = await tr069.status(_ScopeDb(), _admin())
    assert st["device_count"] == 1
    assert st["faults_count"] == 1
    assert st["tr069_onu_count"] == 1

    st_sa = await tr069.status(_ScopeDb(), _superadmin())
    assert st_sa["device_count"] == 3
    assert st_sa["faults_count"] == 2
