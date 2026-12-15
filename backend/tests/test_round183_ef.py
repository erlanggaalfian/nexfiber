"""Putaran 183 (rotasi backend E kinerja + F tes).

- E183-1: tingkat kasar rollup Graph Data 240-minute time limit
  (onu_graph_rollup_coarse). Seri 1w/1m membaca baris kasar
  (masukan tingkat dalam menyusut 8x/24x; terukur produksi
  2026-12-08 tingkat dalam 1m armada 676 ribu baris rollup,
  976 ms dingin). Invarian yang dijaga tes ini: baris seri jalur
  kasar identik dengan jalur halus (termasuk tepi kiri rentang
  yang is not selaras bucket kasar, ONU tak tercakup sesudah
  refresh, dan perpindahan PON di tengah bucket kasar), dan
  gerbang kasar yang gagal jatuh kembali ke jalur halus.
- E183-1b: purge retensi dan hapus manual ikut memangkas/
  menghitung ulang tingkat kasar, jadi grafik kasar is not pernah
  menampilkan data yang sudah dihapus.
- F183-1: reset cache terpusat conftest ikut mengosongkan cache
  probe kasar (kelas flaky urutan suite putaran 57).

DB nyata, skip bila Postgres mati (pola test_graph_rollup.py).
Semua baris bertanda tag acak dan dibersihkan sendiri.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text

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
from app.schemas.graph_data import GraphDeleteRequest, GraphRetention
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
        assert exp[0] == act[0]                      # bucket sama
        assert exp[3] == act[3]                      # cakupan ONU sama
        assert exp[4] == act[4]                      # total ONU sama
        for a, b in ((exp[1], act[1]), (exp[2], act[2])):
            if a is None:
                assert b is None
            else:
                assert float(a) == pytest.approx(float(b), rel=1e-9)


async def _seed(tag: str):
    """Admin + OLT + 2 PON + 3 ONU + sampel 50 jam dari batas kasar.

    ONU A tetap on PON 1/1. ONU B pindah PON 1/1 -> 1/2 di tengah
    bucket kasar kedua (cap posisi sampel mengikuti PON asal).
    ONU C is not bersampel sampai after refresh (kasus tak
    tercakup). Traffic tiap 30-minute time limit, signal tiap 1 jam.
    """
    base = svc._floor_coarse(datetime.now(UTC) - timedelta(days=3))
    async with SessionLocal() as db:
        admin = User(username=f"r183_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r183_{tag}", host="192.0.2.183", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=32000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pon1 = PonPort(olt_id=olt.id, slot=1, port=1)
        pon2 = PonPort(olt_id=olt.id, slot=1, port=2)
        db.add_all([pon1, pon2])
        await db.flush()
        onus = []
        for idx in (1, 2, 3):
            onu = Onu(olt_id=olt.id, pon_port_id=pon1.id, onu_index=idx,
                      serial_number=f"R183{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        for idx, onu in enumerate(onus[:2]):
            for step in range(100):  # 50 jam, tiap 30 menit
                at = base + timedelta(minutes=30 * step)
                in_bps = None if step == 20 else \
                    2_000_000 + idx * 100_000 + step * 1_000
                # B pindah PON pada langkah 12 (jam ke-6, di tengah
                # bucket kasar kedua yang membentang jam 4-8).
                slot, port = (1, 2) if (idx == 1 and step >= 12) else (1, 1)
                db.add(OnuTrafficHistory(
                    onu_id=onu.id, in_octets=1, out_octets=2,
                    in_bps=in_bps,
                    out_bps=(in_bps // 2 if in_bps else None),
                    sampled_at=at, slot=slot, port=port,
                    onu_index=onu.onu_index,
                    serial_number=onu.serial_number))
            for hour in range(50):
                db.add(OnuSignalHistory(
                    onu_id=onu.id, status="online",
                    rx_power_dbm=-21.0 - idx, olt_rx_power_dbm=-24.0,
                    sampled_at=base + timedelta(hours=hour)))
        await db.commit()
    return admin, olt, onus, base


async def _build_rollups_scoped(db, start, end, onu_ids):
    """Bangun rollup halus+kasar only for ONU seed tes ini.

    Tes kesetaraan murni is not membutuhkan refresh global:
    refresh global menghitung ulang celah seluruh DB tes bersama
    (biaya suite yang tumbuh bersama akumulasi tes lain, terukur
    test_rollup_ready_gate_and_series_fallback 39,75 seconds di
    suite melawan 0,74 seconds sendirian). Tes yang meValue gerbang
    global (_series_rows_with_source, refresh itu sendiri) tetap
    memakai refresh_rollup."""
    await svc.recompute_rollup(db, start, end, onu_ids=onu_ids)
    await svc.recompute_coarse_rollup(db, start, end, onu_ids=onu_ids)
    await db.commit()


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


# --- E183-1: fungsi murni bucket kasar -------------------------------------

def test_floor_ceil_coarse_240_menit():
    dt = datetime(2026, 12, 5, 10, 17, 42, tzinfo=UTC)
    assert svc._floor_coarse(dt) == datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
    assert svc._ceil_coarse(dt) == datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    aligned = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert svc._floor_coarse(aligned) == aligned
    assert svc._ceil_coarse(aligned) == aligned
    assert svc.COARSE_BUCKET_MIN == 240
    # Bucket kasar membagi bucket 1w/1m dan kelipatan bucket halus:
    # syarat penyusunan tanpa sisa pecahan di kedua arah.
    assert svc.COARSE_BUCKET_MIN % svc.ROLLUP_BUCKET_MIN == 0
    for range_key in ("1w", "1m"):
        assert svc.RANGES[range_key][1] % svc.COARSE_BUCKET_MIN == 0
    # Batas kasar adalah batas halus: tepi kiri halus selalu di
    # dalam satu bucket kasar yang sama.
    assert svc._floor_bucket(svc._floor_coarse(dt)) == svc._floor_coarse(dt)


# --- E183-1: kesetaraan jalur kasar dan halus -------------------------------

async def test_coarse_rows_equal_fine_rollup_rows():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db, now=base + timedelta(hours=50))
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            # Jumlah kasar adalah jumlah dari jumlah halus per ONU:
            # total n_a kasar == total n_a halus untuk kedua jenis.
            for kind in ("traffic", "signal"):
                fine_n = await db.scalar(
                    select(func.coalesce(func.sum(OnuGraphRollup.n_a), 0))
                    .where(OnuGraphRollup.onu_id.in_(onu_ids),
                           OnuGraphRollup.kind == kind))
                coarse_n = await db.scalar(
                    select(func.coalesce(
                        func.sum(OnuGraphRollupCoarse.n_a), 0))
                    .where(OnuGraphRollupCoarse.onu_id.in_(onu_ids),
                           OnuGraphRollupCoarse.kind == kind))
                assert coarse_n == fine_n > 0
            # Awal rentang tidak selaras bucket kasar maupun halus:
            # tepi kiri [ceil30, ceil240) dilayani tingkat halus oleh
            # jalur kasar, jadi barisnya identik dengan jalur halus.
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            for kind in ("traffic", "signal"):
                for bucket_min in (240, 720):
                    fine = await svc._series_rows_rollup(
                        db, kind, start, end, onu_ids, bucket_min)
                    coarse = await svc._series_rows_coarse(
                        db, kind, start, end, onu_ids, bucket_min, [])
                    _assert_rows_equal(fine, coarse)
            # Pemilih sumber memakai jalur kasar untuk bucket 240/720
            # dan melaporkan sumber rollup.
            rows, source = await svc._series_rows_with_source(
                db, "traffic", start, end, onu_ids, 720)
            assert source == "rollup"
            fine = await svc._series_rows_rollup(
                db, "traffic", start, end, onu_ids, 720)
            _assert_rows_equal(fine, rows)
    finally:
        await _cleanup(admin, olt, onus)


async def test_coarse_uncovered_onu_matches_hybrid():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await _build_rollups_scoped(
                db, base, base + timedelta(hours=50), onu_ids)
            # ONU C bersampel pada tepi kiri dan tengah rentang
            # tanpa baris rollup: daftar tak tercakup diberikan
            # eksplisit (deteksi anti-joinnya sendiri diuji jalur
            # ekor pada tes berikutnya; sampel backdated seperti
            # ini tidak pernah ditulis sampler produksi yang selalu
            # memakai sampled_at=now).
            onu_c = onus[2]
            for step in range(20):
                at = base + timedelta(minutes=30 * step)
                db.add(OnuTrafficHistory(
                    onu_id=onu_c.id, in_octets=1, out_octets=2,
                    in_bps=500_000 + step * 500, out_bps=250_000,
                    sampled_at=at, slot=1, port=1, onu_index=3,
                    serial_number=onu_c.serial_number))
            await db.commit()
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            hybrid = await svc._series_rows_hybrid(
                db, "traffic", start, end, onu_ids, 720, [onu_c.id])
            coarse = await svc._series_rows_coarse(
                db, "traffic", start, end, onu_ids, 720, [onu_c.id])
            _assert_rows_equal(hybrid, coarse)
    finally:
        await _cleanup(admin, olt, onus)


async def test_coarse_tail_uncovered_via_source_selector():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db, now=base + timedelta(hours=50))
            # ONU C pertama bersampel sesudah refresh terakhir, pada
            # ekor rentang (pola produksi: sampled_at=now sesudah
            # bucket rollup terakhir): anti-join ekor menemukannya
            # tak tercakup dan pemilih sumber melayani jalur kasar
            # hibrida dengan sumber raw.
            onu_c = onus[2]
            for at in (base + timedelta(hours=49, minutes=35),
                       base + timedelta(hours=49, minutes=50)):
                db.add(OnuTrafficHistory(
                    onu_id=onu_c.id, in_octets=1, out_octets=2,
                    in_bps=700_000, out_bps=350_000,
                    sampled_at=at, slot=1, port=1, onu_index=3,
                    serial_number=onu_c.serial_number))
            await db.commit()
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            uncovered = await svc._uncovered_onu_ids(
                db, "traffic", start, end, onu_ids)
            assert uncovered == [onu_c.id]
            rows, source = await svc._series_rows_with_source(
                db, "traffic", start, end, onu_ids, 720)
            assert source == "raw"  # hibrida: penyebut dari mentah
            hybrid = await svc._series_rows_hybrid(
                db, "traffic", start, end, onu_ids, 720, uncovered)
            _assert_rows_equal(hybrid, rows)
    finally:
        await _cleanup(admin, olt, onus)


async def test_coarse_pon_series_matches_fine():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await _build_rollups_scoped(
                db, base, base + timedelta(hours=50), onu_ids)
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            # B pindah PON di tengah bucket kasar kedua: seri PON
            # 1/1 hanya memuat sampel bercap 1/1, seri PON 1/2 hanya
            # sampel B sesudah pindah. Jalur kasar dan halus wajib
            # memberi baris yang sama untuk kedua PON.
            for pon in ((1, 1, []), (1, 2, [])):
                fine = await svc._series_rows_rollup(
                    db, "traffic", start, end, onu_ids, 240, pon=pon)
                coarse = await svc._series_rows_coarse(
                    db, "traffic", start, end, onu_ids, 240, [], pon=pon)
                _assert_rows_equal(fine, coarse)
                assert fine  # kedua PON punya baris pada rentang ini
    finally:
        await _cleanup(admin, olt, onus)


async def test_coarse_gate_failure_falls_back_to_fine(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db, now=base + timedelta(hours=50))
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            assert await svc._coarse_gates(db, "traffic", start, end)
            # Tabel kasar kosong (mis. baru deploy, backfill belum
            # jalan): gerbang menolak dan pemilih sumber jatuh ke
            # jalur halus dengan baris yang sama.
            await db.execute(delete(OnuGraphRollupCoarse).where(
                OnuGraphRollupCoarse.onu_id.in_(onu_ids)))
            await db.commit()
            svc._coarse_probe_cache.clear()
            calls = []
            real_coarse = svc._series_rows_coarse

            async def spy(*args, **kwargs):
                calls.append(1)
                return await real_coarse(*args, **kwargs)

            monkeypatch.setattr(svc, "_series_rows_coarse", spy)
            rows, source = await svc._series_rows_with_source(
                db, "traffic", start, end, onu_ids, 720)
            assert source == "rollup"
            assert calls == []  # jalur kasar tidak dipakai
            fine = await svc._series_rows_rollup(
                db, "traffic", start, end, onu_ids, 720)
            _assert_rows_equal(fine, rows)
    finally:
        await _cleanup(admin, olt, onus)


async def test_refresh_rebuilds_coarse_idempotently():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            now = base + timedelta(hours=50)
            await svc.refresh_rollup(db, now=now)
            onu_ids = await svc._onu_ids(db, admin, olt.id)

            async def coarse_totals():
                return list(await db.execute(
                    select(OnuGraphRollupCoarse.onu_id,
                           OnuGraphRollupCoarse.kind,
                           func.sum(OnuGraphRollupCoarse.n_a),
                           func.count())
                    .where(OnuGraphRollupCoarse.onu_id.in_(onu_ids))
                    .group_by(OnuGraphRollupCoarse.onu_id,
                              OnuGraphRollupCoarse.kind)
                    .order_by(OnuGraphRollupCoarse.onu_id,
                              OnuGraphRollupCoarse.kind)))

            first = await coarse_totals()
            assert first
            await svc.refresh_rollup(db, now=now)
            assert await coarse_totals() == first
    finally:
        await _cleanup(admin, olt, onus)


# --- E183-1b: purge dan hapus manual mengikuti tingkat kasar ----------------

async def test_purge_expired_trims_coarse_and_recomputes_boundary(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db, now=base + timedelta(hours=50))
            onu_ids = [o.id for o in onus[:2]]

            async def fake_retention(_db):
                return GraphRetention(traffic=7, signal=0)

            monkeypatch.setattr(svc, "get_retention", fake_retention)
            # Cutoff jatuh di tengah jendela seed (base+26 jam).
            now = base + timedelta(days=7, hours=26)
            cutoff = now - timedelta(days=7)
            await svc.purge_expired(db, now=now)
            # Bucket kasar yang sepenuhnya sebelum cutoff hilang.
            old = await db.scalar(
                select(func.count(OnuGraphRollupCoarse.id)).where(
                    OnuGraphRollupCoarse.onu_id.in_(onu_ids),
                    OnuGraphRollupCoarse.kind == "traffic",
                    OnuGraphRollupCoarse.bucket_start
                    < svc._floor_coarse(cutoff)))
            assert old == 0
            # Bucket kasar terpotong cutoff diturunkan ulang dari
            # tingkat halus yang tersisa: jumlahnya sama dengan
            # jumlah halus bucket itu.
            boundary = svc._floor_coarse(cutoff)
            coarse_n = await db.scalar(
                select(func.coalesce(
                    func.sum(OnuGraphRollupCoarse.n_a), 0)).where(
                    OnuGraphRollupCoarse.onu_id.in_(onu_ids),
                    OnuGraphRollupCoarse.kind == "traffic",
                    OnuGraphRollupCoarse.bucket_start == boundary))
            fine_n = await db.scalar(
                select(func.coalesce(func.sum(OnuGraphRollup.n_a), 0)).where(
                    OnuGraphRollup.onu_id.in_(onu_ids),
                    OnuGraphRollup.kind == "traffic",
                    OnuGraphRollup.hour_start >= boundary,
                    OnuGraphRollup.hour_start < boundary + svc.COARSE_BUCKET))
            assert coarse_n == fine_n > 0
    finally:
        await _cleanup(admin, olt, onus)


async def test_delete_range_recomputes_coarse():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db, now=base + timedelta(hours=50))
            middle = (base + timedelta(days=1)).astimezone(svc.WIB).date()
            body = GraphDeleteRequest(kinds=["traffic"], date_from=middle,
                                      date_to=middle, olt_id=olt.id,
                                      confirm=True)
            result = await svc.delete_range(db, body, admin)
            await db.commit()
            assert result.deleted["traffic"] > 0
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            start = base + timedelta(minutes=70)
            end = base + timedelta(hours=50)
            # Jalur kasar tidak menampilkan yang terhapus: barisnya
            # sama dengan jalur halus sesudah penghapusan.
            fine = await svc._series_rows_rollup(
                db, "traffic", start, end, onu_ids, 720)
            coarse = await svc._series_rows_coarse(
                db, "traffic", start, end, onu_ids, 720, [])
            _assert_rows_equal(fine, coarse)
            rows, source = await svc._series_rows_with_source(
                db, "traffic", start, end, onu_ids, 720)
            assert source == "rollup"
            _assert_rows_equal(fine, rows)
    finally:
        await _cleanup(admin, olt, onus)


# --- F183-1: cache probe kasar ikut reset terpusat --------------------------

def test_conftest_reset_clears_coarse_probe_cache():
    # conftest terimpor sebagai modul tingkat atas (pythonpath
    # "tests" di pyproject, tests/ bukan paket): bentuk
    # "tests.conftest" gagal ModuleNotFoundError di lingkungan
    # yang tidak menaruh root backend sebagai paket namespace
    # (putaran 186 F, pola sama dengan test_round105_ef).
    from conftest import reset_module_caches

    svc._coarse_probe_cache["traffic"] = (0.0, 0, (None, None))
    reset_module_caches()
    assert svc._coarse_probe_cache == {}
