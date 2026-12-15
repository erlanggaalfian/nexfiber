"""Tes putaran 301 (rotasi C job/worker + D integrasi perangkat).

C301-1: tahanan zombie klaim diperluas lintas onu_id. Zombie
job tulis level OLT tanpa onu_id menahan kandidat pengubah
perangkat se-OLT (celahnya kandidat ACS; kandidat CLI sudah
ditahan predikat sibuk), dan kandidat cleanup ACS tanpa
onu_id ditahan selagi zombie se-OLT hidup.

C301-2: dedup cleanup ACS per device diserialkan kunci
advisory transaksi per device, jadi panggilan bersamaan
lintas OLT untuk device yang sama tidak lagi lolos berdua.

D301-1: frasa galat "invalid command" dan "unrecognized
command" (kata-kata yang terbukti di repo) dikenali juga
dalam bentuk telanjang tanpa "%" atau awalan "Error".

D301-2: sel kosakata laporan ONU (Speed, Admin, Mode VLAN,
Type MAC) tervalidasi bentuk/kosakatanya; token rusak
tampil "--", bukan fakta terparse.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output
from app.drivers.onu_report import lan_block, mac_block, vlan_block
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import job_repo, onu_repo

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
        datetime(2026, 12, 10, tzinfo=UTC), timedelta(hours=1))
    params = captured["stmt"].compile().params
    assert any(isinstance(v, timedelta) for v in params.values())


# --- C301-1: tahanan zombie lintas onu_id --------------------------------------


def test_c301_1_sql_tahanan_zombie_mengkorelasikan_olt():
    cond = job_repo._onu_zombie_hold_condition(datetime.now(UTC))
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    # Zombie dinilai se-OLT dan ketiadaan onu_id di salah satu
    # sisi tidak lagi membebaskan kandidat: korelasi olt_id
    # dan cabang IS NULL harus ada di EXISTS zombie.
    assert "olt_id" in sql
    assert "IS NULL" in sql
    assert "JobTimeoutError" in sql


# --- C301-2: kunci advisory dedup cleanup per device ---------------------------


@pytest.mark.asyncio
async def test_c301_2_kunci_cleanup_per_device_postgres():
    from app.services.job_service import _acs_cleanup_xact_lock

    calls = []

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, params=None):
            calls.append((str(stmt), params))
            return None

    await _acs_cleanup_xact_lock(_Db(), "device-123")
    lock_calls = [params for stmt, params in calls
                  if "pg_advisory_xact_lock" in stmt]
    assert lock_calls == [{"key": "nexfiber:acs-cleanup:device-123"}]


@pytest.mark.asyncio
async def test_c301_2_kunci_cleanup_dilewati_non_postgres():
    from app.services.job_service import _acs_cleanup_xact_lock

    db = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        execute=AsyncMock())
    await _acs_cleanup_xact_lock(db, "device-123")
    db.execute.assert_not_called()


# --- D301-1: frasa galat telanjang invalid/unrecognized command ----------------


@pytest.mark.parametrize("output", [
    "Invalid command",
    "invalid command.",
    "Unrecognized command",
    "unrecognized command",
    "%Error: invalid command",
    "Error: unrecognized command",
])
def test_d301_1_bentuk_telanjang_dikenali_galat(output):
    assert is_error_output(output, ZTE_ERROR_PATTERNS)


@pytest.mark.parametrize("output", [
    "description invalid command cafe",
    "description unrecognized command rumah",
    "name invalid command",
    "cafe# invalid command kemarin",
    "description operation failed cafe",
])
def test_d301_1_teks_bebas_bukan_galat(output):
    assert not is_error_output(output, ZTE_ERROR_PATTERNS)


# --- D301-2: sel kosakata laporan ONU ------------------------------------------

ETH_RUSAK = """\
Interface      : eth_0/1
Speed status   : abc
Admin status   : bogus
Speed config   : 1e2
Max frame      : 1632
Status changes : 3

