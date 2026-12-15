"""Putaran 390 backend: item 10 antrean test ONU.

ONU online FHTTC19C689D: refresh CLI mengukur Rx -26,02 dBm dan
histori signal memuat nilai itu, tetapi rx_power/olt_rx_power
Detail API dan Configured kosong sesudah sinkron. Akar yang
dipaku di sini:

- Baris walk SNMP yang HILANG (Rx ONU tidak ada di walk, atau
  Rx OLT tidak ada) bukan sentinel perangkat "tidak terukur":
  keadaan itu tidak diketahui siklus ini (pola olt_rx_unknown
  putaran 295 dan posisi rusak putaran 212/297), jadi konsumen
  mempertahankan bacaan tersimpan. Sentinel eksplisit perangkat
  tetap mengosongkan seperti sebelumnya.
- Sentinel yang datang sesudah pengukuran sah segar (titik
  histori optik di dalam jendela satu siklus optik, termasuk
  pengukuran refresh CLI) tidak menghapus pengukuran itu;
  sentinel berikutnya sesudah jendela lewat tetap mengosongkan.
- Refresh detail CLI yang terverifikasi menulis titik histori
  signal yang sama dengan nilai barisnya, supaya histori,
  Detail, dan Configured tidak lagi berbeda cerita dan sampel
  optik pra-baca yang lebih tua tertahan penjaga basi yang ada.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.drivers import zte_c320 as zc
from app.drivers.types import OnuLiveDetail, OpticalSample
from app.drivers.zte_c320 import ZteC320Driver
from app.services import onu_service, sync_service

SERIAL = "FHTTC19C689D"


def _onu(**over):
    base = dict(
        id=7, status="online", serial_number=SERIAL,
        rx_power_dbm=-26.02, tx_power_dbm=2.0, olt_rx_power_dbm=-29.75,
        temperature_c=45.0, voltage_v=3.3, bias_current_ma=12.0,
        last_sync_at=None, registered_at=None)
    base.update(over)
    return SimpleNamespace(**base)


class _OpticalDb:
    def __init__(self, latest_rows=()):
        self.latest_rows = list(latest_rows)
        self.added = []

    async def execute(self, stmt):
        rows = self.latest_rows if "onu_signal_history" in str(stmt) else []

        class _R:
            def __iter__(self):
                return iter(rows)

            def scalars(self):
                return SimpleNamespace(all=lambda: [])

        return _R()

    def add(self, obj):
        self.added.append(obj)


async def _run_optical(monkeypatch, onu, sample, latest_rows=()):
    async def _positions(_db, _olt_id):
        return {(2, 6, 106): onu}

    async def _noop_lock(*_a, **_k):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", _positions)
    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", _noop_lock)
    olt = SimpleNamespace(id=31, settings=None)
    db = _OpticalDb(latest_rows)
    out = await sync_service.sync_onu_optical(
        db, olt, None, samples=[sample])
    return out, db


def _sample(**over):
    base = dict(slot=2, port=6, onu_id=106, serial_number=SERIAL,
                rx_power_dbm=None, olt_rx_power_dbm=None)
    base.update(over)
    return OpticalSample(**base)


@pytest.mark.asyncio
async def test_rx_tidak_diketahui_tidak_mengosongkan_bacaan(monkeypatch):
    """Baris Rx hilang dari walk (sampel hanya Rx OLT): Rx tersimpan
    dipertahankan, Rx OLT baru tetap ditulis."""
    onu = _onu()
    sample = _sample(olt_rx_power_dbm=-29.75)
    sample.rx_unknown = True
    await _run_optical(monkeypatch, onu, sample)
    assert onu.rx_power_dbm == -26.02
    assert onu.olt_rx_power_dbm == -29.75


@pytest.mark.asyncio
async def test_olt_rx_tidak_diketahui_tidak_mengosongkan(monkeypatch):
    """Sentinel Rx eksplisit tetap mengosongkan Rx, tetapi Rx OLT
    yang baris walk-nya hilang tidak ikut dikosongkan."""
    onu = _onu()
    sample = _sample()
    sample.rx_unknown = False
    sample.olt_rx_unknown = True
    await _run_optical(monkeypatch, onu, sample)
    assert onu.rx_power_dbm is None
    assert onu.olt_rx_power_dbm == -29.75


@pytest.mark.asyncio
async def test_sentinel_sesudah_pengukuran_segar_tidak_menghapus(
        monkeypatch):
    """Titik histori optik segar (pengukuran sah baru saja, mis.
    refresh CLI) menahan pengosongan sentinel siklus ini."""
    onu = _onu()
    latest = [(7, datetime.now(UTC) - timedelta(minutes=2))]
    await _run_optical(monkeypatch, onu, _sample(), latest_rows=latest)
    assert onu.rx_power_dbm == -26.02
    assert onu.olt_rx_power_dbm == -29.75


@pytest.mark.asyncio
async def test_sentinel_tanpa_pengukuran_segar_tetap_mengosongkan(
        monkeypatch):
    """Tanpa titik histori segar, sentinel perangkat tetap
    mengosongkan seperti aturan lama (bukan Rx basi selamanya)."""
    onu = _onu()
    await _run_optical(monkeypatch, onu, _sample())
    assert onu.rx_power_dbm is None
    assert onu.olt_rx_power_dbm is None


def _driver():
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="x",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)


@pytest.mark.asyncio
async def test_driver_baris_walk_hilang_bukan_sentinel(monkeypatch):
    """Klasifikasi driver: baris hilang/rusak = tidak diketahui,
    sentinel eksplisit = tidak terukur."""
    driver = _driver()
    # PON 2/6 skema 1082.500: (1<<28)|(1<<24)|(1<<16)|(2<<8)|6.
    ifx = (1 << 28) | (1 << 24) | (1 << 16) | (2 << 8) | 6
    pon_ifx = zc.encode_pon_ifindex(2, 6)

    async def fake_bulkwalk(base_oid):
        if base_oid == zc.OID_ONU_RX_POWER:
            return [
                # ONU 106: sentinel eksplisit, tanpa baris Rx OLT.
                (f"{zc.OID_ONU_RX_POWER}.{ifx}.106.1", 65535),
                # ONU 107: nilai rusak di luar rentang 16-bit.
                (f"{zc.OID_ONU_RX_POWER}.{ifx}.107.1", 70000),
            ]
        if base_oid == zc.OID_OLT_RX_POWER:
            return [
                # ONU 108: hanya baris Rx OLT, baris Rx ONU hilang.
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.108", -29750),
                (f"{zc.OID_OLT_RX_POWER}.{ifx}.107", -25000),
            ]
        if base_oid == zc.OID_ONU_SERIAL:
            return [
                (f"{zc.OID_ONU_SERIAL}.{pon_ifx}.106", SERIAL),
                (f"{zc.OID_ONU_SERIAL}.{pon_ifx}.107", "ZTEGC0000107"),
                (f"{zc.OID_ONU_SERIAL}.{pon_ifx}.108", "ZTEGC0000108"),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    by_id = {s.onu_id: s for s in samples}
    assert set(by_id) == {106, 107, 108}
    # Sentinel eksplisit: Rx tidak terukur, Rx OLT hilang = tidak tahu.
    assert by_id[106].rx_power_dbm is None
    assert getattr(by_id[106], "rx_unknown", False) is False
    assert by_id[106].olt_rx_power_dbm is None
    assert by_id[106].olt_rx_unknown is True
    # Nilai rusak: tidak diketahui, bukan sentinel.
    assert by_id[107].rx_power_dbm is None
    assert getattr(by_id[107], "rx_unknown", False) is True
    assert by_id[107].olt_rx_power_dbm == -25.0
    # Baris Rx hilang: tidak diketahui, Rx OLT tetap terbaca.
    assert by_id[108].rx_power_dbm is None
    assert getattr(by_id[108], "rx_unknown", False) is True
    assert by_id[108].olt_rx_power_dbm == -29.75


class _RefreshDb:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)


async def _run_refresh(monkeypatch, onu, detail):
    pon = SimpleNamespace(slot=2, port=6)

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_unchanged(_db, _onu, _identity):
        return True

    async def noop(*_a, **_k):
        return None

    class _Driver:
        async def fetch_onu_detail(self, *_a):
            return detail

    monkeypatch.setattr(onu_service, "_load_positioned", fake_load)
    monkeypatch.setattr(onu_service, "_identity_unchanged", fake_unchanged)
    monkeypatch.setattr(onu_service, "log_activity", noop)
    db = _RefreshDb()
    job = SimpleNamespace(id=5, created_by=1, onu_id=onu.id)
    out = await onu_service.refresh_onu_detail(db, job, _Driver())
    return out, db


@pytest.mark.asyncio
async def test_refresh_menulis_baris_dan_histori(monkeypatch):
    """Refresh terverifikasi: baris dan histori signal memuat
    pengukuran yang sama, sebagai angka bukan string."""
    onu = _onu(rx_power_dbm=None, olt_rx_power_dbm=None,
               pon_port_id=3, onu_index=106, olt_id=31)
    detail = OnuLiveDetail(
        serial_number=SERIAL, phase_state="working",
        rx_power_dbm=-26.02, tx_power_dbm=2.1, olt_rx_power_dbm=-29.75,
        raw_command="show", running_config="cfg")
    out, db = await _run_refresh(monkeypatch, onu, detail)
    assert onu.rx_power_dbm == -26.02
    assert onu.olt_rx_power_dbm == -29.75
    assert isinstance(out["rx_power_dbm"], float)
    assert len(db.added) == 1
    point = db.added[0]
    assert point.onu_id == onu.id
    assert point.rx_power_dbm == -26.02
    assert point.olt_rx_power_dbm == -29.75
    assert point.source == "optical"
    assert point.status == "online"


@pytest.mark.asyncio
async def test_refresh_tidak_terverifikasi_tidak_menulis(monkeypatch):
    """Serial posisi tidak terverifikasi: laporan tetap kembali,
    baris dan histori tidak disentuh (gerbang identitas utuh)."""
    onu = _onu(rx_power_dbm=None, olt_rx_power_dbm=None,
               pon_port_id=3, onu_index=106, olt_id=31)
    detail = OnuLiveDetail(
        serial_number="", phase_state="working",
        rx_power_dbm=-26.02, olt_rx_power_dbm=-29.75,
        raw_command="show", running_config="cfg")
    out, db = await _run_refresh(monkeypatch, onu, detail)
    assert out["rx_power_dbm"] == -26.02
    assert onu.rx_power_dbm is None
    assert onu.olt_rx_power_dbm is None
    assert db.added == []
