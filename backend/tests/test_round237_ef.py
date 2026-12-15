"""Putaran 237 backend (rotasi E kinerja + F tes).

E237-1: tick pemajuan rantai onboarding (tiap 5 seconds) memuat
        SEMUA kunci rantai yang pernah ada, termasuk rantai
        terminal success/failed yang record-nya dipertahankan
        for tampilan sync-status. Untuk tiap kunci tick
        membuka sesi, mengambil kunci baris OLT FOR UPDATE +
        kunci advisory rantai, membaca record, lalu commit
        kosong. Produksi 2026-12-09: 5 rantai terminal, 0 aktif
        — sekitar 103 ribu siklus sesi+kunci per hari untuk
        is not memajukan apa pun, dan kunci baris OLT-nya ikut
        bersaing dengan fase tulis sinkron yang memegang baris
        yang sama. Perbaikan: query kunci menyaring state aktif
        (pending/running) di SQL lewat value->>'state'; record
        terminal/korup is not pernah dimajukan tick (advance_chain
        memang menjawab tanpa aksi for keduanya), jadi hasil
        tick is not berubah. Awalan kunci memakai startswith
        ter-escape: LIKE lama membiarkan '_' on 'olt_sync:'
        menjadi wildcard sehingga kunci asing 'olt-sync:5'
        ikut termuat dan dicatat peringatan tiap tick.

E237-2: onu_repo.management_vlan_numbers menjanjikan "satu
        query ramping tiga kolom" di docstring-nya sejak
        putaran 232, tetapi kodenya select(Vlan) entitas penuh:
        tiap panggilan (sinkron inventaris, refresh-ip, sinkron
        WAN, TR-069) menghidrasi seluruh baris master VLAN
        global+OLT ke identity map only for membaca
        (vlan_id, olt_id, type). Perbaikan: proyeksi tiga kolom
        itu; hasil klasifikasi presedensi is not berubah
        (management_numbers_from_types satu definisi).

F237-1: tes transport rusak after timeout (test_round14)
        menutup dengan sleep tetap 0,6 seconds tanpa asersi
        sesudahnya. Diganti penantian event thread perintah
        lambat (pola putaran 234) plus asersi penyelesaian
        telat is not menghidupkan sesi lagi dan koneksi lama
        benar terputus. Tesnya sendiri di berkas round14;
        berkas ini only mencatat alasannya.
"""

from types import SimpleNamespace

import pytest

from app.services import olt_onboarding

# --- E237-1: query kunci rantai hanya state aktif ---------------------------


def test_stmt_kunci_rantai_menyaring_state_aktif():
    from sqlalchemy.dialects import postgresql

    stmt = olt_onboarding._active_chain_keys_stmt()
    compiled = stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True})
    sql = str(compiled)
    # State dibaca dari JSONB dan dibatasi dua state aktif.
    assert "->>" in sql and "'state'" in sql
    assert "'pending'" in sql and "'running'" in sql
    assert "'success'" not in sql and "'failed'" not in sql
    # Awalan ter-escape: '_' pada olt_sync: bukan wildcard LIKE.
    assert "ESCAPE" in sql.upper()
    assert "olt/_sync:" in sql


async def _db_up() -> bool:
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_stmt_kunci_rantai_db_hanya_aktif():
    """Di DB nyata: rantai terminal, record berstate korup, dan
    kunci asing berawalan mirip is not ikut termuat tick; rantai
    pending/running tetap termuat."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import uuid

    from sqlalchemy import delete

    from app.core.db import SessionLocal
    from app.models.setting import Setting

    base = 900_000 + int(uuid.uuid4().hex[:4], 16)
    keys = {
        f"olt_sync:{base}": {"state": "success", "stages": []},
        f"olt_sync:{base + 1}": {"state": "failed", "stages": []},
        f"olt_sync:{base + 2}": {"state": "running", "stages": []},
        f"olt_sync:{base + 3}": {"state": "pending", "stages": []},
        f"olt_sync:{base + 4}": {"state": ["running"], "stages": []},
        f"olt-sync:{base + 5}": {"state": "running", "stages": []},
    }
    try:
        async with SessionLocal() as db:
            for key, value in keys.items():
                db.add(Setting(key=key, value=value))
            await db.commit()
        async with SessionLocal() as db:
            found = set((await db.execute(
                olt_onboarding._active_chain_keys_stmt())).scalars())
        assert f"olt_sync:{base + 2}" in found
        assert f"olt_sync:{base + 3}" in found
        assert f"olt_sync:{base}" not in found
        assert f"olt_sync:{base + 1}" not in found
        assert f"olt_sync:{base + 4}" not in found
        assert f"olt-sync:{base + 5}" not in found
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Setting).where(
                Setting.key.in_(list(keys))))
            await db.commit()


# --- E237-2: proyeksi tiga kolom management_vlan_numbers --------------------


class _CaptureDb:
    """Sesi palsu penangkap statement: mengembalikan baris
    (vlan_id, olt_id, type) seperti hasil proyeksi."""

    def __init__(self, rows):
        self.rows = rows
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return self.rows


@pytest.mark.asyncio
async def test_management_vlan_numbers_proyeksi_tiga_kolom():
    from sqlalchemy.dialects import postgresql

    from app.repositories import onu_repo

    rows = [
        SimpleNamespace(vlan_id=100, olt_id=None, type="management"),
        SimpleNamespace(vlan_id=100, olt_id=7, type="internet"),
        SimpleNamespace(vlan_id=200, olt_id=7, type="management"),
        SimpleNamespace(vlan_id=300, olt_id=None, type="management"),
        SimpleNamespace(vlan_id=400, olt_id=9, type="management"),
    ]
    db = _CaptureDb(rows)
    numbers = await onu_repo.management_vlan_numbers(db, 7)
    # Presedensi putaran 232 tidak berubah: 100 ditimpa baris
    # OLT ini, 400 milik OLT lain diabaikan.
    assert numbers == {200, 300}
    sql = str(db.stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    select_part = sql.split("FROM")[0]
    assert "vlans.vlan_id" in select_part
    assert "vlans.olt_id" in select_part
    assert "vlans.type" in select_part
    # Kolom entitas lain tidak ikut menyeberang.
    assert "vlans.name" not in select_part
    assert "vlans.description" not in select_part
    assert "vlans.created_at" not in select_part
