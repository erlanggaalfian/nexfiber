"""Putaran 201 E/F: batas waktu dan pembatalan saudara bacaan
speed uplink, serta korutina yatim pra-baca metrik.

E201-1: read_speeds di _read_uplinks memakai asyncio.gather polos
for dua walk SNMP (ifHighSpeed + ifOperStatus). Walk yang gagal
meneruskan pengecualian seketika tetapi walk saudaranya tetap
berjalan yatim di latar (kelas kebocoran putaran 161 yang sudah
diperbaiki gather_cancel_on_error di jalur walk lain): engine/
socket SNMP-nya tertahan dan pengecualiannya is not pernah diambil.
Selain itu speed terukur hanyalah pengayaan tampilan
(actual_speed_mbps port up), tetapi walk lambat bisa menahan
seluruh bacaan uplink sampai batas walk 180 seconds walau bacaan
CLI-nya sudah selesai jauh lebih dulu. Speed wajib berbatas
waktu sendiri dan kegagalannya menjawab is not diketahui
(actual_speed_mbps None), not menahan or mengarang angka.

E201-2: gather luar (read_speeds, _run_cli_tasks) polos: kegagalan
bacaan CLI meneruskan pengecualian tetapi task speed yatim
terus membebani agen SNMP device yang baru saja gagal dibaca
CLI-nya. Kegagalan satu cabang wajib membatalkan cabang lain dan
menunggunya berhenti sebelum pengecualian diteruskan.

F201-1: _prefetch_task sync_olt_metrics membuat korutina metode
driver lebih dulu (method(*args)) lalu membungkusnya dalam
korutina _prefetch. Bila task pra-baca dibatalkan sebelum sempat
berjalan (fase inventaris gagal tanpa yield, mis. penolakan sesi
sinkron), korutina metode is not pernah di-await: RuntimeWarning
"coroutine was never awaited" dan pekerjaan yang dibuang diam-
diam. Korutina wajib created di dalam task supaya pembatalan
sebelum mulai is not meninggalkan korutina yatim.
"""

import asyncio
import gc
import time
import warnings
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError, SessionRefusedError
from app.drivers import zte_c320
from app.drivers.types import InterfaceStatus, OltHealth
from app.drivers.zte_c320 import ZteC320Driver
from app.services import sync_service

_PORT = "xgei_1/3/2"
_IFINDEX = zte_c320.UPLINK_IFINDEX_BASE + 3 * 256 + 2


class _FakeSnmp:
    """bulkwalk per OID dengan perilaku yang bisa diatur tes."""

    def __init__(self, behaviors):
        self.behaviors = behaviors  # oid -> async callable() -> rows
        self.cancelled = []

    async def bulkwalk(self, base_oid, stop_oid=None):
        try:
            return await self.behaviors[base_oid]()
        except asyncio.CancelledError:
            self.cancelled.append(base_oid)
            raise


def _driver(snmp, cli_impl=None):
    drv = object.__new__(ZteC320Driver)
    drv._host = "192.0.2.201"
    drv._cli_port = 22
    drv._snmp = snmp

    async def _noop_cli(tasks):
        return None

    drv._run_cli_tasks = cli_impl or _noop_cli
    return drv


def _discovered():
    return {_PORT: InterfaceStatus(name=_PORT, link="up")}


def _rows(speed=10000, oper=1):
    high = [(f"{zte_c320.OID_IF_HIGH_SPEED}.{_IFINDEX}", speed)]
    oper_rows = [(f"{zte_c320.OID_IF_OPER_STATUS}.{_IFINDEX}", oper)]
    return high, oper_rows


@pytest.mark.asyncio
async def test_kecepatan_sukses_tetap_terpasang():
    # Kontrak lama utuh: kedua walk sukses -> speed terukur
    # port up terpasang seperti sebelumnya.
    high, oper = _rows()

    async def _high():
        return high

    async def _oper():
        return oper

    snmp = _FakeSnmp({zte_c320.OID_IF_HIGH_SPEED: _high,
                      zte_c320.OID_IF_OPER_STATUS: _oper})
    rows = await _driver(snmp)._read_uplinks(
        [_PORT], [], _discovered(), force=True)
    assert rows[0].actual_speed_mbps == 10000


