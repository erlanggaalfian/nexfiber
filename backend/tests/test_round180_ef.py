"""Putaran 180 area E (kinerja) dan F (tes).

E180-1: histori traffic per ONU rentang bucket kelipatan 30-minute time limit
(7d=30m, 30d=2h) membaca rollup Graph Data, not mengagregasi
seluruh sampel mentah. Batch 12 ONU 30 hari terukur produksi
2026-12-08: mentah 393 ms atas 102.300 baris indeks, rollup
114 ms atas 17.280 baris. Kesetaraan dijaga potong mentah
terbatas (kepala tepi rentang, ekor bucket berjalan, ONU tak
tercakup), pola hibrida seri Graph Data putaran 117: bucket
tanpa sampel tetap absen, bucket semua-tanpa-laju tetap null,
label bucket pertama tetap terjepit ke awal rentang.

E180-2: indeks unik rollup per ONU menjadi penutup
(INCLUDE sum_a/n_a/sum_b/n_b, migrasi e2130a000032) supaya
pemindaian rollup per ONU index-only, not kunjungan heap
acak per baris.

F180-1: flake seed test_round20_1450. _seed_olt lama menurunkan
host only dari 4 digit hex pertama tag (ruang 65 ribu) dengan
cli_port bawaan tetap dan baris seed is not pernah dibersihkan,
sehingga tabrakan uq_olt_host_cliport menumpuk antar-jalan
suite. Seed kini memakai tiga oktet dari tag penuh plus
cli_port turunan tag, pola seed tes lain.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as gd
from app.services import onu_traffic_history_service as hsvc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- E180-1: kesetaraan rollup vs mentah pada DB nyata -----------------------

def _floor30(dt: datetime) -> datetime:
    return dt - timedelta(minutes=dt.minute % 30, seconds=dt.second,
                          microseconds=dt.microsecond)


async def _seed_traffic(tag: str):
    """OLT + 3 ONU: A tercakup rollup, B tak tercakup, C tanpa sampel.

    Sampel A/B: kepala tepi rentang 7d, tengah rentang (satu bucket
    semua-tanpa-laju), dan ekor bucket berjalan dekat sekarang.
    """
    now = datetime.now(UTC)
    since7 = now - timedelta(days=7)
    mid = _floor30(now - timedelta(days=3))
    samples: dict[int, list[tuple[datetime, int | None, int | None]]] = {}
    async with SessionLocal() as db:
        admin = User(username=f"r180_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        n = int(tag, 16)
        olt = Olt(name=f"r180-{tag}",
                  host=f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255 or 9}",
                  vendor="zte", model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=20000 + n % 40000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in (1, 2, 3):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R180{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        a, b, _c = onus
        rows_a = [
            (since7 + timedelta(minutes=3), 100, 50),      # kepala
            (mid + timedelta(minutes=5), 1000, 500),       # tengah
            (mid + timedelta(minutes=10), 3000, 1500),     # tengah
            (mid + timedelta(hours=1, minutes=5), None, None),  # null
            (now - timedelta(minutes=4), 700, 350),        # ekor
        ]
        rows_b = [
            (mid + timedelta(minutes=7), 2000, 1000),
            (now - timedelta(minutes=3), 900, 450),
        ]
        for onu, rows in ((a, rows_a), (b, rows_b)):
            samples[onu.id] = rows
            for at, in_bps, out_bps in rows:
                db.add(OnuTrafficHistory(
                    onu_id=onu.id, in_octets=1, out_octets=2,
                    in_bps=in_bps, out_bps=out_bps, sampled_at=at))
        await db.commit()
        ids = (admin.id, olt.id, pon.id, [o.id for o in onus])
    return ids, mid, samples


async def _cleanup(ids) -> None:
    admin_id, olt_id, pon_id, onu_ids = ids
    async with SessionLocal() as db:
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id == pon_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == admin_id))
        await db.commit()


def _shape(points: dict) -> dict:
    return {onu_id: [(p.sampled_at, p.in_bps, p.out_bps) for p in pts]
            for onu_id, pts in points.items()}


def _assert_same_points(got: dict, want: dict) -> None:
    assert set(got) == set(want)
    for onu_id in want:
        g, w = got[onu_id], want[onu_id]
        assert len(g) == len(w), (onu_id, g, w)
        for i, ((gt, gi, go), (wt, wi, wo)) in enumerate(zip(g, w)):
            assert (gi, go) == (wi, wo), (onu_id, i, g, w)
            if i == 0:
                # Label pertama terjepit ke `since` masing-masing
                # panggilan: selisih hanya jeda antar-panggilan.
                assert abs((gt - wt).total_seconds()) < 10
            else:
                assert gt == wt


@pytest.mark.asyncio
async def test_db_rollup_sama_dengan_mentah_7d_dan_30d():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    ids, mid, _samples = await _seed_traffic(tag)
    _admin_id, _olt_id, _pon_id, onu_ids = ids
    a_id, b_id, c_id = onu_ids
    try:
        async with SessionLocal() as db:
            # Oracle mentah sebelum rollup ada: jalur rollup harus
            # menjawab titik yang sama persis.
            want7 = _shape(await hsvc._points_by_onu(db, onu_ids, "7d"))
            want30 = _shape(await hsvc._points_by_onu(db, onu_ids, "30d"))
            now = datetime.now(UTC)
            await gd.recompute_rollup(
                db, now - timedelta(days=31), now,
                onu_ids=[a_id, b_id], kinds=("traffic",))
            # B menjadi tak tercakup: baris rollupnya dibuang, jadi
            # B harus dilayani potong mentah hibrida.
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id == b_id,
                OnuGraphRollup.kind == "traffic"))
            await db.commit()
        async with SessionLocal() as db:
            got7 = _shape(await hsvc._points_by_onu(db, onu_ids, "7d"))
            got30 = _shape(await hsvc._points_by_onu(db, onu_ids, "30d"))
        _assert_same_points(got7, want7)
        _assert_same_points(got30, want30)
        assert c_id not in got7 and c_id not in got30
        # Bucket tengah A: rata-rata 1000 dan 3000 = 2000.
        mid_points = [p for p in got7[a_id] if p[0] == mid]
        assert mid_points and mid_points[0][1] == 2000
        # Bucket semua-tanpa-laju tetap titik null, bukan absen.
        null_points = [p for p in got7[a_id]
                       if p[0] == mid + timedelta(hours=1)]
        assert null_points and null_points[0][1] is None
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_db_rollup_melayani_sesudah_mentah_tengah_dibuang():
    # Bukti jalur rollup benar-benar dipakai: sampel mentah tengah
    # A dibuang sesudah recompute, titik tengahnya tetap ada dari
    # rollup (bentuk mentah lama kehilangan titik itu).
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    ids, mid, _samples = await _seed_traffic(tag)
    _admin_id, _olt_id, _pon_id, onu_ids = ids
    a_id = onu_ids[0]
    try:
        async with SessionLocal() as db:
            now = datetime.now(UTC)
            await gd.recompute_rollup(
                db, now - timedelta(days=31), now,
                onu_ids=[a_id], kinds=("traffic",))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id == a_id,
                OnuTrafficHistory.sampled_at >= mid,
                OnuTrafficHistory.sampled_at < mid + timedelta(hours=2)))
            await db.commit()
        async with SessionLocal() as db:
            got = _shape(await hsvc._points_by_onu(db, [a_id], "7d"))
            raw = _shape(await hsvc._points_raw_bucketed(
                db, [a_id], datetime.now(UTC) - timedelta(days=7),
                timedelta(minutes=30)))
        assert [p for p in got[a_id] if p[0] == mid][0][1] == 2000
        assert not [p for p in raw.get(a_id, []) if p[0] == mid]
    finally:
        await _cleanup(ids)


@pytest.mark.asyncio
async def test_rollup_none_pada_sesi_bukan_postgres():
    class _Db:
        bind = None

    out = await hsvc._points_via_rollup(
        _Db(), [7], datetime.now(UTC) - timedelta(days=7),
        datetime.now(UTC), 30)
    assert out is None


@pytest.mark.asyncio
async def test_bucket_48h_tidak_menyentuh_rollup(monkeypatch):
    # Bucket 15 menit lebih halus dari granularitas rollup 30
    # menit: jalur rollup tidak boleh dipanggil sama sekali.
    async def boom(*_a, **_k):
        raise AssertionError("rollup dipanggil for bucket 15m")

    monkeypatch.setattr(hsvc, "_points_via_rollup", boom)
    base = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)

    class _Db:
        async def execute(self, _stmt, *_a, **_k):
            return [(7, base, 250.0, 500.0)]

    out = await hsvc._points_by_onu(_Db(), [7], "48h")
    assert [p.in_bps for p in out[7]] == [250]


# --- E180-2: indeks rollup penutup -------------------------------------------

@pytest.mark.asyncio
async def test_db_indeks_rollup_per_onu_include_jumlah():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    async with SessionLocal() as db:
        indexdef = (await db.execute(text(
            "SELECT indexdef FROM pg_indexes WHERE indexname = "
            "'uq_onu_graph_rollup_onu_kind_hour_pos'"))).scalar()
    assert indexdef is not None
    assert "INCLUDE (sum_a, n_a, sum_b, n_b)" in indexdef
    assert "NULLS NOT DISTINCT" in indexdef
    assert "UNIQUE" in indexdef


# --- F180-1: seed test_round20_1450 tidak bertabrakan -------------------------
# Bukti perilaku DB-nya hidup di test_round20_1450 sendiri
# (test_seed_tag_beda_ekor_tidak_bertabrakan): impor antar-modul
# tes dilarang test_round57_ef. Di sini penurunan seednya yang
# dikunci: tag penuh dan cli_port turunan tag, bukan 4 digit
# pertama dengan port tetap.

def test_seed_round20_penurunan_dari_tag_penuh():
    from pathlib import Path

    text = (Path(__file__).parent / "test_round20_1450.py").read_text()
    seed = text.split("async def _seed_olt")[1].split("async def ")[0]
    assert "int(tag, 16)" in seed
    assert "cli_port=20000 + n % 40000" in seed
    assert "tag[:2]" not in seed and "tag[2:4]" not in seed
