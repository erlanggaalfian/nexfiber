"""Putaran 186 (rotasi backend E kinerja + F tes).

- E186-1: seri signal bucket 240 (1w) dari tingkat kasar tanpa
  tingkat dalam. Rollup signal tepat satu baris per (ONU, bucket
  240) (recompute kasar signal mengelompokkan (onu, bucket),
  slot/port NULL, indeks unik nulls-not-distinct), dan tiga
  bagian jalur kasar saling lepas on (bucket, ONU), jadi
  pengelompokan tingkat dalam kasar dan pengelompokan ulang
  gabungan keduanya identitas. Baris kasar signal kini masuk
  tingkat luar apa adanya (cermin pengecualian signal 30-minute time limit
  putaran 117 E). Invarian: baris seri identik dengan jalur
  halus/hibrida, termasuk tepi kiri tak selaras dan ONU tak
  tercakup.
- F186-1: impor tests.conftest on test_round183_ef gagal
  ModuleNotFoundError (tests/ not paket; conftest terimpor
  sebagai modul tingkat atas lewat pythonpath "tests").
  Diperbaiki ke bentuk kanonis "from conftest import ...";
  tes penjaga di sini menolak bentuk paket itu di berkas tes
  mana pun supaya kelas kegagalan ini is not kembali.

DB nyata, skip bila Postgres mati (pola test_round183_ef.py).
Semua baris bertanda tag acak dan dibersihkan sendiri.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuGraphRollupCoarse,
    OnuSignalHistory,
    OnuTrafficHistory,
)
from app.models.user import User
from app.services import graph_data_service as svc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _assert_rows_equal(expected, actual):
    assert len(expected) == len(actual)
    for exp, act in zip(expected, actual):
        assert exp[0] == act[0]
        assert exp[3] == act[3]
        assert exp[4] == act[4]
        for a, b in ((exp[1], act[1]), (exp[2], act[2])):
            if a is None:
                assert b is None
            else:
                assert float(a) == pytest.approx(float(b), rel=1e-9)


async def _seed(tag: str):
    """Admin + OLT + 1 PON + 3 ONU; signal per jam 50 jam untuk
    ONU A dan B (Rx berbeda per ONU dan per jam, satu jam tanpa
    bacaan sah supaya bucket n=0 ikut teruji). ONU C tanpa
    sampel sampai tes tak tercakup menambahkannya."""
    base = svc._floor_coarse(datetime.now(UTC) - timedelta(days=3))
    async with SessionLocal() as db:
        admin = User(username=f"r186_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r186_{tag}", host="192.0.2.186", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=32000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in (1, 2, 3):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R186{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        for idx, onu in enumerate(onus[:2]):
            for hour in range(50):
                # Jam 9: sampel ada tetapi tanpa bacaan sah
                # (bucket tetap ada dengan n=0 pada rollup).
                rx = None if hour == 9 else -20.0 - idx - hour * 0.01
                db.add(OnuSignalHistory(
                    onu_id=onu.id, status="online",
                    rx_power_dbm=rx,
                    olt_rx_power_dbm=None if rx is None else rx - 3.0,
                    sampled_at=base + timedelta(hours=hour)))
        await db.commit()
    return admin, olt, onus, base


async def _cleanup(admin, olt, onus):
    async with SessionLocal() as db:
        onu_ids = [o.id for o in onus]
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == admin.id))
        await db.execute(delete(OnuGraphRollupCoarse).where(
            OnuGraphRollupCoarse.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


# --- E186-1: bentuk statement -----------------------------------------------

def test_coarse_signal_rows_stmt_tanpa_group_by():
    start = datetime(2026, 12, 5, 10, 17, tzinfo=UTC)
    end = start + timedelta(days=7)
    sql = str(svc._coarse_signal_rows_stmt(
        None, start, end, [1, 2]).compile(dialect=postgresql.dialect()))
    assert "GROUP BY" not in sql.upper()
    assert "onu_graph_rollup_coarse" in sql
    # Bentuk terkelompok lama tetap untuk traffic/720: tingkat
    # dalam kasar mengelompokkan per (bucket, ONU).
    grouped = str(svc._coarse_inner_stmt(
        None, "traffic", start, end, [1, 2], 240).compile(
            dialect=postgresql.dialect()))
    assert "GROUP BY" in grouped.upper()


# --- E186-1: kesetaraan jalur langsung dan halus/hibrida ---------------------

async def test_signal_240_direct_equal_fine_and_hybrid():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await svc.recompute_rollup(
                db, base, base + timedelta(hours=50), onu_ids=onu_ids)
            await svc.recompute_coarse_rollup(
                db, base, base + timedelta(hours=50), onu_ids=onu_ids)
            await db.commit()
            end = base + timedelta(hours=50)
            # Awal tak selaras: tepi kiri halus ikut jalur langsung.
            start = base + timedelta(minutes=70)
            fine = await svc._series_rows_rollup(
                db, "signal", start, end, onu_ids, 240)
            direct = await svc._series_rows_coarse(
                db, "signal", start, end, onu_ids, 240, [])
            _assert_rows_equal(fine, direct)
            # Awal selaras bucket kasar: tanpa bagian tepi kiri.
            fine_aligned = await svc._series_rows_rollup(
                db, "signal", base, end, onu_ids, 240)
            direct_aligned = await svc._series_rows_coarse(
                db, "signal", base, end, onu_ids, 240, [])
            _assert_rows_equal(fine_aligned, direct_aligned)
            # ONU C bersampel signal tanpa baris rollup: bagian
            # mentah tak tercakup bergabung tanpa menghitung ONU
            # mana pun dua kali pada bucket yang sama.
            onu_c = onus[2]
            for hour in range(20):
                db.add(OnuSignalHistory(
                    onu_id=onu_c.id, status="online",
                    rx_power_dbm=-26.0 - hour * 0.02,
                    olt_rx_power_dbm=-29.0,
                    sampled_at=base + timedelta(hours=hour)))
            await db.commit()
            hybrid = await svc._series_rows_hybrid(
                db, "signal", start, end, onu_ids, 240, [onu_c.id])
            direct_uncovered = await svc._series_rows_coarse(
                db, "signal", start, end, onu_ids, 240, [onu_c.id])
            _assert_rows_equal(hybrid, direct_uncovered)
            # Bucket 720 signal tetap bentuk terkelompok dan
            # setara jalur halus (jalur langsung tidak melebar).
            fine_720 = await svc._series_rows_rollup(
                db, "signal", start, end, onu_ids, 720)
            coarse_720 = await svc._series_rows_coarse(
                db, "signal", start, end, onu_ids, 720, [])
            _assert_rows_equal(fine_720, coarse_720)
    finally:
        await _cleanup(admin, olt, onus)


# --- F186-1: impor conftest kanonis ------------------------------------------

def test_conftest_terimpor_sebagai_modul_tingkat_atas():
    from conftest import reset_module_caches

    svc._coarse_probe_cache["signal"] = (0.0, 0, (None, None))
    reset_module_caches()
    assert svc._coarse_probe_cache == {}


def test_reset_conftest_mengosongkan_cache_oldest_dan_series():
    # F186-3: cache ujung tertua stats (putaran 162) dan titik
    # seri (putaran 156) sebelumnya tidak ikut reset terpusat;
    # kunci superadmin (None) sama lintas tes sehingga nilai
    # tes sebelumnya bisa terbaca tes berikutnya dalam TTL.
    from conftest import reset_module_caches

    svc._stats_oldest_cache[("signal", None)] = (0.0, 0, None)
    svc._series_cache[("signal", "1w", None, None)] = (0.0, 0, [])
    reset_module_caches()
    assert svc._stats_oldest_cache == {}
    assert svc._series_cache == {}


def test_tidak_ada_impor_paket_tests_di_berkas_tes():
    # tests/ bukan paket (tanpa __init__.py) dan pythonpath
    # memuat "tests" supaya modul bersamanya terimpor sebagai
    # modul tingkat atas; bentuk paket gagal ModuleNotFoundError
    # bergantung lingkungan (kegagalan lama test_round183_ef).
    needles = ("from " + "tests.", "import " + "tests.")
    own = Path(__file__).name
    offenders = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        if path.name == own:
            continue
        text = path.read_text(encoding="utf-8")
        if any(needle in text for needle in needles):
            offenders.append(path.name)
    assert offenders == []
