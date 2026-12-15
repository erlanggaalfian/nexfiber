"""Putaran 197 rotasi C (job/worker) dan D (integrasi device).

C197-1: pon_port_admin khusus manager di router dan service
enqueue, tetapi daftar recheck peran worker MANAGER_JOB_TYPES
melewatkannya: Admin yang diturunkan menjadi User selagi job
shutdown port PON antre tetap dieksekusi dengan wewenang basi
(kelas temuan putaran 107/173).

D197-1: parse_pon_oper_state memeriksa substring "line protocol
is up" lebih dulu, jadi keluaran yang contains up dan down
sekaligus selalu menjawab up, frasa "uptime" terbaca up, dan
segmen port lain on keluaran bergeser diterima sebagai bukti
port yang ditanyakan. Kini batas kata, konflik adalah tidak
terbaca, dan slot/port mengatribusikan segmen headernya.

D197-2: fallback per port _port_status_range menerima baris
port wanted lain dari keluaran perintah port ini, mengisi port
itu tanpa bacaan per portnya sendiri (kelanjutan D194-4).

D197-3: SNMP get mengembalikan varbind cocok pertama: agen
rusak yang menjawab dua Value berbeda (atau Value + exception)
for OID yang sama dipilihkan klaim pertama diam-diam. Kini
klaim bertentangan adalah DriverError (tidak diketahui),
klaim identik tetap satu Value sah.

D197-4: label fase spesifik _parse_onu_detail_info dan
kelompok versi spesifik _parse_equip yang konflik jatuh ke
label cadangan/generik, menyembunyikan konfliknya. Cadangan
only for label berprioritas lebih tinggi yang absen, bukan
yang konflik (pola _kv_map jalur laporan).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers import zte_c320 as zc
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import parse_pon_oper_state
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.worker import main as worker_main


# --- C197-1: recheck peran worker mencakup pon_port_admin -----------------


def test_pon_port_admin_termasuk_job_khusus_manager():
    assert "pon_port_admin" in worker_main.MANAGER_JOB_TYPES
    # Job yang sah untuk User tidak ikut tergerbang peran.
    for job_type in ("authorize_onu", "reboot_onu", "replace_onu",
                     "sync_unconfigured", "sync_onu_status"):
        assert job_type not in worker_main.MANAGER_JOB_TYPES


async def _run_pon_admin_job(monkeypatch, creator_role: str) -> dict:
    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=31, job_type="pon_port_admin", status="running",
        started_at=token, created_at=now, first_claimed_at=now,
        created_by=7, onu_id=None, olt_id=8)
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    creator = SimpleNamespace(
        id=7, role=creator_role, deleted_at=None, is_active=True)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            if model is User:
                return creator
            return None

        async def scalar(self, _stmt):
            # Probe zombie sesudah klaim (307 C2) menilai
            # error_code: tidak ada zombie di fixture ini.
            if "error_code" in str(_stmt):
                return None
            return 8

        async def execute(self, stmt, *_a, **_kw):
            # Recheck wewenang pembuat worker lima kolom
            # (putaran 590): jawab baris pembuat fixture.
            if "users.role" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (creator.id, creator.role,
                                   getattr(creator, "admin_id", None),
                                   creator.deleted_at,
                                   creator.is_active,
                                   getattr(creator,
                                           "must_change_password",
                                           False)),
                    rowcount=1)
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        return olt, True

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    async def fake_cancel(_db, _job, reason, started_at=None):
        captured["cancelled"] = reason
        return True

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(worker_main.job_repo, "cancel_claimed", fake_cancel)
    monkeypatch.setattr(worker_main, "scope_olt_ids", lambda _u: None)
    await worker_main.run_job(31, 8, token)
    return captured


@pytest.mark.asyncio
async def test_pon_admin_pembuat_turun_peran_dibatalkan(monkeypatch):
    captured = await _run_pon_admin_job(monkeypatch, "user")
    assert "executed" not in captured
    assert "no longer authorized" in captured["cancelled"]


@pytest.mark.asyncio
async def test_pon_admin_manager_tetap_jalan(monkeypatch):
    captured = await _run_pon_admin_job(monkeypatch, "admin")
    assert captured.get("executed") is True
    assert "cancelled" not in captured


# --- D197-1: oper-state PON konflik dan atribusi jujur --------------------


def test_oper_state_konflik_tidak_terbaca():
    out = ("gpon-olt_1/2/10 is activate,line protocol is up.\n"
           "gpon-olt_1/2/10 is activate,line protocol is down.\n")
    assert parse_pon_oper_state(out) is None
    assert parse_pon_oper_state(out, 2, 10) is None


def test_oper_state_uptime_bukan_up():
    assert parse_pon_oper_state(
        "gpon-olt_1/2/10 line protocol is uptime 3 days") is None


def test_oper_state_teratribusi_port_yang_ditanyakan():
    out = ("gpon-olt_1/2/9 is activate,line protocol is up.\n"
           "gpon-olt_1/2/10 is deactivate,line protocol is down.\n")
    assert parse_pon_oper_state(out, 2, 10) == "down"
    assert parse_pon_oper_state(out, 2, 9) == "up"
    # Port yang tidak ada segmennya: tidak diketahui, bukan
    # segmen port lain.
    assert parse_pon_oper_state(out, 2, 11) is None
    # Tanpa atribusi dua klaim berbeda tetap konflik.
    assert parse_pon_oper_state(out) is None


def test_oper_state_bentuk_nyata_tetap_terbaca():
    assert parse_pon_oper_state(
        "gpon-olt_1/2/10 is activate,line protocol is down.\n"
        "  The port is activate.", 2, 10) == "down"
    assert parse_pon_oper_state(
        "gpon-olt_1/2/1 is activate,line protocol is up.") == "up"


# --- D197-2: fallback per port did not respond port lain -------------------


def _status_row(name: str, link: str = "up") -> str:
    return (f"{name}      optical  1       enable     auto    full  "
            f"disable activate   {link}\n")


@pytest.mark.asyncio
async def test_port_status_range_fallback_hanya_menjawab_portnya():
    driver = zc.ZteC320Driver.__new__(zc.ZteC320Driver)
    calls: list[str] = []

    async def fake_read(cli, command):
        return ""

    async def fake_port_status(cli, name):
        calls.append(name)
        if name == "xgei_1/3/1":
            # Keluaran perintah port 1 bergeser: ikut memuat
            # baris port 2 ber-link down.
            return (_status_row("xgei_1/3/1", "up")
                    + _status_row("xgei_1/3/2", "down"))
        return _status_row(name, "up")

    driver._read = fake_read
    driver._port_status = fake_port_status
    rows = await driver._port_status_range(
        None, ["xgei_1/3/1", "xgei_1/3/2"])
    # Port 2 tetap dibaca per portnya sendiri dan menjawab
    # bacaannya sendiri, bukan baris bergeser dari port 1.
    assert calls == ["xgei_1/3/1", "xgei_1/3/2"]
    assert rows["xgei_1/3/2"].link == "up"
    assert rows["xgei_1/3/1"].link == "up"


# --- D197-3: SNMP get duplikat bertentangan tidak terbaca -----------------


class _FakeObjectType:
    """ObjectType pysnmp: teriterasi sebagai pasangan (oid, nilai),
    not tuple polos (pola tests/test_snmp_transport.py)."""

    def __init__(self, oid, value):
        self._pair = (oid, value)

    def __iter__(self):
        return iter(self._pair)

    def __getitem__(self, i):
        return self._pair[i]


def _fake_get(monkeypatch, pairs):
    var_binds = [_FakeObjectType(oid, value) for oid, value in pairs]

    async def fake_get_cmd(*_args, **_kwargs):
        return (None, 0, 0, var_binds)

    monkeypatch.setattr(
        "app.drivers.transport.snmp.getCmd", fake_get_cmd)
    return SnmpTransport("10.0.0.1", "public", 161)


@pytest.mark.asyncio
async def test_snmp_get_dua_nilai_berbeda_gagal_jujur(monkeypatch):
    oid = "1.3.6.1.2.1.2.2.1.10.7"
    t = _fake_get(monkeypatch, [(oid, 100), (oid, 200)])
    with pytest.raises(DriverError):
        await t.get(oid)


@pytest.mark.asyncio
async def test_snmp_get_nilai_dan_exception_gagal_jujur(monkeypatch):
    from pysnmp.hlapi.asyncio import NoSuchInstance

    oid = "1.3.6.1.2.1.2.2.1.10.7"
    t = _fake_get(monkeypatch, [(oid, 100), (oid, NoSuchInstance())])
    with pytest.raises(DriverError):
        await t.get(oid)


@pytest.mark.asyncio
async def test_snmp_get_duplikat_identik_tetap_satu_nilai(monkeypatch):
    oid = "1.3.6.1.2.1.2.2.1.10.7"
    t = _fake_get(monkeypatch, [(oid, 100), (oid, 100)])
    assert await t.get(oid) == 100


@pytest.mark.asyncio
async def test_snmp_get_exception_saja_tetap_absen(monkeypatch):
    from pysnmp.hlapi.asyncio import NoSuchInstance

    oid = "1.3.6.1.2.1.2.2.1.10.7"
    t = _fake_get(monkeypatch, [(oid, NoSuchInstance())])
    assert await t.get(oid) is None


# --- D197-4: label konflik tidak jatuh ke cadangan ------------------------


def test_detail_phase_konflik_tidak_jatuh_ke_label_cadangan():
    detail = zc._parse_onu_detail_info(
        "Phase State: working\n"
        "Phase State: offline\n"
        "ONU State: working\n")
    assert detail.phase_state is None


def test_detail_phase_absen_tetap_jatuh_ke_cadangan():
    detail = zc._parse_onu_detail_info("ONU State: working\n")
    assert detail.phase_state == "working"
    detail = zc._parse_onu_detail_info(
        "Phase State: working\nONU State: offline\n")
    assert detail.phase_state == "working"


def test_equip_versi_spesifik_konflik_tidak_jatuh_ke_generik():
    active, _standby, _hw = zc._parse_equip(
        "Active Version: V1.0\n"
        "Active Version: V2.0\n"
        "Version: V3.0\n", None, "V9.9")
    # Generik tidak menutupi konflik spesifik; versi detail-info
    # (sumber lain) yang dipakai.
    assert active == "V9.9"


def test_equip_versi_spesifik_absen_tetap_generik():
    active, _standby, _hw = zc._parse_equip("Version: V3.0\n", None)
    assert active == "V3.0"


def test_equip_hardware_konflik_tidak_jatuh_ke_model():
    _active, _standby, hardware = zc._parse_equip(
        "Hardware Version: HW1\n"
        "Hardware Version: HW2\n"
        "Model: F660\n", None)
    assert hardware is None


def test_equip_hardware_absen_tetap_model():
    _active, _standby, hardware = zc._parse_equip("Model: F660\n", None)
    assert hardware == "F660"
