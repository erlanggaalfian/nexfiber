"""Tes putaran 264 area E (kinerja) + F (tes).

E264-1: bulk resync_onu menilai PON penuh per item lewat
_reject_if_pon_full (satu count per ONU ber-index kosong atas
PON yang sama, sampai 200 statement untuk putusan identik).
Perbaikan: _pon_full_verdicts menilai semua PON target dalam
satu statement berkelompok sebelum loop bulk, pola potret
egress_provers/profiles yang sama; cabang resync menilai dari
peta itu tanpa query per item.

E264-2: _check_authorize memuat entitas Olt penuh tiga kali
(get_active, kunci try_lock_olt, baca ulang fresh_olt di bawah
kunci PON) padahal yang dibaca hanya keberadaan, is_active,
dan max_onu_per_port. Perbaikan: probe keberadaan ramping
exists_active, keadaan dari baris terkunci, dan baca ulang
ketiga dibuang (kunci FOR UPDATE baris OLT terpegang sampai
commit, jadi default kapasitas tidak bisa berubah di antara
kunci dan cek PON).

E264-3: probe keberadaan OLT `get_active(...) is None` di
daftar VLAN/profile, cek rujukan profile/splitter, dan
enqueue_sync memuat entitas Olt penuh (kredensial terenkripsi
+ JSONB) hanya untuk menjawab ada/tidak. Perbaikan: semua
probe itu memakai exists_active satu kolom yang sama.

F264-1: bentuk statement exists_active dan _pon_full_verdicts
dipaku tes supaya regresi ke entitas penuh / count per item
tertangkap.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError, NotFoundError
from app.repositories import olt_repo
from app.services import onu_service, speed_profile_service, vlan_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


class _CaptureDb:
    """Sesi fake penangkap statement scalar/execute."""

    def __init__(self, scalar_value=1, rows=()):
        self.scalar_value = scalar_value
        self.rows = list(rows)
        self.scalar_stmts = []
        self.execute_stmts = []

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_stmts.append(stmt)
        return self.scalar_value

    async def execute(self, stmt, *_a, **_kw):
        self.execute_stmts.append(stmt)
        return list(self.rows)


# --- F264-1 / E264-3: exists_active ramping -------------------------------


async def test_exists_active_hanya_kolom_id():
    db = _CaptureDb(scalar_value=7)
    assert await olt_repo.exists_active(db, 7, None) is True
    assert len(db.scalar_stmts) == 1
    sql = _sql(db.scalar_stmts[0])
    # Hanya olts.id yang dipilih: kredensial/JSONB tidak ikut.
    select_part = sql.split(" from ")[0]
    assert "olts.id" in select_part
    for banned in ("cli_password", "snmp_community", "cards",
                   "settings", "capabilities", "host"):
        assert banned not in select_part
    assert "deleted_at is null" in sql


async def test_exists_active_hilang_dan_scope():
    db = _CaptureDb(scalar_value=None)
    assert await olt_repo.exists_active(db, 7, None) is False
    # Scope non-superadmin ikut menyaring statement yang sama.
    db = _CaptureDb(scalar_value=7)
    assert await olt_repo.exists_active(db, 7, (3, 7)) is True
    assert "in" in _sql(db.scalar_stmts[0])


# --- E264-1: putusan PON penuh berkelompok --------------------------------


async def test_pon_full_verdicts_satu_statement():
    db = _CaptureDb(rows=[(9, 1, 1, 2, 2), (10, 1, 2, 128, 3),
                          (11, 1, 3, 0, 0), (12, 1, 4, 2, 1)])
    verdicts = await onu_service._pon_full_verdicts(db, {9, 10, 11, 12})
    assert verdicts == {9: (1, 1, 2), 11: (1, 3, 0)}
    assert len(db.execute_stmts) == 1
    sql = _sql(db.execute_stmts[0])
    assert "group by" in sql
    assert "coalesce" in sql
    assert "count" in sql


async def test_pon_full_verdicts_kosong_tanpa_statement():
    db = _CaptureDb()
    assert await onu_service._pon_full_verdicts(db, set()) == {}
    assert db.execute_stmts == []


class _ExplodingDb:
    async def get(self, *_a, **_kw):
        raise AssertionError("db.get per item tidak boleh jalan")

    async def scalar(self, *_a, **_kw):
        raise AssertionError("scalar per item tidak boleh jalan")

    async def execute(self, *_a, **_kw):
        raise AssertionError("execute per item tidak boleh jalan")


async def test_validate_resync_pon_full_dari_peta_tanpa_query():
    onu = SimpleNamespace(id=5, olt_id=1, pon_port_id=9, onu_index=None,
                          vlan_id=None, serial_number="HWTC26400001",
                          config_state="failed", splitter_id=None)
    with pytest.raises(ConflictError, match="is full \\(capacity 2\\)"):
        await onu_service._validate_job_payload(
            _ExplodingDb(), onu, "resync_onu", {},
            pon_full={9: (1, 1, 2)})
    # PON tidak penuh (peta kosong): lolos tanpa menyentuh DB.
    await onu_service._validate_job_payload(
        _ExplodingDb(), onu, "resync_onu", {}, pon_full={})


async def test_bulk_resync_pon_penuh_satu_statement(monkeypatch):
    from app.repositories.onu_repo import EnqueueTarget

    targets = {}
    for n in (1, 2, 3):
        serial = f"HWTC2640000{n}"
        targets[serial] = EnqueueTarget(
            id=n, olt_id=1, pon_port_id=9, onu_index=None,
            config_state="failed", vlan_id=None,
            serial_number=serial, splitter_id=None)
    targets["HWTC26400009"] = EnqueueTarget(
        id=9, olt_id=1, pon_port_id=9, onu_index=1,
        config_state="success", vlan_id=None,
        serial_number="HWTC26400009", splitter_id=None)

    async def fake_resolve(_db, _serials, _user):
        return targets, set()

    async def fake_states(_db, _olt_ids):
        return {1: (True, None)}

    job_ids = iter((101, 102, 103))

    async def fake_enqueue(_db, _job_type, **_kw):
        return SimpleNamespace(id=next(job_ids))

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)

    class _Db:
        def __init__(self):
            self.execute_calls = 0
            self.commit = AsyncMock()
            self.rollback = AsyncMock()

        async def execute(self, _stmt, *_a, **_kw):
            self.execute_calls += 1
            return [(9, 1, 1, 2, 2)]

        async def get(self, *_a, **_kw):
            raise AssertionError("db.get per item tidak boleh jalan")

        async def scalar(self, *_a, **_kw):
            raise AssertionError("count per item tidak boleh jalan")

        def expunge_all(self):
            pass

    db = _Db()
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    results = await onu_service.enqueue_bulk(
        db, ["HWTC26400001", "HWTC26400002", "HWTC26400003",
             "HWTC26400009"], "resync_onu", user)
    by_serial = {r["serial_number"]: r for r in results}
    for n in (1, 2, 3):
        assert by_serial[f"HWTC2640000{n}"]["job_id"] is None
        assert "is full" in by_serial[f"HWTC2640000{n}"]["error"]
    # ONU ber-index di PON penuh yang sama tetap antre.
    assert by_serial["HWTC26400009"]["job_id"] == 101
    # Tiga item ber-index kosong dinilai dari satu statement.
    assert db.execute_calls == 1


# --- E264-2: authorize tanpa muat OLT penuh berulang ----------------------


def _authorize_fakes264(monkeypatch, *, locked, pon=None, claimed=0):
    async def fake_exists(_db, _olt_id, _scope):
        return True

    async def fake_get_active(*_a, **_kw):
        raise AssertionError("get_active entitas penuh tidak boleh jalan")

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return locked, True

    async def fake_pending(_db, _olt_id, _serial):
        return SimpleNamespace(pon_port_id=9)

    async def fake_false(*_a, **_kw):
        return False

    monkeypatch.setattr(onu_service.olt_repo, "exists_active", fake_exists)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists)
    monkeypatch.setattr(onu_service.olt_repo, "get_active", fake_get_active)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", fake_try_lock)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", fake_pending)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_false)

    class _Db:
        def __init__(self):
            self.scalar_sql = []

        async def scalar(self, stmt, *_a, **_kw):
            sql = _sql(stmt)
            self.scalar_sql.append(sql)
            if "pon_ports" in sql:
                return pon
            if "count" in sql:
                return claimed
            return None

        async def get(self, *_a, **_kw):
            return None

    return _Db()


def _authorize_body264(**overrides):
    from app.schemas.onu import AuthorizeBody

    values = {"olt_id": 1, "serial_number": "HWTC26400001",
              "customer_id": "CUST264", "customer_name": "Customer"}
    values.update(overrides)
    return AuthorizeBody(**values)


async def test_authorize_kapasitas_dari_baris_terkunci(monkeypatch):
    locked = SimpleNamespace(id=1, is_active=True, deleted_at=None,
                             max_onu_per_port=2)
    pon = SimpleNamespace(id=9, olt_id=1, slot=1, port=1, max_onus=None)
    db = _authorize_fakes264(monkeypatch, locked=locked, pon=pon,
                             claimed=2)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ConflictError, match="is full"):
        await onu_service._check_authorize(db, _authorize_body264(), user)
    # Tidak ada baca ulang entitas olts sesudah kunci PON:
    # statement scalar ber-olts selain count klaim tidak ada.
    olt_reads = [s for s in db.scalar_sql
                 if "from olts" in s and "count" not in s]
    assert olt_reads == []


async def test_authorize_olt_tidak_ada_404_dari_probe(monkeypatch):
    async def fake_exists(_db, _olt_id, _scope):
        return False

    async def fake_try_lock(*_a, **_kw):
        raise AssertionError("kunci tidak boleh dicoba sesudah 404 probe")

    monkeypatch.setattr(onu_service.olt_repo, "exists_active", fake_exists)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", fake_try_lock)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(NotFoundError):
        await onu_service._check_authorize(
            _ExplodingDb(), _authorize_body264(), user)


async def test_authorize_locked_is_active_korup_409(monkeypatch):
    locked = SimpleNamespace(id=1, is_active=None, deleted_at=None,
                             max_onu_per_port=128)
    db = _authorize_fakes264(monkeypatch, locked=locked)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ConflictError, match="inactive"):
        await onu_service._check_authorize(db, _authorize_body264(), user)


# --- E264-3: probe daftar/rujukan memakai exists_active -------------------


async def test_list_vlans_probe_exists_active(monkeypatch):
    async def fake_get_active(*_a, **_kw):
        raise AssertionError("get_active tidak boleh jalan")

    monkeypatch.setattr(vlan_service.olt_repo, "get_active",
                        fake_get_active)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = _CaptureDb(scalar_value=None)
    with pytest.raises(NotFoundError):
        (await vlan_service.list_vlans_page(db, 7, user))[0]
    assert len(db.scalar_stmts) == 1
    assert "olts.id" in _sql(db.scalar_stmts[0]).split(" from ")[0]


async def test_speed_profile_check_refs_probe_exists_active(monkeypatch):
    async def fake_get_active(*_a, **_kw):
        raise AssertionError("get_active tidak boleh jalan")

    async def fake_exists(_db, _olt_id, _scope):
        return False

    monkeypatch.setattr(speed_profile_service.olt_repo, "get_active",
                        fake_get_active)
    # Putaran 298: _check_refs memakai exists_active_share.
    monkeypatch.setattr(speed_profile_service.olt_repo,
                        "exists_active_share", fake_exists)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(NotFoundError):
        await speed_profile_service._check_refs(
            _ExplodingDb(), 7, None, user)
