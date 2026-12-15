"""Putaran 21 (area E kinerja + F tes): LIVE is not membayar dua kali,
walk cadangan berhenti di daun, dan dua N+1 sinkron menjadi satu query.

Temuan yang dipaku:
- GET daun LIVE yang timeout (agen is not menjawab) sebelumnya jatuh ke
  bulkwalk ke agen mati yang sama: timeout retry yang sama dibayar dua
  kali per arah sebelum popup LIVE menerima galat jujur.
- Bulkwalk cadangan berjalan sampai akhir subtree PON walau daun
  target sudah ditemukan di tengah; agen tanpa instance daun membayar
  GET gagal + walk penuh on SETIAP polling 1 seconds.
- sync_onu_optical menjalankan satu scalar "bacaan pertama" per ONU
  di bawah ambang tolak; sync_onu_metadata_snmp satu scalar bentrok
  serial per baris berhuruf campuran, tiap-minute time limit.
- Sampler histori traffic membaca tabel RX lalu TX berurutan.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError, SnmpUnreachableError
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.types import OnuMetadataSample, OpticalSample
from app.services import onu_traffic_history_service as hist
from app.services import onu_traffic_service as svc
from app.services import sync_service


class Counter64(int):
    pass


@pytest.fixture(autouse=True)
def _clear_leaf_cache():
    svc._leaf_unsupported.clear()
    yield
    svc._leaf_unsupported.clear()


# --- 1. GET: timeout agen vs galat agen -------------------------------------

async def test_get_timeout_agen_menjadi_snmp_unreachable(monkeypatch):
    async def fake_get(*_a, **_k):
        return ("No SNMP response received before timeout", 0, 0, [])

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    t = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(SnmpUnreachableError):
        await t.get("1.3.6.1.2.1.1.3.0")
    # Tetap DriverError (502) untuk pemetaan HTTP yang sudah ada.
    assert issubclass(SnmpUnreachableError, DriverError)


async def test_get_error_status_tetap_driver_error_biasa(monkeypatch):
    """Agen MENJAWAB dengan galat: not is not terjangkau, jalur
    cadangan walk masih masuk akal."""
    async def fake_get(*_a, **_k):
        return (None, 5, 0, [])  # genErr

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    t = SnmpTransport("10.0.0.1", "public", 161)
    with pytest.raises(DriverError) as excinfo:
        await t.get("1.3.6.1.2.1.1.3.0")
    assert not isinstance(excinfo.value, SnmpUnreachableError)


# --- 2. bulkwalk berhenti di stop_oid ----------------------------------------

class _FakeOid:
    def __init__(self, s):
        self._s = s

    def __str__(self):
        return self._s


def _page(*oids):
    return (None, 0, 0, [[(_FakeOid(o), 1)] for o in oids])


async def test_bulkwalk_berhenti_di_stop_oid(monkeypatch):
    calls = {"n": 0}

    async def fake_bulk(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _page("1.3.6.1.9.1", "1.3.6.1.9.2", "1.3.6.1.9.3")
        return _page("1.3.6.1.9.4")

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    t = SnmpTransport("10.0.0.1", "public", 161)
    rows = await t.bulkwalk("1.3.6.1.9", stop_oid="1.3.6.1.9.2")
    assert [oid for oid, _ in rows] == ["1.3.6.1.9.1", "1.3.6.1.9.2"]
    assert calls["n"] == 1, "halaman after target is not boleh diminta"


async def test_bulkwalk_stop_oid_terlewati_berhenti(monkeypatch):
    """Target is not ada dan baris berikutnya sudah melewatinya: walk
    berhenti, not menyapu sisa subtree for membuktikan ketiadaan."""
    calls = {"n": 0}

    async def fake_bulk(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _page("1.3.6.1.9.1", "1.3.6.1.9.3")
        return _page("1.3.6.1.9.4")

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    t = SnmpTransport("10.0.0.1", "public", 161)
    rows = await t.bulkwalk("1.3.6.1.9", stop_oid="1.3.6.1.9.2")
    assert [oid for oid, _ in rows] == ["1.3.6.1.9.1"]
    assert calls["n"] == 1


async def test_bulkwalk_tanpa_stop_oid_tetap_walk_penuh(monkeypatch):
    calls = {"n": 0}

    async def fake_bulk(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _page("1.3.6.1.9.1", "1.3.6.1.9.2")
        if calls["n"] == 2:
            return _page("1.3.6.1.9.3")
        # Akhir walk agen nyata: varbind exception EndOfMibView
        # (putaran 140 D3), bukan halaman kosong.
        from pysnmp.hlapi.asyncio import EndOfMibView

        return (None, 0, 0, [[(_FakeOid("1.3.6.1.9.3"), EndOfMibView())]])

    monkeypatch.setattr("app.drivers.transport.snmp.bulkCmd", fake_bulk)
    t = SnmpTransport("10.0.0.1", "public", 161)
    rows = await t.bulkwalk("1.3.6.1.9")
    assert [oid for oid, _ in rows] == ["1.3.6.1.9.1", "1.3.6.1.9.2", "1.3.6.1.9.3"]


# --- 3. _walk_octets: tidak ada fallback ke agen mati ------------------------

class _FakeSnmp:
    host = "192.0.2.20"
    port = 161

    def __init__(self, get_result=None, get_exc=None, rows=None):
        self._get_result = get_result
        self._get_exc = get_exc
        self._rows = rows or []
        self.get_calls = 0
        self.walk_calls = []

    async def get(self, _oid):
        self.get_calls += 1
        if self._get_exc is not None:
            raise self._get_exc
        return self._get_result

    async def bulkwalk(self, prefix, stop_oid=None):
        self.walk_calls.append((prefix, stop_oid))
        return list(self._rows)


BASE = "1.3.6.1.4.1.3902.1082.500.4.2.2.2.1.1"
IFINDEX = 285279745
LEAF = f"{BASE}.{IFINDEX}.7"


async def test_walk_octets_agen_mati_tidak_fallback():
    snmp = _FakeSnmp(get_exc=SnmpUnreachableError("timed out"))
    with pytest.raises(SnmpUnreachableError):
        await svc._walk_octets(snmp, BASE, IFINDEX, 7)
    assert snmp.walk_calls == [], "walk ke agen mati only mengulang timeout"


async def test_walk_octets_galat_agen_tetap_fallback():
    snmp = _FakeSnmp(get_exc=DriverError("genErr"),
                     rows=[(LEAF, Counter64(555))])
    assert await svc._walk_octets(snmp, BASE, IFINDEX, 7) == (555, 64)
    assert snmp.walk_calls == [(f"{BASE}.{IFINDEX}", LEAF)]


async def test_walk_octets_daun_tidak_didukung_diingat():
    """GET exception varbind (None) diingat per agen+tabel: polling
    berikutnya langsung walk (berhenti di daun), tanpa GET gagal
    yang sama. Tabel lain tetap mencoba GET."""
    snmp = _FakeSnmp(get_result=None, rows=[(LEAF, Counter64(777))])
    assert await svc._walk_octets(snmp, BASE, IFINDEX, 7) == (777, 64)
    assert snmp.get_calls == 1
    assert await svc._walk_octets(snmp, BASE, IFINDEX, 7) == (777, 64)
    assert snmp.get_calls == 1, "GET gagal yang sama is not diulang dalam TTL"
    assert len(snmp.walk_calls) == 2

    other_base = "1.3.6.1.4.1.3902.1082.500.4.2.2.2.1.44"
    snmp2 = _FakeSnmp(get_result=Counter64(42))
    assert await svc._walk_octets(snmp2, other_base, IFINDEX, 7) == (42, 64)
    assert snmp2.get_calls == 1 and snmp2.walk_calls == []


# --- 4. sync optik: satu query bacaan pertama --------------------------------

class _Scalars:
    def __init__(self, values):
        self._values = values

    def all(self):
        return list(self._values)


class _Result:
    def __init__(self, rows=(), scalars=()):
        self._rows = list(rows)
        self._scalars = list(scalars)

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return _Scalars(self._scalars)


class _SyncFakeDb:
    """execute pertama = peta posisi, berikutnya = query gabungan
    putaran 21. scalar() dilarang: pola N+1 lama memakainya."""

    def __init__(self, position_rows, combined):
        self._position_rows = position_rows
        self._combined = combined
        self.execute_calls = 0
        self.added = []

    async def execute(self, _stmt):
        self.execute_calls += 1
        if self.execute_calls == 1:
            return _Result(rows=self._position_rows)
        return self._combined

    async def scalar(self, _stmt):
        raise AssertionError("scalar per ONU adalah N+1 yang dihapus putaran 21")

    def add(self, obj):
        self.added.append(obj)


def _optical_onu(onu_id, index):
    return SimpleNamespace(
        id=onu_id, onu_index=index, serial_number=f"ZTEGC{onu_id:06d}",
        status="online", rx_power_dbm=-24.0, tx_power_dbm=2.0,
        olt_rx_power_dbm=-18.0, temperature_c=40.0, voltage_v=3.3,
        bias_current_ma=10.0, last_sync_at=None,
        registered_at=datetime(2026, 12, 1, tzinfo=UTC))


class _OpticalDriver:
    def __init__(self, samples):
        self._samples = samples

    async def fetch_optical(self, _slot, _port):
        return self._samples


def _optical_setup(first_reading_ids):
    onus = [_optical_onu(i, i) for i in (1, 2, 3)]
    samples = [OpticalSample(slot=1, port=1, onu_id=i, rx_power_dbm=-29.0,
                             tx_power_dbm=2.0, olt_rx_power_dbm=-20.0)
               for i in (1, 2, 3)]
    db = _SyncFakeDb(
        position_rows=[(1, 1, onu) for onu in onus],
        combined=_Result(scalars=first_reading_ids))
    olt = SimpleNamespace(id=9, settings={"reject_below_dbm": -27.0},
                          status="offline", last_sync_at=None, last_error="x")
    return db, olt, _OpticalDriver(samples), onus


async def test_sync_optical_satu_query_untuk_semua_peringatan(monkeypatch):
    logs = []

    async def fake_log(*_a, **kw):
        logs.append(kw)

    monkeypatch.setattr(sync_service, "log_activity", fake_log)
    db, olt, driver, onus = _optical_setup(first_reading_ids=[])
    out = await sync_service.sync_onu_optical(db, olt, driver)
    assert db.execute_calls == 3, \
        "posisi + satu query bacaan pertama + satu query histori-terkini penjarangan (putaran 177), not 1+3"
    assert out["reject_below_warnings"] == [onu.serial_number for onu in onus]
    assert len(logs) == 3


async def test_sync_optical_bacaan_pertama_sudah_ada_tidak_menulis_log(monkeypatch):
    logs = []

    async def fake_log(*_a, **kw):
        logs.append(kw)

    monkeypatch.setattr(sync_service, "log_activity", fake_log)
    db, olt, driver, _onus = _optical_setup(first_reading_ids=[1, 2, 3])
    out = await sync_service.sync_onu_optical(db, olt, driver)
    assert out["reject_below_warnings"] == []
    assert logs == []


# --- 5. sync metadata: satu query bentrok serial -----------------------------

def _metadata_setup(holder_rows):
    onu = SimpleNamespace(
        id=5, onu_index=1, serial_number="ZtegC000005", name="Budi", customer_name="Budi",
        device_name="Budi", description="zone_A", device_description="zone_A",
        onu_type="F670L", onu_type_id=3)
    sample = OnuMetadataSample(slot=1, port=1, onu_id=1, name="Budi",
                               description="zone_A", onu_type="F670L",
                               serial_number="ZTEGC000005")
    db = _SyncFakeDb(position_rows=[(1, 1, onu)],
                     combined=_Result(rows=holder_rows))

    class _Driver:
        async def fetch_onu_metadata(self):
            return [sample]

    return db, SimpleNamespace(id=9), _Driver(), onu


async def test_sync_metadata_serial_sembuh_tanpa_bentrok():
    db, olt, driver, onu = _metadata_setup(holder_rows=[(5, "ZTEGC000005")])
    out = await sync_service.sync_onu_metadata_snmp(db, olt, driver)
    assert onu.serial_number == "ZTEGC000005"
    assert out["matched"] == 1
    assert db.execute_calls == 2, "posisi + satu query bentrok"


async def test_sync_metadata_serial_bentrok_tidak_sembuh():
    db, olt, driver, onu = _metadata_setup(
        holder_rows=[(5, "ZTEGC000005"), (99, "ZTEGC000005")])
    await sync_service.sync_onu_metadata_snmp(db, olt, driver)
    assert onu.serial_number == "ZtegC000005", "duplikat nyata is not ditabrak"


# --- 6. sampler histori: walk sejajar ---------------------------------------

async def test_sampler_dua_walk_sejajar(monkeypatch):
    state = {"active": 0, "peak": 0}

    class _FakeTransport:
        def __init__(self, *_a, **_k):
            pass

        async def bulkwalk(self, _base_oid):
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            await asyncio.sleep(0.05)
            state["active"] -= 1
            return []

    monkeypatch.setattr(hist, "SnmpTransport", _FakeTransport)
    monkeypatch.setattr(hist, "decrypt_credential", lambda _b, _label=None: "public")

    async def fake_settings(_db):
        return {}

    monkeypatch.setattr("app.services.olt_service.get_advanced_settings",
                        fake_settings)

    class _Db:
        async def execute(self, _stmt):
            return _Result(rows=[])

    olt = SimpleNamespace(id=1, host="192.0.2.1", snmp_port=161,
                          snmp_community_enc=b"x", snmp_version="2c")
    out = await hist.sample_olt(_Db(), olt)
    assert state["peak"] == 3, "walk RX, TX, dan serial must be tumpang tindih"
    assert out["samples_written"] == 0


# --- 7. reboot massal PON: hanya id yang dimuat ------------------------------

async def test_reboot_massal_hanya_memuat_id(monkeypatch):
    from app.core.exceptions import ConflictError
    from app.services import olt_service

    seen = {}

    class _Db:
        async def execute(self, stmt):
            seen["sql"] = str(stmt)
            return _Result(scalars=[11, 12, 13])

        async def commit(self):
            pass

    async def fake_gate(_db, _olt_id, _user):
        return SimpleNamespace(id=1)

    async def fake_enqueue_many(_db, _type, *, olt_id, onu_ids, created_by,
                                payload=None):
        # Putaran 72: antre massal satu panggilan enqueue_many_onu;
        # ONU berjob aktif (12) dilewati tanpa id, sama seperti
        # ConflictError loop enqueue() lama.
        # Penanda bulk wajib diteruskan (putaran 236 C5).
        assert payload == {"bulk": True}
        seen["onu_ids"] = list(onu_ids)
        return [onu_id * 10 for onu_id in onu_ids if onu_id != 12]

    async def fake_log(*_a, **_k):
        pass

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_gate)
    monkeypatch.setattr(
        olt_service.job_service, "enqueue_many_onu", fake_enqueue_many)
    monkeypatch.setattr(olt_service, "log_activity", fake_log)
    out = await olt_service._reboot_onus(
        _Db(), 1, SimpleNamespace(id=7, role="admin"), 1, 2, confirm=True)
    assert out.job_ids == [110, 130] and out.skipped == 1
    assert seen["onu_ids"] == [11, 12, 13]
    assert "onus.id" in seen["sql"]
    assert "serial_number" not in seen["sql"], "entitas penuh is not boleh dimuat"


async def test_live_bps_tidak_menghitung_latensi_bacaan_pertama(monkeypatch):
    """Bacaan dingin: jeda laju adalah jarak dua counter terbaca,
    not termasuk waktu tunggu bacaan pertama (jalur cadangan walk
    bisa 1-2 seconds; cap waktu lama membuatnya bps terbaca ~7x lebih
    rendah dari laju sebenarnya)."""
    from fakes_onu_traffic import Counter64 as C64
    from fakes_onu_traffic import _patch, _row, _rows, _test_user

    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.05)
    reads = {"n": 0}

    async def fake_walk(_self, base_oid, stop_oid=None):
        # Walk serial posisi (putaran 103) bukan bacaan counter:
        # tidak memajukan fase dan tidak ikut tidur latensi.
        if base_oid.startswith(svc.OID_ONU_SERIAL):
            return _rows(up=C64(0), down=C64(0)).get(base_oid, [])
        reads["n"] += 1
        if reads["n"] <= 2:
            await asyncio.sleep(0.3)  # bacaan pertama lambat (walk cadangan)
            return _rows(up=C64(0), down=C64(0)).get(base_oid, [])
        return _rows(up=C64(62_500), down=C64(125_000)).get(base_oid, [])

    db = _patch(monkeypatch, row=_row(), rows={})
    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    sample = await svc.read_live(db, "TEST0001", user=_test_user())
    # 125.000 octet / 0,05 dtk = 20 Mbps; cap lama memberi ~2,8 Mbps.
    assert sample.download_bps is not None and sample.download_bps > 10_000_000


# --- 8. aktor kedaluwarsa sesudah rollback no-op (DB nyata) -------------------

async def test_update_olt_noop_tidak_meracuni_panggilan_berikutnya():
    """Kegagalan lama (tes s6 masked-username): jalur no-op
    update_olt rollback mengedaluarsakan aktor; panggilan service
    kedua dengan sesi+aktor yang sama meledak MissingGreenlet di
    cek scope. Putaran 19 memperbaiki pola ini di onu/user service,
    putaran 21 di olt_service."""
    import uuid

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.setting import Setting
    from app.models.user import User
    from app.schemas.olt import OltUpdate
    from app.schemas.olt_settings import OltSettingsUpdate
    from app.services import olt_service
    from app.services.olt_onboarding import KEY_PREFIX

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres unreachable")

    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"r21_{tag}", full_name="r21",
                     password_hash="x", role="superadmin")
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r21_{tag}", host="192.0.2.21", vendor="zte",
                  model="C320", cli_username="asli21",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id, pon_port_count=16,
                  cli_port=24000 + int(tag, 16) % 5000)
        db.add(olt)
        await db.commit()
        olt_id, owner_id = olt.id, owner.id
    try:
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            # No-op (username masker dibuang): rollback jalur ini
            # tidak boleh mengedaluarsakan aktor untuk panggilan
            # berikutnya dalam sesi yang sama.
            updated = await olt_service.update_olt(
                db, olt_id, OltUpdate(cli_username="********"), owner)
            assert updated.cli_username == "asli21"
            renamed = await olt_service.update_olt(
                db, olt_id, OltUpdate(cli_username="baru21"), owner)
            assert renamed.cli_username == "baru21"
            # Jalur no-op settings dua kali berurutan juga aman.
            first = await olt_service.update_olt_settings(
                db, olt_id, OltSettingsUpdate(signal_warn_dbm=-26), owner)
            second = await olt_service.update_olt_settings(
                db, olt_id, OltSettingsUpdate(signal_warn_dbm=-26), owner)
            assert first.signal_warn_dbm == second.signal_warn_dbm == -26
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id == olt_id))
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Setting).where(
                Setting.key == f"{KEY_PREFIX}{olt_id}"))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            olt = await db.get(Olt, olt_id)
            if olt is not None:
                await db.delete(olt)
            owner = await db.get(User, owner_id)
            if owner is not None:
                await db.delete(owner)
            await db.commit()
        await engine.dispose()


# --- 9. penjaga regresi 2026-12-02 -------------------------------------------

def test_regresi_rx_tetap_angka_bukan_string_decimal():
    from app.schemas.onu_traffic import OnuLiveSample

    sample = OnuLiveSample(
        serial_number="ZTEGC1", sampled_at=datetime.now(UTC),
        rx_power_dbm=Decimal("-24.50"), olt_rx_power_dbm=Decimal("-18.25"),
        in_octets="1", out_octets="2", in_counter_bits=64,
        out_counter_bits=64, download_bps=1, upload_bps=2)
    dumped = sample.model_dump()
    assert isinstance(dumped["rx_power_dbm"], float)
    assert dumped["rx_power_dbm"] == -24.5


def test_regresi_interval_date_bin_timedelta():
    for bucket in hist.HISTORY_BUCKETS.values():
        assert bucket is None or isinstance(bucket, timedelta)
    from app.services.onu_service import SIGNAL_BUCKETS

    for bucket in SIGNAL_BUCKETS.values():
        assert bucket is None or isinstance(bucket, timedelta)


def test_regresi_status_perhatian_enum_sah():
    from app.models.onu import OnuStatus
    from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES

    assert set(ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
    assert {"los", "offline", "dying_gasp", "power_off"} <= set(OnuStatus.enums)