Interface      : eth_0/2
Speed status   : 1000M
Admin status   : unlock
Speed config   : auto
Max frame      : 1518
Status changes : 1
"""


def test_d301_2_speed_dan_admin_rusak_tampil_strip():
    out = lan_block(ETH_RUSAK)
    lines = out.splitlines()
    assert lines[1].split() == ["eth_0/1", "--", "--", "1632", "3"]
    assert lines[2].split() == ["eth_0/2", "auto", "unlock", "1518", "1"]


def test_d301_2_speed_bentuk_angka_sah_bertahan():
    eth = ("Port Speed Admin Max-frame Status changes\n"
           "eth_0/1 1000M lock 1632 3\n")
    out = lan_block(eth)
    assert "1000M" in out and "lock" in out


VLAN_RUSAK = """\
Interface     Mode        VLAN-ID    Def-Prio    Vlan-list
eth_0/1       bogus       100        0           100
eth_0/2       hybrid      200        1           200
"""


def test_d301_2_mode_vlan_di_luar_kosakata_tampil_strip():
    out = vlan_block(VLAN_RUSAK)
    lines = out.splitlines()
    assert lines[1].split() == ["eth_0/1", "--", "100", "0", "100"]
    assert lines[2].split() == ["eth_0/2", "hybrid", "200", "1", "200"]


MACS_RUSAK = """\
Mac address         Vlan  Type      Port                     Vc
0011.2233.4455      100   Weird     gpon-onu_1/4/1:11        vport 1
0011.2233.4466      200   Static    gpon-onu_1/4/1:11        vport 2
"""


def test_d301_2_type_mac_di_luar_kosakata_tampil_strip():
    out = mac_block(MACS_RUSAK)
    lines = out.splitlines()
    assert "--" in lines[1] and "Weird" not in out
    assert "Static" in lines[2]

# --- D301-3: label data error/code bukan galat (pemburu D H1) -------------------


@pytest.mark.parametrize("output", [
    "Error packets: 0",
    "error_count: 3",
    "Error code: 0",
    "Error: 0",
    "Code: 200 OK",
    "Code version: 2.1",
    "error-rate: 0.001",
])
def test_d301_3_label_data_bukan_galat(output):
    assert not is_error_output(output, ZTE_ERROR_PATTERNS)


@pytest.mark.parametrize("output", [
    "Error 20202: Invalid input detected",
    "Error: command rejected",
    "Error: Unknown command",
    "Code 63953-GPONRM : Flow does not exist.",
    "Error 30: Writing is on, please wait for a moment",
])
def test_d301_3_bentuk_galat_polos_tetap_galat(output):
    assert is_error_output(output, ZTE_ERROR_PATTERNS)


# --- D301-4: frasa invalid parameter (pemburu D H2) ----------------------------


def test_d301_4_invalid_parameter_telanjang_galat():
    assert is_error_output("Invalid parameter", ZTE_ERROR_PATTERNS)
    assert not is_error_output(
        "description invalid parameter cafe", ZTE_ERROR_PATTERNS)


# --- D301-5: ketiadaan bersubjek interface (pemburu D H3) ----------------------


def test_d301_5_ketiadaan_subjek_interface():
    from app.drivers.errors import is_absence_output

    assert is_absence_output("gpon-onu_1/2/3:4 does not exist.")
    assert is_absence_output("Flow 1 of gemport 1 does not exist")
    assert is_absence_output("No such flow")
    assert not is_absence_output("description flow does not exist")
    assert not is_absence_output(
        "name gpon-onu_1/2/3:4 does not exist")


# --- D301-2 lanjutan: Speed 99999, Port MAC, Distance/Duration -----------------


def test_d301_2_speed_di_luar_himpunan_tampil_strip():
    eth = ("Port Speed Admin Max-frame Status changes\n"
           "eth_0/1 99999 enabled 1632 3\n")
    out = lan_block(eth)
    assert out.splitlines()[1].split() == [
        "eth_0/1", "--", "enabled", "1632", "3"]


def test_d301_2_port_mac_rusak_tampil_strip():
    macs = ("Mac address Vlan Type Port Vc\n"
            "0011.2233.4455 100 Dynamic banana vport 1\n")
    out = mac_block(macs)
    assert "banana" not in out and "--" in out.splitlines()[1]


def test_d301_2_distance_duration_rusak_tampil_strip():
    from app.drivers.onu_report import details_block

    detail = ("ONU interface: gpon-onu_1/4/1:11\n"
              "  Serial number: TESTSN000011\n"
              "  ONU Distance: 1e9\n"
              "  Online Duration: banana\n")
    out = details_block(detail)
    assert "ONU Distance:" in out and "1e9" not in out
    assert "Online Duration:" in out and "banana" not in out
    sah = details_block(detail.replace("1e9", "1832m")
                        .replace("banana", "3h 04m 31s"))
    assert "1832m" in sah and "3h 04m 31s" in sah


# --- D301-6: baris suhu rusak membatalkan bacaan (pemburu D H5) ----------------


class _FakeSnmpTemp:
    host = "192.0.2.61"
    port = 161

    def __init__(self, rows):
        self._rows = rows

    async def bulkwalk(self, _oid, stop_oid=None):
        return list(self._rows)


def _temp_driver(values):
    from app.drivers.zte_c320 import OID_OLT_TEMPERATURE, ZteC320Driver

    driver = object.__new__(ZteC320Driver)
    driver._snmp = _FakeSnmpTemp([
        (f"{OID_OLT_TEMPERATURE}.{i}", v) for i, v in enumerate(values)])
    return driver


@pytest.mark.asyncio
@pytest.mark.parametrize("values,expected", [
    ([62, 999], None),
    ([62, "abc"], None),
    ([62, 0], 62.0),
    ([62, 62], 62.0),
    ([62, 63], None),
])
async def test_d301_6_suhu_baris_rusak_tidak_terbaca(values, expected):
    assert await _temp_driver(values)._snmp_temperature_c() == expected


# --- D301-7: counter ketat (pemburu D H6) --------------------------------------


@pytest.mark.parametrize("value", [
    "1_000", "+7", b"1000", True, 1.5, "١٠٠٠",
])
def test_d301_7_counter_nonkanonis_ditolak(value):
    from app.core.exceptions import DriverError
    from app.services.onu_traffic_service import _counter_value

    with pytest.raises(DriverError):
        _counter_value("1.3.6.1", value)


def test_d301_7_counter_sah_lolos():
    from app.services.onu_traffic_service import _counter_value

    class Counter64(int):
        pass

    assert _counter_value("1.3.6.1", Counter64(1000)) == (1000, 64)
    assert _counter_value("1.3.6.1", "1000") == (1000, 32)

# --- C301-3: gerbang FIFO lintas level bertarget sama (pemburu C H5) -----------


def test_c301_3_sql_fifo_lintas_level_target():
    cond = job_repo._fifo_gate_condition()
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "jsonb_typeof" in sql
    assert "vlan_db_id" in sql and "speed_profile_id" in sql


# --- C301-4: delegasi onu_mode idempoten (pemburu C H6) ------------------------


async def _run_delegasi_konflik(monkeypatch, active_fields):
    from app.core.exceptions import ConflictError
    from app.services import onu_action_service, tr069_service

    onu = SimpleNamespace(id=3, config_method="tr069",
                          wan_remote_access=False)
    body = {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 100,
            "config_method": "tr069", "confirm": True}

    async def fake_onu_and_pon(_db, _oid, _user):
        return onu, SimpleNamespace(slot=1, port=1)

    async def fake_enqueue(_db, _onu_id, _kind, _payload, _user, **_kw):
        raise ConflictError(
            "Job tr069_set_params for this target is still "
            "pending/running", extra={"active_job_id": 55})

    class _Db:
        async def get(self, _model, _id):
            return SimpleNamespace(
                id=55, job_type="tr069_set_params",
                payload={"section": "wan_mode",
                         "fields": active_fields})

    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        fake_onu_and_pon)
    monkeypatch.setattr(tr069_service, "enqueue_action", fake_enqueue)
    user = SimpleNamespace(id=1, role="admin")
    return await onu_action_service.run_action(
        _Db(), 3, "onu-mode", body, user, via_job=True)


async def test_c301_4_retry_delegasi_ke_anak_aktif_sama(monkeypatch):
    fields = {"onu_mode": "routing", "wan_mode": "dhcp",
              "wan_vlan": 100, "pppoe_username": None,
              "pppoe_password": None, "wan_ip": None,
              "subnet_mask": None, "gateway": None, "dns": None}
    out = await _run_delegasi_konflik(monkeypatch, fields)
    assert out["ok"] is True and out["job_id"] == 55


async def test_c301_4_anak_aktif_berbeda_tetap_konflik(monkeypatch):
    from app.core.exceptions import ConflictError

    fields = {"onu_mode": "bridging", "wan_mode": "dhcp",
              "wan_vlan": 100, "pppoe_username": None,
              "pppoe_password": None, "wan_ip": None,
              "subnet_mask": None, "gateway": None, "dns": None}
    with pytest.raises(ConflictError):
        await _run_delegasi_konflik(monkeypatch, fields)
