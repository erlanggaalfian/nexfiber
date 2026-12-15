"""Putaran 304 backend (rotasi A API + B lapisan data).

A304-1 (sisa C303-2): seed SSE menekan event terminal sesudah
putus >120 detik. Frontend (lib/jobs.ts) tidak menginvalidasi
query saat onopen, jadi job yang selesai selama koneksi putus
lebih dari STREAM_SEED_GRACE tidak pernah ter-yield sesudah
sambung ulang: tampilan basi dan toast hasil job hilang.
Perbaikan: kandidat seed berstatus terminal selalu di-yield
(kandidat sudah terbatas jendela overlap 35 menit; yield
ekstra hanya invalidasi duplikat yang tidak berbahaya).

B304-1 (sisa D303-8): device ACS ber-id >100 karakter tidak
pernah terikat (kolom String(100) + gerbang len<=100 di tiga
jalur binding tr069_service) sehingga panel mengandalkan
pencarian serial mahal tiap buka dan cleanup yatim tidak
pernah menemukan record-nya lewat binding. Perbaikan:
kolom dilebarkan ke 255 (migrasi e2130a000065) dan gerbang
memakai konstanta yang sama dengan lebar kolom.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.models.onu import Onu
from app.services import job_service


def _seed_job(**over):
    base = dict(
        status="success",
        finished_at=datetime(2026, 12, 11, 0, 0, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 0, 30, tzinfo=UTC))
    base.update(over)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------- A304-1

def test_a304_1_seed_terminal_selesai_saat_putus_di_yield():
    # Koneksi putus 10 menit: job selesai 00:05, stream baru
    # mulai 00:12 sehingga seed_before = 00:10. Kode lama
    # menandai baris ini terkirim tanpa yield; klien yang
    # tersambung ulang tidak pernah tahu job selesai.
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    job = _seed_job(
        finished_at=datetime(2026, 12, 11, 0, 5, tzinfo=UTC),
        updated_at=datetime(2026, 12, 11, 0, 4, 50, tzinfo=UTC))
    assert job_service._seed_yields_terminal(job, seed_before)


def test_a304_1_seed_terminal_tanpa_finished_di_yield():
    # Baris terminal warisan tanpa finished_at tetap fakta
    # akhir yang harus sampai ke klien yang tersambung ulang.
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    job = _seed_job(finished_at=None)
    assert job_service._seed_yields_terminal(job, seed_before)


def test_a304_1_seed_nonterminal_tetap_ditandai():
    # Job berjalan/pending tetap ditandai tanpa yield: transisi
    # berikutnya mengubah updated_at dan ter-stream normal.
    seed_before = datetime(2026, 12, 11, 0, 10, tzinfo=UTC)
    for status in ("pending", "running"):
        job = _seed_job(status=status, finished_at=None)
        assert not job_service._seed_yields_terminal(job, seed_before)


# ---------------------------------------------------------------- B304-1

def test_b304_1_kolom_genieacs_device_id_255():
    column = Onu.__table__.c.genieacs_device_id
    assert column.type.length == 255


def test_b304_1_gerbang_binding_selebar_kolom():
    from app.models.onu import GENIEACS_DEVICE_ID_MAX_LEN
    from app.services import tr069_service

    # Id ACS 150 karakter (product class + serial panjang)
    # harus lolos gerbang binding; konstanta gerbang adalah
    # konstanta yang sama dengan lebar kolom.
    assert GENIEACS_DEVICE_ID_MAX_LEN == 255
    assert tr069_service.GENIEACS_DEVICE_ID_MAX_LEN == 255
    assert len("x" * 150) <= GENIEACS_DEVICE_ID_MAX_LEN


def test_b304_1_migrasi_065_satu_head():
    import pathlib
    import re

    versions = pathlib.Path("alembic/versions")
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
        down = re.search(
            r'^down_revision\s*(?::[^\n=]*)?=\s*(?:"([^"]+)"|None|\(([^)]*)\))',
            text, re.M)
        if rev:
            single = down.group(1) if down else None
            revisions[rev.group(1)] = single
            if single:
                downs.add(single)
            if down and down.group(2):
                downs.update(re.findall(r'"([^"]+)"', down.group(2)))
    heads = sorted(set(revisions) - downs)
    assert heads == ["e2130a000085"]  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000065"] == "e2130a000064"


# ---------------------------------------------------------------- A304-2

@pytest.fixture
async def client304():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


async def test_a304_2_body_raksasa_rute_tanpa_body_413(client304):
    # UnexpectedBodyMiddleware berjalan di luar
    # BodySizeLimitMiddleware dan dulu membaca seluruh body
    # tanpa plafon: body 3 MB dijawab 422 sesudah dibuffer
    # utuh, batas 2 MB tidak pernah bekerja di jalur ini.
    r = await client304.post(
        "/api/olts/1/test", content=b"x" * (3 * 1024 * 1024),
        headers={"Authorization": "Bearer x",
                 "Content-Type": "application/json"})
    assert r.status_code == 413


async def test_a304_2_body_kecil_rute_tanpa_body_tetap_422(client304):
    r = await client304.post(
        "/api/olts/1/test", content=b'{"serial_number": "LAIN"}',
        headers={"Authorization": "Bearer x",
                 "Content-Type": "application/json"})
    assert r.status_code == 422
    assert "not accepted" in r.json()["detail"]


# ---------------------------------------------------------------- A304-3

def test_a304_3_patch_vpn_settings_tidak_tertelan_tunnel_id():
    from starlette.routing import Match

    from app.main import app
    from app.routers.vpn import put_settings

    scope = {"type": "http", "method": "PATCH",
             "path": "/api/settings/vpn-tunnels/settings",
             "headers": []}
    matched = None
    for route in app.routes:
        match, _child = route.matches(scope)
        if match == Match.FULL:
            matched = route
            break
    assert matched is not None
    assert matched.endpoint is put_settings


# ---------------------------------------------------------------- A304-4

class _PoolDb:
    def __init__(self, rows):
        self._rows = rows
        self.calls = 0

    async def execute(self, _stmt, *_a, **_k):
        self.calls += 1
        if self.calls == 1:
            return []
        return list(self._rows)


@pytest.mark.asyncio
async def test_a304_4_pool_global_vs_per_olt_tumpang_tindih_ditolak():
    from app.core.exceptions import ConflictError
    from app.services import network_master_service as nms

    # Pool global 10.111.199.0/24 ada; pool per-OLT di
    # dalamnya berbagi domain alokasi yang sama (pool global
    # menghitung pemakaian se-armada) sehingga harus ditolak.
    db = _PoolDb([(1, "global-mgmt", "10.111.199.0/24",
                   "management", None)])
    with pytest.raises(ConflictError):
        await nms._check_pool_overlap(
            db, kind="management", cidr="10.111.199.128/25",
            olt_id=7)


@pytest.mark.asyncio
async def test_a304_4_pool_per_olt_beda_olt_tetap_boleh():
    from app.services import network_master_service as nms

    # Pasangan per-OLT beda OLT tetap tidak dibandingkan:
    # domain alokasinya memang terpisah per OLT.
    db = _PoolDb([(1, "wng-mgmt", "10.111.199.0/24",
                   "management", 3)])
    await nms._check_pool_overlap(
        db, kind="management", cidr="10.111.199.128/25", olt_id=7)


# ---------------------------------------------------------------- A304-5

def test_a304_5_bool_query_ketat_hanya_true_false():
    from pydantic import TypeAdapter, ValidationError

    from app.schemas.base import StrictBoolQuery, parse_bool_query

    adapter = TypeAdapter(StrictBoolQuery)
    assert parse_bool_query(adapter.validate_python("true")) is True
    assert parse_bool_query(adapter.validate_python("false")) is False
    assert parse_bool_query(None) is None
    for bad in ("on", "yes", "1", "t", "y", "0", "no", 1, 0, True):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


async def test_a304_5_confirm_on_ditolak_422(client304):
    # Gerbang konfirmasi hapus ONU tidak boleh lolos oleh
    # koersi longgar confirm=on; nilai asing dijawab 422
    # sebelum handler berjalan.
    from app.core.db import get_db
    from app.core.deps import get_current_user
    from app.main import app

    async def _fake_db():
        yield SimpleNamespace()

    user = SimpleNamespace(
        id=1, username="op304", full_name="Op 304",
        role="superadmin", admin_id=None, password_hash="hash304",
        must_change_password=False)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    try:
        r = await client304.delete(
            "/api/onus/ZTEG12345678?confirm=on",
            headers={"Authorization": "Bearer x"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
    assert r.status_code == 422


# ---------------------------------------------------------------- B304-2

@pytest.mark.asyncio
async def test_b304_2_lock_timeout_tidak_meracuni_transaksi():
    import asyncpg.exceptions
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import DBAPIError

    from app.core.exceptions import ConflictError
    from app.services import job_service

    class _Db:
        """Sesi fake bersemantik Postgres: galat 55P03 di luar
        savepoint meracuni transaksi; rollback savepoint
        memulihkannya."""

        def __init__(self):
            self.poisoned = False
            self.in_savepoint = False
            self.statements = []

        @asynccontextmanager
        async def begin_nested(self):
            self.in_savepoint = True
            try:
                yield
            except BaseException:
                self.poisoned = False
                raise
            finally:
                self.in_savepoint = False

        async def execute(self, stmt, *_a, **_kw):
            sql = str(stmt)
            self.statements.append(sql)
            if self.poisoned:
                raise RuntimeError("PendingRollbackError")
            if "pg_advisory_xact_lock" in sql:
                self.poisoned = True
                raise DBAPIError(
                    sql, {},
                    asyncpg.exceptions.LockNotAvailableError("sibuk"))
            return None

    db = _Db()
    with pytest.raises(ConflictError):
        await job_service._bounded_xact_lock(db, "kunci-304")
    # Pemanggil penangkap ConflictError (trigger job OLT, push
    # VLAN, onboarding) langsung query lagi pada sesi yang
    # sama: sesi harus pulih, bukan PendingRollbackError.
    await db.execute("SELECT 1")
    assert db.statements[-1] == "SELECT 1"


# ---------------------------------------------------------------- B304-3

def test_b304_3_direction_asing_tidak_menjatuhkan_bacaan():
    from app.schemas.onu import SpeedProfileOut
    from app.schemas.speed_profile import SpeedProfileRow
    from app.services.speed_profile_service import strip_device_suffix

    # Skenario TolerantEnum: nilai direction baru tertulis
    # lalu kode di-rollback; bacaan tidak boleh 500.
    row = SpeedProfileRow(
        id=1, name="PAKET20", direction="both", speed_kbps=20480,
        olt_id=None, device_profile_id=None, vlan_db_id=None,
        vlan_id=None,
        vlan_name=None, olt_name=None, description=None,
        is_active=True, onu_count=0)
    assert row.direction == "both"
    out = SpeedProfileOut(
        id=1, name="PAKET20", direction="both", speed_kbps=20480,
        olt_id=None, device_profile_id=None)
    assert out.direction == "both"
    assert strip_device_suffix("PAKET20-UP", "both") == "PAKET20-UP"


# ---------------------------------------------------------------- B304-4

@pytest.mark.asyncio
async def test_b304_4_kunci_baris_onu_mereset_lock_timeout():
    from app.services import onu_action_service as oas

    statements = []
    sentinel_row = SimpleNamespace(id=7)

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            statements.append(str(stmt))
            return None

        async def scalar(self, _stmt, *_a, **_kw):
            return sentinel_row

    row = await oas._lock_onu_row(_Db(), 7, attempts=1)
    assert row is sentinel_row
    # lock_timeout 5 detik hanya untuk percobaan kunci;
    # pernyataan berikutnya dalam transaksi yang sama tidak
    # boleh ikut terbatasi.
    assert statements[-1] == "SET LOCAL lock_timeout = '0'"
