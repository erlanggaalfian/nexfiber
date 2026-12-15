"""Putaran 179 (C job/worker, D integrasi device).

D1: Value numerik ringkasan TR-069 diteruskan mentah dari pohon ACS:
CPU 999% / -5% / bool tampil sebagai beban karangan, RAM negatif atau
bebas exceeds total tampil apa adanya, uptime bool menjadi 1 seconds,
counter negatif/bool tampil sebagai angka. Value device yang
mustahil must be unreadable (None), pola _pct OLT (0..100).

D2: fallback `or` menelan Value 0 yang sah: CPUUsage 0 (beban nol
sungguhan) jatuh ke X_HW_CpuUsed, X_HW_Speed 0 (port tanpa link)
jatuh ke MaxBitRate sehingga port mati tampil "1000 Mbps",
X_HW_VLAN 0 (tanpa tag) jatuh ke VLANID basi, CurrentMRUSize 0
jatuh ke MaxMRUSize. Fallback only for Value absen.
"""

from app.services.genieacs_service import device_summary, wan_entries


def _v(value):
    return {"_value": value}


def _device(info=None, lan_extra=None, wan_ppp=None, wan_ip=None):
    igd = {"DeviceInfo": info or {}}
    lan = {"LANHostConfigManagement": {}}
    if lan_extra:
        lan.update(lan_extra)
    igd["LANDevice"] = {"1": lan}
    if wan_ppp is not None or wan_ip is not None:
        wcd = {}
        if wan_ppp is not None:
            wcd["WANPPPConnection"] = {"1": wan_ppp}
        if wan_ip is not None:
            wcd["WANIPConnection"] = {"1": wan_ip}
        igd["WANDevice"] = {"1": {"WANConnectionDevice": {"1": wcd}}}
    return {"_id": "dev-1", "InternetGatewayDevice": igd}


def _general(**info):
    return device_summary(_device(info=info))["general"]


# --- D2: nilai 0 yang sah tidak boleh jatuh ke fallback ---

def test_cpu_nol_sah_tidak_jatuh_ke_fallback():
    g = _general(ProcessStatus={"CPUUsage": _v(0)},
                 X_HW_CpuUsed=_v(77))
    assert g["cpu_usage"] == 0


def test_cpu_absen_jatuh_ke_fallback():
    g = _general(X_HW_CpuUsed=_v(77))
    assert g["cpu_usage"] == 77


def test_speed_port_mati_tidak_menjadi_max_bit_rate():
    lan = {"LANEthernetInterfaceConfig": {"1": {
        "Status": _v("Down"), "X_HW_Speed": _v(0),
        "MaxBitRate": _v("1000")}}}
    s = device_summary(_device(lan_extra=lan))
    assert s["lan_ports"][0]["speed"] == 0


def test_speed_absen_jatuh_ke_max_bit_rate():
    # Kontrak putaran 297 (D297-3): X_HW_Speed absen berarti
    # speed ternegosiasi tidak diketahui; MaxBitRate adalah
    # kapasitas, bukan speed tautan, dan tampil di fieldnya
    # sendiri terbatasi _speed_or_none.
    lan = {"LANEthernetInterfaceConfig": {"1": {
        "Status": _v("Up"), "MaxBitRate": _v("100")}}}
    s = device_summary(_device(lan_extra=lan))
    assert s["lan_ports"][0]["speed"] is None
    assert s["lan_ports"][0]["max_bit_rate"] == 100


def test_vlan_nol_tidak_jatuh_ke_vlanid_basi():
    wan = wan_entries(_device(wan_ppp={
        "X_HW_VLAN": _v(0), "VLANID": _v(100)}))
    assert wan["ppp"][0]["vlan"] is None


def test_vlan_absen_jatuh_ke_vlanid():
    wan = wan_entries(_device(wan_ppp={"VLANID": _v(100)}))
    assert wan["ppp"][0]["vlan"] == 100


