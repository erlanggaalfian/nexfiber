"""Putaran 44 area C (job/worker) + D (integrasi device).

Prioritas 1, sukses palsu:
- D-P1: bacaan keadaan ONU ber-%Error adalah kegagalan jujur dan
  header interface absen berarti keadaan unreadable (None),
  not keadaan kosong yang membuat mode inactive sukses tanpa
  mengirim apa pun.
- D-P2: password PPPoE mengandung '?' is rejected di service dan di
  builder CLI.

Prioritas 2, kegagalan sesaat is not ditutup permanen:
- C-P1: hasil driver transient on tr069_push dan wrapper
  mgmt-ip/onu-mode menjadi DriverError (retry), penolakan
  deterministik tetap CommandRejectedError.
- C-P2: ConflictError kunci baris/identitas berpindah on jalur
  via_job menjadi DriverError; jalur HTTP tetap 409.
- C-P3: kegagalan set-params ACS sesaat (transport/5xx) menjadi
  DriverError; penolakan deterministik permanen.

Prioritas 3: D-P4 racun sesi transport dari exception thread,
D-P5 %Error fallback PON/probe uplink, F7 pertahanan TR-069
worker, C-P6 probe CLI mengecualikan job ACS, D-P8 segmen path
berakhiran Key tersensor, D-P9 auth_type selain sn 501,
C-P4 metrik semua fase gagal = job failed, C-P7 dedupe backup.
"""

import hashlib
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    DriverError,
    NotSupportedError,
)
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.drivers.types import AuthorizeRequest, DriverResult
from app.drivers.zte_c320 import ZteC320Driver, parse_onu_running_state
from app.services import genieacs_service as acs
from app.services import onu_action_service as oas
from app.services import sync_service, tr069_service
from app.services.job_service import scrub_payload_secrets

_RUNNING_OK = (
    "interface gpon-onu_1/2/3:46\n"
    "  name Pelanggan\n"
    "  tcont 1 profile 50M\n"
    "  gemport 1 tcont 1\n"
    "  service-port 1 vport 1 user-vlan 15 vlan 15\n"
    "!\n"
    "pon-onu-mng gpon-onu_1/2/3:46\n"
    "  flow 1 pri 0 vlan 15\n"
    "  gemport 1 flow 1\n"
    "!\n"
)


class _FakeCli:
    """CLI palsu: jawaban per perintah dari dict, catat yang terkirim."""

    def __init__(self, answers: dict[str, str]):
        self.answers = answers
        self.sent: list[str] = []

    async def show(self, command, read_timeout=60):
        self.sent.append(command)
        return self.answers.get(command, "")

    async def send_command(self, command, **_kw):
        return await self.show(command)


class _CliCtx:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _driver(cli: _FakeCli, monkeypatch) -> ZteC320Driver:
    drv = ZteC320Driver("192.0.2.44", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(cli))
    return drv


# ------------------------------------------------------------------ D-P1

def test_parse_tanpa_header_interface_none():
    iface, _mng = parse_onu_running_state("")
    assert iface is None
    iface, _mng = parse_onu_running_state(
        "pon-onu-mng gpon-onu_1/2/3:46\n  flow 1 pri 0 vlan 15\n!\n")
    assert iface is None
    iface, mng = parse_onu_running_state(_RUNNING_OK)
    assert iface is not None and mng is not None


@pytest.mark.asyncio
async def test_read_onu_state_error_perangkat_driver_error(monkeypatch):
    cli = _FakeCli({
        "show running-config interface gpon-onu_1/2/3:46":
            "%Error 20203: Incomplete command",
    })
    drv = _driver(cli, monkeypatch)
    with pytest.raises(DriverError):
        await drv._read_onu_state(cli, "gpon-onu_1/2/3:46")


