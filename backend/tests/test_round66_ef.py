"""Putaran 66 (rotasi backend E kinerja + F tes).

- Rollup 30-minute time limit: bucket selaras epoch, gerbang seri hanya
  kelipatan 30, kesetaraan dengan agregasi mentah on bucket 30,
  celah data tetap absen, dan pembangunan ulang baris per jam lama
  lewat penanda granularitas.
- Jendela polusi status/optik/traffic semenit: sampel berbasis
  posisi yang serial device-nya not baris DB posisi itu
  dilewati (pertukaran/pindah belum teradopsi metadata), termasuk
  serial is not terverifikasi; sampel legacy tanpa serial tetap
  berjalan berbasis posisi.
- Verifikasi community: sysDescr saja is not cukup (view MIB-2
  saja gagal), community tulis terbukti menjawab or jujur belum.
- MAX_SLOT per model benar-benar dipakai parser (C300 14, C320 64).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.drivers import zte_c320
from app.drivers.types import OnuStatusSample, OpticalSample
from app.drivers.zte_c300 import ZteC300Driver
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.setting import Setting
from app.models.user import User
from app.services import graph_data_service as gsvc
from app.services import onu_traffic_history_service as hist
from app.services import sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- 1. Rollup 30 menit: fungsi murni dan gerbang seri ---

def test_floor_ceil_bucket_30_menit():
    dt = datetime(2026, 12, 5, 10, 17, 42, tzinfo=UTC)
    assert gsvc._floor_bucket(dt) == datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    assert gsvc._ceil_bucket(dt) == datetime(2026, 12, 5, 10, 30, tzinfo=UTC)
    aligned = datetime(2026, 12, 5, 10, 30, tzinfo=UTC)
    assert gsvc._floor_bucket(aligned) == aligned
    assert gsvc._ceil_bucket(aligned) == aligned
    assert gsvc.ROLLUP_BUCKET == timedelta(minutes=30)
    assert all(bucket % gsvc.ROLLUP_BUCKET_MIN == 0
               for _hours, bucket in gsvc.RANGES.values())


async def test_gerbang_seri_rollup_hanya_kelipatan_30(monkeypatch):
    calls = []

    async def gates(_db, _kind, _start, _end, _ids=None):
        return True

    async def uncovered(_db, _kind, _start, _end, _ids=None, pon=None):
        return []

    async def rollup_rows(_db, _kind, _start, _end, _ids, bucket, pon=None):
        calls.append(("rollup", bucket))
        return [("r",)]

    async def raw_rows(_db, _kind, _start, _end, _ids, bucket, pon=None):
        calls.append(("raw", bucket))
        return [("m",)]

    monkeypatch.setattr(gsvc, "_rollup_gates", gates)
    monkeypatch.setattr(gsvc, "_uncovered_onu_ids", uncovered)
    monkeypatch.setattr(gsvc, "_series_rows_rollup", rollup_rows)
    monkeypatch.setattr(gsvc, "_series_rows_raw", raw_rows)
    start = datetime(2026, 12, 5, tzinfo=UTC)
    end = start + timedelta(days=1)
    # 1d (30) kini dilayani rollup; bucket bukan kelipatan 30 tetap mentah.
    assert await gsvc._series_rows(object(), "traffic", start, end, None, 30) == [("r",)]
    assert await gsvc._series_rows(object(), "traffic", start, end, None, 45) == [("m",)]
    assert await gsvc._series_rows(object(), "traffic", start, end, None, 15) == [("m",)]
    assert calls == [("rollup", 30), ("raw", 45), ("raw", 15)]


async def test_gerbang_seri_rollup_belum_siap_jatuh_ke_mentah(monkeypatch):
    async def gates_gagal(_db, _kind, _start, _end, _ids=None):
        return False

    async def raw_rows(_db, _kind, _start, _end, _ids, bucket, pon=None):
        return [("mentah", bucket)]

    monkeypatch.setattr(gsvc, "_rollup_gates", gates_gagal)
    monkeypatch.setattr(gsvc, "_series_rows_raw", raw_rows)
    start = datetime(2026, 12, 5, tzinfo=UTC)
    out = await gsvc._series_rows(
        object(), "traffic", start, start + timedelta(days=1), None, 30)
    assert out == [("mentah", 30)]


# --- 1b. Rollup 30 menit: DB nyata ---

async def _seed_rollup(tag: str):
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) \
        - timedelta(days=2)
    async with SessionLocal() as db:
        admin = User(username=f"r66_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r66_{tag}", host="192.0.2.66", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=31000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R66{tag}1", status="online")
        db.add(onu)
        await db.flush()
        # 8 jam sampel tiap 10 menit, dengan celah 2 jam di tengah
        # (jam 3-4 tidak ada sampel sama sekali).
        for step in range(48):
            at = base + timedelta(minutes=10 * step)
            if timedelta(hours=3) <= at - base < timedelta(hours=5):
                continue
            db.add(OnuTrafficHistory(
                onu_id=onu.id, in_octets=1, out_octets=2,
                in_bps=1_000_000 + step * 1000, out_bps=500_000,
                sampled_at=at))
        await db.commit()
    return admin, olt, onu, base


async def _cleanup_rollup(admin, olt, onu):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == admin.id))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id == onu.id))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id == onu.id))
        await db.execute(delete(Onu).where(Onu.id == onu.id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def test_rollup_30_menit_sama_mentah_dan_celah_jujur():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onu, base = await _seed_rollup(tag)
    try:
        start, end = base, base + timedelta(hours=8)
        async with SessionLocal() as db:
            onu_ids = await gsvc._onu_ids(db, admin, olt.id)
            await gsvc.recompute_rollup(db, start, end, onu_ids=onu_ids)
            await db.commit()
            raw = await gsvc._series_rows_raw(db, "traffic", start, end, onu_ids, 30)
            roll = await gsvc._series_rows_rollup(db, "traffic", start, end, onu_ids, 30)
            assert len(raw) == len(roll)
            for r, q in zip(raw, roll, strict=True):
                assert r[0] == q[0] and r[3] == q[3]
                assert float(r[1]) == pytest.approx(float(q[1]), rel=1e-9)
            # Celah 2 jam: tidak ada titik rollup di sana (bukan nol).
            gap_lo, gap_hi = base + timedelta(hours=3), base + timedelta(hours=5)
            assert not any(gap_lo <= row[0] < gap_hi for row in roll)
            # Baris rollup berawal :00 dan :30 saja.
            starts = list((await db.execute(select(
                OnuGraphRollup.hour_start).where(
                OnuGraphRollup.onu_id == onu.id))).scalars())
            assert starts and all(s.minute in (0, 30) for s in starts)
            assert any(s.minute == 30 for s in starts)
    finally:
        await _cleanup_rollup(admin, olt, onu)


async def test_refresh_membangun_ulang_baris_per_jam_lama():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onu, base = await _seed_rollup(tag)
    try:
        async with SessionLocal() as db:
            # Baris warisan per jam: satu baris jam penuh di jam 0
            # dengan jumlah sejam, penanda granularitas dihapus
            # (keadaan sesudah deploy dari versi per jam).
            await db.execute(delete(Setting).where(
                Setting.key == gsvc.ROLLUP_GRANULARITY_KEY))
            db.add(OnuGraphRollup(
                onu_id=onu.id, kind="traffic", hour_start=base,
                sum_a=999_999_999, n_a=99, sum_b=1, n_b=1))
            await db.commit()
            await gsvc.refresh_rollup(db)
            rows = list(await db.execute(select(
                OnuGraphRollup.hour_start, OnuGraphRollup.n_a).where(
                OnuGraphRollup.onu_id == onu.id,
                OnuGraphRollup.kind == "traffic",
                OnuGraphRollup.hour_start >= base,
                OnuGraphRollup.hour_start < base + timedelta(hours=1))))
            # Jam 0 kini dua bucket 30 menit dari mentah (3 sampel
            # 10-menitan per bucket), baris warisan hilang.
            by_start = {r[0]: r[1] for r in rows}
            assert by_start[base] == 3
            assert by_start[base + timedelta(minutes=30)] == 3
            marker = await db.get(Setting, gsvc.ROLLUP_GRANULARITY_KEY)
            assert marker is not None and marker.value["minutes"] == 30
    finally:
        await _cleanup_rollup(admin, olt, onu)


# --- 2. Verifikasi serial status/optik ---

def _onu(id_, index, status, serial):
    return SimpleNamespace(
        id=id_, onu_index=index, status=status, serial_number=serial,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None,
        last_sync_at=None, registered_at=None)


class _Scalars:
    def all(self):
        return []

    def __iter__(self):
        return iter([])


class _Result:
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        return _Scalars()

    def __iter__(self):
        return iter(self._rows)


class _SyncDb:
    """Fake session pola test_sync_onu_status: _onus_by_position dari
    baris (slot, port, onu), query lain menjawab kosong/rowcount."""

    def __init__(self, rows):
        self.rows = rows
        self.added: list = []

    async def execute(self, stmt):
        text_ = str(stmt)
        if "JOIN onus" in text_:
            return _Result(rows=self.rows)
        if "FROM pon_ports" in text_:
            return _Result(rows=[(1, 1, 9)])
        return _Result()

    async def scalar(self, _stmt):
        return None

    def add(self, obj):
        self.added.append(obj)


def _olt():
    return SimpleNamespace(id=66, status=None, last_sync_at=None,
                           last_error=None, settings=None)


async def test_status_swap_tidak_menulis_ke_pasangan():
    """Dua ONU bertukar posisi di device, baris DB belum diputar
    metadata: status is not tertulis ke baris pasangan, is not ada
    history, dan is not ada yang ditandai absent."""
    a = _onu(1, 1, "online", "ZTEGC0000001")
    b = _onu(2, 2, "offline", "ZTEGC0000002")
    db = _SyncDb([(1, 1, a), (1, 1, b)])

    class _Driver:
        async def fetch_onu_status(self):
            # Device: posisi 1 kini serial B (los), posisi 2 serial A (online).
            return [
                OnuStatusSample(slot=1, port=1, onu_id=1, status="los",
                                serial_number="ZTEGC0000002"),
                OnuStatusSample(slot=1, port=1, onu_id=2, status="online",
                                serial_number="ZTEGC0000001"),
            ]

    out = await sync_service.sync_onu_status(db, _olt(), _Driver())
    assert out["serial_mismatch_skipped"] == 2
    assert out["changed"] == 0 and out["absent_marked_offline"] == 0
    assert a.status == "online" and a.rx_power_dbm == -20.0
    assert b.status == "offline"
    assert db.added == []  # tidak ada history status_change karangan


async def test_status_serial_tidak_terverifikasi_dilewati():
    a = _onu(1, 1, "online", "ZTEGC0000001")
    db = _SyncDb([(1, 1, a)])

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=1, port=1, onu_id=1, status="los",
                                    serial_number="")]

    out = await sync_service.sync_onu_status(db, _olt(), _Driver())
    assert out["serial_unverified_skipped"] == 1
    assert a.status == "online" and a.rx_power_dbm == -20.0
    assert out["absent_marked_offline"] == 0


async def test_status_serial_cocok_dan_legacy_tetap_jalan():
    a = _onu(1, 1, "online", "ZTEGC0000001")
    b = _onu(2, 2, "online", "ZTEGC0000002")
    db = _SyncDb([(1, 1, a), (1, 1, b)])

    class _Driver:
        async def fetch_onu_status(self):
            return [
                OnuStatusSample(slot=1, port=1, onu_id=1, status="los",
                                serial_number="ZTEGC0000001"),
                # Legacy: driver tanpa serial (None) tetap berbasis posisi.
                OnuStatusSample(slot=1, port=1, onu_id=2, status="los"),
            ]

    out = await sync_service.sync_onu_status(db, _olt(), _Driver())
    assert out["changed"] == 2
    assert a.status == "los" and b.status == "los"
    assert out["serial_mismatch_skipped"] == 0


async def test_optik_swap_tidak_menulis_ke_pasangan():
    a = _onu(1, 1, "online", "ZTEGC0000001")
    b = _onu(2, 2, "online", "ZTEGC0000002")
    db = _SyncDb([(1, 1, a), (1, 1, b)])

    class _Driver:
        async def fetch_optical(self, _slot, _port):
            return [
                OpticalSample(slot=1, port=1, onu_id=1, rx_power_dbm=-31.0,
                              serial_number="ZTEGC0000002"),
                OpticalSample(slot=1, port=1, onu_id=2, rx_power_dbm=-18.0,
                              serial_number="ZTEGC0000002"),
            ]

    out = await sync_service.sync_onu_optical(db, _olt(), _Driver())
    assert out["serial_mismatch_skipped"] == 1
    assert out["updated"] == 1
    assert a.rx_power_dbm == -20.0  # tidak tertimpa Rx pasangan
    assert b.rx_power_dbm == -18.0
    assert len(db.added) == 1  # hanya histori ONU yang cocok


# --- 2b. Sampler traffic ---

async def test_sampler_trafik_melewati_posisi_serial_beda(monkeypatch):
    # Skema optik nyata (1<<28)|(rack<<24)|(shelf<<16)|(slot<<8)|port:
    # PON 1/1 = 285278721. Index polos 257 bukan skema itu dan
    # ditolak decode sejak putaran 203 D2.
    ifindex = (1 << 28) | (1 << 24) | (1 << 16) | (1 << 8) | 1
    pon_ifindex = zte_c320.encode_pon_ifindex(1, 1)

    class _FakeTransport:
        def __init__(self, *_a, **_k):
            pass

        async def bulkwalk(self, oid):
            if oid == zte_c320.OID_ONU_SERIAL:
                return [(f"{oid}.{pon_ifindex}.1", "ZTEGC0000002"),
                        (f"{oid}.{pon_ifindex}.2", "ZTEGC0000002")]
            return [(f"{oid}.{ifindex}.1", 1_000_000),
                    (f"{oid}.{ifindex}.2", 2_000_000)]

    monkeypatch.setattr(hist, "SnmpTransport", _FakeTransport)
    monkeypatch.setattr(hist, "decrypt_credential", lambda _b, _label=None: "public")

    async def fake_settings(_db):
        return {}

    monkeypatch.setattr("app.services.olt_service.get_advanced_settings",
                        fake_settings)

    class _Db:
        def __init__(self):
            self.added = []
            self.calls = 0

        async def execute(self, _stmt):
            self.calls += 1
            if self.calls == 1:
                return _Result(rows=[(1, 1, 11, 1, "ZTEGC0000001"),
                                     (1, 1, 22, 2, "ZTEGC0000002")])
            return _Result(rows=[])

        def add(self, obj):
            self.added.append(obj)

    db = _Db()
    olt = SimpleNamespace(id=1, host="192.0.2.1", snmp_port=161,
                          snmp_community_enc=b"x", snmp_version="2c")
    out = await hist.sample_olt(db, olt)
    assert out["samples_serial_skipped"] == 1
    assert out["samples_written"] == 1
    assert [row.onu_id for row in db.added] == [22]


# --- 2c. Driver melampirkan serial ---

def _driver(cls=zte_c320.ZteC320Driver):
    return cls(host="192.0.2.9", cli_username="u", cli_password="p",
               cli_protocol="ssh", cli_port=22, snmp_community="public",
               snmp_port=161)


async def test_driver_status_melampirkan_serial_dan_batas_slot_c300():
    pon_ifindex = zte_c320.encode_pon_ifindex(1, 1)
    pon15 = zte_c320.encode_pon_ifindex(15, 1)

    class _Snmp:
        async def bulkwalk(self, oid):
            if oid == zte_c320.OID_ONU_SERIAL:
                return [(f"{oid}.{pon_ifindex}.1", "ZTEGC0000001"),
                        (f"{oid}.{pon15}.1", "ZTEGC0000015")]
            return [(f"{oid}.{pon_ifindex}.1", 3),
                    (f"{oid}.{pon15}.1", 3)]

    # C300 produksi punya slot sampai 20 (TGR): batas 32 menerima
    # slot 15 seperti C320; slot mustahil ditolak di tes parser.
    for cls, expect_slots in ((zte_c320.ZteC320Driver, {1, 15}),
                              (ZteC300Driver, {1, 15})):
        driver = _driver(cls)
        driver._snmp = _Snmp()
        samples = await driver.fetch_onu_status()
        assert {s.slot for s in samples} == expect_slots
        by_slot = {s.slot: s for s in samples}
        assert by_slot[1].serial_number == "ZTEGC0000001"


async def test_driver_optik_melampirkan_serial():
    pon_ifindex = zte_c320.encode_pon_ifindex(1, 1)
    # Index optik nyata PON 1/1 (skema 2, putaran 203 D2).
    optical_ifindex = (1 << 28) | (1 << 24) | (1 << 16) | (1 << 8) | 1

    class _Snmp:
        async def bulkwalk(self, oid):
            if oid == zte_c320.OID_ONU_SERIAL:
                return [(f"{oid}.{pon_ifindex}.1", "ZTEGC0000001")]
            if oid == zte_c320.OID_ONU_RX_POWER:
                # raw -21 dBm: (raw*0.002-30) = -21 -> raw 4500
                return [(f"{oid}.{optical_ifindex}.1.1", 4500)]
            return []

    driver = _driver()
    driver._snmp = _Snmp()
    samples = await driver.fetch_optical(None, None)
    assert len(samples) == 1
    assert samples[0].serial_number == "ZTEGC0000001"
    assert samples[0].rx_power_dbm == -21.0


# --- 3. Verifikasi community ---

def _patch_snmp(monkeypatch, rows_by_oid):
    class _FakeSnmp:
        def __init__(self, _host, community, *_a):
            self.community = community

        async def bulkwalk(self, oid):
            rows = rows_by_oid.get(self.community, {}).get(oid, [])
            if isinstance(rows, Exception):
                raise rows
            return rows

    monkeypatch.setattr(zte_c320, "SnmpTransport", _FakeSnmp)


async def test_verifikasi_community_view_mib2_saja_gagal(monkeypatch):
    _patch_snmp(monkeypatch, {"ro": {
        zte_c320.OID_SYS_DESCR: [("1.3.6.1.2.1.1.1.0", "ZTE")],
        zte_c320.OID_BOARD_NAME: [],
    }})
    driver = _driver()
    assert await driver._verify_snmp_community("ro", 161, "2c") is False


async def test_verifikasi_community_zte_tercakup_lulus(monkeypatch):
    _patch_snmp(monkeypatch, {"ro": {
        zte_c320.OID_SYS_DESCR: [("1.3.6.1.2.1.1.1.0", "ZTE")],
        zte_c320.OID_BOARD_NAME: [("1.3.6.1.4.1.3902.1015.2.1.1.3.1.4.1", "SMXA")],
    }})
    driver = _driver()
    assert await driver._verify_snmp_community("ro", 161, "2c") is True


async def test_verifikasi_community_galat_snmp_gagal_jujur(monkeypatch):
    _patch_snmp(monkeypatch, {"ro": {
        zte_c320.OID_SYS_DESCR: RuntimeError("timed out"),
        zte_c320.OID_BOARD_NAME: [("x", "SMXA")],
    }})
    driver = _driver()
    assert await driver._verify_snmp_community("ro", 161, "2c") is False


async def test_ensure_tulis_belum_terverifikasi_jujur(monkeypatch):
    from contextlib import asynccontextmanager

    driver = _driver()

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, _command):
        return ("snmp-server community ro1 view allview ro\n"
                "snmp-server community rw1 view allview rw\n")

    monkeypatch.setattr(driver, "_open_cli", fake_open_cli)
    monkeypatch.setattr(driver, "_read", fake_read)
    _patch_snmp(monkeypatch, {
        "ro1": {zte_c320.OID_SYS_DESCR: [("x", "ZTE")],
                zte_c320.OID_BOARD_NAME: [("y", "SMXA")]},
        "rw1": {zte_c320.OID_SYS_DESCR: [],
                zte_c320.OID_BOARD_NAME: []},
    })
    ro, rw, created, verified, verified_rw = \
        await driver.ensure_snmp_communities()
    assert (ro, rw, created) == ("ro1", "rw1", False)
    assert verified is True
    assert verified_rw is False


# --- 5. Durasi job terjepit int32 ---

def test_duration_ms_terjepit_batas_int32():
    from app.repositories.job_repo import _duration_ms

    now = datetime(2026, 12, 5, tzinfo=UTC)
    assert _duration_ms(None, now) is None
    assert _duration_ms(now - timedelta(seconds=90), now) == 90_000
    assert _duration_ms(now + timedelta(seconds=5), now) == 0
    # Token zombie 2020: durasi mentah melewati int32 dan dulu
    # meledakkan UPDATE penanda akhir (DataError).
    assert _duration_ms(datetime(2020, 1, 1, tzinfo=UTC), now) == 2_147_483_647


# --- 4. MAX_SLOT parser ---

def test_max_slot_per_model_dipakai_parser():
    # C300 TGR produksi: kartu uplink slot 19/20 (show card
    # 2026-12-08); batas 14 lama membuangnya dari probe.
    assert ZteC300Driver.MAX_SLOT == 32
    assert zte_c320.ZteC320Driver.MAX_SLOT == 64
    assert zte_c320._valid_position(33, 1, 1, max_slot=32) is False
    assert zte_c320._valid_position(20, 1, 1, max_slot=32) is True
    assert zte_c320._valid_position(15, 1, 1) is True
    assert zte_c320._valid_position(65, 1, 1) is False
    assert zte_c320._position_key("33", "1", "1", max_slot=32) is None


def test_parser_state_menghormati_max_slot():
    output = ("1/14/1:1     enable       enable       working    1(GPON)\n"
              "1/15/1:1     enable       enable       working    1(GPON)\n")
    assert {s.slot for s in zte_c320._parse_onu_state(output)} == {14, 15}
    assert {s.slot for s in zte_c320._parse_onu_state(output, max_slot=14)} == {14}


def test_parser_kartu_menghormati_max_slot():
    # Bentuk baris show card nyata (transkrip SBI di test_olt_detail):
    # slot 15 terbaca pada batas keluarga, tetapi di luar batas
    # C300 tidak menjadi kartu hantu.
    output = "1    1     15   GTGO    GTGOG    8     V1.0.0  V2.1.0          INSERVICE\n"
    assert [c.slot for c in zte_c320._parse_cards(output)] == [15]
    assert zte_c320._parse_cards(output, max_slot=14) == []
    assert zte_c320._parse_processor(
        "1 1 15 10% 10% 10% 1024 20%\n", max_slot=14) == {}
    assert 15 in zte_c320._parse_processor("1 1 15 10% 10% 10% 1024 20%\n")
