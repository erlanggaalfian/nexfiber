"""Putaran 50 area C (job/worker) + D (integrasi device).

Fokus pengunci:
- balasan GenieACS NBI HTTP 200 berbentuk rusak (not JSON array
  objek) menjadi AcsError jujur, not daftar kosong/device tidak
  terdaftar yang ter-cache;
- password tunnel VPN ter-quote dan ter-escape di skrip .rsc
  MikroTik, host/port pengaturan lama divalidasi ulang di titik
  pakai, dan penghitung byte status log rusak is not meledakkan
  sinkron VPN;
- kegagalan advisory unlock kunci sesi CLI is not menimpa hasil
  handler dan is not membocorkan kunci sesi ke pool.
"""

import base64
from types import SimpleNamespace

import httpx
import pytest

from app.core import db as db_module
from app.core.exceptions import CommandRejectedError, ValidationAppError
from app.core.security import encrypt_secret
from app.models.setting import Setting
from app.models.vpn import VpnTunnel
from app.services import genieacs_service as acs
from app.services import vpn_service as vpn


def _acs_client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


# ------------------------------------------------- GenieACS balasan rusak

@pytest.mark.asyncio
async def test_list_devices_200_bukan_json_acs_error_tidak_tercache():
    calls = {"n": 0}

    def handler(_req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, text="<html>proxy error</html>")
        return httpx.Response(200, json=[{"_id": "d1"}])

    client = _acs_client(handler)
    with pytest.raises(acs.AcsError) as exc:
        await client.list_devices()
    assert exc.value.transient is True
    # Balasan rusak tidak ter-cache sebagai daftar kosong: panggilan
    # berikutnya membaca ulang NBI dan mendapat daftar sah.
    assert await client.list_devices() == [{"_id": "d1"}]
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_list_devices_array_bukan_objek_acs_error():
    client = _acs_client(lambda _req: httpx.Response(200, json=[1, 2]))
    with pytest.raises(acs.AcsError):
        await client.list_devices()


@pytest.mark.asyncio
async def test_faults_200_bukan_json_acs_error():
    client = _acs_client(lambda _req: httpx.Response(200, text="not json"))
    with pytest.raises(acs.AcsError):
        await client.faults(50)


@pytest.mark.asyncio
async def test_get_device_rusak_acs_error_kosong_none():
    rusak = _acs_client(lambda _req: httpx.Response(200, text="<html/>"))
    with pytest.raises(acs.AcsError):
        await rusak.get_device("d1")

    kosong = _acs_client(lambda _req: httpx.Response(200, json=[]))
    assert await kosong.get_device("d1") is None

    sah = _acs_client(lambda _req: httpx.Response(200, json=[{"_id": "d1"}]))
    assert await sah.get_device("d1") == {"_id": "d1"}


@pytest.mark.asyncio
async def test_health_list_rusak_nbi_tidak_ok():
    def handler(req):
        if req.method == "HEAD":
            # NBI GenieACS nyata: 404 berheader versi (putaran 119).
            if req.url.port == 7547:
                return httpx.Response(405)
            if req.url.port == 7567:
                return httpx.Response(404)
            return httpx.Response(
                404, headers={"GenieACS-Version": "1.2.13"})
        return httpx.Response(200, text="<html>layanan lain</html>")

    health = await _acs_client(handler).health()
    assert health["services"]["nbi"]["status"] == "running"
    # NBI menjawab HEAD tetapi daftar device-nya tidak terbaca:
    # nbi_ok tidak boleh True dengan device_count 0 karangan.
    assert health["nbi_ok"] is False


# ------------------------------------------------------------------- VPN

def test_parse_status_log_penghitung_rusak_tidak_meledak():
    text = (
        "CLIENT_LIST,tunnel-uji,203.0.113.7:51234,10.198.198.2,,²,99999999999999999999999999,2026-12-05 09:00:00\n"
        "CLIENT_LIST,tunnel-dua,203.0.113.8:51235,10.198.198.3,,12345,6789,2026-12-05 09:00:00\n"
    )
    live = vpn.parse_status_log(text)
    assert live["tunnel-uji"]["bytes_in"] is None
    assert live["tunnel-uji"]["bytes_out"] is None
    assert live["tunnel-dua"]["bytes_in"] == 12345
    assert live["tunnel-dua"]["bytes_out"] == 6789