@pytest.mark.asyncio
async def test_mgmt_ip_inactive_bacaan_tanpa_header_kirim_urutan_penuh(
        monkeypatch):
    # Bacaan keadaan kosong (tanpa header): dulu upsert mengira tidak
    # ada yang terpasang dan mode inactive sukses tanpa perintah.
    cli = _FakeCli({
        "show running-config interface gpon-onu_1/2/3:46": "",
        "show onu running config gpon-onu_1/2/3:46": "",
    })
    drv = _driver(cli, monkeypatch)
    captured: dict = {}

    async def fake_send(_cli, commands, **_kw):
        captured["commands"] = commands
        return DriverResult(success=True, raw_command=" ; ".join(commands),
                            raw_output="")

    monkeypatch.setattr(drv, "_send_config", fake_send)
    result = await drv.set_mgmt_ip_host(2, 3, 46, mode="inactive")
    assert result.success
    assert "no ip-host 2" in captured["commands"]
    assert "no service-port 2" in captured["commands"]


@pytest.mark.asyncio
async def test_mgmt_ip_inactive_error_bacaan_gagal_jujur(monkeypatch):
    cli = _FakeCli({
        "show running-config interface gpon-onu_1/2/3:46":
            "%Error 20203: Incomplete command",
        "show onu running config gpon-onu_1/2/3:46": "",
    })
    drv = _driver(cli, monkeypatch)
    with pytest.raises(DriverError):
        await drv.set_mgmt_ip_host(2, 3, 46, mode="inactive")


# ------------------------------------------------------------------ D-P2

def test_pppoe_password_tanya_ditolak_service():
    assert oas._PPPOE_PASS_RE.match("abc123")
    assert not oas._PPPOE_PASS_RE.match("abc?123")
    onu = SimpleNamespace(wan_vlan=15)
    body = {"onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 15,
            "pppoe_username": "budi@isp", "pppoe_password": "abc?123"}
    with pytest.raises(oas.ValidationError):
        oas._prepare_onu_mode(onu, body)


def test_pppoe_password_tanya_ditolak_builder():
    with pytest.raises(CommandValidationError):
        za.build_onu_mode_omci_full(
            2, 3, 46, onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
            pppoe_username="budi@isp", pppoe_password="abc?123")
    cmds = za.build_onu_mode_omci_full(
        2, 3, 46, onu_mode="routing", wan_mode="pppoe", wan_vlan=15,
        pppoe_username="budi@isp", pppoe_password="abc123")
    assert any("pppoe 1 nat enable" in c for c in cmds)


# ------------------------------------------------------------------ C-P1

def test_raise_for_failed_result_transient_vs_deterministik():
    with pytest.raises(DriverError) as exc:
        oas._raise_for_failed_result(
            {"detail": "write timeout", "transient": True}, "failed")
    assert not isinstance(exc.value, CommandRejectedError)
    with pytest.raises(CommandRejectedError):
        oas._raise_for_failed_result(
            {"detail": "rejected", "transient": False}, "failed")


class _FakeDb:
    def __init__(self, onu=None, olt=None):
        self._onu = onu
        self._olt = olt
        self.added: list = []
        self.committed = 0

    async def get(self, model, _id):
        from app.models.olt import Olt
        from app.models.onu import Onu
        if model is Onu:
            return self._onu
        if model is Olt:
            return self._olt
        return None

    async def commit(self):
        self.committed += 1

    async def scalar(self, _stmt):
        # Probe scope ulang sesudah CLI (putaran 320 A2).
        return 8

    async def rollback(self):
        pass

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


def _onu_stub(**over):
    base = dict(id=3, olt_id=8, pon_port_id=2, onu_index=46,
                serial_number="ZTEGC0000046", config_state="success",
                config_method="omci", wan_vlan=15, deleted_at=None,
                tr069_profile_id=None, genieacs_device_id=None)
    return SimpleNamespace(**{**base, **over})


