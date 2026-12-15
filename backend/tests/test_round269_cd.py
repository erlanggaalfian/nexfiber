"""Putaran 269 rotasi C+D.

C269-1: timeout fase recheck berputar tanpa akuntansi percobaan.
C269-2: commit _record tengah handler tidak ter-fencing token
klaim; zombie menimpa config_state/job.result klaim pengganti.
D269-1: penolakan kandidat PPPoE tidak diketahui runtuh menjadi permanen.
D269-2: password PPPoE derive tanpa penjaga tipe.
D269-3: delete_object 9005 tanpa verifikasi instance.
D269-4: sentinel optik Rx di luar rentang mempertahankan nilai basi.
D269-5: verifikasi profile duplikat digerbangi kata perangkat.
D269-6: baris profil telanjang menjawab daftar profil kosong.
D269-7: validate_wpa_key menghitung karakter, bukan byte.
D269-8: int() longgar _cast/_same_port/strict_int.
D269-9: substring no related information tidak terjangkar.
D269-10: VLAN WLAN tidak melewati validasi worker PPP/IP.
D269-11: jaring _send_config tidak menolak "?".
D269-12: skalar ACS numerik menerima bool/angka mustahil.
D269-13: pesan galat NBI memuat query username PPPoE.
D269-14: prefix/mask ip-host bertentangan mask menang diam-diam.
D269-15: _meters memotong float; wrap PPPoE baris kedua tidak dinilai.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.errors import CommandValidationError
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import ZteC320Driver, _meters, _profiles_or_honest_error
from app.drivers.zte_onu_actions import validate_wpa_key
from app.repositories import job_repo
from app.services import onu_service, vlan_service
from app.services.genieacs_service import AcsError, GenieAcsClient, edit_wlan_params
from app.worker import main as worker_main


def _driver() -> ZteC320Driver:
    return ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)


# ================================================================ C269-1

def test_c269_1_penanda_recheck_tervalidasi():
    job = SimpleNamespace(payload={"_recheck_timeouts": 2})
    assert worker_main._recheck_timeouts(job) == 2
    worker_main._set_recheck_timeouts(job, 0)
    assert "_recheck_timeouts" not in job.payload
    for rusak in (True, "2", -1, None, 1.5):
        job.payload = {"_recheck_timeouts": rusak}
        assert worker_main._recheck_timeouts(job) == 0
    job.payload = {"_recheck_timeouts": 99}
    assert worker_main._recheck_timeouts(job) == \
        worker_main.RECHECK_TIMEOUT_MAX_CONSECUTIVE


class _FakeDb:
    def __init__(self, job):
        self._job = job

    async def get(self, _model, _id, populate_existing=False):
        return self._job


class _FakeSession:
    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *_exc):
        return None


async def _recheck_timeout(monkeypatch, payload, token_match=True):
    token = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    job = SimpleNamespace(
        id=7, status="running", started_at=token, payload=dict(payload),
        job_type="sync_onu_status", attempts=1, max_attempts=3)
    calls = {"requeue": 0, "mark_failed": 0}

    async def fake_requeue(_db, _job, _delay, _reason, **_kw):
        calls["requeue"] += 1
        return True

    async def fake_mark_failed(_db, _job, _msg, _code, **_kw):
        calls["mark_failed"] += 1
        return True

    async def fake_outcome(_db, _job, _exc):
        return "pesan"

    monkeypatch.setattr(worker_main, "SessionLocal",
                        lambda: _FakeSession(_FakeDb(job)))
    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    monkeypatch.setattr(worker_main, "_apply_failure_outcome", fake_outcome)
    await worker_main._recheck_timeout_requeue(
        7, token if token_match else datetime(2026, 1, 1, tzinfo=UTC),
        "sync_onu_status")
    return job, calls


@pytest.mark.asyncio
async def test_c269_1_timeout_pertama_requeue_berpenanda(monkeypatch):
    job, calls = await _recheck_timeout(monkeypatch, {})
    assert calls == {"requeue": 1, "mark_failed": 0}
    assert job.payload["_recheck_timeouts"] == 1


@pytest.mark.asyncio
async def test_c269_1_timeout_ketiga_gagal_terhitung(monkeypatch):
    job, calls = await _recheck_timeout(
        monkeypatch, {"_recheck_timeouts": 2})
    assert calls == {"requeue": 0, "mark_failed": 1}
    assert "_recheck_timeouts" not in job.payload


@pytest.mark.asyncio
async def test_c269_1_token_berpindah_tidak_disentuh(monkeypatch):
    _job, calls = await _recheck_timeout(monkeypatch, {}, token_match=False)
    assert calls == {"requeue": 0, "mark_failed": 0}


# ================================================================ C269-2

@pytest.mark.asyncio
async def test_c269_2_claim_owned():
    class _Db:
        def __init__(self, rowcount):
            self._rowcount = rowcount
            self.calls = 0

        async def execute(self, _stmt):
            self.calls += 1
            return SimpleNamespace(rowcount=self._rowcount)

    token = datetime(2026, 12, 10, tzinfo=UTC)
    assert await job_repo.claim_owned(_Db(1), 7, token) is True
    assert await job_repo.claim_owned(_Db(0), 7, token) is False
    db_none = _Db(0)
    assert await job_repo.claim_owned(db_none, 7, None) is True
    assert db_none.calls == 0


class _RecordDb:
    def __init__(self):
        self.rollbacks = 0
        self.commits = 0

    async def rollback(self):
        self.rollbacks += 1

    async def commit(self):
        self.commits += 1


def _failed_result():
    return DriverResult(success=False, raw_command="cmd",
                        raw_output="out", message="ditolak")


@pytest.mark.asyncio
async def test_c269_2_record_onu_zombie_tidak_menimpa(monkeypatch):
    logs = []

    async def fake_owned(_db, _job_id, _token):
        return False

    async def fake_log(_db, **kw):
        logs.append(kw)

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    db = _RecordDb()
    onu = SimpleNamespace(id=5, olt_id=2, config_state="success")
    job = SimpleNamespace(
        id=7, created_by=1, job_type="authorize_onu",
        started_at=datetime(2026, 12, 10, tzinfo=UTC))
    with pytest.raises(DriverError):
        await onu_service._record(db, job, onu, "onu.authorize",
                                  _failed_result())
    assert onu.config_state == "success"
    assert db.rollbacks == 1
    assert len(logs) == 1 and logs[0]["success"] is False


@pytest.mark.asyncio
async def test_c269_2_record_onu_pemilik_tetap_menandai(monkeypatch):
    async def fake_owned(_db, _job_id, _token):
        return True

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    db = _RecordDb()
    onu = SimpleNamespace(id=5, olt_id=2, config_state="success")
    job = SimpleNamespace(
        id=7, created_by=1, job_type="authorize_onu",
        started_at=datetime(2026, 12, 10, tzinfo=UTC))
    with pytest.raises(DriverError):
        await onu_service._record(db, job, onu, "onu.authorize",
                                  _failed_result())
    assert onu.config_state == "failed"
    assert db.rollbacks == 0 and db.commits == 1


@pytest.mark.asyncio
async def test_c269_2_record_vlan_zombie_result_utuh(monkeypatch):
    async def fake_owned(_db, _job_id, _token):
        return False

    async def fake_log(_db, **_kw):
        return None

    monkeypatch.setattr(vlan_service.job_repo, "claim_owned", fake_owned)
    monkeypatch.setattr(vlan_service, "log_activity", fake_log)
    db = _RecordDb()
    vlan = SimpleNamespace(id=9, olt_id=2)
    job = SimpleNamespace(
        id=7, created_by=1, result={"ok": True},
        started_at=datetime(2026, 12, 10, tzinfo=UTC))
    with pytest.raises(DriverError):
        await vlan_service._record(db, job, vlan, "vlan.push_create",
                                   _failed_result())
    assert job.result == {"ok": True}
    assert db.rollbacks == 1


# ================================================================ D269-6

def test_d269_6_profil_telanjang_bukan_kosong():
    with pytest.raises(DriverError):
        _profiles_or_honest_error("cmd", "profile tcont\n", [], gpon=False)
    with pytest.raises(DriverError):
        _profiles_or_honest_error("cmd", "profile traffic", [], gpon=False)
    with pytest.raises(DriverError):
        _profiles_or_honest_error("cmd", "Profile name :\n", [], gpon=True)
    with pytest.raises(DriverError):
        _profiles_or_honest_error(
            "cmd", "profile tcont P1 type 5 maximum 1000", [], gpon=False)


def test_d269_6_keluaran_benar_kosong_tetap_kosong():
    assert _profiles_or_honest_error("cmd", "", [], gpon=False) == []
    assert _profiles_or_honest_error("cmd", "no profiles here", [],
                                     gpon=False) == []
    assert _profiles_or_honest_error("cmd", "", [], gpon=True) == []


# ================================================================ D269-15

def test_d269_15_meters_membulatkan_km():
    assert _meters("1.83(km)") == 1830
    assert _meters("1.5(km)") == 1500
    assert _meters("1832 m") == 1832
    assert _meters("0 m") is None


# ================================================================ D269-10

class _FakeAcs:
    def __init__(self):
        self.sent = []

    async def set_params(self, device_id, params):
        self.sent.append((device_id, params))
        return False


@pytest.mark.asyncio
async def test_d269_10_vlan_wlan_tidak_sah_gagal_per_field():
    client = _FakeAcs()
    result = await edit_wlan_params(
        client, "dev-1", {"ssid": "Rumah", "vlan": 99999})
    assert "vlan" in result["failed"]
    assert "ssid" in result["sent"]
    assert all("X_HW_VLAN" not in str(p) for _d, p in client.sent)


@pytest.mark.asyncio
async def test_d269_10_vlan_wlan_sah_terkirim_string():
    client = _FakeAcs()
    result = await edit_wlan_params(client, "dev-1", {"vlan": "100"})
    assert "vlan" in result["sent"]
    assert client.sent[0][1] == {
        "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.X_HW_VLAN":
            ("100", "xsd:string")}


@pytest.mark.asyncio
async def test_d269_10_vlan_wlan_bool_ditolak():
    client = _FakeAcs()
    result = await edit_wlan_params(client, "dev-1", {"vlan": True})
    assert "vlan" in result["failed"]
    assert client.sent == []


# ================================================================ D269-7

def test_d269_7_wpa_key_dihitung_byte():
    with pytest.raises(CommandValidationError):
        validate_wpa_key("é" * 32)  # 64 byte
    assert validate_wpa_key("é" * 31 + "a") == "é" * 31 + "a"  # 63 byte
    assert validate_wpa_key("a" * 63) == "a" * 63
    with pytest.raises(CommandValidationError):
        validate_wpa_key("é" * 4)  # 8 byte tetapi hanya 4 karakter
    with pytest.raises(CommandValidationError):
        validate_wpa_key("a" * 64)


# ================================================================ D269-11

class _FakeCli:
    def __init__(self):
        self.sent = []

    async def send_command_timing(self, command, **_kw):
        self.sent.append(command)
        return ""

    async def send_command(self, command, **_kw):
        self.sent.append(command)
        return ""


@pytest.mark.asyncio
async def test_d269_11_send_config_menolak_tanda_tanya():
    cli = _FakeCli()
    result = await _driver()._send_config(cli, ["name Foo?"])
    assert not result.success
    assert "question mark" in result.message
    assert cli.sent == []


@pytest.mark.asyncio
async def test_d269_11_send_config_perintah_sah_jalan():
    cli = _FakeCli()
    result = await _driver()._send_config(cli, ["name Foo"])
    assert result.success
    assert cli.sent != []


# ================================================================ D269-1
# Penolakan kandidat PPPoE: tidak diketahui = transient, konflik
# terbukti = None bersih.


def _pppoe_tree269(username):
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Username": {"_value": username}}}}}}}}}


class _PppoeClient269(GenieAcsClient):
    def __init__(self, *, refresh_mode, tree_username="user@isp"):
        self.refresh_mode = refresh_mode
        self.tree_username = tree_username
        self._raw_memo = {}

    async def _request(self, _method, path, **_kw):
        if "Username" in path:
            return [{"_id": "CPE-F660"}]
        return []

    async def refresh(self, _device_id, _object_name="", **_kw):
        if self.refresh_mode == "error":
            raise AcsError("NBI timeout", transient=True)
        return self.refresh_mode == "queued"

    async def get_device(self, _device_id, **_kw):
        if self.tree_username is None:
            return {"InternetGatewayDevice": {}}
        return _pppoe_tree269(self.tree_username)


@pytest.mark.asyncio
async def test_d269_1_pppoe_terantre_transient_bukan_permanen():
    from app.services.genieacs_service import AcsError as _AcsError
    client = _PppoeClient269(refresh_mode="queued")
    with pytest.raises(_AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC00000001", None, pppoe_username="user@isp",
            allow_stale_refresh=True)
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_d269_1_pppoe_konflik_terbukti_none_bersih():
    client = _PppoeClient269(
        refresh_mode="executed", tree_username="pelanggan-lain@isp")
    found = await client.find_device_id(
        "ZTEGC00000001", None, pppoe_username="user@isp",
        allow_stale_refresh=True)
    assert found is None


@pytest.mark.asyncio
async def test_d269_1_pppoe_pohon_tanpa_username_transient():
    from app.services.genieacs_service import AcsError as _AcsError
    client = _PppoeClient269(refresh_mode="executed", tree_username=None)
    with pytest.raises(_AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC00000001", None, pppoe_username="user@isp",
            allow_stale_refresh=True)
    assert excinfo.value.transient is True


# ================================================================ D269-2


def test_d269_2_password_derive_berpenjaga():
    from app.services.tr069_service import _as_pppoe_password
    assert _as_pppoe_password("rahasia123") == "rahasia123"
    assert _as_pppoe_password(123456) is None
    assert _as_pppoe_password({"x": 1}) is None
    assert _as_pppoe_password("ada\nnewline") is None
    assert _as_pppoe_password("x" * 129) is None
    assert _as_pppoe_password("") is None
    assert _as_pppoe_password(None) is None


# ================================================================ D269-10


class _DeleteObjectClient(GenieAcsClient):
    def __init__(self, *, tree):
        self._tree = tree
        self._raw_memo = {}

    async def _task(self, _device_id, _body, **_kw):
        exc = AcsError("fault 9005")
        exc.fault_code = "9005"
        raise exc

    async def refresh(self, _device_id, _object_name="", **_kw):
        return False

    async def get_device(self, _device_id, **_kw):
        return self._tree


def _pm_tree(with_instance: bool):
    pm = {"1": {"ExternalPort": {"_value": 8080}}} if with_instance else {}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "PortMapping": pm}}}}}}}}


_PM_PATH = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANPPPConnection.1.PortMapping.1")


@pytest.mark.asyncio
async def test_d269_3_9005_instance_hilang_terverifikasi():
    client = _DeleteObjectClient(tree=_pm_tree(False))
    assert await client.delete_object("dev-1", _PM_PATH) is False


@pytest.mark.asyncio
async def test_d269_3_9005_instance_masih_ada_gagal_jujur():
    from app.services.genieacs_service import AcsError as _AcsError
    client = _DeleteObjectClient(tree=_pm_tree(True))
    with pytest.raises(_AcsError) as excinfo:
        await client.delete_object("dev-1", _PM_PATH)
    assert excinfo.value.transient is False


# ================================================================ D269-4


@pytest.mark.asyncio
async def test_d269_4_rx_di_luar_rentang_membersihkan_sentinel(monkeypatch):
    from app.drivers.types import OpticalSample
    from app.services import sync_service

    onu = SimpleNamespace(
        id=7, status="online", serial_number="TEST00000007",
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-22.0,
        temperature_c=45.0, voltage_v=3.3, bias_current_ma=12.0,
        last_sync_at=None, registered_at=None)

    async def _positions(_db, _olt_id):
        return {(1, 1, 1): onu}

    async def _noop_lock(*_a, **_k):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", _positions)
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", _noop_lock)

    class _Db:
        async def execute(self, _stmt):
            class _R:
                def scalars(self):
                    return self

                def all(self):
                    return []

                def __iter__(self):
                    # Probe optik gabungan putaran 270 E.
                    return iter(())

            return _R()

        def add(self, _obj):
            pass

    olt = SimpleNamespace(id=31, settings=None)
    samples = [OpticalSample(
        slot=1, port=1, onu_id=1, serial_number="TEST00000007",
        rx_power_dbm=5.0, olt_rx_power_dbm=12345.67)]
    await sync_service.sync_onu_optical(_Db(), olt, None, samples=samples)
    assert onu.rx_power_dbm is None
    assert onu.olt_rx_power_dbm is None


# ================================================================ D269-11


@pytest.mark.asyncio
async def test_d269_5_create_gagal_kata_lain_tetap_diverifikasi(monkeypatch):
    import asyncio as _asyncio

    from app.services import speed_profile_service

    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands", True)
    monkeypatch.setattr(
        speed_profile_service, "log_activity",
        lambda *a, **k: _asyncio.sleep(0))
    profile = SimpleNamespace(
        id=7, name="10Mbps", direction="download", speed_kbps=10000,
        olt_id=1, is_active=True, device_profile_id=None)
    job = SimpleNamespace(id=99, olt_id=1, created_by=1,
                          payload={"speed_profile_id": 7})

    class _Db:
        async def get(self, _model, _pk, **_kw):
            return profile

        async def execute(self, _stmt):
            return SimpleNamespace(first=lambda: profile)

        async def commit(self):
            pass

    class _Driver:
        async def create_traffic_profile(self, _n, _d, _k):
            return SimpleNamespace(
                success=False, raw_command="add",
                raw_output="%Error: duplicate profile name")

        async def list_traffic_profiles(self):
            return [SimpleNamespace(
                name="10Mbps_DN", direction="download", kbps=10000)]

        async def save_config(self):
            return SimpleNamespace(
                success=True, raw_command="write", raw_output="ok",
                message=None, transient=False)

    out = await speed_profile_service.push_to_olt(_Db(), job, _Driver())
    assert profile.device_profile_id == "10Mbps_DN"
    assert out["verified_existing"] is True


# ================================================================ D269-8


def test_d269_8_cast_dan_strict_int_ascii_ketat():
    from app.core.payload_int import strict_int
    from app.services.genieacs_service import _cast
    assert strict_int("١٢٣") is None
    assert strict_int("123") == 123
    assert strict_int("1_0") is None
    with pytest.raises(ValueError):
        _cast("1_0", "int")
    with pytest.raises(ValueError):
        _cast("١٢", "int")
    assert _cast("42", "int") == 42
    assert _cast(7.0, "int") == 7


# ================================================================ D269-9


@pytest.mark.asyncio
async def test_d269_9_uncfg_frasa_di_luar_baris_galat_bukan_kosong(
        monkeypatch):
    drv = _driver()

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(drv, "_open_cli", lambda: _Ctx())

    async def fake_read(_cli, _cmd, **_kw):
        return ("show gpon onu uncfg\n"
                "catatan: no related information untuk scan lain\n"
                "%Error 20200: system busy\n")

    monkeypatch.setattr(drv, "_read", fake_read)
    with pytest.raises(DriverError):
        await drv.list_unconfigured()


@pytest.mark.asyncio
async def test_d269_9_uncfg_62310_tetap_kosong_sah(monkeypatch):
    drv = _driver()

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(drv, "_open_cli", lambda: _Ctx())

    async def fake_read(_cli, _cmd, **_kw):
        return "%Code 62310-GPONSRV : No related information to show\n"

    monkeypatch.setattr(drv, "_read", fake_read)
    assert await drv.list_unconfigured() == []


# ================================================================ D269-12


def test_d269_12_skalar_acs_numerik_menolak_bool_dan_mustahil():
    from app.schemas.tr069 import _acs_channel, _acs_scalar_no_bool, _acs_signal
    assert _acs_channel(True) is None
    assert _acs_channel(99999) is None
    assert _acs_channel(36) == 36
    assert _acs_channel("6") == 6
    assert _acs_signal(99999) is None
    assert _acs_signal(-55) == -55
    assert _acs_scalar_no_bool(True) is None
    assert _acs_scalar_no_bool("Auto") == "Auto"


# ================================================================ D269-13


@pytest.mark.asyncio
async def test_d269_13_pesan_nbi_tanpa_query_username(monkeypatch):
    import httpx

    from app.services.genieacs_service import AcsError as _AcsError

    def handler(_request):
        return httpx.Response(500, text="boom")

    client = GenieAcsClient.__new__(GenieAcsClient)
    client._base = "http://127.0.0.1:7559"
    client._transport = httpx.MockTransport(handler)
    path = "/devices/?query=%7B%22Username%22%3A%22cust123%22%7D"
    with pytest.raises(_AcsError) as excinfo:
        await client._request_status("GET", path)
    assert "cust123" not in str(excinfo.value)
    assert "/devices/" in str(excinfo.value)


# ================================================================ D269-14


def test_d269_14_prefix_dan_mask_bertentangan_ambigu():
    from app.drivers.onu_report import parse_ip_host_value
    conflict = parse_ip_host_value(
        "ip-address 10.0.0.5/24 mask 255.255.0.0 gateway 10.0.0.1")
    assert conflict["mode"] == "unknown"
    agree = parse_ip_host_value(
        "ip-address 10.0.0.5/24 mask 255.255.255.0 gateway 10.0.0.1")
    assert agree["mode"] == "static"
    assert agree["mask"] == "255.255.255.0"


# ================================================================ D269-15


def test_d269_15_wrap_pppoe_baris_kedua_dan_fragmen_satu_token():
    from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
    second_wrap = (
        "pon-onu-mng gpon-onu_1/2/3:4\n"
        "  pppoe 1 nat enable user satu password rahasia1\n"
        "  flow 1 pri 0 vlan 100\n"
        "  pppoe 2 nat enable user dua password rahasia2\n"
        "  lanjutanwrap\n"
    )
    assert parse_pppoe(second_wrap) == PPPOE_UNREADABLE
    fragment = (
        "pon-onu-mng gpon-onu_1/2/3:4\n"
        "  pppoe 1 nat enable user satu password rahasia1\n"
        "  flow\n"
    )
    assert parse_pppoe(fragment) == PPPOE_UNREADABLE
    clean = (
        "pon-onu-mng gpon-onu_1/2/3:4\n"
        "  pppoe 1 nat enable user satu password rahasia1\n"
        "  flow 1 pri 0 vlan 100\n"
        "!\n"
    )
    assert parse_pppoe(clean) == ("satu", "rahasia1")


# ================================================================ C269-3


def test_c269_3_redact_job_kunci_teks_result():
    from app.services import job_service
    now = datetime(2026, 12, 10, tzinfo=UTC)
    job = SimpleNamespace(
        id=9, job_type="test_connection", status="success", priority=100,
        payload={}, olt_id=1, onu_id=None, created_by=3, attempts=1,
        max_attempts=3, created_at=now, started_at=now, finished_at=now,
        duration_ms=5, error_message=None, error_code=None,
        result={
            "cli_message": "CLI failed: password rahasia123 ditolak",
            "snmp_message": "SNMP responded",
            "message": "community rahasia456 tidak cocok",
            "detail": "vlan 100 terpasang"})
    out = job_service.redact_job(job, None)
    assert "rahasia123" not in out.result["cli_message"]
    assert "rahasia456" not in out.result["message"]
    assert out.result["snmp_message"] == "SNMP responded"
    assert out.result["detail"] == "vlan 100 terpasang"

# ================================================================ C269-4
# Watcher kunci advisory + cek job tulis running jalur langsung.


class _LockConn:
    def __init__(self, verify_value):
        self._verify_value = verify_value

    async def scalar(self, stmt, params=None):
        if "pg_locks" in str(stmt):
            return self._verify_value
        return True

    async def exec_driver_sql(self, _sql):
        return None

    async def close(self):
        return None

    async def invalidate(self):
        return None


class _LockEngine:
    def __init__(self, verify_value):
        self._conn = _LockConn(verify_value)

    async def connect(self):
        return self._conn


@pytest.mark.asyncio
async def test_c269_4_kunci_hilang_menghentikan_pemegang(monkeypatch):
    import asyncio as _asyncio

    from app.core import db as db_module
    from app.core.exceptions import LockLostError

    monkeypatch.setattr(db_module, "engine", _LockEngine(None))
    monkeypatch.setattr(db_module, "LOCK_VERIFY_INTERVAL_S", 0.05)
    with pytest.raises(LockLostError):
        async with db_module.olt_cli_lock("dkey-269") as got:
            assert got is True
            await _asyncio.sleep(1.0)


@pytest.mark.asyncio
async def test_c269_4_kunci_utuh_tidak_mengganggu(monkeypatch):
    import asyncio as _asyncio

    from app.core import db as db_module

    monkeypatch.setattr(db_module, "engine", _LockEngine(1))
    monkeypatch.setattr(db_module, "LOCK_VERIFY_INTERVAL_S", 0.05)
    async with db_module.olt_cli_lock("dkey-269") as got:
        assert got is True
        await _asyncio.sleep(0.2)


@pytest.mark.asyncio
async def test_c269_4_active_onu_write_job_id():
    captured = {}

    class _Db:
        async def scalar(self, stmt):
            captured["sql"] = str(stmt.compile(
                compile_kwargs={"literal_binds": True}))
            return 4242

    found = await job_repo.active_onu_write_job_id(
        _Db(), 77, job_repo.DEVICE_WRITE_JOB_TYPES)
    assert found == 4242
    assert "running" in captured["sql"]
    assert "onu_id" in captured["sql"]


def test_c269_4_error_code_lock_lost_bukti_zombie():
    from app.core.exceptions import LockLostError

    assert worker_main._error_code_for(
        LockLostError("hilang"), "authorize_onu") == "JobTimeoutError"
    assert worker_main._zombie_unresolved(LockLostError("hilang")) is True


# ================================================================ C269-7
# Akuisisi kunci gagal / kunci hilang pra-handler = tunda.


class _RunJobDb:
    def __init__(self, job, olt, onu=None):
        self._job = job
        self._olt = olt
        self._onu = onu

    async def get(self, model, _id, populate_existing=False, **_kw):
        name = getattr(model, "__name__", "")
        if name == "Job":
            return self._job
        if name == "Olt":
            return self._olt
        if name == "Onu":
            return self._onu
        return None

    async def scalar(self, *_a, **_kw):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if "onus.olt_id" in str(stmt):
            # Recheck pasangan (onu_id, olt_id) worker satu kolom
            # (putaran 589): jawab baris olt_id ONU fixture.
            row = (self._onu.olt_id,) if self._onu is not None else None
            return SimpleNamespace(first=lambda: row, rowcount=1)
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _run_job_fixture(job_type="authorize_onu"):
    job = SimpleNamespace(
        id=269, job_type=job_type, status="running",
        attempts=1, max_attempts=3, olt_id=31,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None, result=None,
        created_by=None, onu_id=77, created_at=None,
        first_claimed_at=None, handler_started_at=None, payload={},
    )
    olt = SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host="192.0.2.1", cli_port=22, snmp_port=161)
    onu = SimpleNamespace(id=77, olt_id=31, deleted_at=None)
    return job, _RunJobDb(job, olt, onu)


@pytest.mark.asyncio
async def test_c269_7_akuisisi_kunci_onu_timeout_ditunda(monkeypatch):
    from contextlib import asynccontextmanager

    job, db = _run_job_fixture()

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def timeout_lock(_onu_id):
        raise TimeoutError("pool habis")
        yield  # pragma: no cover

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker_main, "onu_write_lock", timeout_lock)
    worker_main._cli_sessions.clear()

    await worker_main.run_job(job.id, job.olt_id)
    # Kode lama: TimeoutError akuisisi jatuh ke _fail, attempts
    # terhitung dan error_code tercatat padahal perintah belum
    # terkirim.
    assert job.status == "pending"
    assert job.attempts == 0
    assert job.error_code is None


@pytest.mark.asyncio
async def test_c269_7_kunci_hilang_pra_handler_ditunda(monkeypatch):
    from contextlib import asynccontextmanager

    from app.core.exceptions import LockLostError

    job, db = _run_job_fixture(job_type="sample_onu_traffic")

    @asynccontextmanager
    async def fake_session():
        yield db

    async def lock_lost(*_a, **_kw):
        raise LockLostError("kunci hilang")

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(
        worker_main, "_defer_periodic_behind_write", lock_lost)
    worker_main._cli_sessions.clear()

    await worker_main.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0
    assert job.error_code is None


# ================================================================ C269-5
# Fencing sisa commit tengah handler.


@pytest.mark.asyncio
async def test_c269_5_recover_zombie_dilewati(monkeypatch):
    onu = SimpleNamespace(
        id=77, serial_number="BARU", config_state="success",
        last_sync_at=datetime.now(UTC))
    commits = {"n": 0}

    class _Db:
        async def rollback(self):
            return None

        async def get(self, _model, _id, populate_existing=False):
            return onu

        async def commit(self):
            commits["n"] += 1

    async def not_owned(_db, _job_id, _token):
        return False

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", not_owned)
    job = SimpleNamespace(id=269, started_at=datetime.now(UTC))
    out = await onu_service._recover_onu_after_failure(
        _Db(), 77, {"serial_number": "LAMA", "config_state": "failed",
                    "last_sync_at": None}, job=job)
    assert out is None
    assert onu.serial_number == "BARU"
    assert onu.config_state == "success"
    assert commits["n"] == 0


@pytest.mark.asyncio
async def test_c269_5_recover_pemilik_berjalan(monkeypatch):
    onu = SimpleNamespace(id=77, config_state="success")
    commits = {"n": 0}

    class _Db:
        async def rollback(self):
            return None

        async def get(self, _model, _id, populate_existing=False):
            return onu

        async def commit(self):
            commits["n"] += 1

    async def owned(_db, _job_id, _token):
        return True

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", owned)
    job = SimpleNamespace(id=269, started_at=datetime.now(UTC))
    out = await onu_service._recover_onu_after_failure(
        _Db(), 77, {"config_state": "failed"}, job=job)
    assert out is onu
    assert onu.config_state == "failed"
    assert commits["n"] == 1


@pytest.mark.asyncio
async def test_c269_5_require_claim_owned(monkeypatch):
    rollbacks = {"n": 0}

    class _Db:
        async def rollback(self):
            rollbacks["n"] += 1

    async def not_owned(_db, _job_id, _token):
        return False

    monkeypatch.setattr(onu_service.job_repo, "claim_owned", not_owned)
    job = SimpleNamespace(id=269, started_at=datetime.now(UTC))
    with pytest.raises(DriverError):
        await onu_service._require_claim_owned(_Db(), job)
    assert rollbacks["n"] == 1


@pytest.mark.asyncio
async def test_c269_5_fenced_log_commit(monkeypatch):
    events = []

    class _Db:
        async def commit(self):
            events.append("commit")

        async def rollback(self):
            events.append("rollback")

    async def relog():
        events.append("relog")

    async def not_owned(_db, _job_id, _token):
        return False

    monkeypatch.setattr(job_repo, "claim_owned", not_owned)
    await job_repo.fenced_log_commit(
        _Db(), 269, datetime.now(UTC), relog)
    assert events == ["rollback", "relog", "commit"]

    events.clear()

    async def owned(_db, _job_id, _token):
        return True

    monkeypatch.setattr(job_repo, "claim_owned", owned)
    await job_repo.fenced_log_commit(
        _Db(), 269, datetime.now(UTC), relog)
    assert events == ["commit"]


# ================================================================ C269-6
# Kunci per device ACS cleanup vs binding.


@pytest.mark.asyncio
async def test_c269_6_lock_acs_device():
    from app.core.db import lock_acs_device

    class _FakeDb:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="sqlite"))

        async def scalar(self, *_a, **_kw):
            raise AssertionError("tidak boleh dipanggil")

    assert await lock_acs_device(_FakeDb(), "dev-1") is True

    class _PgDb:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, *_a, **_kw):
            return False

    assert await lock_acs_device(
        _PgDb(), "dev-1", attempts=2, interval_s=0) is False


@pytest.mark.asyncio
async def test_c269_6_cleanup_kunci_tidak_didapat_tidak_menghapus(monkeypatch):
    from app.services import tr069_service

    deleted = {"n": 0}

    class _Client:
        async def get_device(self, _device_id):
            return {"_id": "dev-1"}

        async def delete_device(self, _device_id):
            deleted["n"] += 1

    class _Db:
        async def get(self, _model, _id, **_kw):
            return SimpleNamespace(id=5, deleted_at=None)

        async def scalar(self, _stmt):
            # Baris cleanup load_only (putaran 594).
            return SimpleNamespace(
                id=5, olt_id=9, deleted_at=None,
                genieacs_device_id="dev-1")

        async def execute(self, *_a, **_kw):
            return SimpleNamespace(scalar=lambda: None)

    async def fake_client(_db):
        return _Client()

    async def no_lock(_db, _device_id, **_kw):
        return False

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "lock_acs_device", no_lock,
                        raising=False)
    job = SimpleNamespace(
        id=269, job_type="tr069_delete_device", onu_id=None,
        created_by=None,
        payload={"cleanup_device_id": "dev-1", "cleanup_onu_id": 5})
    with pytest.raises(DriverError):
        await tr069_service.run_acs_action(_Db(), job)
    assert deleted["n"] == 0


@pytest.mark.asyncio
async def test_c269_6_resolve_binding_device_hilang_ditolak(monkeypatch):
    from app.core.exceptions import CommandRejectedError
    from app.services import tr069_service

    class _Client:
        async def get_device(self, _device_id):
            return None

    async def fake_client(_db):
        return _Client()

    async def fake_mgmt_ip(_db, _onu):
        return "192.0.2.5"

    async def fake_verified(_client, _onu, _ip, **_kw):
        return "dev-1", {"_id": "dev-1"}

    async def got_lock(_db, _device_id, **_kw):
        return True

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069_service, "lock_acs_device", got_lock,
                        raising=False)
    onu = SimpleNamespace(
        id=77, serial_number="ZTEG123", genieacs_device_id=None)

    class _Db:
        async def scalar(self, stmt):
            # Penjaga kepemilikan putaran 316: tidak ada
            # pemegang lain, ambiguitas global tepat satu.
            return 1 if "count" in str(stmt).lower() else None

    with pytest.raises(CommandRejectedError):
        await tr069_service._resolve_device_raw(_Db(), onu)
    assert onu.genieacs_device_id is None


# ================================================================ C269-8
# Pesan recheck eksplisit + reset penanda saat penundaan.


@pytest.mark.asyncio
async def test_c269_8_pesan_recheck_eksplisit(monkeypatch):
    token = datetime.now(UTC)
    job = SimpleNamespace(
        id=7, status="running", started_at=token,
        payload={"_recheck_timeouts": 2},
        job_type="sync_onu_status", attempts=1, max_attempts=3)
    captured = {}

    async def fake_mark_failed(_db, _job, msg, _code, **_kw):
        captured["msg"] = msg
        return True

    async def fake_outcome(_db, _job, _exc):
        return "Internal error while running the job"

    monkeypatch.setattr(worker_main, "SessionLocal",
                        lambda: _FakeSession(_FakeDb(job)))
    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    monkeypatch.setattr(worker_main, "_apply_failure_outcome", fake_outcome)
    await worker_main._recheck_timeout_requeue(7, token, "sync_onu_status")
    assert captured["msg"].startswith("Recheck phase exceeded")


@pytest.mark.asyncio
async def test_c269_8_defer_mereset_penanda_recheck(monkeypatch):
    job = SimpleNamespace(payload={"_recheck_timeouts": 2})
    seen = {}

    async def fake_requeue(_db, _job, _delay, _reason, **_kw):
        seen["payload"] = dict(_job.payload)
        return True

    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    await worker_main._defer_requeue(
        SimpleNamespace(), job, 7, datetime.now(UTC),
        worker_main.busy_retry_delay(), "tunda")
    assert "_recheck_timeouts" not in seen["payload"]


# ================================================================ C269-9
# Redaksi permanen kunci teks result di housekeeping.


def test_c269_9_redact_terminal_kunci_teks():
    from app.services.housekeeping_service import _redact_terminal_job_text

    job = SimpleNamespace(
        error_message=None,
        result={"message": "pppoe password rahasia123 ditolak",
                "detail": "community rahasia456 tidak cocok",
                "cli_message": "vlan 100 terpasang"})
    assert _redact_terminal_job_text(job) is True
    assert "rahasia123" not in job.result["message"]
    assert "rahasia456" not in job.result["detail"]
    assert job.result["cli_message"] == "vlan 100 terpasang"


# ================================================================ C269-10
# Pool kontrol worker.


def test_c269_10_control_session(monkeypatch):
    from app.core.db import ControlSessionLocal, control_engine

    session = worker_main._control_session()
    assert session.bind is control_engine

    sentinel = object()
    monkeypatch.setattr(worker_main, "SessionLocal", lambda: sentinel)
    assert worker_main._control_session() is sentinel
    assert ControlSessionLocal is not None


# ================================================================ C269-11
# Kunci transaksi enqueue berbatas waktu.


@pytest.mark.asyncio
async def test_c269_11_xact_lock_timeout_jadi_conflict():
    import asyncpg.exceptions
    from sqlalchemy.exc import DBAPIError

    from app.core.exceptions import ConflictError
    from app.services import job_service

    statements = []

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            sql = str(stmt)
            statements.append(sql)
            if "pg_advisory_xact_lock" in sql:
                raise DBAPIError(
                    sql, {},
                    asyncpg.exceptions.LockNotAvailableError("sibuk"))
            return None

    with pytest.raises(ConflictError):
        await job_service._bounded_xact_lock(_Db(), "kunci-269")
    assert any("lock_timeout" in s for s in statements)


@pytest.mark.asyncio
async def test_c269_11_xact_lock_sukses_mereset_timeout():
    from app.services import job_service

    statements = []

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            statements.append(str(stmt))
            return None

    await job_service._bounded_xact_lock(_Db(), "kunci-269")
    assert statements[0].startswith("SET LOCAL lock_timeout")
    assert statements[-1] == "SET LOCAL lock_timeout = '0'"