def test_rsc_quote_escape_dan_kontrol():
    assert vpn._rsc_quote('p@ss;word"x$\\y') == '"p@ss;word\\"x\\$\\\\y"'
    with pytest.raises(ValidationAppError):
        vpn._rsc_quote("abc\ndef")


class _VpnDb:
    def __init__(self, tunnel, setting_value):
        self._tunnel = tunnel
        self._setting_value = setting_value

    async def get(self, model, _id):
        if model is VpnTunnel:
            return self._tunnel
        if model is Setting:
            return SimpleNamespace(value=self._setting_value)
        return None


def _vpn_db(password: str, **setting_overrides):
    tunnel = SimpleNamespace(
        id=7, username="tunnel-uji",
        password_enc=encrypt_secret(password))
    setting = {
        "enabled": True, "server_host": "vpn.contoh.id", "port": 1194,
        "subnet": "10.198.198.0/24",
        "api_token_enc": base64.b64encode(
            encrypt_secret("token-induk-uji")).decode(),
    }
    setting.update(setting_overrides)
    return _VpnDb(tunnel, setting)


@pytest.mark.asyncio
async def test_mikrotik_script_password_terquote(monkeypatch):
    async def no_cert(_username):
        return False

    monkeypatch.setattr(vpn, "_ensure_cert", no_cert)
    _name, script = await vpn.mikrotik_script(
        _vpn_db('p@ss;word"x$\\y'), 7)
    assert 'password="p@ss;word\\"x\\$\\\\y"' in script
    assert "password=p@ss;" not in script


@pytest.mark.asyncio
async def test_mikrotik_script_host_dan_port_lama_divalidasi(monkeypatch):
    async def no_cert(_username):
        return False

    monkeypatch.setattr(vpn, "_ensure_cert", no_cert)
    with pytest.raises(ValidationAppError):
        await vpn.mikrotik_script(
            _vpn_db("password-uji", server_host='host";jahat'), 7)
    with pytest.raises(ValidationAppError):
        await vpn.mikrotik_script(
            _vpn_db("password-uji", port="bukan-angka"), 7)


# ------------------------------------------------------- kunci sesi CLI

class _FakeLockConn:
    def __init__(self, *, unlock_fails: bool):
        self.unlock_fails = unlock_fails
        self.invalidated = False
        self.unlocked = False

    async def scalar(self, *_args, **_kwargs):
        return True

    async def exec_driver_sql(self, *_args, **_kwargs):
        if self.unlock_fails:
            raise RuntimeError("koneksi DB putus")
        self.unlocked = True

    async def invalidate(self):
        self.invalidated = True


class _FakeLockCtx:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *_exc):
        return False


class _FakeEngine:
    def __init__(self, conn):
        self._conn = conn

    def connect(self):
        return _FakeLockCtx(self._conn)


@pytest.mark.asyncio
async def test_unlock_gagal_tidak_menimpa_galat_handler(monkeypatch):
    conn = _FakeLockConn(unlock_fails=True)
    monkeypatch.setattr(db_module, "engine", _FakeEngine(conn))
    with pytest.raises(CommandRejectedError):
        async with db_module.olt_cli_lock(3) as got:
            assert got is True
            raise CommandRejectedError("device menolak perintah")
    assert conn.invalidated is True


@pytest.mark.asyncio
async def test_unlock_gagal_tidak_menggagalkan_job_sukses(monkeypatch):
    conn = _FakeLockConn(unlock_fails=True)
    monkeypatch.setattr(db_module, "engine", _FakeEngine(conn))
    async with db_module.olt_cli_lock(3) as got:
        assert got is True
    assert conn.invalidated is True


@pytest.mark.asyncio
async def test_unlock_sukses_tidak_invalidate(monkeypatch):
    conn = _FakeLockConn(unlock_fails=False)
    monkeypatch.setattr(db_module, "engine", _FakeEngine(conn))
    async with db_module.olt_cli_lock(3) as got:
        assert got is True
    assert conn.unlocked is True
    assert conn.invalidated is False