@pytest.mark.asyncio
async def test_tr069_push_transient_driver_error(monkeypatch):
    monkeypatch.setattr(tr069_service.app_settings,
                        "allow_write_commands", True)
    onu = _onu_stub(config_method="tr069")
    pon = SimpleNamespace(slot=2, port=3)

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_log(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_load_onu_pon", fake_load)
    monkeypatch.setattr(tr069_service, "log_activity", fake_log)

    class FakeDriver:
        def __init__(self, result):
            self._result = result

        async def set_tr069_profile(self, *_a, **_kw):
            return self._result

    job = SimpleNamespace(payload={"profile_id": None}, created_by=1, id=9)
    db = _FakeDb(onu=onu)
    with pytest.raises(DriverError) as exc:
        await tr069_service.run_tr069_push(
            db, job, FakeDriver(DriverResult(
                success=False, raw_command="", raw_output="",
                message="write timeout", transient=True)))
    assert not isinstance(exc.value, CommandRejectedError)
    with pytest.raises(CommandRejectedError):
        await tr069_service.run_tr069_push(
            db, job, FakeDriver(DriverResult(
                success=False, raw_command="", raw_output="",
                message="ditolak device", transient=False)))


# ------------------------------------------------------------------ C-P2

async def _run_action_lock_busy(monkeypatch, via_job: bool):
    onu = _onu_stub()
    pon = SimpleNamespace(slot=2, port=3)
    olt = SimpleNamespace(id=8, deleted_at=None, is_active=True,
                          vendor="zte")

    async def fake_onu_pon(_db, _id, _user):
        return onu, pon

    async def fake_lock(_db, _id, attempts):
        return oas._LOCK_BUSY

    monkeypatch.setattr(oas, "_onu_and_pon", fake_onu_pon)
    monkeypatch.setattr(oas, "_lock_onu_row", fake_lock)
    monkeypatch.setattr(oas, "_build_commands",
                        lambda *_a, **_kw: ["interface gpon-onu_1/2/3:46"])
    monkeypatch.setattr(oas.onu_service, "ensure_writes_allowed",
                        lambda: None)
    user = SimpleNamespace(id=1, role="admin")
    return await oas.run_action(
        _FakeDb(onu=onu, olt=olt), onu.id, "wifi-clear",
        {"confirm": True, "port": 1}, user, via_job=via_job)


@pytest.mark.asyncio
async def test_conflict_kunci_baris_via_job_driver_error(monkeypatch):
    with pytest.raises(DriverError) as exc:
        await _run_action_lock_busy(monkeypatch, via_job=True)
    assert not isinstance(exc.value, ConflictError)


@pytest.mark.asyncio
async def test_conflict_kunci_baris_http_tetap_409(monkeypatch):
    with pytest.raises(ConflictError):
        await _run_action_lock_busy(monkeypatch, via_job=False)


@pytest.mark.asyncio
async def test_conflict_identitas_berpindah_via_job_driver_error(
        monkeypatch):
    onu = _onu_stub()
    moved = _onu_stub(serial_number="ZTEGC9999999")
    pon = SimpleNamespace(slot=2, port=3)
    olt = SimpleNamespace(id=8, deleted_at=None, is_active=True,
                          vendor="zte")

    async def fake_onu_pon(_db, _id, _user):
        return onu, pon

    async def fake_lock(_db, _id, attempts):
        return moved

    monkeypatch.setattr(oas, "_onu_and_pon", fake_onu_pon)
    monkeypatch.setattr(oas, "_lock_onu_row", fake_lock)
    monkeypatch.setattr(oas, "_build_commands",
                        lambda *_a, **_kw: ["interface gpon-onu_1/2/3:46"])
    monkeypatch.setattr(oas.onu_service, "ensure_writes_allowed",
                        lambda: None)
    user = SimpleNamespace(id=1, role="admin")
    with pytest.raises(DriverError) as exc:
        await oas.run_action(
            _FakeDb(onu=onu, olt=olt), onu.id, "wifi-clear",
            {"confirm": True, "port": 1}, user, via_job=True)
    assert not isinstance(exc.value, ConflictError)


# ------------------------------------------------------------------ C-P3

def _acs_client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_acs_error_taksonomi_transient():
    def h503(_req):
        return httpx.Response(503, text="busy")

    def h400(_req):
        return httpx.Response(400, text="bad")

    def hconn(_req):
        raise httpx.ConnectError("refused", request=_req)

    with pytest.raises(acs.AcsError) as exc:
        await _acs_client(h503).list_devices()
    assert exc.value.transient is True
    with pytest.raises(acs.AcsError) as exc:
        await _acs_client(h400).list_devices()
    assert exc.value.transient is False
    with pytest.raises(acs.AcsError) as exc:
        await _acs_client(hconn).list_devices()
    assert exc.value.transient is True


@pytest.mark.asyncio
async def test_send_per_field_transient_terpisah():
    class FakeClient:
        async def set_params(self, _device_id, params, timeout=10.0):
            if any(k.endswith(".SSID") for k in params):
                raise acs.AcsError("timed out", transient=True)
            return False

    res = await acs.edit_wlan_params(
        FakeClient(), "d1", {"ssid": "Rumah", "enable": True}, 1)
    assert res["failed_transient"] == ["ssid"]
    assert res["failed"] == []
    assert res["sent"] == ["enable"]


@pytest.mark.asyncio
async def test_set_params_job_transient_retry_deterministik_permanen(
        monkeypatch):
    onu = _onu_stub(config_method="tr069")

    async def fake_record(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)

    class FakeClient:
        def __init__(self, exc):
            self._exc = exc

        async def set_params(self, _device_id, _params, timeout=10.0):
            raise self._exc

    async def run_with(exc):
        async def fake_resolve(_db, _onu, **_kw):  # putaran 295: terima job fencing
            return FakeClient(exc), "d1"

        monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
        job = SimpleNamespace(
            job_type="tr069_set_params", onu_id=onu.id, id=5,
            created_by=1,
            payload={"section": "wlan", "wlan_index": 1,
                     "fields": {"ssid": "Rumah"}})
        return await tr069_service.run_acs_action(_FakeDb(onu=onu), job)

    with pytest.raises(DriverError) as exc:
        await run_with(acs.AcsError("NBI timeout", transient=True))
    assert not isinstance(exc.value, CommandRejectedError)
    with pytest.raises(CommandRejectedError):
        await run_with(acs.AcsError("rejected", transient=False))


# ------------------------------------------------------------------ D-P4

class ReadTimeout(Exception):
    pass


class _BrokenConn:
    def __init__(self, exc):
        self._exc = exc
        self.disconnected = False

    def send_command_timing(self, *_a, **_kw):
        raise self._exc

    def disconnect(self):
        self.disconnected = True


@pytest.mark.asyncio
async def test_transport_racun_exception_thread():
    from app.drivers.transport.ssh import SshTransport
    from app.drivers.transport.telnet import TelnetTransport

    for cls in (SshTransport, TelnetTransport):
        for exc in (ReadTimeout("slow"), OSError("reset"), EOFError()):
            t = cls("192.0.2.44", "u", "p")
            t._conn = _BrokenConn(exc)
            with pytest.raises(DriverError):
                await t.send_command("show card")
            assert t._broken is True


@pytest.mark.asyncio
async def test_transport_exception_biasa_tidak_meracuni():
    from app.drivers.transport.ssh import SshTransport

    t = SshTransport("192.0.2.44", "u", "p")
    t._conn = _BrokenConn(ValueError("bug"))
    with pytest.raises(ValueError):
        await t.send_command("show card")
    assert t._broken is False


# ------------------------------------------------------------------ D-P5

@pytest.mark.asyncio
async def test_probe_uplink_show_card_error(monkeypatch):
    cli = _FakeCli({"show card": "%Error 20203: Incomplete command"})
    drv = _driver(cli, monkeypatch)
    with pytest.raises(DriverError):
        await drv._discover_uplinks()


@pytest.mark.asyncio
async def test_list_pon_ports_fallback_error(monkeypatch):
    cli = _FakeCli({
        "show gpon onu state": "%Error 20203: Incomplete command"})
    drv = _driver(cli, monkeypatch)

    class FakeSnmp:
        async def bulkwalk(self, _oid):
            return []

    monkeypatch.setattr(drv, "_snmp", FakeSnmp())
    with pytest.raises(DriverError):
        await drv.list_pon_ports()


# -------------------------------------------------------------------- F7

class _GenericFakeClient:
    def __init__(self):
        self.calls: list = []

    async def set_params(self, _device_id, params, timeout=10.0):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_generic_params_int_ketat():
    path = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.Channel"
    for bad in (True, 1.5, -1, 4294967296, "bukan-angka"):
        with pytest.raises(acs.AcsError):
            await acs.edit_generic_params(
                _GenericFakeClient(), "d1",
                [{"path": path, "value": bad, "type": "xsd:unsignedInt"}])
    client = _GenericFakeClient()
    res = await acs.edit_generic_params(
        client, "d1",
        [{"path": path, "value": 6, "type": "xsd:unsignedInt"}])
    assert res["sent"] == [path]
    assert client.calls[0][path] == (6, "xsd:unsignedInt")


@pytest.mark.asyncio
async def test_delete_port_mapping_path_ketat():
    client = _GenericFakeClient()
    client.delete_object = lambda *_a: _false()
    for bad in (
            "InternetGatewayDevice.ManagementServer.PortMapping.1",
            "InternetGatewayDevice.WANDevice.1.PortMapping.1",
            "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1.PortMapping",
            "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1.PortMapping.1.ExternalPort"):
        with pytest.raises(acs.AcsError):
            await acs.delete_port_mapping(client, "d1", bad)
    res = await acs.delete_port_mapping(
        client, "d1",
        "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
        ".WANPPPConnection.1.PortMapping.1")
    assert res["sent"] == ["port_mapping"]


async def _false():
    return False


def _pm_tree(pm: dict) -> dict:
    def v(x):
        return {"_value": x}

    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Name": v("Internet_PPPoE"),
            "PortMapping": {"1": {k: v(val) for k, val in pm.items()}},
        }}}},
    }}}}