def test_vlan_di_luar_rentang_tidak_terbaca():
    wan = wan_entries(_device(wan_ip={"X_HW_VLAN": _v(99999)}))
    assert wan["ip"][0]["vlan"] is None
    wan = wan_entries(_device(wan_ip={"X_HW_VLAN": _v(True)}))
    assert wan["ip"][0]["vlan"] is None


def test_mru_nol_tidak_jatuh_ke_max():
    wan = wan_entries(_device(wan_ppp={
        "CurrentMRUSize": _v(0), "MaxMRUSize": _v(1500)}))
    assert wan["ppp"][0]["mru"] is None


def test_mru_absen_jatuh_ke_max():
    wan = wan_entries(_device(wan_ppp={"MaxMRUSize": _v(1500)}))
    assert wan["ppp"][0]["mru"] == 1500


# --- D1: numerik mustahil menjadi tidak terbaca ---

def test_cpu_di_luar_persen_tidak_terbaca():
    for bad in (999, -5, True, "abc", {"x": 1}):
        g = _general(ProcessStatus={"CPUUsage": _v(bad)})
        assert g["cpu_usage"] is None, bad


def test_cpu_sah_terbaca():
    assert _general(ProcessStatus={"CPUUsage": _v(42)})["cpu_usage"] == 42
    assert _general(ProcessStatus={"CPUUsage": _v("42")})["cpu_usage"] == 42


def test_ram_negatif_dan_bool_tidak_terbaca():
    g = _general(MemoryStatus={"Total": _v(-1024), "Free": _v(True)})
    assert g["ram_total_kb"] is None
    assert g["ram_free_kb"] is None


def test_ram_bebas_melebihi_total_tidak_terbaca():
    g = _general(MemoryStatus={"Total": _v(131072), "Free": _v(262144)})
    assert g["ram_total_kb"] == 131072
    assert g["ram_free_kb"] is None


def test_ram_sah_terbaca():
    g = _general(MemoryStatus={"Total": _v(131072), "Free": _v(65536)})
    assert g["ram_total_kb"] == 131072
    assert g["ram_free_kb"] == 65536


def test_uptime_mustahil_tidak_terbaca():
    for bad in (-10, True, 10 ** 12, "abc"):
        assert _general(UpTime=_v(bad))["uptime"] is None, bad
    assert _general(UpTime=_v(3600))["uptime"] == 3600
    assert _general(UpTime=_v(0))["uptime"] == 0


def test_uptime_ppp_mustahil_tidak_terbaca():
    wan = wan_entries(_device(wan_ppp={"Uptime": _v(-5)}))
    assert wan["ppp"][0]["uptime"] is None
    wan = wan_entries(_device(wan_ppp={"Uptime": _v(120)}))
    assert wan["ppp"][0]["uptime"] == 120


def test_counter_lan_mustahil_tidak_terbaca():
    lan = {"LANEthernetInterfaceConfig": {"1": {"Stats": {
        "BytesSent": _v(-100), "BytesReceived": _v(True),
        "PacketsSent": _v(5000), "ErrorsSent": _v("12")}}}}
    c = device_summary(_device(lan_extra=lan))["lan_ports"][0]["counters"]
    assert c["bytes_sent"] is None
    assert c["bytes_received"] is None
    assert c["packets_sent"] == 5000
    assert c["errors_sent"] == 12


def test_counter_wlan_mustahil_tidak_terbaca():
    lan = {"WLANConfiguration": {"1": {
        "TotalBytesSent": _v(-1), "TotalPacketsSent": _v(77)}}}
    s = device_summary(_device(lan_extra=lan))
    c = s["wlan"][0]["counters"]
    assert c["bytes_sent"] is None
    assert c["packets_sent"] == 77


