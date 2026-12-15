"""Tes putaran 289 (rotasi C job/worker + D integrasi perangkat).

C289-1: galat DB transien pra-handler diantre ulang tanpa penalti
berakuntansi berurutan, bukan menutup terminal job sekali-
percobaan yang perintahnya belum terkirim.
C289-2: commit snapshot FH ACL ter-fencing token klaim.
C289-3: predikat indeks parsial sibuk-tulis memuat WorkerDied.
C289-4: sync_unconfigured terdaftar multi-sesi.
C289-5: seed SSE meng-yield terminal bertransaksi pencatatan
panjang yang commit-nya bisa menyeberangi ambil-daftar klien.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import (
    DBAPIError,
    IntegrityError,
    OperationalError,
)
from sqlalchemy.exc import TimeoutError as SATimeoutError

from app.core.exceptions import DriverError, JobTimeoutError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import job_repo, onu_repo
from app.services import job_service, tr069_service
from app.worker import main as worker_main

TOKEN = datetime(2026, 12, 11, 0, 30, tzinfo=UTC)


def _op_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception("server closed"))


class _DeadlockOrig(Exception):
    pgcode = "40P01"


# ---------------------------------------------------------------- C289-1

def test_c289_1_klasifikasi_galat_db_transien():
    assert worker_main._is_transient_db_error(_op_error())
    assert worker_main._is_transient_db_error(
        SATimeoutError("pool checkout timed out"))
    deadlock = DBAPIError("UPDATE jobs", {}, _DeadlockOrig())
    assert worker_main._is_transient_db_error(deadlock)
    invalidated = DBAPIError("SELECT 1", {}, Exception("gone"))
    invalidated.connection_invalidated = True
    assert worker_main._is_transient_db_error(invalidated)
    # Deterministik dan bukan galat DB: tidak transien.
    assert not worker_main._is_transient_db_error(
        IntegrityError("INSERT", {}, Exception("duplicate key")))
    assert not worker_main._is_transient_db_error(
        DBAPIError("SELECT", {}, Exception("syntax")))
    assert not worker_main._is_transient_db_error(
        JobTimeoutError("hard limit"))
    assert not worker_main._is_transient_db_error(
        DriverError("device refused"))


def _job289(**over):
    base = dict(
        id=7, status="running", started_at=TOKEN,
        handler_started_at=None, payload={},
        job_type="reboot_onu", attempts=1, max_attempts=1,
        olt_id=31, onu_id=5)
    base.update(over)
    return SimpleNamespace(**base)


class _FakeDb289:
    def __init__(self, job):
        self._job = job
        self.rollbacks = 0
        self.commits = 0

    async def get(self, _model, _id, populate_existing=False):
        return self._job

    async def rollback(self):
        self.rollbacks += 1

    async def commit(self):
        self.commits += 1


def _patch_fail_paths(monkeypatch):
    calls = {"requeue": 0, "mark_failed": 0}

    async def fake_requeue(_db, _job, _delay, _reason, **_kw):
        calls["requeue"] += 1
        return True

    async def fake_mark_failed(_db, _job, _msg, _code, **_kw):
        calls["mark_failed"] += 1
        return True

    async def fake_outcome(_db, _job, _exc):
        return "pesan"

    monkeypatch.setattr(job_repo, "requeue_unpenalized", fake_requeue)
    monkeypatch.setattr(job_repo, "mark_failed", fake_mark_failed)
    monkeypatch.setattr(
        worker_main, "_apply_failure_outcome", fake_outcome)
    return calls


@pytest.mark.asyncio
async def test_c289_1_reboot_galat_db_pra_handler_requeue(monkeypatch):
    calls = _patch_fail_paths(monkeypatch)
    job = _job289()
    await worker_main._fail(
        _FakeDb289(job), 7, _op_error(), TOKEN, handler_started=False)
    assert calls == {"requeue": 1, "mark_failed": 0}
    assert job.payload["_recheck_timeouts"] == 1
    assert job.attempts == 1  # tidak terhitung gagal


@pytest.mark.asyncio
async def test_c289_1_handler_sudah_mulai_tetap_terhitung(monkeypatch):
    calls = _patch_fail_paths(monkeypatch)
    job = _job289(handler_started_at=TOKEN)
    await worker_main._fail(
        _FakeDb289(job), 7, _op_error(), TOKEN, handler_started=True)
    assert calls == {"requeue": 0, "mark_failed": 1}


@pytest.mark.asyncio
async def test_c289_1_batas_berurutan_jatuh_terhitung(monkeypatch):
    calls = _patch_fail_paths(monkeypatch)
    job = _job289(payload={"_recheck_timeouts": 2})
    await worker_main._fail(
        _FakeDb289(job), 7, _op_error(), TOKEN, handler_started=False)
    assert calls == {"requeue": 0, "mark_failed": 1}
    assert "_recheck_timeouts" not in job.payload


@pytest.mark.asyncio
async def test_c289_1_galat_deterministik_tidak_requeue(monkeypatch):
    calls = _patch_fail_paths(monkeypatch)
    job = _job289()
    await worker_main._fail(
        _FakeDb289(job), 7,
        IntegrityError("INSERT", {}, Exception("duplicate key")),
        TOKEN, handler_started=False)
    assert calls == {"requeue": 0, "mark_failed": 1}


@pytest.mark.asyncio
async def test_c289_1_fallback_juga_requeue(monkeypatch):
    calls = _patch_fail_paths(monkeypatch)
    job = _job289()

    class _Session:
        async def __aenter__(self):
            return _FakeDb289(job)

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(
        worker_main, "_control_session", lambda: _Session())
    await worker_main._fail_fallback(
        7, _op_error(), TOKEN, handler_started=False)
    assert calls == {"requeue": 1, "mark_failed": 0}


# ---------------------------------------------------------------- C289-2

@pytest.mark.asyncio
async def test_c289_2_snapshot_fh_token_basi_ditolak(monkeypatch):
    async def not_owned(_db, _job_id, _token):
        return False

    monkeypatch.setattr(job_repo, "claim_owned", not_owned)
    db = _FakeDb289(None)
    job = SimpleNamespace(
        id=9, started_at=TOKEN,
        payload={"fh_acl_snapshot": [[1, {"old": True}]],
                 "_session_refused_at": "penanda"})
    with pytest.raises(DriverError, match="superseded"):
        await tr069_service._store_fh_acl_snapshot(
            db, job, [(2, {"new": True})])
    assert db.rollbacks == 1
    assert db.commits == 0
    assert job.payload["fh_acl_snapshot"] == [[1, {"old": True}]]
    assert job.payload["_session_refused_at"] == "penanda"


@pytest.mark.asyncio
async def test_c289_2_snapshot_fh_pemilik_tersimpan(monkeypatch):
    async def owned(_db, _job_id, _token):
        return True

    monkeypatch.setattr(job_repo, "claim_owned", owned)
    db = _FakeDb289(None)
    job = SimpleNamespace(
        id=9, started_at=TOKEN,
        payload={"_session_refused_at": "penanda"})
    await tr069_service._store_fh_acl_snapshot(
        db, job, [(2, {"new": True})])
    assert db.commits == 1
    assert job.payload["fh_acl_snapshot"] == [[2, {"new": True}]]
    # Penanda lain di payload tidak tertimpa snapshot.
    assert job.payload["_session_refused_at"] == "penanda"


# ---------------------------------------------------------------- C289-3

def test_c289_3_predikat_indeks_memuat_semua_bukti_zombie():
    from app.models.job import Job

    index = next(
        ix for ix in Job.__table__.indexes
        if ix.name == "ix_jobs_write_busy_olt")
    predicate = str(index.dialect_options["postgresql"]["where"])
    for code in job_repo.ZOMBIE_EVIDENCE_ERROR_CODES:
        assert code in predicate
    assert "status = 'running'" in predicate


def test_c289_3_migrasi_061_satu_head_dan_predikat():
    from pathlib import Path

    path = (Path(__file__).parent.parent / "alembic" / "versions"
            / "e2130a000061_round289_write_busy_index.py")
    text = path.read_text()
    assert 'revision: str = "e2130a000061"' in text
    assert 'down_revision: Union[str, None] = "e2130a000060"' in text
    for code in job_repo.ZOMBIE_EVIDENCE_ERROR_CODES:
        assert code in text
    # Satu head: hanya migrasi 062 (putaran 290) yang menunjuk
    # 061 sebagai down_revision, dan 060 tidak lagi menjadi
    # head karena 061 menunjuknya.
    versions = path.parent
    children = [
        p.name for p in versions.glob("*.py")
        if 'down_revision: Union[str, None] = "e2130a000061"'
        in p.read_text()]
    assert children == ["e2130a000062_splitter_nz_name_unique.py"]


# ---------------------------------------------------------------- C289-4

def test_c289_4_sync_unconfigured_multi_sesi():
    assert "sync_unconfigured" in job_repo.MULTI_SESSION_JOB_TYPES


# ---------------------------------------------------------------- C289-5

def _seed_job(**over):
    base = dict(
        status="success",
        finished_at=datetime(2026, 12, 11, 0, 0, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 0, 30, tzinfo=UTC))
    base.update(over)
    return SimpleNamespace(**base)


def test_c289_5_seed_terminal_transaksi_panjang_di_yield():
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    # finished_at lebih tua dari seed_before tetapi transaksi
    # pencatatannya berumur 5 menit: commit bisa menyeberangi
    # ambil-daftar klien.
    job = _seed_job(
        finished_at=datetime(2026, 12, 11, 0, 5, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 0, tzinfo=UTC))
    assert job_service._seed_yields_terminal(job, seed_before)


def test_c289_5_seed_riwayat_biasa_tidak_di_yield():
    # Kontrak berubah putaran 304 A1: kandidat terminal selalu
    # di-yield supaya sambung ulang sesudah putus >120 detik
    # tidak menelan kabar selesainya (klien tidak invalidasi
    # saat onopen). Nama tes dipertahankan sebagai penanda
    # riwayat; asersinya mengikuti kontrak baru.
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    job = _seed_job(
        finished_at=datetime(2026, 12, 11, 0, 5, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 4, 50, tzinfo=UTC))
    assert job_service._seed_yields_terminal(job, seed_before)


def test_c289_5_seed_terminal_segar_dan_nonterminal():
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    segar = _seed_job(
        finished_at=datetime(2026, 12, 11, 0, 11, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 10, 30, tzinfo=UTC))
    assert job_service._seed_yields_terminal(segar, seed_before)
    berjalan = _seed_job(status="running", finished_at=None)
    assert not job_service._seed_yields_terminal(berjalan, seed_before)
    tanpa_finished = _seed_job(finished_at=None)
    # Putaran 304 A1: terminal tanpa finished_at tetap di-yield.
    assert job_service._seed_yields_terminal(
        tanpa_finished, seed_before)


# ---------------------------------------------------------------- D289-1

def _v289(value):
    return {"_value": value}


def _device289(*, mgmt_status="Connected", mgmt_ip="10.111.200.60",
               mgmt2=None, ppp_status="Connected",
               ppp_ip="172.29.108.97", ip_conn=None,
               crurl_ip="10.111.200.60"):
    wcd = {}
    if mgmt_ip is not None or mgmt_status is not None:
        wcd["1"] = {"WANIPConnection": {"1": {
            "Name": _v289("1_TR069_R_VID_100"),
            "Enable": _v289(True),
            "ConnectionStatus": _v289(mgmt_status),
            "ConnectionType": _v289("IP_Routed"),
            "AddressingType": _v289("DHCP"),
            "ExternalIPAddress": _v289(mgmt_ip or "0.0.0.0"),
            "VLANID": _v289(100),
        }}}
    if mgmt2 is not None:
        wcd["3"] = {"WANIPConnection": {"1": {
            "Name": _v289("3_MGMT_R_VID_100"),
            "Enable": _v289(True),
            "ConnectionStatus": _v289(mgmt2[0]),
            "ConnectionType": _v289("IP_Routed"),
            "AddressingType": _v289("DHCP"),
            "ExternalIPAddress": _v289(mgmt2[1]),
            "VLANID": _v289(100),
        }}}
    if ip_conn is not None:
        wcd["2"] = {"WANIPConnection": {"1": {
            "Name": _v289("2_INTERNET_R_VID_15"),
            "Enable": _v289(True),
            "ConnectionStatus": _v289(ip_conn[0]),
            "ConnectionType": _v289("IP_Routed"),
            "AddressingType": _v289("DHCP"),
            "ExternalIPAddress": _v289(ip_conn[1]),
            "VLANID": _v289(15),
        }}}
    else:
        wcd["2"] = {"WANPPPConnection": {"1": {
            "Name": _v289("2_INTERNET_R_VID_15"),
            "Enable": _v289(True),
            "ConnectionStatus": _v289(ppp_status),
            "ConnectionType": _v289("IP_Routed"),
            "ExternalIPAddress": _v289(ppp_ip),
            "Username": _v289("1802250500012@mamura.net"),
            "VLANID": _v289(15),
        }}}
    return {
        "_id": "000AC2-HG6045F3-FHTTC1966825",
        "InternetGatewayDevice": {
            "DeviceInfo": {
                "Manufacturer": _v289("FiberHome"),
                "ModelName": _v289("HG6045F3"),
                "SerialNumber": _v289("FHTTC1966825"),
            },
            "ManagementServer": {
                "ConnectionRequestURL": _v289(f"http://{crurl_ip}:7547/"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": wcd}},
        },
    }


def test_d289_1_mgmt_terputus_ip_basi_tidak_diperaya():
    derived = tr069_service._derive_from_device(_device289(
        mgmt_status="Disconnected", mgmt_ip="10.198.198.55",
        crurl_ip="10.198.198.55"))
    # IP terakhir diketahui tetap tampil berpenanda basi
    # (perintah pemilik 2026-12-14).
    assert derived.get("_mgmt_ip_proven_absent") is True
    assert derived["ip_address"] == "10.198.198.55"
    assert derived["_mgmt_ip_stale"] is True


def test_d289_1_mgmt_terputus_kalah_dari_cadangan_crurl():
    derived = tr069_service._derive_from_device(_device289(
        mgmt_status="Connected", mgmt_ip=None,
        mgmt2=("Disconnected", "10.198.198.99")))
    assert derived["ip_address"] == "10.111.200.60"


def test_d289_1_ppp_terputus_ip_basi_dikosongkan():
    derived = tr069_service._derive_from_device(_device289(
        ppp_status="Disconnected", ppp_ip="100.64.7.7"))
    assert derived["wan_mode"] == "pppoe"
    assert derived["wan_ip_address"] == "100.64.7.7"
    assert derived["_wan_ip_stale"] is True


def test_d289_1_ip_terputus_ip_basi_dikosongkan():
    derived = tr069_service._derive_from_device(_device289(
        ip_conn=("Unconfigured", "100.64.9.9")))
    assert derived["wan_ip_address"] == "100.64.9.9"
    assert derived["_wan_ip_stale"] is True


def test_d289_1_terhubung_ip_tetap_terderive():
    derived = tr069_service._derive_from_device(_device289())
    assert derived["ip_address"] == "10.111.200.60"
    assert derived["wan_ip_address"] == "172.29.108.97"
    assert "_wan_ip_proven_absent" not in derived


# ---------------------------------------------------------------- D289-2

class _CliCtx289:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _driver289():
    from app.drivers.zte_c320 import ZteC320Driver

    return ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)


async def _authorize_entry_exists(monkeypatch, baseinfo_out):
    from app.drivers.types import AuthorizeRequest, DriverResult

    drv = _driver289()
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx289(object()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(
            success=False, raw_command=" ; ".join(commands),
            raw_output="%Code 62391-GPONSRV : The entry is existed. "
                       "This is a re-create operation.",
            message="OLT rejected command")

    async def fake_read(_cli, _command, **_kw):
        return baseinfo_out

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_read", fake_read)
    req = AuthorizeRequest(
        slot=2, port=3, onu_id=46, onu_type="ALL-ONT",
        serial_number="HWTC12345678", auth_type="sn", name="Pelanggan",
        upload_profile="50M", download_profile="50M", vlan_id=100)
    return await drv.authorize(req)


@pytest.mark.asyncio
async def test_d289_2_serial_berkonflik_transient(monkeypatch):
    result = await _authorize_entry_exists(monkeypatch, (
        "gpon-onu_1/2/3:46   ALL-ONT     sn      SN:HWTC12345678         ready\n"
        "gpon-onu_1/2/3:46   ALL-ONT     sn      SN:HWTC87654321         ready\n"))
    assert not result.success
    assert result.transient is True
    assert "could not be verified" in result.message


@pytest.mark.asyncio
async def test_d289_2_posisi_absen_transient(monkeypatch):
    result = await _authorize_entry_exists(monkeypatch, (
        "gpon-onu_1/2/3:47   ALL-ONT     sn      SN:HWTC87654321         ready\n"))
    assert not result.success
    assert result.transient is True
    assert "could not be verified" in result.message


@pytest.mark.asyncio
async def test_d289_2_serial_rusak_transient(monkeypatch):
    result = await _authorize_entry_exists(monkeypatch, (
        "gpon-onu_1/2/3:46   ALL-ONT     sn      SN:READY         ready\n"))
    assert not result.success
    assert result.transient is True
    assert "could not be verified" in result.message


@pytest.mark.asyncio
async def test_d289_2_serial_lain_sah_tetap_permanen(monkeypatch):
    result = await _authorize_entry_exists(monkeypatch, (
        "gpon-onu_1/2/3:46   ALL-ONT     sn      SN:HWTC87654321         ready\n"))
    assert not result.success
    assert result.transient is False
    assert "already used by another serial" in result.message


# ---------------------------------------------------------------- D289-3

@pytest.mark.asyncio
async def test_d289_3_refresh_terantre_gagal_sesaat_tanpa_add():
    from unittest.mock import AsyncMock, MagicMock

    from app.services import genieacs_service as acs

    client = MagicMock()
    client.refresh = AsyncMock(return_value=True)
    client.get_device = AsyncMock()
    client.add_object = AsyncMock()
    res = await acs.edit_fh_acl(client, "DEV", {
        "action": "add", "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "ALL", "interface": "WAN"})
    assert res["failed_transient"] == ["acl_rule"]
    client.refresh.assert_awaited_once_with("DEV", acs.FH_ACL_BASE)
    client.add_object.assert_not_awaited()
    client.get_device.assert_not_awaited()


@pytest.mark.asyncio
async def test_d289_3_refresh_memuat_rule2_snapshot_utuh():
    from unittest.mock import AsyncMock, MagicMock

    from app.services import genieacs_service as acs

    def _rule(ip):
        return {"Enable": {"_value": 1}, "StartIp": {"_value": ip},
                "EndIp": {"_value": ip}, "Protocol": {"_value": "TCP"},
                "Interface": {"_value": "WAN"},
                "Direction": {"_value": 1}, "WanPort": {"_value": 0}}

    client = MagicMock()
    client.refresh = AsyncMock(return_value=False)
    before = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {
        "1": _rule("10.0.0.1"), "2": _rule("10.0.0.2")}}}}
    after = {"InternetGatewayDevice": {"X_FH_ACL": {"Rule": {
        "1": {}, "2": {}, "3": {}}}}}
    client.get_device = AsyncMock(side_effect=[before, after])
    client.add_object = AsyncMock(return_value=False)
    client.set_params = AsyncMock(return_value=False)
    stored = {}

    async def store(snapshot):
        stored["snapshot"] = snapshot

    res = await acs.edit_fh_acl(client, "DEV", {
        "action": "add", "enable": True, "start_ip": "", "end_ip": "",
        "protocol": "ALL", "interface": "WAN"}, snapshot_store=store)
    assert res["failed"] == []
    assert {idx for idx, _f in stored["snapshot"]} == {"1", "2"}
    calls = [c.args[1] for c in client.set_params.await_args_list]
    restored = [c for c in calls
                if any(".Rule.2." in k for k in c)]
    assert restored, "Rule.2 hasil refresh harus dipasang ulang"


# ---------------------------------------------------------------- D289-4

def test_d289_4_sentinel_versi_kartu_ditolak():
    from app.drivers.zte_c320 import _parse_cards

    out = (
        "1 1 2 GTGH GTGH 16 N/A N/A INSERVICE\n"
        "1 1 3 GTGH GTGH 16 -- V2.1 INSERVICE\n"
        "1 1 4 GTGH GTGH 16 B 5.10.50 INSERVICE\n")
    cards = {c.slot: c for c in _parse_cards(out)}
    assert cards[2].hardware_version is None
    assert cards[2].software_version is None
    assert cards[3].hardware_version is None
    assert cards[3].software_version == "V2.1"
    assert cards[4].hardware_version == "B"
    assert cards[4].software_version == "5.10.50"


def test_d289_4_frasa_sentinel_berdigit_bukan_versi():
    from app.drivers.zte_c320 import _parse_software_version

    assert _parse_software_version(
        "Version: not available (error 404)\n") is None
    assert _parse_software_version(
        "No version information available\n") is None
    assert _parse_software_version("Version: V5.10.50.30\n") == "V5.10.50.30"


# ---------------------------------------------------------------- D289-5

def test_d289_5_redaksi_result_path_value_dan_tripel():
    result = {
        "items": [
            {"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1."
                     "PreSharedKey.1.KeyPassphrase",
             "value": "s3cret-wifi"},
            {"path": "InternetGatewayDevice.DeviceInfo.Manufacturer",
             "value": "FiberHome"},
        ],
        "parameterValues": [
            ["InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1."
             "WANPPPConnection.1.Password", "pppoe-s3cret", "xsd:string"],
            ["InternetGatewayDevice.DeviceInfo.ModelName", "HG6045F3",
             "xsd:string"],
        ],
        "password": "telanjang",
    }
    redacted = job_repo._redact_result_value(result, "tr069_set_params")
    assert redacted["items"][0]["value"] is None
    assert redacted["items"][1]["value"] == "FiberHome"
    assert redacted["parameterValues"][0][1] is None
    assert redacted["parameterValues"][0][2] == "xsd:string"
    assert redacted["parameterValues"][1][1] == "HG6045F3"
    assert redacted["password"] is None


# ---------------------------------------------------------------- D289-6

def test_d289_6_token_korup_membatalkan_daftar_vlan():
    from app.drivers.zte_c320 import _parse_vlan_summary

    assert _parse_vlan_summary("1,15,19,200-150,9999,3045\n") == []
    assert _parse_vlan_summary("1,15,9999\n") == []
    assert _parse_vlan_summary("1,15,19,3045\n") == [1, 15, 19, 3045]
    assert _parse_vlan_summary(
        "All created vlan num: 4\n1,15,19,3045\n") == [1, 15, 19, 3045]
    assert _parse_vlan_summary("10-12,100\n") == [10, 11, 12, 100]


# --- Pin tiga bug 2026-12-02 ---------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    compiled = captured["stmt"].compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled)
    assert timedelta(minutes=30) in compiled.params.values()
