"""Putaran 164 area C/D.

D1: posisi phase-state ambigu (dua baris walk ter-decode ke posisi
sama dengan status berbeda) sebelumnya dibuang dari sampel
fetch_onu_status. Sinkron status membaca posisi yang dibuang itu
sebagai hilang dari tabel phase device dan menandai ONU online
di sana offline pasti (optik dikosongkan, last_down_reason
absent_from_device_sample), padahal device baru saja
melaporkan posisi itu. Posisi ambigu kini dilaporkan berstatus
"unknown": terlihat device, statusnya unreadable.

C1: job interval scheduler memakai misfire_grace_time bawaan
APScheduler (1 seconds). Tick yang jatuh tepat saat event loop
terblokir sesaat (parse inventaris CLI berjalan sinkron di loop
yang sama) dihitung misfire dan dibuang diam-diam sampai tick
berikutnya. Job interval kini membawa tenggang 300 seconds
(30/120 seconds for rantai onboarding 5 seconds dan sinkron VPN
60 seconds); coalesce tetap menggabung tick menumpuk jadi satu.
"""

from types import SimpleNamespace

from app.drivers.types import OnuStatusSample
from app.drivers.zte_c320 import (
    OID_ONU_PHASE_STATE,
    OID_ONU_SERIAL,
    ZteC320Driver,
)
from app.services import sync_service
from app.worker import schedules

IFX_1_3_6 = 268435456 + 3 * 65536 + 6 * 256


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="<redacted>",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161,
    )


# ---------------------------------------------------------------- D1 driver


async def test_fetch_onu_status_ambiguous_position_reported_unknown(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{IFX_1_3_6}.59", "ZTEGC0000059")]
        assert base_oid == OID_ONU_PHASE_STATE
        return [
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6}.59", 3),      # online
            # Index mentah berbit rendah berbeda ter-decode ke
            # posisi yang sama tetapi statusnya bertentangan.
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6 + 1}.59", 1),  # los
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6}.60", 3),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    by_id = {s.onu_id: s for s in samples}
    # Posisi ambigu tetap dilaporkan (device melaporkannya),
    # statusnya unknown, serialnya tetap terbawa untuk verifikasi.
    assert by_id[59].status == "unknown"
    assert by_id[59].serial_number == "ZTEGC0000059"
    assert by_id[60].status == "online"


async def test_fetch_onu_status_duplicate_same_value_single_sample(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return []
        return [
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6}.59", 3),
            (f"{OID_ONU_PHASE_STATE}.{IFX_1_3_6 + 1}.59", 3),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    assert [(s.onu_id, s.status) for s in samples] == [(59, "online")]


# ------------------------------------------------------------- D1 sinkron


def _onu(id_, index, status):
    return SimpleNamespace(
        id=id_, onu_index=index, status=status,
        serial_number="ZTEGC0000059",
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None,
    )


class _Result:
    rowcount = 1


class _StatusDb:
    def __init__(self, rows):
        self.rows = rows
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "JOIN onus" in text:
            rows = self.rows
            if "onu_index IS NOT NULL" in text:
                rows = [r for r in rows if r[2].onu_index is not None]
            return iter(rows)
        if "FROM pon_ports" in text:
            return iter([(1, 1, 9)])
        return _Result()

    def add(self, obj):
        self.added.append(obj)


class _AmbiguousDriver:
    async def fetch_onu_status(self):
        # Bentuk sampel sesudah perbaikan D1: posisi ambigu
        # dilaporkan unknown, bukan hilang dari sampel.
        return [OnuStatusSample(slot=1, port=1, onu_id=1, status="unknown",
                                 serial_number="ZTEGC0000059")]


async def test_ambiguous_position_not_absent_marked():
    onu = _onu(1, 1, "online")
    db = _StatusDb([(1, 1, onu)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)

    out = await sync_service.sync_onu_status(db, olt, _AmbiguousDriver())

    # Bukan absent: tidak ditandai offline, optik tidak dikosongkan,
    # last_down tidak ditulis. Status jujur unknown siklus ini.
    assert out["absent_marked_offline"] == 0
    assert onu.status == "unknown"
    assert onu.rx_power_dbm == -20.0
    assert onu.last_down_at is None and onu.last_down_reason is None


# ------------------------------------------------------------------- C1


async def test_interval_jobs_carry_misfire_grace():
    scheduler = schedules.start_scheduler()
    try:
        jobs = {job.id: job for job in scheduler.get_jobs()}
        by_func: dict[str, object] = {}
        for job in scheduler.get_jobs():
            args = job.args or ()
            key = args[0] if args else job.func.__name__
            by_func[str(key)] = job
        for job_type in ("sync_onu_status", "sync_onu_metadata",
                         "sync_unconfigured", "sample_onu_traffic",
                         "sync_olt_metrics", "save_olt_config"):
            assert by_func[job_type].misfire_grace_time == 300, job_type
        assert by_func["backup_olt_config"].misfire_grace_time == 3600
        assert by_func["refresh_graph_rollup"].misfire_grace_time == 300
        assert by_func["scrub_sensitive_results"].misfire_grace_time == 300
        assert by_func["sync_vpn_status"].misfire_grace_time == 120
        assert by_func["advance_active_chains"].misfire_grace_time == 30
        assert jobs  # scheduler benar-benar memuat job
    finally:
        scheduler.shutdown(wait=False)