@pytest.mark.asyncio
async def test_add_port_mapping_retry_pakai_ulang_instance():
    wan = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
           ".WANPPPConnection.1")
    fields = {"enabled": True, "external_port": 8080,
              "internal_port": 80, "internal_client": "192.168.1.5",
              "protocol": "TCP"}

    class FakeClient:
        def __init__(self, tree):
            self._tree = tree
            self.set_calls: list = []
            self.add_calls = 0

        async def get_device(self, _device_id, **_kw):
            return self._tree

        async def set_params(self, _device_id, params, timeout=10.0):
            self.set_calls.append(params)
            return False

        async def refresh(self, _device_id, _path, timeout=15.0):
            # Refresh memuat parameter absen dengan bawaan kosong
            # (putaran 110: absen != kosong).
            node = self._tree["InternetGatewayDevice"]["WANDevice"][
                "1"]["WANConnectionDevice"]["1"]["WANPPPConnection"][
                "1"]["PortMapping"]["1"]
            for key, val in (("ExternalPort", 0),
                             ("InternalClient", ""),
                             ("InternalPort", 0),
                             ("PortMappingProtocol", "")):
                node.setdefault(key, {"_value": val})
            return False

        async def add_object(self, _device_id, _path):
            self.add_calls += 1
            return False

    # Instance terisi sebagian dengan ExternalPort yang sama.
    client = FakeClient(_pm_tree({"ExternalPort": 8080}))
    res = await acs.add_port_mapping(client, "d1", wan, fields)
    assert client.add_calls == 0
    assert all(f"{wan}.PortMapping.1." in k
               for call in client.set_calls for k in call)
    assert res["failed"] == []

    # ExternalPort belum terisi tetapi InternalClient/Port cocok.
    client = FakeClient(_pm_tree(
        {"ExternalPort": 0, "InternalClient": "192.168.1.5",
         "InternalPort": 80}))
    await acs.add_port_mapping(client, "d1", wan, fields)
    assert client.add_calls == 0


