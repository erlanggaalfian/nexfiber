"""Putaran 71 (rotasi backend C job/worker + D integrasi device).

Temuan dan perbaikan yang dipaku tes ini:

- C: cap run_started_at rantai onboarding yang naive/not string
  is not lagi meledakkan pemajuan rantai tiap tick (TypeError
  aware-naive); cap naive dibaca UTC dan timeout 2 jam tetap
  dinilai, cap tak terbaca is not menggagalkan rantai.
- C: sampler traffic berkala ikut ditunda di belakang job tulis
  operator seperti sinkron berkala lain, tanpa mengubah semantik
  retry-nya (not anggota PERIODIC_SYNC_JOBS).
- C: enqueue pusat memaksakan satu percobaan for tr069_reboot
  dan tr069_factory_reset, sama seperti reboot_onu: retry
  reboot/reset ACS bisa mengeksekusi dua kali.
- D: pesan kegagalan membuka sesi CLI created generik berkategori;
  str(exc) mentah netmiko/paramiko (memuat host/username) tidak
  lagi mengalir ke error_message job dan olt.last_error.
- D: pesan galat tak terduga on test_connection driver dan
  pra-simpan only menyebut nama tipe, not str(exc) mentah;
  pesan DriverError domain tetap diteruskan.
- D: label duplikat bertentangan on _kv_map laporan ONU menjadi
  unreadable (fase state basi is not menandai ONU online).
- D: klaim IP host ganda bertentangan on laporan ip-host
  membuat host itu unreadable (not blok pertama menang);
  blok 0.0.0.0 + blok IP nyata juga konflik.
- D: prefix CIDR digit raksasa dan token kbps digit raksasa
  is not meledakkan int() on parser profil/ip-host.
- D: profil (nama, arah) duplikat dengan kbps bertentangan
  menjadi kbps unreadable, not salah satu menang.
- D: tabrakan posisi ter-decode SNMP (dua pon_ifindex mentah
  ter-decode ke posisi sama) on metadata/optik/provisioning:
  klaim sepakat digabung, klaim bertentangan membuat posisi
  or klaim itu unreadable.
- D: slot kartu, baris status port, stanza uplink, dan serial
  unconfigured duplikat bertentangan menjadi unreadable.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import (
    DriverError,
    SessionRefusedError,
    wrap_connect_error,
)
from app.drivers.onu_report import (
    _host_ip_claims,
    _kv_map,
    _onu_online,
    _parse_host_ip,
    parse_ip_host_value,
    wan_block,
)
from app.drivers.types import TrafficProfile
from app.drivers.zte_c320 import (
    OID_BOARD_NAME,
    OID_OLT_RX_POWER,
    OID_ONU_DESCRIPTION,
    OID_ONU_DISTANCE,
    OID_ONU_GEMPORT_DOWN_PROFILE_REF,
    OID_ONU_NAME,
    OID_ONU_RX_POWER,
    OID_ONU_SERIAL,
    OID_ONU_SERVICE_PORT_VLAN,
    OID_ONU_TCONT_PROFILE_REF,
    OID_ONU_TYPE,
    OID_SYS_UPTIME,
    OID_TCONT_PROFILE_MAX_KBPS,
    OID_TCONT_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_PIR_KBPS,
    ZteC320Driver,
    _dedupe_profiles,
    _parse_cards,
    _parse_gpon_tcont_profiles,
    _parse_gpon_traffic_profiles,
    _parse_port_status,
    _parse_unconfigured,
    encode_pon_ifindex,
    parse_uplink_config,
)
from app.models.user import User
from app.schemas.olt import OltTestRequest
from app.services import job_service, olt_onboarding, olt_service
from app.worker import main as worker

MARKER = "penanda-rahasia-71"


# --- C: cap waktu rantai onboarding -----------------------------------------

def _chain_record(run_started_at):
    return {"state": "running", "stages": [],
            "run_started_at": run_started_at}


async def _advance(monkeypatch, record):
    async def fake_load(db, olt_id):
        return record

    async def fake_cancel(db, olt_id, reason):
        record["state"] = "failed"
        record["cancel_reason"] = reason

    monkeypatch.setattr(olt_onboarding, "_load", fake_load)
    monkeypatch.setattr(olt_onboarding, "_save", AsyncMock())
    monkeypatch.setattr(olt_onboarding, "_advance_one",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(olt_onboarding, "cancel_chain", fake_cancel)

    class _Db:
        async def get(self, model, ident):
            return SimpleNamespace(deleted_at=None, is_active=True)

    return await olt_onboarding.advance_chain(_Db(), 31)


async def test_rantai_cap_naive_tua_tetap_timeout(monkeypatch):
    naive_old = (datetime.now(UTC) - timedelta(hours=3)).replace(
        tzinfo=None).isoformat()
    out = await _advance(monkeypatch, _chain_record(naive_old))
    assert out["state"] == "failed"
    assert "exceeded 2 hours" in out["cancel_reason"]


async def test_rantai_cap_naive_baru_tidak_timeout(monkeypatch):
    naive_new = datetime.now(UTC).replace(tzinfo=None).isoformat()
    out = await _advance(monkeypatch, _chain_record(naive_new))
    assert out["state"] == "running"


async def test_rantai_cap_bukan_string_tidak_meledak(monkeypatch):
    out = await _advance(monkeypatch, _chain_record(12345))
    assert out["state"] == "running"


async def test_rantai_cap_rusak_tidak_meledak(monkeypatch):
    out = await _advance(monkeypatch, _chain_record("bukan-tanggal"))
    assert out["state"] == "running"


# --- C: sampler traffic ditunda di belakang job tulis -------------------------

class _FakeDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key, getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _sampler_job():
    return SimpleNamespace(
        id=711, job_type="sample_onu_traffic", status="running", attempts=1,
        max_attempts=3, olt_id=31, started_at=datetime.now(UTC),
        finished_at=None, duration_ms=None, error_message=None,
        error_code=None, locked_at=None, locked_by=None, run_after=None,
        result=None, created_by=None, onu_id=None, created_at=None,
    )


def _wire_sampler(monkeypatch, job, handler, write_id):
    db = _FakeDb(job, SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host=None, cli_port=None, snmp_port=None))

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_snmp_lock(_dkey, wait=False):
        yield True

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "snmp_device_lock", fake_snmp_lock)
    monkeypatch.setattr(worker.job_repo, "active_write_job_id",
                        AsyncMock(return_value=write_id))
    monkeypatch.setattr(worker, "_defer_expired",
                        AsyncMock(return_value=False))
    return db


async def test_sampler_ditunda_di_belakang_job_tulis(monkeypatch):
    job = _sampler_job()
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire_sampler(monkeypatch, job, handler, write_id=999)
    await worker.run_job(job.id, job.olt_id)
    assert called == []
    assert job.status == "pending"
    assert job.attempts == 0  # antre ulang, bukan gagal


async def test_sampler_jalan_tanpa_job_tulis(monkeypatch):
    job = _sampler_job()
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire_sampler(monkeypatch, job, handler, write_id=None)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"


def test_sampler_bukan_sinkron_berkala_terminal():
    # Penundaan di belakang job tulis tidak mengubah semantik
    # retry sampler: ia tetap bukan PERIODIC_SYNC_JOBS (yang
    # terminal per tick), jadi kegagalan sesaatnya tetap retry.
    assert "sample_onu_traffic" not in worker.PERIODIC_SYNC_JOBS


# --- C: satu percobaan reboot/reset ACS di titik enqueue pusat --------------

class _EnqueueDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    def __init__(self):
        self.added = []

    def add(self, job):
        self.added.append(job)

    async def flush(self):
        return None

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def get(self, model, ident):
        return SimpleNamespace(id=ident, olt_id=31)

    async def execute(self, *_a, **_kw):
        return SimpleNamespace(rowcount=0)


async def _enqueue(monkeypatch, job_type, max_attempts=3):
    monkeypatch.setattr(
        job_service.olt_repo, "lock_olt",
        AsyncMock(return_value=SimpleNamespace(
            deleted_at=None, is_active=True)))
    monkeypatch.setattr(job_service.job_repo, "active_id_for_olt",
                        AsyncMock(return_value=None))
    db = _EnqueueDb()
    job = await job_service.enqueue(
        db, job_type, olt_id=31, onu_id=7, max_attempts=max_attempts)
    return job


async def test_enqueue_tr069_reboot_satu_percobaan(monkeypatch):
    job = await _enqueue(monkeypatch, "tr069_reboot", max_attempts=3)
    assert job.max_attempts == 1


async def test_enqueue_tr069_factory_reset_satu_percobaan(monkeypatch):
    job = await _enqueue(monkeypatch, "tr069_factory_reset", max_attempts=3)
    assert job.max_attempts == 1


async def test_enqueue_job_biasa_tetap_bisa_retry(monkeypatch):
    job = await _enqueue(monkeypatch, "sync_onu_status", max_attempts=3)
    assert job.max_attempts == 3


# --- D: pesan connect CLI generik berkategori --------------------------------

class NetmikoAuthenticationException(Exception):
    pass


class NetmikoTimeoutException(Exception):
    pass


def test_wrap_connect_auth_tidak_memuat_detail_mentah():
    exc = NetmikoAuthenticationException(
        f"Authentication failed for admin@{MARKER}")
    out = wrap_connect_error(exc)
    assert isinstance(out, SessionRefusedError)
    assert MARKER not in out.message
    assert "CLI login rejected" in out.message


def test_wrap_connect_timeout_tidak_memuat_detail_mentah():
    exc = NetmikoTimeoutException(f"timed out reaching {MARKER}")
    out = wrap_connect_error(exc)
    assert isinstance(out, SessionRefusedError)
    assert MARKER not in out.message
    assert "timed out" in out.message


def test_wrap_connect_refused_tidak_memuat_detail_mentah():
    exc = ConnectionRefusedError(f"refused by {MARKER}")
    out = wrap_connect_error(exc)
    assert isinstance(out, SessionRefusedError)
    assert MARKER not in out.message
    assert "refused" in out.message


def test_wrap_connect_generik_tidak_memuat_detail_mentah():
    exc = OSError(f"connect ke {MARKER} gagal")
    out = wrap_connect_error(exc)
    assert isinstance(out, SessionRefusedError)
    assert MARKER not in out.message


def test_wrap_connect_bukan_kegagalan_sesi_diteruskan():
    exc = ValueError("bug pemrograman")
    assert wrap_connect_error(exc) is exc


# --- D: pesan galat test_connection tidak memuat str(exc) mentah ------------

class _FakeSnmp:
    def __init__(self, rows_by_oid):
        self.rows_by_oid = rows_by_oid

    async def bulkwalk(self, oid):
        value = self.rows_by_oid.get(oid, [])
        if isinstance(value, Exception):
            raise value
        return value


def _driver_with_snmp(rows_by_oid, cli_exc=None):
    driver = object.__new__(ZteC320Driver)
    driver._snmp = _FakeSnmp(rows_by_oid)

    @asynccontextmanager
    async def fake_cli():
        if cli_exc is not None:
            raise cli_exc
        yield object()

    driver._open_cli = fake_cli

    async def fake_read(cli, command, read_timeout=60):
        return "ZXA10 C320 version-running ok"

    driver._read = fake_read
    return driver


async def test_driver_test_connection_galat_cli_hanya_nama_tipe():
    driver = _driver_with_snmp(
        {OID_SYS_UPTIME: [(OID_SYS_UPTIME + ".0", 12345)],
         OID_BOARD_NAME: [(OID_BOARD_NAME + ".1", "SCXN")]},
        cli_exc=RuntimeError(f"gagal ke {MARKER}"))
    check = await driver.test_connection()
    assert check.cli_ok is False
    assert MARKER not in check.cli_message
    assert "RuntimeError" in check.cli_message


async def test_driver_test_connection_galat_snmp_hanya_nama_tipe():
    driver = _driver_with_snmp(
        {OID_SYS_UPTIME: RuntimeError(f"agen {MARKER}")})
    check = await driver.test_connection()
    assert check.snmp_ok is False
    assert MARKER not in check.snmp_message
    assert "RuntimeError" in check.snmp_message


async def test_driver_test_connection_pesan_domain_diteruskan():
    driver = _driver_with_snmp(
        {OID_SYS_UPTIME: [(OID_SYS_UPTIME + ".0", 12345)],
         OID_BOARD_NAME: DriverError("subtree is rejected agen")})
    check = await driver.test_connection()
    assert check.snmp_ok is False
    assert "subtree is rejected agen" in check.snmp_message


async def _pra_simpan(monkeypatch, rows_by_oid):
    # Cooldown kegagalan test_connection (putaran 133) adalah
    # keadaan proses: bersihkan supaya dua tes pra-simpan berurutan
    # ke endpoint yang sama tidak saling mengunci 429.
    olt_service._test_conn_failure_at.clear()
    olt_service._test_conn_locks.clear()
    monkeypatch.setattr(
        olt_service, "SnmpTransport",
        lambda *a, **kw: _FakeSnmp(rows_by_oid))
    monkeypatch.setattr(olt_service, "log_activity", AsyncMock())
    db = MagicMock()
    db.commit = AsyncMock()
    body = OltTestRequest(host="192.0.2.1", snmp_community="uji")
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    return await olt_service.test_connection(db, body, user)


async def test_pra_simpan_galat_sysdescr_hanya_nama_tipe(monkeypatch):
    out = await _pra_simpan(monkeypatch, {
        olt_service.OID_SYS_DESCR: RuntimeError(f"agen {MARKER}"),
    })
    assert out.success is False
    assert MARKER not in out.message
    assert "RuntimeError" in out.message


async def test_pra_simpan_galat_board_hanya_nama_tipe(monkeypatch):
    out = await _pra_simpan(monkeypatch, {
        olt_service.OID_SYS_DESCR: [
            (olt_service.OID_SYS_DESCR + ".0", "ZTE")],
        OID_BOARD_NAME: RuntimeError(f"agen {MARKER}"),
    })
    assert out.success is False
    assert MARKER not in out.message
    assert "RuntimeError" in out.message


# --- D: label duplikat bertentangan pada laporan ONU --------------------------

def test_kv_map_label_bertentangan_tidak_terbaca():
    out = _kv_map(
        "Phase state: working\n"
        "Phase state: offline\n"
        "Serial number: ZTEG00000001\n")
    assert "phase state" not in out
    assert out["serial number"] == "ZTEG00000001"


def test_kv_map_label_identik_satu_nilai():
    out = _kv_map("Phase state: working\nPhase state: working\n")
    assert out["phase state"] == "working"


def test_onu_online_fase_bertentangan_tidak_terbaca():
    detail = "Phase state: working\nPhase state: offline\n"
    assert _onu_online(detail) is None


# --- D: klaim IP host ganda bertentangan --------------------------------------

_RUNNING_HOST1 = "vlan-filter iphost 1 priority 0 vlan 100\n"
_HOST1_A = "Host ID: 1\nCurrent IP address: 10.10.0.5\n"
_HOST1_B = "Host ID: 1\nCurrent IP address: 10.10.0.9\n"


def test_host_blok_ganda_bertentangan_tidak_terbaca():
    claims = _host_ip_claims(_HOST1_A + _HOST1_B)
    assert claims[1]["conflicted"] is True
    assert _parse_host_ip(
        _HOST1_A + _HOST1_B, _RUNNING_HOST1, {100},
        want_management=True) is None


def test_host_blok_ganda_identik_satu_nilai():
    assert _parse_host_ip(
        _HOST1_A + _HOST1_A, _RUNNING_HOST1, {100},
        want_management=True) == "10.10.0.5"


def test_host_dua_baris_ip_bertentangan_tidak_terbaca():
    report = ("Host ID: 1\n"
              "Current IP address: 10.10.0.5\n"
              "Current IP address: 10.10.0.9\n")
    assert _parse_host_ip(
        report, _RUNNING_HOST1, {100}, want_management=True) is None


def test_host_ip_tidak_sah_vs_sah_tetap_konflik():
    report = ("Host ID: 1\nCurrent IP address: 999.999.999.999\n"
              + _HOST1_A)
    assert _parse_host_ip(
        report, _RUNNING_HOST1, {100}, want_management=True) is None


def test_host_kosong_lalu_berisi_adalah_konflik():
    report = ("Host ID: 1\nCurrent IP address: 0.0.0.0\n" + _HOST1_A)
    assert _host_ip_claims(report)[1]["conflicted"] is True


def test_wan_block_host_berkonflik_tidak_klaim_connected():
    running = "pppoe 1 nat enable user usera password passa\n"
    out = wan_block(_HOST1_A + _HOST1_B, running)
    assert "10.10.0.5" not in out
    assert "10.10.0.9" not in out
    # Putaran 291 D16: host berkonflik adalah tidak terbaca,
    # bukan disconnected karangan.
    assert "Status:           unreadable" in out


def test_wan_block_host_sehat_tetap_connected():
    running = "pppoe 1 nat enable user usera password passa\n"
    out = wan_block(_HOST1_A, running)
    assert "10.10.0.5" in out
    assert "connected" in out
    assert "disconnected" not in out


# --- D: token digit raksasa tidak meledakkan parser ----------------------------

def test_parse_ip_host_prefix_raksasa_tidak_meledak():
    # Putaran 179 D7: prefix di luar 1..32 adalah baris rusak
    # (tidak terbaca), bukan static bermask kosong; yang dijaga
    # tes ini tetap: token raksasa tidak meledakkan parser.
    out = parse_ip_host_value(f"ip-address 10.10.0.5/{'9' * 5000}")
    assert out == {"mode": "unknown"}


def test_parse_ip_host_prefix_sah_tetap_mask():
    out = parse_ip_host_value("ip-address 10.10.0.5/24")
    assert out["mask"] == "255.255.255.0"


def test_gpon_tcont_token_raksasa_tidak_meledak():
    giant = "9" * 5000
    out = (f"Profile name :UP-UJI\n"
           f" 5 {giant} {giant} {giant} x y\n"
           "Profile name :UP-SEHAT\n"
           " 5 64 64 20000 x y\n")
    profiles = _parse_gpon_tcont_profiles(out)
    assert [(p.name, p.kbps) for p in profiles] == [
        ("UP-UJI", None), ("UP-SEHAT", 20000)]


def test_gpon_traffic_token_raksasa_tidak_meledak():
    out = (f"Profile name :DN-UJI\n"
           f" 1 {'9' * 5000} x y\n")
    profiles = _parse_gpon_traffic_profiles(out)
    assert len(profiles) == 1
    assert profiles[0].kbps is None


# --- D: profil duplikat bertentangan -------------------------------------------

def test_dedupe_profiles_kbps_bertentangan_tidak_terbaca():
    out = _dedupe_profiles([
        TrafficProfile("UP-10M", "upload", 10240),
        TrafficProfile("UP-10M", "upload", 20480),
    ])
    assert out == [TrafficProfile("UP-10M", "upload", None)]


def test_dedupe_profiles_identik_satu():
    out = _dedupe_profiles([
        TrafficProfile("UP-10M", "upload", 10240),
        TrafficProfile("UP-10M", "upload", 10240),
        TrafficProfile("UP-10M", "download", 10240),
    ])
    assert out == [
        TrafficProfile("UP-10M", "upload", 10240),
        TrafficProfile("UP-10M", "download", 10240),
    ]


# --- D: tabrakan posisi ter-decode SNMP ----------------------------------------

IFX = encode_pon_ifindex(2, 9)
IFX_TABRAK = IFX + 1  # bit rendah berbeda, ter-decode ke posisi sama
OPT = 285279745       # PON 1/6/1 skema optical
OPT_TABRAK = OPT + (1 << 24)  # bit rack berbeda, ter-decode ke posisi sama


def _driver_snmp(rows_by_oid):
    driver = object.__new__(ZteC320Driver)
    driver._snmp = _FakeSnmp(rows_by_oid)
    return driver


async def test_metadata_posisi_tabrakan_bertentangan_dibuang():
    driver = _driver_snmp({
        OID_ONU_NAME: [
            (f"{OID_ONU_NAME}.{IFX}.40", "Nama A"),
            (f"{OID_ONU_NAME}.{IFX_TABRAK}.40", "Nama B"),
            (f"{OID_ONU_NAME}.{IFX}.41", "Nama C"),
        ],
        OID_ONU_DESCRIPTION: [
            (f"{OID_ONU_DESCRIPTION}.{IFX_TABRAK}.41", "zone_Uji_odb_X"),
        ],
        OID_ONU_TYPE: [
            (f"{OID_ONU_TYPE}.{IFX}.42", "ALL-ONT"),
            (f"{OID_ONU_TYPE}.{IFX_TABRAK}.42", "ALL-ONT"),
        ],
        OID_ONU_SERIAL: [],
    })
    samples = await driver.fetch_onu_metadata()
    by_id = {s.onu_id: s for s in samples}
    assert 40 not in by_id
    # Klaim sepakat dari dua index mentah digabung per field.
    assert by_id[41].name == "Nama C"
    assert by_id[41].description == "zone_Uji_odb_X"
    assert by_id[42].onu_type == "ALL-ONT"


async def test_optical_olt_rx_bertentangan_tidak_terbaca():
    driver = _driver_snmp({
        OID_ONU_RX_POWER: [
            (f"{OID_ONU_RX_POWER}.{OPT}.1.1", 5470),
            (f"{OID_ONU_RX_POWER}.{OPT_TABRAK}.1.1", 5470),
            (f"{OID_ONU_RX_POWER}.{OPT}.2.1", 5470),
            (f"{OID_ONU_RX_POWER}.{OPT_TABRAK}.2.1", 6000),
            (f"{OID_ONU_RX_POWER}.{OPT}.3.1", 5470),
        ],
        OID_OLT_RX_POWER: [
            (f"{OID_OLT_RX_POWER}.{OPT}.1", -23768),
            (f"{OID_OLT_RX_POWER}.{OPT_TABRAK}.1", -25000),
            (f"{OID_OLT_RX_POWER}.{OPT}.3", -23768),
        ],
        OID_ONU_SERIAL: [],
    })
    samples = await driver.fetch_optical(slot=6, port=1)
    by_id = {s.onu_id: s for s in samples}
    # Rx ONU sepakat, Rx OLT bertentangan: sampel ada, Rx OLT None.
    assert by_id[1].rx_power_dbm == pytest.approx(-19.06)
    assert by_id[1].olt_rx_power_dbm is None
    # Rx ONU bertentangan: posisi ambigu, dibuang.
    assert 2 not in by_id
    assert by_id[3].olt_rx_power_dbm == pytest.approx(-23.77)


async def test_provisioning_tabrakan_posisi_tidak_terbaca():
    driver = _driver_snmp({
        OID_TCONT_PROFILE_NAME: [
            (f"{OID_TCONT_PROFILE_NAME}.1", "UP-A"),
            (f"{OID_TCONT_PROFILE_NAME}.2", "UP-B"),
            # Nama sama dua id katalog, kbps berbeda: tidak terbaca.
            (f"{OID_TCONT_PROFILE_NAME}.3", "UP-A"),
        ],
        OID_TCONT_PROFILE_MAX_KBPS: [
            (f"{OID_TCONT_PROFILE_MAX_KBPS}.1", 10240),
            (f"{OID_TCONT_PROFILE_MAX_KBPS}.2", 20480),
            (f"{OID_TCONT_PROFILE_MAX_KBPS}.3", 40960),
        ],
        OID_TRAFFIC_PROFILE_NAME: [],
        OID_TRAFFIC_PROFILE_PIR_KBPS: [],
        OID_ONU_TCONT_PROFILE_REF: [
            # ONU 5: tcont 1 diklaim dua index mentah berbeda profil.
            (f"{OID_ONU_TCONT_PROFILE_REF}.{IFX}.5.1", 1),
            (f"{OID_ONU_TCONT_PROFILE_REF}.{IFX_TABRAK}.5.1", 2),
            # ONU 9: klaim sepakat.
            (f"{OID_ONU_TCONT_PROFILE_REF}.{IFX}.9.1", 1),
            (f"{OID_ONU_TCONT_PROFILE_REF}.{IFX_TABRAK}.9.1", 1),
        ],
        OID_ONU_GEMPORT_DOWN_PROFILE_REF: [],
        OID_ONU_SERVICE_PORT_VLAN: [
            # ONU 6: daftar VLAN bertentangan antar index mentah.
            (f"{OID_ONU_SERVICE_PORT_VLAN}.{IFX}.6.1.100", 100),
            (f"{OID_ONU_SERVICE_PORT_VLAN}.{IFX_TABRAK}.6.1.200", 200),
            (f"{OID_ONU_SERVICE_PORT_VLAN}.{IFX}.9.1.100", 100),
        ],
        OID_ONU_DISTANCE: [
            # ONU 7: jarak bertentangan. ONU 8: jarak sepakat.
            (f"{OID_ONU_DISTANCE}.{OPT}.7", 1200),
            (f"{OID_ONU_DISTANCE}.{OPT_TABRAK}.7", 1500),
            (f"{OID_ONU_DISTANCE}.{OPT}.8", 1200),
            (f"{OID_ONU_DISTANCE}.{OPT_TABRAK}.8", 1200),
        ],
    })
    out = await driver.fetch_provisioning()
    by_id = {o.onu_id: o for o in out.onus}
    assert by_id[5].upload_profile is None
    assert by_id[5].upload_unresolved is True
    assert 6 not in by_id
    assert by_id[7].distance_m is None
    assert by_id[8].distance_m == 1200
    assert by_id[9].upload_profile == "UP-A"
    assert by_id[9].vlan_ids == [100]
    up_a = [p for p in out.profiles if p.name == "UP-A"]
    assert up_a == [TrafficProfile("UP-A", "upload", None)]


# --- D: duplikat bertentangan parser CLI lain ----------------------------------

def test_cards_slot_bertentangan_dibuang():
    out = (
        "1 1 3 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
        "1 1 3 GTGH GTGH 8 V1.0 V2.0 INSERVICE\n"
        "1 1 4 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
    )
    assert [c.slot for c in _parse_cards(out)] == [4]


def test_cards_slot_identik_satu():
    row = "1 1 3 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
    assert [c.slot for c in _parse_cards(row + row)] == [3]


def test_port_status_port_bertentangan_dibuang():
    out = (
        "gei_1/3/1 optical 1 enable auto full disable activate up\n"
        "gei_1/3/1 optical 100 enable auto full disable activate up\n"
        "gei_1/3/2 optical 1 enable auto full disable activate down\n"
    )
    rows = _parse_port_status(out)
    assert [(r.name, r.pvid) for r in rows] == [("gei_1/3/2", 1)]


def test_port_status_port_identik_satu():
    row = "gei_1/3/1 optical 1 enable auto full disable activate up\n"
    rows = _parse_port_status(row + row)
    assert [(r.name, r.pvid) for r in rows] == [("gei_1/3/1", 1)]


def test_uplink_mode_bertentangan_tidak_terbaca():
    cfg = (
        "interface gei_1/3/1\n"
        " switchport mode trunk\n"
        " switchport mode access\n"
        " switchport default vlan 100\n"
        " exit\n"
    )
    entry = parse_uplink_config(cfg)["gei_1/3/1"]
    assert entry["mode"] is None
    assert entry["pvid"] == 100


def test_uplink_pvid_bertentangan_tidak_terbaca():
    cfg = (
        "interface gei_1/3/1\n"
        " switchport mode access\n"
        " switchport default vlan 100\n"
        " switchport default vlan 200\n"
        " exit\n"
    )
    entry = parse_uplink_config(cfg)["gei_1/3/1"]
    assert entry["pvid"] is None
    assert entry["mode"] == "access"


def test_uplink_stanza_ganda_bertentangan_dibuang():
    cfg = (
        "interface gei_1/3/1\n"
        " switchport mode trunk\n"
        " exit\n"
        "interface gei_1/3/1\n"
        " switchport mode access\n"
        " exit\n"
        "interface gei_1/3/2\n"
        " switchport mode trunk\n"
        " exit\n"
    )
    out = parse_uplink_config(cfg)
    # Port berkonflik tidak lagi dibuang diam-diam (putaran
    # 236 D3): entri vlan_unknown tinggal di hasil supaya
    # inversi VLAN menjawab None alih-alih mengklaim port
    # itu tidak membawa VLAN apa pun. Mode tetap tidak
    # terbaca (None), bukan salah satu klaim.
    assert out["gei_1/3/1"]["vlan_unknown"] is True
    assert out["gei_1/3/1"]["mode"] is None
    assert out["gei_1/3/2"]["mode"] == "trunk"


def test_uplink_stanza_ganda_identik_satu():
    stanza = (
        "interface gei_1/3/1\n"
        " switchport mode trunk\n"
        " switchport vlan 100 tag\n"
        " exit\n"
    )
    out = parse_uplink_config(stanza + stanza)
    assert out["gei_1/3/1"]["mode"] == "trunk"
    assert out["gei_1/3/1"]["tagged_vlans"] == "100"


def test_unconfigured_serial_bertentangan_dibuang():
    out = (
        "gpon-onu_1/2/1:1 ZTEGCC929729 ALL-ONT\n"
        "gpon-onu_1/2/3:5 ZTEGCC929729 ALL-ONT\n"
        "gpon-onu_1/2/2:2 ZTEGAABBCCDD ALL-ONT\n"
    )
    onus = _parse_unconfigured(out)
    assert [o.serial_number for o in onus] == ["ZTEGAABBCCDD"]


def test_unconfigured_serial_identik_satu():
    row = "gpon-onu_1/2/1:1 ZTEGCC929729 ALL-ONT\n"
    onus = _parse_unconfigured(row + row)
    assert [(o.slot, o.port, o.serial_number) for o in onus] == [
        (2, 1, "ZTEGCC929729")]