@pytest.mark.asyncio
async def test_walk_gagal_membatalkan_saudara():
    # E201-1: walk ifHighSpeed gagal seketika; walk ifOperStatus
    # yang lambat wajib dibatalkan dan ditunggu berhenti, bukan
    # dibiarkan yatim sesudah bacaan uplink kembali.
    release = asyncio.Event()

    async def _high():
        raise DriverError("walk ifHighSpeed gagal")

    async def _oper():
        await release.wait()
        return []

    snmp = _FakeSnmp({zte_c320.OID_IF_HIGH_SPEED: _high,
                      zte_c320.OID_IF_OPER_STATUS: _oper})
    try:
        rows = await _driver(snmp)._read_uplinks(
            [_PORT], [], _discovered(), force=True)
        # Kegagalan speed = tidak diketahui, bukan angka karangan.
        assert rows[0].actual_speed_mbps is None
        assert snmp.cancelled == [zte_c320.OID_IF_OPER_STATUS]
    finally:
        release.set()
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_kecepatan_lambat_berbatas_waktu(monkeypatch):
    # E201-1: kedua walk menggantung; bacaan uplink wajib kembali
    # sesudah batas speed sendiri (pengayaan tidak boleh
    # menahan bacaan CLI yang sudah selesai), dengan speed
    # tidak diketahui.
    monkeypatch.setattr(zte_c320, "_UPLINK_SPEED_TIMEOUT_S", 0.05,
                        raising=False)
    release = asyncio.Event()

    async def _slow():
        await release.wait()
        return []

    snmp = _FakeSnmp({zte_c320.OID_IF_HIGH_SPEED: _slow,
                      zte_c320.OID_IF_OPER_STATUS: _slow})
    started = time.monotonic()
    try:
        rows = await asyncio.wait_for(
            _driver(snmp)._read_uplinks(
                [_PORT], [], _discovered(), force=True),
            timeout=3)
        assert time.monotonic() - started < 2
        assert rows[0].actual_speed_mbps is None
        assert sorted(snmp.cancelled) == sorted(
            [zte_c320.OID_IF_HIGH_SPEED, zte_c320.OID_IF_OPER_STATUS])
    finally:
        release.set()
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_cli_gagal_membatalkan_kecepatan():
    # E201-2: bacaan CLI failed; task speed yang sedang berjalan
    # wajib dibatalkan dan ditunggu sebelum pengecualian CLI
    # diteruskan ke pemanggil.
    release = asyncio.Event()

    async def _slow():
        await release.wait()
        return []

    async def _cli_gagal(tasks):
        raise DriverError("sesi CLI failed dibuka")

    snmp = _FakeSnmp({zte_c320.OID_IF_HIGH_SPEED: _slow,
                      zte_c320.OID_IF_OPER_STATUS: _slow})
    try:
        with pytest.raises(DriverError):
            await _driver(snmp, cli_impl=_cli_gagal)._read_uplinks(
                [_PORT], [], _discovered(), force=True)
        assert sorted(snmp.cancelled) == sorted(
            [zte_c320.OID_IF_HIGH_SPEED, zte_c320.OID_IF_OPER_STATUS])
    finally:
        release.set()
        await asyncio.sleep(0.05)


# --- F201-1: pra-baca metrik tanpa korutina yatim -------------------------


class _MetricsDb:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


class _RefusedDriver:
    # fetch_inventory gagal tanpa await di dalamnya: fase
    # inventaris selesai (gagal) sebelum task pra-baca sempat
    # dijadwalkan, persis keadaan yang meninggalkan korutina
    # metode yatim pada bentuk lama.
    async def fetch_inventory(self):
        raise SessionRefusedError("Failed to open a CLI session to the OLT")

    async def fetch_health(self):
        return OltHealth(cpu_pct=10.0, snmp_read=True)

    async def fetch_optical(self, slot, port):
        return []

    async def fetch_provisioning(self):
        from app.drivers.types import OltProvisioning
        return OltProvisioning(profiles=[], onus={})


def _patch_metric_phases(monkeypatch):
    async def fake_optical(db, olt, driver, **_kw):
        return {"olt_marked_ok": True}

    async def fake_metadata(db, olt, driver, **_kw):
        return {}

    async def fake_lock(db, _olt_id):
        return None

    async def fake_upsert(db, _olt_id, _ports, _now):
        return None

    async def fake_refresh(db, olt, driver, prefetched=None):
        return 0

    async def fake_pre_fetch(db, olt):
        return {}

    async def fake_apply(db, olt, inv, pre, now, **_kw):
        return {"snapshot_complete": True,
                "description_changed_onu_ids": []}

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", fake_pre_fetch)
    monkeypatch.setattr(sync_service, "_apply_adoption", fake_apply)
    monkeypatch.setattr(sync_service, "sync_onu_optical", fake_optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        fake_metadata)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        fake_lock)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", fake_upsert)
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states", fake_refresh)
    monkeypatch.setattr(sync_service, "_mark_olt_ok", lambda olt, now: None)


@pytest.mark.asyncio
async def test_prabaca_tanpa_korutina_yatim(monkeypatch):
    _patch_metric_phases(monkeypatch)
    olt = SimpleNamespace(
        id=201, host="192.0.2.201", cli_port=22, snmp_port=161,
        cpu_pct=None, ram_pct=None, temperature_c=None, uptime_seconds=None,
        software_version=None, sys_name=None, sys_location=None,
        cards=None, uplink_ports=None, health_cli_at=None,
        health_snmp_at=None, last_full_inventory_at=None)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(SessionRefusedError):
            await sync_service.sync_olt_metrics(
                _MetricsDb(), olt, _RefusedDriver(), full=True)
        gc.collect()
        await asyncio.sleep(0)
        gc.collect()
    yatim = [w for w in caught
             if issubclass(w.category, RuntimeWarning)
             and "never awaited" in str(w.message)]
    assert yatim == []