# ------------------------------------------------------------------ C-P6

@pytest.mark.asyncio
async def test_probe_cli_mengecualikan_job_acs(monkeypatch):
    from app.worker import main as worker_main

    captured: dict = {}

    async def fake_exists(_db, _olt_id, _job_id, exclude_types=(), host=None,
                          cli_port=None, snmp_port=None):
        captured["exclude"] = set(exclude_types)
        captured["host"] = host
        return False

    async def fake_lock(_db, _olt_id):
        return False

    monkeypatch.setattr(worker_main.job_repo, "exists_other_running_job",
                        fake_exists)
    monkeypatch.setattr(worker_main, "olt_write_lock_held", fake_lock)
    # Semua probe wajib ter-fake: sejak putaran 212 C3 probe yang
    # gagal menjawab True (tidak diketahui), jadi probe baca live
    # dan probe sesi-baru-berakhir yang tidak ter-fake membuat
    # jawaban False tes ini bergantung kecelakaan semantik lama.
    monkeypatch.setattr(worker_main, "cli_read_lock_held", fake_lock)

    async def fake_finished(_db, _olt_id, _job_id, _since,
                            exclude_types=(), host=None,
                            cli_port=None, snmp_port=None):
        return False

    monkeypatch.setattr(worker_main.job_repo,
                        "exists_cli_job_finished_since", fake_finished)
    monkeypatch.setattr(worker_main.job_repo,
                        "zombie_cli_session_active", fake_finished)
    assert await worker_main._other_cli_activity(None, 8, 99) is False
    assert worker_main.ACS_JOBS <= captured["exclude"]
    assert worker_main.SNMP_ONLY_JOBS <= captured["exclude"]


