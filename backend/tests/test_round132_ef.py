"""Putaran 132 area E (kinerja) dan F (tes).

E132-1: penyumbang seri traffic per PON is not lagi DISTINCT atas
seluruh sampel OLT dalam rentang. Bentuk lama terukur produksi
2026-12-07 (PON tersibuk TGR, 122 penyumbang bercap, 243 dengan
warisan): contributors mentah 544,9 ms on 30 hari dan 203,8 ms
pada 1 hari (1,08 jt entri indeks for 122 hasil), contributors
rollup segmen armada 83,0 ms, dan total muat grafik PON 30 hari
sekitar 886 ms server-side bersama gates 60,2 ms, probe
tak-tercakup 38,9 ms, seri rollup 60,4 ms, keadaan awal segmen
44,8 ms, dan batas segmen 53,5 ms.

Bentuk baru (_pon_contributors): bagian bercap posisi dijawab
loose index scan CTE rekursif (sampel terakhir per ONU bercap
PON ini sebelum akhir rentang; ada sampel on [start, end)
tepat bila sampel terakhir itu is not lebih tua dari start),
bagian warisan (slot NULL anggota PON saat ini) dijawab probe
EXISTS per anggota. Empat indeks parsial baru (migrasi
e2130a000029) membuat tiap lompatan satu seek dan agregasi
mentah/rollup per PON index-only. Kesetaraan himpunan dibuktikan
pada data produksi (8 kasus TGR/WNG x 30d/2d/1d x mentah/rollup,
beda 0) dan on data sintetis DB tes 3,37 jt baris: bentuk lama
2.140,6 ms melawan loose scan 4,1 ms + probe warisan 3,8 ms;
contributors rollup 126,9 ms (bentuk lama walau indeks baru ada)
melawan 3,3 ms; tingkat dalam rollup PON 30 hari after VACUUM
411,7 ms menjadi 273,8 ms index-only tanpa heap fetch.

Audit E132 tanpa perubahan (angka produksi 2026-12-07, armada
2.563 ONU aktif, traffic 3,22 jt baris, rollup 1,06 jt, jobs
143.330): dashboard_counts_by_olt 38,9 ms wall, attention_onus
61,9 ms wall (tanpa by_kind turunan; jalur dashboard memasoknya),
count_pending 8,4 ms, daftar OLT 38,9 ms, search Configured
default 127,8 ms wall pertama lalu q ILIKE 90,3 ms dan rx_warn
59,0 ms (SQL-nya sendiri sekitar 10 ms sejak subquery halaman;
sisa adalah hidrasi/serialisasi 50 baris, endpoint live 87 ms),
daftar jobs 64,6 ms wall (CTE E126-1 tetap bentuk tercepat),
seri armada rollup 30 hari bucket 720: signal 885,0 ms dan
traffic 827,2 ms (wilayah diterima putaran 129; pemangkasan
berikutnya butuh rollup tingkat kedua), gates PON 60,2 ms,
probe tak-tercakup PON 38,9 ms, keadaan awal segmen 44,8 ms,
batas segmen 53,5 ms. Tidak ditemukan N+1 or hasil tak
terbatas baru on jalur yang diaudit.

F132: bentuk statement loose scan (rekursif + lateral + urutan
probe), perilaku irisan cakupan/gabungan warisan on DB palsu,
indeks migrasi 029 on metadata model, dan kesetaraan DB nyata
penyumbang mentah+rollup melawan bentuk lama DISTINCT (skip
jujur tanpa Postgres).
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as gsvc


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class _BatchDb:
    """DB palsu: execute menjawab batch baris berikutnya dan
    mencatat SQL terkompilasi (pola _segment_db putaran 111)."""

    def __init__(self, batches):
        self._batches = list(batches)
        self.sqls: list[str] = []

    async def execute(self, stmt, *args, **kwargs):
        self.sqls.append(_sql(stmt))
        rows = self._batches.pop(0) if self._batches else []
        return SimpleNamespace(
            scalars=lambda rows=rows: SimpleNamespace(
                all=lambda: list(rows)),
            all=lambda rows=rows: list(rows),
            __iter__=lambda rows=rows: iter(rows),
        )


# --- E132-1: bentuk statement loose scan ------------------------------------


def test_stamped_contributors_loose_scan_rekursif():
    start = datetime(2026, 11, 7, tzinfo=UTC)
    end = datetime(2026, 12, 7, tzinfo=UTC)
    stmt = gsvc._stamped_contributors_stmt(
        OnuTrafficHistory, OnuTrafficHistory.sampled_at,
        start, end, 2, 6, [])
    sql = _sql(stmt)
    # Loose index scan: CTE rekursif + probe lateral per ONU
    # berikutnya, bukan DISTINCT atas rentang.
    assert "with recursive" in sql
    assert "join lateral" in sql
    assert "distinct" not in sql
    # Probe membaca sampel terakhir per ONU: urutan (onu_id,
    # sampled_at DESC) LIMIT 1 adalah urutan indeks
    # ix_onu_traffic_pon_scan.
    assert "order by onu_traffic_history.onu_id, " \
        "onu_traffic_history.sampled_at desc" in sql
    assert "limit" in sql
    # Keanggotaan rentang dinilai dari sampel terakhir sebelum
    # end: probe menyaring ts < end, hasil akhir ts >= start.
    assert "sampled_at <" in sql
    assert "pon_contrib_scan.ts >=" in sql


def test_stamped_contributors_rollup_bawa_filter_kind():
    start = datetime(2026, 11, 7, tzinfo=UTC)
    end = datetime(2026, 12, 7, tzinfo=UTC)
    stmt = gsvc._stamped_contributors_stmt(
        OnuGraphRollup, OnuGraphRollup.hour_start, start, end, 1, 3,
        [OnuGraphRollup.kind == "traffic"])
    sql = _sql(stmt)
    assert "onu_graph_rollup" in sql
    assert "kind" in sql
    assert "hour_start desc" in sql


@pytest.mark.asyncio
async def test_pon_contributors_irisan_cakupan_dan_warisan():
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(days=2)
    # Bercap: 5, 9, dan 999 (OLT lain slot/port sama). Warisan: 7, 9.
    db = _BatchDb([[5, 9, 999], [7, 9]])
    out = await gsvc._pon_contributors(
        db, OnuTrafficHistory, OnuTrafficHistory.sampled_at,
        start, end, (2, 6, [7, 9]), [5, 7, 9, 10])
    # 999 di luar cakupan dibuang; gabungan menaik tanpa duplikat.
    assert out == [5, 7, 9]
    assert len(db.sqls) == 2
    assert "with recursive" in db.sqls[0]
    # Probe warisan adalah EXISTS per anggota, bukan pemindaian
    # rentang slot NULL.
    assert "exists" in db.sqls[1]
    assert "slot is null" in db.sqls[1]


@pytest.mark.asyncio
async def test_pon_contributors_tanpa_warisan_satu_statement():
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    db = _BatchDb([[3, 4]])
    out = await gsvc._pon_contributors(
        db, OnuTrafficHistory, OnuTrafficHistory.sampled_at,
        start, end, (1, 1, []), [3, 4, 5])
    assert out == [3, 4]
    # Tanpa legacy_ids tidak ada probe warisan yang dibayar.
    assert len(db.sqls) == 1


# --- E132-1: indeks migrasi 029 pada metadata --------------------------------


def test_indeks_scan_pon_pada_metadata():
    traffic_idx = {ix.name: ix for ix in OnuTrafficHistory.__table__.indexes}
    pon_scan = traffic_idx["ix_onu_traffic_pon_scan"]
    cols = [c.name for c in pon_scan.columns]
    assert cols == ["slot", "port", "onu_id"]
    assert "sampled_at desc" in str(pon_scan.expressions[-1]).lower()
    assert "slot is not null" in str(
        pon_scan.dialect_options["postgresql"]["where"]).lower()
    legacy = traffic_idx["ix_onu_traffic_legacy_scan"]
    assert "slot is null" in str(
        legacy.dialect_options["postgresql"]["where"]).lower()

    rollup_idx = {ix.name: ix for ix in OnuGraphRollup.__table__.indexes}
    r_pon = rollup_idx["ix_onu_graph_rollup_pon_scan"]
    assert "kind = 'traffic'" in str(
        r_pon.dialect_options["postgresql"]["where"]).lower()
    assert "slot is not null" in str(
        r_pon.dialect_options["postgresql"]["where"]).lower()
    r_legacy = rollup_idx["ix_onu_graph_rollup_legacy_scan"]
    assert "slot is null" in str(
        r_legacy.dialect_options["postgresql"]["where"]).lower()


# --- F132: kesetaraan DB nyata melawan bentuk lama ---------------------------


async def _old_contributors(db, model, ts_col, start, end, pon,
                            scope_ids, extra):
    stmt = (select(model.onu_id).distinct().where(
        *extra, ts_col >= start, ts_col < end,
        gsvc._pon_predicate(db, model.slot, model.port,
                            model.onu_id, pon),
        gsvc._onu_id_in(db, model.onu_id, scope_ids, "pon_onu_ids")))
    return {int(i) for i in (await db.execute(stmt)).scalars().all()}


@pytest.mark.asyncio
async def test_db_pon_contributors_sama_dengan_bentuk_lama():
    if not await _db_up():
        pytest.skip("Postgres lokal is not terjangkau")
    tag = "r132p"
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[], onu_ids=[])
    end = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    start = end - timedelta(days=2)
    try:
        async with SessionLocal() as db:
            admin = User(username=f"{tag}_a", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(admin)
            await db.flush()
            ids.user_ids.append(admin.id)
            olt = Olt(name=f"{tag}-olt", host="10.0.0.132", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      pon_port_count=16, owner_id=admin.id)
            olt_b = Olt(name=f"{tag}-oltb", host="10.0.0.133", vendor="zte",
                        model="C320", cli_username="x",
                        cli_password_enc=b"x", snmp_community_enc=b"x",
                        pon_port_count=16, owner_id=admin.id)
            db.add_all([olt, olt_b])
            await db.flush()
            ids.olt_ids += [olt.id, olt_b.id]
            pon = PonPort(olt_id=olt.id, slot=2, port=6)
            pon_b = PonPort(olt_id=olt.id, slot=3, port=1)
            pon_other = PonPort(olt_id=olt_b.id, slot=2, port=6)
            db.add_all([pon, pon_b, pon_other])
            await db.flush()
            ids.pon_ids += [pon.id, pon_b.id, pon_other.id]

            def _onu(serial, olt_id, pon_id, idx):
                onu = Onu(serial_number=serial, olt_id=olt_id,
                          pon_port_id=pon_id, onu_index=idx,
                          status="online")
                db.add(onu)
                return onu

            member_stamped = _onu(f"{tag}00000001", olt.id, pon.id, 1)
            member_legacy = _onu(f"{tag}00000002", olt.id, pon.id, 2)
            member_quiet = _onu(f"{tag}00000003", olt.id, pon.id, 3)
            mover = _onu(f"{tag}00000004", olt.id, pon_b.id, 1)
            stale = _onu(f"{tag}00000005", olt.id, pon_b.id, 2)
            edge = _onu(f"{tag}00000006", olt.id, pon_b.id, 3)
            foreign = _onu(f"{tag}00000007", olt_b.id, pon_other.id, 1)
            await db.flush()
            all_onus = [member_stamped, member_legacy, member_quiet,
                        mover, stale, edge, foreign]
            ids.onu_ids += [o.id for o in all_onus]

            def _hist(onu_id, at, slot, port):
                db.add(OnuTrafficHistory(
                    onu_id=onu_id, sampled_at=at, in_octets=1000,
                    out_octets=2000, in_bps=100, out_bps=50,
                    slot=slot, port=port))

            mid = start + timedelta(hours=12)
            _hist(member_stamped.id, mid, 2, 6)
            _hist(member_legacy.id, mid, None, None)
            # member_quiet: hanya sampel sebelum rentang.
            _hist(member_quiet.id, start - timedelta(hours=1), 2, 6)
            # mover: kini di PON lain, sampel bercap PON target di rentang.
            _hist(mover.id, mid, 2, 6)
            _hist(mover.id, mid + timedelta(hours=1), 3, 1)
            # stale: sampel bercap PON target hanya sebelum rentang.
            _hist(stale.id, start - timedelta(minutes=5), 2, 6)
            # edge: tepat di start ikut, tepat di end tidak.
            _hist(edge.id, start, 2, 6)
            _hist(edge.id, end, 2, 6)
            # foreign: slot/port sama di OLT lain, di luar cakupan.
            _hist(foreign.id, mid, 2, 6)

            def _roll(onu_id, at, slot, port, kind="traffic"):
                db.add(OnuGraphRollup(
                    onu_id=onu_id, kind=kind, hour_start=at,
                    slot=slot, port=port, sum_a=3000, n_a=30,
                    sum_b=1500, n_b=30))

            _roll(member_stamped.id, mid, 2, 6)
            _roll(member_legacy.id, mid, None, None)
            _roll(mover.id, mid, 2, 6)
            # Baris signal bercap PON target tidak boleh menyumbang
            # penyumbang traffic.
            _roll(member_quiet.id, mid, 2, 6, kind="signal")
            await db.commit()

            scope_ids = [o.id for o in all_onus if o.olt_id == olt.id]
            pon_scope = (2, 6, [member_stamped.id, member_legacy.id,
                                member_quiet.id])
            expected = {member_stamped.id, member_legacy.id,
                        mover.id, edge.id}

            new = set(await gsvc._pon_contributors(
                db, OnuTrafficHistory, OnuTrafficHistory.sampled_at,
                start, end, pon_scope, scope_ids))
            old = await _old_contributors(
                db, OnuTrafficHistory, OnuTrafficHistory.sampled_at,
                start, end, pon_scope, scope_ids, [])
            assert new == expected
            assert new == old

            new_r = set(await gsvc._pon_contributors(
                db, OnuGraphRollup, OnuGraphRollup.hour_start,
                start, end, pon_scope, scope_ids,
                extra_where=[OnuGraphRollup.kind == "traffic"]))
            old_r = await _old_contributors(
                db, OnuGraphRollup, OnuGraphRollup.hour_start,
                start, end, pon_scope, scope_ids,
                [OnuGraphRollup.kind == "traffic"])
            assert new_r == {member_stamped.id, member_legacy.id,
                             mover.id}
            assert new_r == old_r
    finally:
        if await _db_up():
            async with SessionLocal() as db:
                await db.execute(delete(OnuGraphRollup).where(
                    OnuGraphRollup.onu_id.in_(ids.onu_ids or [0])))
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id.in_(ids.onu_ids or [0])))
                await db.execute(delete(Onu).where(
                    Onu.id.in_(ids.onu_ids or [0])))
                await db.execute(delete(PonPort).where(
                    PonPort.id.in_(ids.pon_ids or [0])))
                await db.execute(delete(Olt).where(
                    Olt.id.in_(ids.olt_ids or [0])))
                await db.execute(delete(User).where(
                    User.id.in_(ids.user_ids or [0])))
                await db.commit()
