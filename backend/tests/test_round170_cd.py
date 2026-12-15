"""Putaran 170 C/D.

C1: sukses sync_olt_metrics mode ringan yang connect CLI fase
health-nya is rejected is not pernah memegang sesi CLI, tetapi
exists_cli_job_finished_since menghitungnya sebagai bukti
"sesi CLI lain aktif di jendela klaim" (kelas yang sama dengan
C167-1 for test_connection/delete_onu). Bukti semu itu membuat
penolakan sesi yang sebenarnya kegagalan sungguhan ditunda tanpa
penalti. Hasil job metrik kini membawa penanda cli_session
(fase health melaporkan cli_connected terpisah dari cli_read),
dan probe only mengecualikan Value false eksplisit.

D1: label "OLT Tx optical power" on detail-info contains frasa
"tx optical power" sehingga tercatat sebagai Tx ONU, atau
mengkonflikkan Tx ONU asli menjadi unreadable. Penjaga
"olt rx" sudah ada for Rx; Tx kini dijaga dengan cara yang
sama (Tx OLT is not pernah menjadi Tx ONU).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError, SessionRefusedError
from app.drivers.types import OltHealth
from app.repositories import job_repo
from app.services import sync_service


class _ScalarDb:
    def __init__(self, value=None):
        self.value = value
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self.value


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_bukti_sesi_mengecualikan_metrik_tanpa_sesi_cli():
    from datetime import UTC, datetime

    db = _ScalarDb(value=999)
    assert await job_repo.exists_cli_job_finished_since(
        db, 31, 77, datetime.now(UTC)) is True
    sql = _sql(db.statements[0])
    # Sukses metrik ber-cli_session=false bukan bukti sesi aktif;
    # baris warisan tanpa penanda (NULL) tetap dihitung.
    assert "sync_olt_metrics" in sql
    assert "cli_session" in sql
    assert "'false'" in sql


# --- C1: cli_connected pada fetch_health -------------------------------


class _RefusedCli:
    async def __aenter__(self):
        raise SessionRefusedError("sesi is rejected device")

    async def __aexit__(self, *_exc):
        return False


class _HealthSnmp:
    async def bulkwalk(self, oid):
        from app.drivers.zte_c320 import (
            OID_OLT_TEMPERATURE,
            OID_SYS_NAME,
            OID_SYS_UPTIME,
        )

        if oid == OID_OLT_TEMPERATURE:
            return [(f"{oid}.1", 41.0)]
        if oid == OID_SYS_UPTIME:
            return [(f"{oid}.0", 360000)]
        if oid == OID_SYS_NAME:
            return [(f"{oid}.0", "WNG")]
        return []


@pytest.mark.asyncio
async def test_fetch_health_connect_ditolak_bukan_sesi():
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(host="192.0.2.1", cli_username="u",
                           cli_password="x", cli_protocol="ssh",
                           cli_port=22, snmp_community="c", snmp_port=161)
    driver._open_cli = lambda: _RefusedCli()  # noqa: SLF001 - test seam
    driver._snmp = _HealthSnmp()  # noqa: SLF001 - test seam
    health = await driver.fetch_health()
    assert health.cli_connected is False
    assert health.cli_read is False
    assert health.snmp_read is True


@pytest.mark.asyncio
async def test_fetch_health_terhubung_walau_satu_perintah_gagal():
    from contextlib import asynccontextmanager

    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, command, read_timeout=60):
        if command == "show card":
            return "1 1 0 SCXN SCXN 2 V1.0 V5.10.50 online\n"
        if command == "show processor":
            raise DriverError("timeout processor")
        return "1/1/0 firmware MVR V5.10.50.30 2024\n"

    async def fake_temp():
        return 43.0

    async def fake_uptime():
        return 12345

    async def fake_uplinks():
        return ["gei_1/3/1"]

    async def fake_str(_oid):
        return None

    driver._open_cli = fake_open_cli
    driver._read = fake_read
    driver._snmp_temperature_c = fake_temp
    driver._snmp_uptime_seconds = fake_uptime
    driver._list_uplink_ports = fake_uplinks
    driver._snmp_first_str = fake_str

    health = await driver.fetch_health()
    # Sesi benar-benar dipegang walau cap cli_read tidak maju.
    assert health.cli_connected is True
    assert health.cli_read is False


# --- C1: penanda cli_session pada hasil job metrik ----------------------


class _PhaseDb:
    async def commit(self):
        return None

    async def rollback(self):
        return None


async def _coro(value):
    return value


class _MetricsDriver:
    def __init__(self, health: OltHealth):
        self._health = health

    async def fetch_health(self):
        return self._health

    async def list_pon_ports(self):
        return []

    async def fetch_inventory(self):
        from app.drivers.types import OltInventory

        return OltInventory(onus=[], vlan_ids=[], state_total=0,
                            state_unresolved=0)


def _olt():
    return SimpleNamespace(
        id=158, status="offline", last_sync_at=None, last_error="lama",
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=[], uplink_ports=[], health_cli_at=None, health_snmp_at=None,
        host="192.0.2.1", cli_port=22, snmp_port=161,
        last_full_inventory_at=None,
    )


def _patch_phases(monkeypatch, *, inventory_fails=False):
    async def fake_inventory(_db, _olt, _inv, _pre, _now, **_kw):
        if inventory_fails:
            raise DriverError("timeout inventaris")
        return {"onus_added": 0, "onus_updated": 0,
                "description_changed_onu_ids": []}

    async def fake_optical(_db, _olt, _driver, **_kw):
        return {"updated": 1, "olt_marked_ok": True}

    async def fake_metadata(*_args, **_kwargs):
        return {"filled_zone": 0}

    async def fake_upsert(_db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(_db, _olt, _driver, prefetched=None):
        return 0

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch",
                        lambda _db, _olt: _coro({}))
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_inventory)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(
        sync_service.onboarding_sync, "sync_onu_metadata", fake_metadata)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(
        sync_service, "_refresh_pon_oper_states", fake_refresh)


@pytest.mark.asyncio
async def test_metrik_ringan_tanpa_sesi_cli_berpenanda_false(monkeypatch):
    _patch_phases(monkeypatch)
    driver = _MetricsDriver(OltHealth(
        cpu_pct=10.0, cli_read=False, snmp_read=True, cli_connected=False))
    out = await sync_service.sync_olt_metrics(
        _PhaseDb(), _olt(), driver, full=False)
    assert out["inventory_skipped"] is True
    assert out["cli_session"] is False


@pytest.mark.asyncio
async def test_metrik_ringan_dengan_sesi_cli_berpenanda_true(monkeypatch):
    _patch_phases(monkeypatch)
    driver = _MetricsDriver(OltHealth(
        cpu_pct=10.0, cli_read=False, snmp_read=True, cli_connected=True))
    out = await sync_service.sync_olt_metrics(
        _PhaseDb(), _olt(), driver, full=False)
    assert out["cli_session"] is True


@pytest.mark.asyncio
async def test_metrik_penuh_inventaris_sukses_berpenanda_true(monkeypatch):
    _patch_phases(monkeypatch)
    driver = _MetricsDriver(OltHealth(
        cpu_pct=10.0, cli_read=False, snmp_read=True, cli_connected=False))
    out = await sync_service.sync_olt_metrics(
        _PhaseDb(), _olt(), driver, full=True)
    # Inventaris penuh sukses membuktikan sesi CLI dibuka walau
    # fase health tidak terhubung.
    assert out["cli_session"] is True


@pytest.mark.asyncio
async def test_metrik_penuh_inventaris_gagal_tanpa_sesi_false(monkeypatch):
    _patch_phases(monkeypatch, inventory_fails=True)
    driver = _MetricsDriver(OltHealth(
        cpu_pct=10.0, cli_read=False, snmp_read=True, cli_connected=False))
    out = await sync_service.sync_olt_metrics(
        _PhaseDb(), _olt(), driver, full=True)
    assert out["inventory_failed"] is True
    assert out["cli_session"] is False


# --- D1: OLT Tx bukan Tx ONU -------------------------------------------


def test_detail_info_olt_tx_tidak_menjadi_tx_onu():
    from app.drivers.zte_c320 import _parse_onu_detail_info

    detail = _parse_onu_detail_info(
        "Rx optical power:    -22.50 dBm\n"
        "Tx optical power:    2.10 dBm\n"
        "OLT Rx optical power: -25.30 dBm\n"
        "OLT Tx optical power: 3.40 dBm\n")
    assert detail.rx_power_dbm == -22.5
    assert detail.tx_power_dbm == 2.1
    assert detail.olt_rx_power_dbm == -25.3


def test_detail_info_hanya_olt_tx_tidak_mengarang_tx_onu():
    from app.drivers.zte_c320 import _parse_onu_detail_info

    detail = _parse_onu_detail_info(
        "Rx optical power:    -22.50 dBm\n"
        "OLT Tx optical power: 3.40 dBm\n")
    assert detail.rx_power_dbm == -22.5
    assert detail.tx_power_dbm is None


# --- D2: penanda entry-exists tidak lahir dari echo serial -------------


def test_entry_exists_bentuk_nyata_perangkat():
    from app.drivers.zte_c320 import _is_entry_exists

    assert _is_entry_exists(
        "onu 40 type ALL-ONT sn FHTTC19C447C\n"
        "%Code 62391-GPONSRV : The entry is existed. "
        "This is a re-create operation.\n") is True


def test_entry_exists_tidak_lahir_dari_echo_serial():
    from app.drivers.zte_c320 import _is_entry_exists

    # Serial sah memuat potongan 62391 dan pembuatan gagal karena
    # sebab lain: bukan entry-exists.
    assert _is_entry_exists(
        "onu 40 type ALL-ONT sn FHTT62391ABC\n"
        "%Error 20202: Invalid input detected\n") is False
    # Frasa multi-kata pada baris mandiri tetap penolakan entry.
    assert _is_entry_exists(
        "onu 40 type ALL-ONT sn FHTT62391ABC\n"
        "The entry is existed\n") is True