# ------------------------------------------------------------------ D-P8

def test_scrub_segmene_key_tersensor():
    payload = {"section": "generic", "items": [
        {"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
                 ".X_HW_EncryptionKey", "value": "kunci", "type": "xsd:string"},
        {"path": "InternetGatewayDevice.Services.VoiceService.1"
                 ".VoiceProfile.1.Line.1.SIP.PrivateKey",
         "value": "kunci2", "type": "xsd:string"},
        {"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID",
         "value": "RumahKu", "type": "xsd:string"},
    ], "monkey": "pisang", "sort_key": "name"}
    out = scrub_payload_secrets(payload)
    assert out["items"][0]["value"] is None
    assert out["items"][1]["value"] is None
    assert out["items"][2]["value"] == "RumahKu"
    assert out["monkey"] == "pisang"


# ------------------------------------------------------------------ D-P9

def test_authorize_auth_type_selain_sn_501():
    from app.drivers.zte_c320 import build_authorize_create_commands

    for auth in ("loid", "password"):
        req = AuthorizeRequest(slot=2, port=3, onu_id=46,
                               serial_number="ZTEGC0000046",
                               auth_type=auth)
        with pytest.raises(NotSupportedError):
            build_authorize_create_commands(req)
    req = AuthorizeRequest(slot=2, port=3, onu_id=46,
                           serial_number="ZTEGC0000046", auth_type="sn")
    assert any("sn ZTEGC0000046" in c
               for c in build_authorize_create_commands(req))


# ------------------------------------------------------------------ C-P4

class _MetricsDriver:
    def __init__(self, health_ok=False, pon_ok=False):
        self._health_ok = health_ok
        self._pon_ok = pon_ok

    async def fetch_health(self):
        from app.drivers.types import OltHealth
        if self._health_ok:
            return OltHealth(cpu_pct=10.0)
        return OltHealth()

    async def list_pon_ports(self):
        if not self._pon_ok:
            raise DriverError("PON unreadable")
        return []

    async def fetch_optical(self, slot, port):
        raise DriverError("optik timeout")

    async def fetch_provisioning(self):
        raise DriverError("provisioning timeout")

    async def fetch_inventory(self):
        raise DriverError("inventaris timeout")


