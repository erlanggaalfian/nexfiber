"""Putaran 225 (rotasi E kinerja + F tes).

E225-1: larik armada seri Graph Data (_fleet_arrays) membaca
(created_at, deleted_at) seluruh cakupan seri. Tanpa INCLUDE
kedua kolom itu on indeks mana pun, sapuan cakupan penuh
adalah seq scan heap onus yang membengkak (terukur produksi
2026-12-09: 18.469 halaman, 17.717 halaman terbaca dari disk
pada tiap cache miss armada, 113 ms, dibayar penghangat seri
tiap siklus 30 seconds). ix_onus_olt_id_all kini meng-INCLUDE
created_at/deleted_at (migrasi e2130a000043) sehingga sapuan
armada dijawab index-only; konsumen lama indeks itu (daftar
id per OLT) is not berubah karena INCLUDE is not ikut urutan.

F225-1: reset cache modul terpusat (conftest) melewatkan
keadaan modul yang selama ini only dibersihkan fixture
per-berkas: cooldown uji koneksi OLT (_test_conn_locks,
_test_conn_failure_at), penanda penyegaran uplink
(_interfaces_refreshing, _interfaces_tasks), klien HTTP
bersama GenieACS (_shared_clients, _closing_clients), dan
cap sapuan penghitung gagal login (_last_full_prune).
Kegagalan uji koneksi on satu tes membuat tes berikutnya
berkunci sama dijawab 429 selama sisa jendela 30 secondsnya,
dan penanda refreshing yang tertinggal loop tertutup membuat
penyegaran uplink tes berikutnya is not pernah dijadwalkan.
"""

import asyncio
import pathlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.services import graph_data_service as gd

BACKEND = pathlib.Path(__file__).resolve().parent.parent


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")
        return True
    except Exception:
        return False


# ------------------------------------------------- E225-1: indeks penutup armada

def test_e225_indeks_armada_meng_include_kolom_sapuan():
    index = next(
        ix for ix in Onu.__table__.indexes
        if ix.name == "ix_onus_olt_id_all")
    assert [c.name for c in index.columns] == ["olt_id", "id"]
    include = index.dialect_options["postgresql"].get("include") or []
    # pon_port_id ikut INCLUDE sejak putaran 325 B325-3
    # (legacy_ids seri PON); kolom sapuan armada tetap
    # tercakup seluruhnya.
    assert set(include) == {"created_at", "deleted_at",
                            "pon_port_id"}


def test_e225_kolom_sapuan_armada_subset_indeks():
    """Kolom yang dipilih _fleet_arrays must be persis kolom
    yang dicakup indeks: kolom tambahan apa pun mengembalikan
    sapuan ke heap."""
    import inspect

    source = inspect.getsource(gd._fleet_arrays)
    assert "select(Onu.created_at, Onu.deleted_at)" in source
    index = next(
        ix for ix in Onu.__table__.indexes
        if ix.name == "ix_onus_olt_id_all")
    covered = {c.name for c in index.columns} | set(
        index.dialect_options["postgresql"].get("include") or [])
    assert {"created_at", "deleted_at"} <= covered


def test_e225_migrasi_043_satu_head_dari_042():
    import re

    revisions, downs = {}, set()
    for path in (BACKEND / "alembic" / "versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^\n]*=\s*["\']([^"\']+)',
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000043"] == "e2130a000042"
    migration = (BACKEND / "alembic" / "versions" /
                 "e2130a000043_onus_olt_id_all_fleet_include.py")
    text = migration.read_text()
    assert 'postgresql_include=["created_at", "deleted_at"]' in text
    # Downgrade memulihkan bentuk indeks lama persis.
    assert 'op.create_index("ix_onus_olt_id_all", "onus", ["olt_id", "id"])' \
        in text


async def test_e225_larik_armada_db():
    """Larik armada dari DB nyata: total aktif, created_none,
    dan daftar terurut sama dengan baris yang ditanam."""
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"r225-{tag}", full_name="R225",
                     password_hash="x", role="admin", is_active=True)
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"OLT-R225-{tag}", host="192.0.2.1", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        now = datetime.now(UTC)
        born = now - timedelta(days=2)
        gone = now - timedelta(days=1)
        made = []
        for i in range(3):
            onu = Onu(serial_number=f"R225{tag}{i}", olt_id=olt.id,
                      pon_port_id=pon.id, onu_index=i + 1,
                      status="online", config_state="success",
                      created_at=born + timedelta(hours=i),
                      deleted_at=gone if i == 2 else None)
            db.add(onu)
            made.append(onu)
        await db.flush()
        ids = [o.id for o in made]
        created_none, created_sorted, deleted_sorted, total = \
            await gd._fleet_arrays(db, ids)
        assert created_none == 0
        assert created_sorted == sorted(
            born + timedelta(hours=i) for i in range(3))
        assert deleted_sorted == [gone]
        assert total == 2
        # Cakupan kosong tetap nol tanpa sapuan.
        assert await gd._fleet_arrays(db, []) == (0, [], [], 0)
        await db.rollback()


# ------------------------------------------------- F225-1: reset keadaan modul

def test_f225_reset_mengosongkan_cooldown_uji_koneksi():
    from conftest import reset_module_caches

    from app.services import olt_service

    key = (7, "192.0.2.9", 161, "2c")
    olt_service._test_conn_failure_at[key] = 123.0
    olt_service._test_conn_locks[("192.0.2.9", 161, "2c")] = \
        asyncio.Lock()
    reset_module_caches()
    assert olt_service._test_conn_failure_at == {}
    assert olt_service._test_conn_locks == {}


def test_f225_reset_mengosongkan_penanda_refreshing_uplink():
    from conftest import reset_module_caches

    from app.services import olt_service

    olt_service._interfaces_refreshing.add(4242)

    async def _tidur():
        await asyncio.sleep(60)

    async def _buat_tugas():
        return asyncio.create_task(_tidur())

    task = asyncio.run(_buat_tugas())
    olt_service._interfaces_tasks.add(task)
    reset_module_caches()
    assert olt_service._interfaces_refreshing == set()
    assert olt_service._interfaces_tasks == set()
    # Penanda kosong berarti penyegaran OLT yang sama boleh
    # dijadwalkan lagi (bentuk lama menjawab False selamanya).
    assert 4242 not in olt_service._interfaces_refreshing


def test_f225_reset_mengosongkan_klien_bersama_genieacs_dan_cap_login():
    from conftest import reset_module_caches

    from app.services import auth_service, genieacs_service

    genieacs_service._shared_clients[("http://x", None)] = (None, None)
    auth_service._last_full_prune = 999.0
    reset_module_caches()
    assert genieacs_service._shared_clients == {}
    assert genieacs_service._closing_clients == set()
    assert auth_service._last_full_prune == 0.0