# --- Area C: job/worker ----------------------------------------------------
#
# C179-1: thread transport zombie sesudah JobTimeoutError bisa
# tumpang tindih sesi config job tulis BERIKUTNYA pada device
# yang sama: lantai retry hanya menunda job yang sama, sedangkan
# _write_busy_condition hanya memblokir job running.
#
# C179-2: galat DB pada penundaan penolakan sesi lolos dari blok
# penilaian run_job tanpa pencatatan: job tertinggal running
# sampai stale-release, penundaan tanpa penalti berubah jadi
# percobaan gagal (sekali-percobaan diterminalkan WorkerDied).
#
# C179-3: klaim yang commit-nya ambigu diterminalkan WorkerDied
# walau handler tidak pernah jalan: tidak ada penanda persisten
# handler-mulai, jadi stale-release tidak bisa membedakan klaim
# yatim pra-handler dari worker mati di tengah handler.
#
# C179-4: SQL kunci advisory tidak berbatas: unlock yang stall
# sesudah handler selesai menahan slot worker permanen.
#
# C179-5: tick save config sebesar interval yang ditolak gerbang
# sesudah restart membuat jarak antar-save sukses dua kali
# interval.
#
# C179-6: kegagalan SessionRefusedError job satu-sesi dihitung
# bukti sesi CLI aktif padahal sesi tidak pernah terbuka.

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core import db as db_module
from app.core.exceptions import SessionRefusedError
from app.models.job import Job
from app.repositories import job_repo
from app.worker import main as worker
from app.worker import schedules


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# C179-1 ---------------------------------------------------------------------

def test_write_busy_memuat_jendela_zombie_timeout():
    stmt = select(Job.id).where(job_repo._write_busy_condition(
        datetime(2026, 12, 8, 15, 0, tzinfo=UTC)))
    sql = _compiled(stmt)
    assert "JobTimeoutError" in sql
    assert "updated_at" in sql
    assert "'pending'" in sql and "'failed'" in sql
    # Satu definisi jendela zombie = lantai retry worker.
    assert worker.JOB_TIMEOUT_RETRY_FLOOR == job_repo.TIMEOUT_THREAD_WINDOW
    # 300 detik sejak putaran 257 C1 (write 240 + thread 30
    # + disconnect 10 + margin); derivasi di job_repo.
    assert job_repo.TIMEOUT_THREAD_WINDOW == timedelta(seconds=300)


# C179-3 ---------------------------------------------------------------------