def _metrics_patches(monkeypatch, *, inventory_ok: bool):
    async def fake_pre_fetch(_db, _olt):
        return {}

    async def fake_apply(_db, _olt, _inv, _pre, _now, **_kw):
        if not inventory_ok:
            raise DriverError("inventaris timeout")
        return {"onus_added": 0, "onus_updated": 0,
                "description_changed_onu_ids": []}

    async def fail_optical(_db, _olt, _driver, **_kw):
        raise DriverError("optik timeout")

    async def fail_metadata(*_a, **_kw):
        raise DriverError("metadata timeout")

    async def fake_fetch_inventory(_self):
        if not inventory_ok:
            raise DriverError("inventaris timeout")
        from app.drivers.types import OltInventory
        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)

    monkeypatch.setattr(_MetricsDriver, "fetch_inventory",
                        fake_fetch_inventory)
    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fail_optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        fail_metadata)


@pytest.mark.asyncio
async def test_metrics_semua_fase_gagal_job_failed(monkeypatch):
    _metrics_patches(monkeypatch, inventory_ok=False)
    olt = SimpleNamespace(id=8, status="online", last_sync_at=None,
                          last_error=None, cpu_pct=None, ram_pct=None,
                          temperature_c=None, uptime_seconds=None,
                          software_version=None, sys_name=None,
                          sys_location=None, cards=None, uplink_ports=None,
                          health_cli_at=None, health_snmp_at=None)
    with pytest.raises(DriverError):
        await sync_service.sync_olt_metrics(
            _FakeDb(olt=SimpleNamespace(
                id=8, deleted_at=None, is_active=True)),
            olt, _MetricsDriver())
    assert olt.status == "online"  # tidak ditandai ok dari kegagalan


@pytest.mark.asyncio
async def test_metrics_sukses_parsial_tetap_success(monkeypatch):
    _metrics_patches(monkeypatch, inventory_ok=True)
    olt = SimpleNamespace(id=8, status="online", last_sync_at=None,
                          last_error=None, cpu_pct=None, ram_pct=None,
                          temperature_c=None, uptime_seconds=None,
                          software_version=None, sys_name=None,
                          sys_location=None, cards=None, uplink_ports=None,
                          health_cli_at=None, health_snmp_at=None)
    out = await sync_service.sync_olt_metrics(
        _FakeDb(olt=SimpleNamespace(id=8, deleted_at=None, is_active=True)),
        olt, _MetricsDriver())
    assert out["olt_marked_ok"] is True
    assert out["optical_failed"] is True


# ------------------------------------------------------------------ C-P7

@pytest.mark.asyncio
async def test_backup_checksum_sama_tanpa_insert():
    config = "hostname OLT\n!"

    class BackupDb(_FakeDb):
        async def execute(self, _stmt):
            latest = SimpleNamespace(
                id=77, size_bytes=len(config.encode()),
                checksum=hashlib.sha256(config.encode()).hexdigest())
            return SimpleNamespace(scalar_one_or_none=lambda: latest,
                                   first=lambda: latest)

    class FakeDriver:
        async def backup_config(self):
            return config

    olt = SimpleNamespace(id=8, status="online", last_sync_at=None,
                          last_error=None)
    db = BackupDb()
    out = await sync_service.backup_olt_config(db, olt, FakeDriver(),
                                               "schedule")
    assert out["backup_id"] == 77
    assert out["unchanged"] is True
    assert db.added == []


# ------------------------------------------------------------------ E-14

