"""Putaran 133 area A (API) dan B (lapisan data).

A133-1: uji koneksi pra-simpan (test_connection) membuka sesi SNMP
ke host + community pilihan pemanggil tanpa jeda kegagalan: satu
tebakan community per panggilan tanpa batas (penguat tebakan
community SNMP) dan agen SNMP device yang sama bisa dihantam
beruntun. Probe community (putaran 58) dan refresh-ip (putaran
59) sudah memakai cooldown kegagalan 30 seconds; endpoint ini
belum. Kini kegagalan berikutnya dalam 30 seconds dijawab 429 +
Retry-After tanpa membuka sesi baru, kunci per (pengguna, host,
port, versi) — community sengaja is not ikut kunci supaya
mengganti tebakan is not menghindarkan cooldown — dan
keberhasilan membersihkan cooldown. Sesi ke endpoint yang sama
juga diserialkan per proses API seperti probe.

A133-2: list_interfaces(force=True) melewati cache TTL 12 seconds
tanpa jeda minimum antar bacaan live, jadi loop force membuka
sesi CLI beruntun ke device yang sama dan menghabiskan batas
sesi device yang dibutuhkan job worker (alasan cooldown
refresh-ip). Kini force dalam 10 seconds dari bacaan live terakhir
mengembalikan bacaan itu; after jeda, force membaca live lagi.

B133-1 (tindak lanjut putaran 132): test_capacity_floor DB nyata
gagal di DB tes server dengan qc.count 2 on jalur default —
not polusi seed. Jalur default _check_pon_capacity_floor
menjalankan kunci FOR UPDATE atas baris PON OLT itu lalu SATU
query agregat pon_capacity_rows; asersi lama count == 1
mendahului kunci itu. Asersi DB nyata diperbarui di
test_round48_ef.py; tes fake di sini mengunci urutan dua
statement itu (kunci dulu, agregat kemudian) dan jalur override
tetap satu statement tanpa kunci.
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError, TooManyRequestsError
from app.models.olt import Olt
from app.models.user import User
from app.schemas.olt import InterfaceOut, OltTestRequest
from app.services import olt_service


@pytest.fixture(autouse=True)
def _bersihkan_keadaan(monkeypatch):
    # getattr supaya tes yang sama di kode lama gagal pada asersi
    # perilaku (bukan AttributeError fixture): keadaan cooldown
    # memang belum ada di sana.
    for name in ("_test_conn_failure_at", "_test_conn_locks",
                 "_interfaces_cache", "_interfaces_locks"):
        state = getattr(olt_service, name, None)
        if state is not None:
            state.clear()
    monkeypatch.setattr(olt_service, "log_activity", AsyncMock())
    yield
    for name in ("_test_conn_failure_at", "_test_conn_locks",
                 "_interfaces_cache", "_interfaces_locks"):
        state = getattr(olt_service, name, None)
        if state is not None:
            state.clear()


def _manager(user_id=7):
    return User(id=user_id, username="op", role="admin", is_active=True)


class _FakeDb:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1

    async def scalar(self, _stmt):
        # Probe scope ulang sesudah CLI (putaran 320 A2).
        return 8


class _FakeSnmpTransport:
    """Transport SNMP palsu: hitung konstruksi + panggilan walk.

    mode "failed": sysDescr kosong (SNMP is not menjawab).
    mode "sukses": sysDescr + nama papan ZTE menjawab.
    """

    mode = "failed"
    instances = 0
    walks = 0

    def __init__(self, host, community, port, version):
        type(self).instances += 1
        self.host = host

    async def bulkwalk(self, oid):
        type(self).walks += 1
        if type(self).mode == "failed":
            return []
        if oid == olt_service.OID_SYS_DESCR:
            return [(f"{oid}.0", "ZTE ZXCTN")]
        return [(f"{oid}.1", "SMXA")]


def _body(community="tebakan1", host="192.0.2.10", port=161):
    return OltTestRequest(host=host, snmp_community=community,
                          snmp_port=port)


# --- A133-1: cooldown kegagalan test_connection ----------------------------

async def test_test_connection_gagal_berikutnya_429_tanpa_sesi_baru(monkeypatch):
    _FakeSnmpTransport.mode = "failed"
    _FakeSnmpTransport.instances = 0
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmpTransport)
    db, user = _FakeDb(), _manager()

    first = await olt_service.test_connection(db, _body("tebakan1"), user)
    assert first.success is False
    assert _FakeSnmpTransport.instances == 1

    # Tebakan community berikutnya dalam jendela cooldown: 429 +
    # Retry-After, dan TIDAK ada transport SNMP baru yang dibuka.
    with pytest.raises(TooManyRequestsError) as excinfo:
        await olt_service.test_connection(db, _body("tebakan2"), user)
    assert excinfo.value.status_code == 429
    assert int(excinfo.value.headers["Retry-After"]) >= 1
    assert _FakeSnmpTransport.instances == 1


async def test_test_connection_cooldown_per_pengguna_dan_endpoint(monkeypatch):
    _FakeSnmpTransport.mode = "failed"
    _FakeSnmpTransport.instances = 0
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmpTransport)
    db = _FakeDb()

    await olt_service.test_connection(db, _body(), _manager(7))
    assert _FakeSnmpTransport.instances == 1

    # Pengguna lain ke endpoint yang sama tidak ikut terkunci.
    await olt_service.test_connection(db, _body(), _manager(8))
    assert _FakeSnmpTransport.instances == 2

    # Endpoint lain (host berbeda) untuk pengguna yang sama bebas.
    await olt_service.test_connection(
        db, _body(host="192.0.2.11"), _manager(7))
    assert _FakeSnmpTransport.instances == 3

    # Port berbeda pada host yang sama adalah endpoint berbeda.
    await olt_service.test_connection(db, _body(port=1161), _manager(7))
    assert _FakeSnmpTransport.instances == 4


async def test_test_connection_sukses_membersihkan_cooldown(monkeypatch):
    _FakeSnmpTransport.mode = "failed"
    _FakeSnmpTransport.instances = 0
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmpTransport)
    db, user = _FakeDb(), _manager()

    await olt_service.test_connection(db, _body(), user)
    assert _FakeSnmpTransport.instances == 1

    # Mundurkan catatan kegagalan melewati cooldown, lalu sukses.
    key = (user.id, "192.0.2.10", 161, "2c")
    failure_at = getattr(olt_service, "_test_conn_failure_at", {})
    assert failure_at.get(key) is not None
    failure_at[key] = (
        time.monotonic() - olt_service.TEST_CONN_FAILURE_COOLDOWN_S - 1)
    _FakeSnmpTransport.mode = "sukses"
    ok = await olt_service.test_connection(db, _body("benar"), user)
    assert ok.success is True
    assert key not in olt_service._test_conn_failure_at

    # Panggilan berikutnya langsung membuka sesi lagi (tidak 429).
    again = await olt_service.test_connection(db, _body("benar"), user)
    assert again.success is True
    assert _FakeSnmpTransport.instances == 3


# --- A133-2: jeda minimum bacaan live Interfaces ---------------------------

async def test_interfaces_force_dalam_jeda_memakai_bacaan_terakhir(monkeypatch):
    """Force dalam jeda minimum memakai potret terakhir tanpa
    sesi CLI kedua; jalur biasa menampilkan potret seketika
    dan menjadwalkan penyegaran latar belakang sesudah
    INTERFACES_REFRESH_AFTER_S (tab Uplink tampil seketika,
    keluhan pemilik 2026-12-08)."""
    from datetime import datetime, timedelta, timezone

    from app.schemas.olt import InterfacesOut

    calls = {"live": 0, "scheduled": []}

    async def fake_live(db, olt, force=False, **_kw):
        calls["live"] += 1
        rows = [InterfaceOut(name="gei_1/1")]
        at = datetime.now(timezone.utc)
        olt_service._store_interfaces(olt.id, rows, at)
        return InterfacesOut(items=rows, fetched_at=at, refreshing=False)

    async def fake_get_olt(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_service, "_list_interfaces_live", fake_live)
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "_schedule_interfaces_refresh",
                        lambda olt_id: calls["scheduled"].append(olt_id) or True)
    user = _manager()

    first = await olt_service.list_interfaces(None, 42, user, force=True)
    assert [row.name for row in first.items] == ["gei_1/1"]
    assert calls["live"] == 1

    # Force beruntun dalam jeda minimum: tanpa sesi CLI kedua.
    await olt_service.list_interfaces(None, 42, user, force=True)
    await olt_service.list_interfaces(None, 42, user, force=True)
    assert calls["live"] == 1

    # Sesudah jeda minimum lewat, force membaca live lagi.
    ts, rows, at = olt_service._interfaces_cache[42]
    olt_service._interfaces_cache[42] = (
        ts, rows,
        at - timedelta(seconds=olt_service.INTERFACES_FORCE_MIN_GAP_S + 1))
    await olt_service.list_interfaces(None, 42, user, force=True)
    assert calls["live"] == 2

    # Jalur biasa: potret muda tampil seketika tanpa CLI dan
    # tanpa penyegaran.
    ts, rows, at = olt_service._interfaces_cache[42]
    olt_service._interfaces_cache[42] = (ts, rows, at - timedelta(seconds=11))
    out = await olt_service.list_interfaces(None, 42, user, force=False)
    assert calls["live"] == 2 and calls["scheduled"] == []
    assert out.refreshing is False

    # Potret melewati ambang segar: tetap tampil seketika,
    # penyegaran latar belakang dijadwalkan (bukan CLI sinkron).
    olt_service._interfaces_cache[42] = (
        ts, rows,
        at - timedelta(seconds=olt_service.INTERFACES_REFRESH_AFTER_S + 1))
    out = await olt_service.list_interfaces(None, 42, user, force=False)
    assert calls["live"] == 2
    assert calls["scheduled"] == [42]
    assert [row.name for row in out.items] == ["gei_1/1"]


# --- B133-1: bentuk statement lantai kapasitas ------------------------------

class _CapacityDb:
    """DB palsu: catat statement, jawab berurutan per panggilan."""

    def __init__(self, results):
        self.results = list(results)
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(str(stmt))
        return self.results.pop(0)


class _OneResult:
    def __init__(self, row):
        self._row = row

    def one(self):
        return self._row


async def test_capacity_floor_default_kunci_lalu_satu_agregat():
    pon = SimpleNamespace(id=9, slot=1, port=2, max_onus=None)
    # Panggilan 1: kunci FOR UPDATE (hasil diabaikan pemanggil).
    # Panggilan 2: pon_capacity_rows -> (pon, jumlah, max_index).
    db = _CapacityDb([object(), [(pon, 5, 100)]])
    with pytest.raises(ConflictError, match="PON 1/2"):
        await olt_service._check_pon_capacity_floor(
            db, Olt(id=1, max_onu_per_port=128), new_default=2)
    assert len(db.statements) == 2
    assert "FOR UPDATE" in db.statements[0]
    assert "pon_ports" in db.statements[0]
    assert "GROUP BY" in db.statements[1]


async def test_capacity_floor_default_lolos_tetap_dua_statement():
    pon = SimpleNamespace(id=9, slot=1, port=2, max_onus=None)
    db = _CapacityDb([object(), [(pon, 5, 100)]])
    await olt_service._check_pon_capacity_floor(
        db, Olt(id=1, max_onu_per_port=128), new_default=200)
    assert len(db.statements) == 2
    assert "FOR UPDATE" in db.statements[0]


async def test_capacity_floor_override_tetap_satu_statement():
    pon = SimpleNamespace(id=9, slot=1, port=2, max_onus=None)
    db = _CapacityDb([_OneResult((1, 100))])
    with pytest.raises(ConflictError, match=r"\(100\)"):
        await olt_service._check_pon_capacity_floor(
            db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=50)
    assert len(db.statements) == 1
    assert "FOR UPDATE" not in db.statements[0]