class _StaleDb:
    """Sesi palsu yang merekam statement release_stale_locks."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=0, all=lambda: [])

    async def commit(self):
        return None


@pytest.mark.asyncio
async def test_stale_release_merequeue_klaim_yatim_pra_handler():
    db = _StaleDb()
    await job_repo.release_stale_locks(db, timedelta(minutes=5))
    sqls = [_compiled(s) for s in db.statements]
    orphan = [s for s in sqls if "handler_started_at IS NULL" in s]
    assert orphan, "tidak ada cabang klaim yatim pra-handler"
    # Attempts klaim yatim dikembalikan (handler tidak pernah jalan).
    assert "attempts" in orphan[0] and "- 1" in orphan[0]
    # Cabang habis percobaan hanya untuk handler yang sudah jalan.
    exhausted = [s for s in sqls if "WorkerDied" in s
                 and "attempts are exhausted" in s]
    assert exhausted and "handler_started_at IS NOT NULL" in exhausted[0]


@pytest.mark.asyncio
async def test_mark_handler_started_terfencing_token_klaim():
    job = SimpleNamespace(id=179, status="running",
                          started_at=datetime.now(UTC),
                          handler_started_at=None)

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            if job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(job, column.key, getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    assert await job_repo.mark_handler_started(
        _Db(), job.id, job.started_at) is True
    assert job.handler_started_at is not None
    job.status = "pending"
    assert await job_repo.mark_handler_started(
        _Db(), job.id, job.started_at) is False


# C179-2 ---------------------------------------------------------------------

class _FakeDb179:
    """Pola wiring run_job putaran 155."""

    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def get(self, model, _ident, **_kw):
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
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


@pytest.mark.asyncio
async def test_galat_db_penundaan_sesi_dicoba_sesi_segar(monkeypatch):
    job = SimpleNamespace(
        id=179, job_type="read_onu_running_config", status="running",
        attempts=1, max_attempts=3, olt_id=31,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None, result=None,
        created_by=None, onu_id=None, created_at=None,
        first_claimed_at=None, handler_started_at=None,
    )
    db = _FakeDb179(job, SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host="192.0.2.1", cli_port=22, snmp_port=161))

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_lock(_olt_id):
        yield True

    async def handler(_db, _job, _olt, _driver):
        raise SessionRefusedError("Sesi CLI is rejected device")

    async def other_active(*_a, **_kw):
        return True

    real_requeue = job_repo.requeue_unpenalized
    calls = {"n": 0}

    async def flaky_requeue(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("koneksi DB putus sesaat")
        return await real_requeue(*a, **kw)

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_lock)
    monkeypatch.setattr(worker, "_other_cli_activity", other_active)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", flaky_requeue)
    worker._cli_sessions.clear()

    # Kode lama: RuntimeError lolos dari run_job, job tertinggal
    # running sampai stale-release menghitungnya percobaan gagal.
    await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0
    assert calls["n"] == 2


# C179-4 ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_unlock_advisory_yang_stall_berbatas(monkeypatch):
    invalidated = []

    class _Conn:
        async def scalar(self, *_a, **_kw):
            return True

        async def exec_driver_sql(self, _sql):
            await asyncio.Event().wait()  # unlock stall selamanya

        async def invalidate(self):
            invalidated.append(True)

    class _Engine:
        @asynccontextmanager
        async def connect(self):
            yield _Conn()

    monkeypatch.setattr(db_module, "engine", _Engine())
    monkeypatch.setattr(db_module, "ADVISORY_SQL_TIMEOUT_S", 0.05)

    async def use_lock():
        async with db_module.olt_cli_lock("dkey-179") as got:
            assert got is True

    await asyncio.wait_for(use_lock(), timeout=2)
    assert invalidated == [True]


# C179-5 ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tick_save_config_rapat_gerbang_interval_tetap():
    scheduler = schedules.start_scheduler({})
    try:
        save_jobs = [j for j in scheduler.get_jobs()
                     if j.args and j.args[0] == "save_olt_config"]
        assert len(save_jobs) == 1
        assert save_jobs[0].trigger.interval == timedelta(minutes=5)
    finally:
        scheduler.shutdown(wait=False)
    # Gerbang per-OLT tidak berubah: sukses 57 menit lalu belum
    # jatuh tempo pada interval 60, jatuh tempo pada menit ke-60.
    now = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    assert schedules.save_config_due(now - timedelta(minutes=57),
                                     now, 60) is False
    assert schedules.save_config_due(now - timedelta(minutes=60),
                                     now, 60) is True


# C179-6 ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bukti_sesi_menolak_session_refused_satu_sesi():
    captured = {}

    class _Db:
        async def scalar(self, stmt, *_a, **_kw):
            captured["sql"] = _compiled(stmt)
            return None

    since = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
    await job_repo.exists_cli_job_finished_since(_Db(), 31, 999, since)
    sql = captured["sql"]
    assert "SessionRefusedError" in sql
    for job_type in job_repo.MULTI_SESSION_JOB_TYPES:
        assert job_type in sql


# --- Area D lanjutan: temuan penjelajah D179-1..D179-17 -------------------
#
# D179-1 serial baseinfo non-hex/16 karakter diterima sebagai
# identitas. D179-2 rack posisi dibuang semua parser. D179-3
# kontrak trio statis service vs builder bertentangan dan
# builder hanya validasi per-field. D179-4 token IP terpotong
# terbaca penuh. D179-5 toleransi security-mgmt menyeluruh.
# D179-6 parser angka awalan tanpa batas token. D179-7
# parse_ip_host_value hanya validasi IP. D179-8 entri VLAN
# rusak dilewati diam-diam. D179-9 redaksi melewatkan bentuk
# rahasia umum + fragmen wrap. D179-10 walk SNMP berhenti
# diam-diam pada OID menurun. D179-11 skalar SNMP temperature/uptime
# longgar. D179-12 hitungan VLAN deklarasi diabaikan. D179-13
# detail/laporan tanpa verifikasi posisi stanza. D179-14 sisa
# nilai mentah GenieACS. D179-15 MAC/field host laporan tanpa
# kelas unicast. D179-16 versi dipotong diam-diam. D179-17
# Vendor ID dari serial rusak + durasi jam 99 bersama hari.

from app.drivers import onu_report, zte_c320, zte_onu_actions as za
from app.drivers.errors import CommandValidationError, redact_secrets
from app.services import genieacs_service


# D179-1 ---------------------------------------------------------------------

def test_serial_baseinfo_harus_vendor_plus_8_hex():
    bad = zte_c320._parse_onu_baseinfo(
        "gpon-onu_1/6/1:2 HG8145V5 sn SN:HWTCGGGGGGGG ready")
    assert bad[(6, 1, 2)][0] is None
    long16 = zte_c320._parse_onu_baseinfo(
        "gpon-onu_1/6/1:2 HG8145V5 sn SN:HWTC123456789012 ready")
    assert long16[(6, 1, 2)][0] is None
    good = zte_c320._parse_onu_baseinfo(
        "gpon-onu_1/6/1:2 HG8145V5 sn SN:HWTC2FB2BAB2 ready")
    assert good[(6, 1, 2)][0] == "HWTC2FB2BAB2"
    digit_vendor = zte_c320._parse_onu_baseinfo(
        "gpon-onu_1/6/1:2 HG8145V5 sn SN:TF2G2FB2BAB2 ready")
    assert digit_vendor[(6, 1, 2)][0] == "TF2G2FB2BAB2"


# D179-2 ---------------------------------------------------------------------

def test_posisi_rack_bukan_satu_tidak_terbaca():
    assert zte_c320._parse_onu_state(
        "2/6/1:7 enable disable Working 1(GPON)") == []
    assert zte_c320._parse_onu_state(
        "1/6/1:7 enable disable Working 1(GPON)")[0].slot == 6
    assert zte_c320._parse_unconfigured(
        "gpon-onu_9/6/1:1 HWTC12345678 HG8145V5") == []
    total, unresolved = zte_c320._state_accounting(
        "2/6/1:7 enable disable Working 1(GPON)", [])
    assert unresolved >= 1
    with pytest.raises(ValueError):
        zte_c320._parse_onu_iface("gpon-onu_2/3/6:59")
    assert zte_c320._parse_cards("9 1 3 SCXN 4 V1.0 V2.0 INSERVICE") == []
    assert zte_c320._parse_processor(
        "9 1 3 10% 10% 10% 512 40%") == {}


# D179-3 ---------------------------------------------------------------------

def test_builder_trio_statis_dinilai_sebagai_kesatuan():
    with pytest.raises(CommandValidationError):
        za.validate_static_trio("10.0.0.5", "255.255.255.0", None)
    for ip, mask, gw in (
            ("224.0.0.5", "255.255.255.0", "224.0.0.1"),
            ("10.0.0.5", "0.0.0.0", "10.0.0.1"),
            ("10.0.0.5", "255.255.255.0", "10.0.0.5"),
            ("10.0.0.255", "255.255.255.0", "10.0.0.1"),
            ("10.0.0.5", "255.255.255.0", "192.168.1.1")):
        with pytest.raises(CommandValidationError):
            za.validate_static_trio(ip, mask, gw)
    assert za.validate_static_trio(
        "10.0.0.5", "255.255.255.0", "10.0.0.1") == (
        "10.0.0.5", "255.255.255.0", "10.0.0.1")
    with pytest.raises(CommandValidationError):
        za.build_mgmt_ip_host(
            1, 1, 1, mode="static", vlan=100, ip="224.0.0.5",
            netmask="0.0.0.0", gateway="224.0.0.1")


# D179-4 + D179-7 --------------------------------------------------------------

def test_token_ip_terpotong_tidak_terbaca_penuh():
    claims = onu_report._host_ip_claims(
        "Host ID: 1\nCurrent IP address: 10.0.0.5.6\n")
    assert onu_report._valid_host_ip(claims[1]["ip"]) is None
    assert onu_report.parse_ip_host_value(
        "ip-address 10.0.0.5.6/24") == {"mode": "unknown"}
    assert onu_report.parse_ip_host_value(
        "ip-address 10.0.0.5/24abc") == {"mode": "unknown"}
    good = onu_report.parse_ip_host_value("ip-address 10.0.0.5/24")
    assert good["mode"] == "static" and good["ip"] == "10.0.0.5"


def test_ip_host_trio_rusak_tidak_terbaca():
    assert onu_report.parse_ip_host_value(
        "ip 10.0.0.5 mask banana gateway 999.999.999.999 "
        "primary-dns 224.0.0.5") == {"mode": "unknown"}
    assert onu_report.parse_ip_host_value(
        "ip-address 10.0.0.5/99") == {"mode": "unknown"}
    sentinel = onu_report.parse_ip_host_value(
        "ip 0.0.0.0 mask 255.255.255.0 gateway 0.0.0.0")
    assert sentinel["mode"] == "static" and sentinel["ip"] is None


# D179-6 ---------------------------------------------------------------------

def test_token_angka_harus_utuh():
    assert onu_report.dbm_float("-2.2e1", "rx") is None
    assert onu_report.dbm_float("-22.11.99", "rx") is None
    assert onu_report.dbm_float("-22.11abc", "rx") is None
    assert onu_report.dbm_float("-22.11dBm", "rx") == -22.11
    assert onu_report.dbm_float("-22.106(dbm)", "rx") == -22.11
    detail = zte_c320._parse_onu_detail_info("Temperature: 2.5e1 C")
    assert detail.temperature_c is None
    detail = zte_c320._parse_onu_detail_info("Temperature: 25.5 C")
    assert detail.temperature_c == 25.5


# D179-8 ---------------------------------------------------------------------

def test_entri_vlan_rusak_mengkonflikkan_flow():
    flows, conflicts = onu_report._flow_vlan_map(
        "flow 1 pri 0 vlan 100\nflow 1 pri 0 vlan 4095\n")
    assert 1 in conflicts and 1 not in flows
    flows, conflicts = onu_report._flow_vlan_map(
        "flow 1 pri 0 vlan 100\nflow 2 pri 0 vlan 4095\n")
    assert flows.get(1) == 100 and 2 in conflicts


# D179-9 ---------------------------------------------------------------------

def test_redaksi_bentuk_rahasia_umum_dan_wrap():
    assert "dXNlcjpwYXNz" not in redact_secrets(
        "Authorization: Basic dXNlcjpwYXNz")
    assert "abc123def" not in redact_secrets(
        "Cookie: session=abc123def")
    assert "mysecret123" not in redact_secrets("wpa psk mysecret123")
    wrapped = redact_secrets(
        "pppoe 1 nat enable user u password abcdef\nxyz123")
    assert "xyz123" not in wrapped and "abcdef" not in wrapped
    control = redact_secrets(
        "ssid auth wpa2-psk encrypt aes key rahasia123")
    assert "rahasia123" not in control
    assert redact_secrets("monkey bypass ping") == "monkey bypass ping"


# D179-10 --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_walk_snmp_oid_menurun_adalah_galat(monkeypatch):
    from app.drivers.transport import snmp as snmp_module

    class _FakeOid:
        def __init__(self, oid):
            self._oid = oid

        def getOid(self):
            return tuple(int(p) for p in self._oid.split("."))

        def __str__(self):
            return self._oid

    class _FakeDispatcher:
        def closeDispatcher(self):
            return None

    class _FakeEngine:
        def __init__(self):
            self.transportDispatcher = _FakeDispatcher()

    calls = {"n": 0}

    async def fake_bulk(*_a, **_kw):
        calls["n"] += 1
        if calls["n"] > 1:
            from pysnmp.hlapi.asyncio import EndOfMibView
            return (None, 0, 0, [[(
                _FakeOid("1.3.6.1.2.1.2.2.1.2.2"), EndOfMibView())]])
        return (None, 0, 0, [
            [(_FakeOid("1.3.6.1.2.1.2.2.1.2.1"), "a")],
            [(_FakeOid("1.3.6.1.2.1.2.2.1.2.2"), "b")],
            [(_FakeOid("1.3.6.1.2.1.1.5.0"), "menurun keluar subtree")],
            [(_FakeOid("1.3.6.1.2.1.2.2.1.2.3"), "c")],
        ])

    monkeypatch.setattr(snmp_module, "SnmpEngine", _FakeEngine)
    monkeypatch.setattr(snmp_module, "UdpTransportTarget",
                        lambda *_a, **_k: None)
    monkeypatch.setattr(snmp_module, "bulkCmd", fake_bulk)
    transport = snmp_module.SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(Exception) as excinfo:
        await transport.bulkwalk("1.3.6.1.2.1.2.2.1.2")
    assert "does not strictly increase" in str(excinfo.value)


# D179-11 --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_snmp_suhu_ambigu_dan_uptime_ketat():
    driver = zte_c320.ZteC320Driver.__new__(zte_c320.ZteC320Driver)

    class _FakeSnmp:
        def __init__(self, rows):
            self.rows = rows

        async def bulkwalk(self, _oid):
            return self.rows

    driver._snmp = _FakeSnmp([
        ("1.3.6.1.4.1.3902.1015.2.1.3.2.1", 80.0),
        ("1.3.6.1.4.1.3902.1015.2.1.3.2.2", 30.0),
    ])
    assert await driver._snmp_temperature_c() is None
    driver._snmp = _FakeSnmp([
        ("1.3.6.1.4.1.3902.1015.2.1.3.2.1", 30.0)])
    assert await driver._snmp_temperature_c() == 30.0
    driver._snmp = _FakeSnmp([("1.3.6.1.2.1.1.3.0", "12345.9")])
    assert await driver._snmp_uptime_seconds() is None
    driver._snmp = _FakeSnmp([("1.3.6.1.2.1.1.3.0", 1234500)])
    assert await driver._snmp_uptime_seconds() == 12345


# D179-12 --------------------------------------------------------------------

def test_vlan_summary_hitungan_deklarasi_harus_cocok():
    assert zte_c320._parse_vlan_summary(
        "All created vlan num: 6\n1,15,19\n") == []
    assert zte_c320._parse_vlan_summary(
        "All created vlan num: 3\n1,15,19\n") == [1, 15, 19]


# D179-14 --------------------------------------------------------------------

def test_genieacs_optik_dan_wan_tervalidasi():
    device = {"VirtualParameters": {"OpticalPower": {"_value": 99999}}}
    assert genieacs_service._optical_power(device) is None
    device = {"VirtualParameters": {"OpticalPower": {"_value": 0}}}
    assert genieacs_service._optical_power(device) is None
    device = {"VirtualParameters": {"OpticalPower": {"_value": -22.5}}}
    assert genieacs_service._optical_power(device) == -22.5
    assert genieacs_service._mac_or_none("zz:zz") is None
    assert genieacs_service._mac_or_none("ff:ff:ff:ff:ff:ff") is None
    assert genieacs_service._mac_or_none("00:11:22:33:44:55") is not None


# D179-15 --------------------------------------------------------------------

def test_mac_dan_field_host_laporan_unicast():
    assert onu_report._valid_mac("ff:ff:ff:ff:ff:ff") == ""
    assert onu_report._valid_mac("01:00:5e:00:00:01") == ""
    assert onu_report._valid_mac("0000.0000.0000") == ""
    assert onu_report._valid_mac("0011.2233.4455") != ""
    block = onu_report.wan_block(
        "Host ID: 1\nCurrent IP address: 10.0.0.5\n"
        "Current mask: banana\nCurrent gateway: 999.1.1.1\n"
        "Current primary DNS: 224.0.0.5\n")
    assert "banana" not in block and "999.1.1.1" not in block
    assert "224.0.0.5" not in block and "10.0.0.5" in block


# D179-16 --------------------------------------------------------------------

def test_versi_melebihi_kolom_tidak_terbaca():
    detail = zte_c320._parse_onu_detail_info(
        "Hardware version: " + "V" * 60)
    assert detail.hardware_version is None
    detail = zte_c320._parse_onu_detail_info(
        "Hardware version: " + "V" * 50)
    assert detail.hardware_version == "V" * 50
    sw, _standby, _hw = zte_c320._parse_equip(
        "Version: " + "A" * 50 + "1\nVersion: " + "A" * 50 + "2\n",
        None)
    assert sw is None


# D179-17 --------------------------------------------------------------------

def test_vendor_id_dan_durasi_tidak_dikarang():
    block = onu_report.details_block(
        "Serial number: GARBAGE!!\nName: X")
    assert "Vendor ID" not in block
    assert zte_c320._duration_seconds("1 day 99:00:00") is None
    assert zte_c320._duration_seconds("1 day 24:00:00") is None
    assert zte_c320._duration_seconds("1 day 23:59:59") == 172799


# D179-5 + D179-13 -------------------------------------------------------------

class _FakeCli179:
    def __init__(self, answers):
        self.answers = answers

    async def show(self, command, read_timeout=60):
        return self.answers.get(command, "")

    async def send_command(self, command, **_kw):
        return await self.show(command)


class _CliCtx179:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


@pytest.mark.asyncio
async def test_toleransi_security_mgmt_hanya_telnet(monkeypatch):
    from app.drivers.types import DriverResult
    from app.drivers.zte_c320 import ZteC320Driver

    cli = _FakeCli179({
        "show running-config interface gpon-onu_1/2/3:46": "",
        "show onu running config gpon-onu_1/2/3:46": "",
    })
    drv = ZteC320Driver("192.0.2.44", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx179(cli))
    captured = {}

    async def fake_send(_cli, commands, **kw):
        captured["tolerated"] = kw.get("tolerated_ok", frozenset())
        captured["unsupported"] = kw.get("unsupported_ok", frozenset())
        return DriverResult(success=True, raw_command="", raw_output="")

    monkeypatch.setattr(drv, "_send_config", fake_send)
    result = await drv.set_mgmt_ip_host(
        2, 3, 46, mode="dhcp", vlan=100, profile="PROFIL",
        wan_remote=True)
    assert result.success
    tolerated = captured["tolerated"]
    assert any("protocol telnet" in c for c in tolerated)
    assert not any("protocol web" in c for c in tolerated)
    # Aturan web hanya masuk jalur sempit penolakan ME 63990
    # (FiberHome HG6045F3), bukan toleransi penuh.
    assert any("protocol web" in c for c in captured["unsupported"])


@pytest.mark.asyncio
async def test_detail_config_posisi_lain_gagal_jujur(monkeypatch):
    from app.drivers.zte_c320 import ZteC320Driver

    iface = "gpon-onu_1/2/3:46"
    cli = _FakeCli179({
        f"show gpon onu detail-info {iface}":
            "Serial number: HWTC2FB2BAB2\nPhase state: working",
        f"show pon power attenuation {iface}": "",
        f"show gpon remote-onu equip {iface}": "",
        f"show running-config interface {iface}":
            "interface gpon-onu_1/9/9:9\n name ONU-LAIN\n!",
    })
    drv = ZteC320Driver("192.0.2.44", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx179(cli))
    with pytest.raises(Exception) as excinfo:
        await drv.fetch_onu_detail(2, 3, 46)
    assert "position" in str(excinfo.value)