@pytest.mark.asyncio
async def test_interfaces_koalesensi_dan_scope(monkeypatch):
    import asyncio as _asyncio

    from app.core.exceptions import NotFoundError
    from app.drivers.types import InterfaceStatus
    from app.services import olt_service

    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    olt = SimpleNamespace(id=8, is_active=True)
    fetch_calls = 0

    class FakeDriver:
        async def fetch_interfaces(self, force=False):
            nonlocal fetch_calls
            fetch_calls += 1
            await _asyncio.sleep(0.05)
            return [InterfaceStatus(name="xgei_1/5/1", link="up")]

    async def fake_get_olt(_db, olt_id, user):
        if user.role != "admin":
            raise NotFoundError("OLT not found")
        return olt

    class IfDb(_FakeDb):
        async def execute(self, _stmt):
            return SimpleNamespace(scalar_one_or_none=lambda: None,
                                   first=lambda: None)

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver",
                        lambda _olt: FakeDriver())
    admin = SimpleNamespace(id=1, role="admin")
    outs = await _asyncio.gather(*[
        olt_service.list_interfaces(IfDb(), 8, admin) for _ in range(3)])
    assert fetch_calls == 1  # tiga panggilan bersamaan, satu fetch CLI
    assert all(out.items[0].name == "xgei_1/5/1" for out in outs)
    # Dalam TTL: tanpa CLI baru.
    await olt_service.list_interfaces(IfDb(), 8, admin)
    assert fetch_calls == 1
    # force dalam jeda minimum (putaran 133) memakai bacaan yang
    # baru selesai: loop force tidak membuka sesi CLI beruntun.
    await olt_service.list_interfaces(IfDb(), 8, admin, force=True)
    assert fetch_calls == 1
    # force sesudah jeda minimum membaca live lagi.
    from datetime import timedelta

    ts, rows, at = olt_service._interfaces_cache[8]
    olt_service._interfaces_cache[8] = (
        ts, rows,
        at - timedelta(seconds=olt_service.INTERFACES_FORCE_MIN_GAP_S + 1))
    await olt_service.list_interfaces(IfDb(), 8, admin, force=True)
    assert fetch_calls == 2
    # Scope luar tetap 404 walau cache hangat.
    outsider = SimpleNamespace(id=2, role="user")
    with pytest.raises(NotFoundError):
        await olt_service.list_interfaces(IfDb(), 8, outsider)


# ------------------------------------------------------------------ E-15

@pytest.mark.asyncio
async def test_acs_list_devices_cache_bersama():
    calls = 0

    def handler(_req):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=[{"_id": "d1"}])

    client = _acs_client(handler)
    first = await client.list_devices()
    second = await client.list_devices()
    assert first == second == [{"_id": "d1"}]
    assert calls == 1  # panggilan kedua dari cache TTL


@pytest.mark.asyncio
async def test_acs_health_probe_paralel():
    import asyncio as _asyncio

    active = 0
    peak = 0

    async def handler(req):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await _asyncio.sleep(0.05)
        active -= 1
        # Jawaban khas GenieACS nyata (putaran 119).
        if req.method == "HEAD":
            if req.url.port == 7547:
                return httpx.Response(405)
            if req.url.port == 7567:
                return httpx.Response(404)
            return httpx.Response(
                404, headers={"GenieACS-Version": "1.2.13"})
        return httpx.Response(200, json=[])

    out = await _acs_client(handler).health()
    assert out["nbi_ok"] is True
    assert peak >= 2  # probe tumpang tindih, bukan berurutan


@pytest.mark.asyncio
async def test_onu_detail_commit_sebelum_http(monkeypatch):
    order: list[str] = []
    onu = _onu_stub(config_method="tr069", ip_address="10.0.0.5")

    async def fake_scoped(_db, _id, _user):
        return onu

    class FakeClient:
        async def get_device(self, _device_id, **_kw):
            order.append("http")
            return None

        async def find_device_id(self, _serial, _mgmt_ip=None, **_kw):
            order.append("http")
            return None

    async def fake_client(_db):
        return FakeClient()

    class DetailDb(_FakeDb):
        async def commit(self):
            order.append("commit")

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    out = await tr069_service.onu_detail(
        DetailDb(onu=onu), onu.id, SimpleNamespace(id=1, role="admin"))
    assert out["device"] is None
    assert order.index("commit") < order.index("http")
