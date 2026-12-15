"""Putaran 48 area E (kinerja) dan F (tes).

E-12 sisa: _check_pon_capacity_floor kini satu query agregat per
jalur. Jalur override menggabungkan count + max(onu_index) satu
PON; jalur default memakai olt_repo.pon_capacity_rows (satu GROUP
BY menggantikan list_pon_ports + _pon_max_indexes) didahului
kunci FOR UPDATE atas baris PON OLT itu (kunci yang sama dengan
klaim index authorize; asersi statement diperbarui putaran 133).
Tes paritas DB nyata membandingkan pon_capacity_rows dengan
hitungan bentuk lama (termasuk baris tak konsisten
pon_port/olt_id dan ONU terhapus), dan hitungan statement
mengunci satu query agregat per panggilan cek.

Seri Graph Data: cakupan ONU dimaterialisasi sekali per request
(series, pon_traffic_series, preview_delete). Tes fake mengunci
tidak ada lagi subquery cakupan "IN (SELECT onus.id ...)" yang
dievaluasi ulang di probe/agregasi; tes DB nyata mengunci paritas
Value seri, isolasi scope, jalur serial, cakupan kosong, dan
pratinjau hapus.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.repositories import olt_repo
from app.services import graph_data_service as gsvc
from app.services import olt_service


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


class _QueryCounter:
    """Hitung statement SQL nyata (pola test_round45_ef)."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            if _statement.strip().upper().startswith(
                    ("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE")):
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute", self._fn)
        return False


# --- E-12 sisa: lantai kapasitas satu query (fake) ---------------------------


class _CapacityDb:
    """Fake cek lantai: execute -> (jumlah, max). scalar() tetap ada
    supaya tes jalan juga terhadap bentuk lama dua query; jumlah
    statement total yang membedakannya."""

    def __init__(self, count, max_index):
        self.count, self.max_index = count, max_index
        self.statements = 0
        self._scalar_values = [count, max_index]

    async def scalar(self, _stmt):
        self.statements += 1
        return self._scalar_values.pop(0)

    async def execute(self, _stmt):
        self.statements += 1
        count, max_index = self.count, self.max_index

        class _R:
            def one(self_inner):
                return (count, max_index)
        return _R()


async def test_capacity_floor_count_message_wins_over_max_index():
    # Jumlah dan largest existing ONU ID sama-sama melanggar: pesan jumlah
    # yang dilaporkan, sama seperti urutan cek bentuk lama.
    pon = SimpleNamespace(id=7, slot=1, port=2, max_onus=None)
    db = _CapacityDb(60, 100)
    with pytest.raises(ConflictError, match="than 60 ONUs"):
        await olt_service._check_pon_capacity_floor(
            db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=50)
    assert db.statements == 1


async def test_capacity_floor_empty_pon_passes():
    pon = SimpleNamespace(id=7, slot=1, port=2, max_onus=None)
    db = _CapacityDb(0, None)
    await olt_service._check_pon_capacity_floor(
        db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=1)
    assert db.statements == 1


async def test_capacity_floor_none_target_skips_query():
    pon = SimpleNamespace(id=7, slot=1, port=2, max_onus=None)
    db = _CapacityDb(5, 9)
    await olt_service._check_pon_capacity_floor(
        db, Olt(id=1, max_onu_per_port=128), pon=pon, new_max_onus=None)
    assert db.statements == 0


# --- E-12 sisa: paritas DB nyata ----------------------------------------------


async def _seed_capacity(tag: str) -> SimpleNamespace:
    base_port = 21000 + int(tag, 16) % 15000
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        admin = User(username=f"r48_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()

        def _olt(name: str, port: int) -> Olt:
            return Olt(name=name, host="192.0.2.48", vendor="zte", model="C320",
                       cli_username="x", cli_password_enc=b"x",
                       snmp_community_enc=b"x", owner_id=admin.id,
                       pon_port_count=16, cli_port=port)

        olt = _olt(f"r48_{tag}", base_port)
        olt2 = _olt(f"r48b_{tag}", base_port + 1)
        db.add_all([olt, olt2])
        await db.flush()
        # PON override diperiksa lebih dulu (slot/port terkecil):
        # ONU ID 3 di sana melanggar default 2 tetapi harus dilewati
        # karena PON itu punya kapasitas sendiri.
        pon_over = PonPort(olt_id=olt.id, slot=1, port=1, max_onus=4)
        pon_plain = PonPort(olt_id=olt.id, slot=1, port=2, max_onus=None)
        pon_empty = PonPort(olt_id=olt.id, slot=2, port=1, max_onus=None)
        pon_other = PonPort(olt_id=olt2.id, slot=1, port=1, max_onus=None)
        db.add_all([pon_over, pon_plain, pon_empty, pon_other])
        await db.flush()

        def _onu(olt_id, pon_id, index, suffix, deleted=False):
            return Onu(olt_id=olt_id, pon_port_id=pon_id, onu_index=index,
                       serial_number=f"R48{tag.upper()}{suffix}",
                       name=f"R48{tag}{suffix}",
                       deleted_at=now if deleted else None)

        onus = [
            _onu(olt.id, pon_over.id, 3, "OV1"),
            _onu(olt.id, pon_plain.id, 1, "P01"),
            _onu(olt.id, pon_plain.id, 2, "P02"),
            _onu(olt.id, pon_plain.id, 100, "P03"),
            _onu(olt.id, pon_plain.id, None, "P04"),
            # Terhapus: tidak dihitung jumlah maupun max.
            _onu(olt.id, pon_plain.id, 200, "P05", deleted=True),
            # Baris tak konsisten (PON milik OLT ini, olt_id OLT
            # lain, dan sebaliknya) tidak bisa lagi disemai:
            # FK gabungan fk_onus_pon_port_olt (putaran 241)
            # menolak pasangan lintas OLT. Semantik kepemilikan
            # bersama query tetap dipertahankan sebagai
            # pertahanan untuk DB pra-migrasi.
        ]
        db.add_all(onus)
        await db.flush()
        ids = SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id, olt2_id=olt2.id,
            pon_over_id=pon_over.id, pon_plain_id=pon_plain.id,
            pon_empty_id=pon_empty.id, pon_other_id=pon_other.id,
            onu_ids=[o.id for o in onus])
        await db.commit()
        return ids


async def _cleanup_capacity(ids: SimpleNamespace) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id.in_(
            [ids.pon_over_id, ids.pon_plain_id, ids.pon_empty_id,
             ids.pon_other_id])))
        await db.execute(delete(Olt).where(Olt.id.in_([ids.olt_id, ids.olt2_id])))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


async def test_pon_capacity_rows_matches_old_two_queries():
    await _require_db()
    ids = await _seed_capacity(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            rows = await olt_repo.pon_capacity_rows(db, ids.olt_id)
            # Bentuk lama: hitungan dari list_pon_ports, max dari
            # query GROUP BY tersaring olt_id (_pon_max_indexes).
            old_counts = {pon.id: count for pon, count, _o, _a, _u
                          in await olt_repo.list_pon_ports(db, ids.olt_id)}
            old_max = {pon_id: int(mx) for pon_id, mx in (await db.execute(
                select(Onu.pon_port_id, func.max(Onu.onu_index))
                .where(Onu.olt_id == ids.olt_id, Onu.deleted_at.is_(None))
                .group_by(Onu.pon_port_id))).all() if mx is not None}
            expected = [(pon.id, old_counts[pon.id], old_max.get(pon.id))
                        for pon, _c, _m in rows]
            assert [(pon.id, count, mx) for pon, count, mx in rows] == expected
            # Nilai eksak kasus tepi: PON polos menghitung 4 ONU
            # aktif (yang terhapus tidak ikut) dan max-nya 100,
            # bukan 200 milik baris terhapus.
            by_pon = {pon.id: (count, mx) for pon, count, mx in rows}
            assert by_pon[ids.pon_plain_id] == (4, 100)
            assert by_pon[ids.pon_over_id] == (1, 3)
            assert by_pon[ids.pon_empty_id] == (0, None)
            assert [pon.id for pon, _c, _m in rows] == [
                ids.pon_over_id, ids.pon_plain_id, ids.pon_empty_id]
    finally:
        await _cleanup_capacity(ids)


async def test_capacity_floor_real_db_single_statement_and_semantics():
    await _require_db()
    ids = await _seed_capacity(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt_id)
            pon_plain = await db.get(PonPort, ids.pon_plain_id)

            # Jalur override: max PON polos 100 melanggar 50
            # (jumlah 4 lolos 50).
            with _QueryCounter() as qc:
                with pytest.raises(ConflictError, match=r"\(100\)"):
                    await olt_service._check_pon_capacity_floor(
                        db, olt, pon=pon_plain, new_max_onus=50)
            assert qc.count == 1
            # Jumlah menang atas max bila keduanya melanggar.
            with _QueryCounter() as qc:
                with pytest.raises(ConflictError, match="4 ONUs already"):
                    await olt_service._check_pon_capacity_floor(
                        db, olt, pon=pon_plain, new_max_onus=3)
            assert qc.count == 1

            # Jalur default: PON override (max 3 > 2) dilewati, PON
            # polos melanggar jumlah lebih dulu. Dua statement:
            # kunci FOR UPDATE atas baris PON OLT ini (supaya
            # hitungan tidak membaca keadaan sebelum klaim
            # authorize bersamaan commit — kunci yang sama dengan
            # klaim index) lalu SATU query agregat pon_capacity_rows.
            # Asersi lama count == 1 mendahului kunci itu dan gagal
            # di DB tes server (putaran 133): yang dijaga tes ini
            # adalah agregatnya tetap satu query, bukan kunci
            # barisnya hilang.
            with _QueryCounter() as qc:
                with pytest.raises(ConflictError, match="PON 1/2"):
                    await olt_service._check_pon_capacity_floor(
                        db, olt, new_default=2)
            assert qc.count == 2
            assert "FOR UPDATE" in qc.statements[0]
            assert "pon_ports" in qc.statements[0]
            # Default 50: max PON polos 100.
            with _QueryCounter() as qc:
                with pytest.raises(ConflictError, match=r"\(100\)"):
                    await olt_service._check_pon_capacity_floor(
                        db, olt, new_default=50)
            assert qc.count == 2
            assert "FOR UPDATE" in qc.statements[0]
            # Default 200 lolos semua PON tanpa override.
            with _QueryCounter() as qc:
                await olt_service._check_pon_capacity_floor(
                    db, olt, new_default=200)
            assert qc.count == 2
            assert "FOR UPDATE" in qc.statements[0]
    finally:
        await _cleanup_capacity(ids)


# --- Seri Graph Data: materialisasi cakupan sekali (fake) ---------------------


def _sql(stmt) -> str:
    try:
        return str(stmt.compile(dialect=postgresql.dialect(),
                                compile_kwargs={"literal_binds": True}))
    except Exception:
        return str(stmt)


class _Scalars(list):
    def all(self):
        return list(self)


class _Res:
    def __init__(self, rows=None, one=None, scalars=()):
        self._rows = rows or []
        self._one = one
        self._scalars = _Scalars(scalars)

    def all(self):
        return self._rows

    def one(self):
        return self._one

    def scalars(self):
        return self._scalars

    def __iter__(self):
        return iter(self._rows)


class _ScopedSeriesDb:
    """DB palsu seri ter-scope Admin+olt_id: rollup siap, agregat
    tetap. Semua statement dicatat for membuktikan subquery
    cakupan is not dievaluasi ulang."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.floor = datetime.now(UTC).replace(minute=0, second=0,
                                                microsecond=0)
        self.records: list[str] = []
        self.spans = [(self.floor - timedelta(days=40), None)] * 2

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.records.append(sql)
        if "settings" in sql:
            return _Res(rows=[])
        if "EXISTS" in sql:
            # Anti-join cakupan putaran 117 mengembalikan id tak
            # tercakup: kosong berarti rollup tercakup penuh.
            return _Res(scalars=[])
        if sql.lstrip().startswith("SELECT onus.id"):
            # Gerbang OLT + daftar id satu statement outer join
            # (putaran 531): baris (onu_id, olt_id), bukan scalar
            # gerbang lalu materialisasi subquery terpisah.
            return _Res(rows=[(1, 31), (2, 31)], scalars=[1, 2])
        if "min(onu_graph_rollup_coarse.bucket_start)" in sql:
            # Probe kasar (putaran 183): (lo, hi) bucket kasar.
            return _Res(one=(self.floor - timedelta(days=40), self.floor))
        if "min(onu_graph_rollup.hour_start)" in sql:
            # Probe satu pernyataan (putaran 57): (lo, hi, raw_min).
            return _Res(one=(self.floor - timedelta(days=40), self.floor,
                             self.floor - timedelta(days=40)))
        if "date_bin" in sql:
            # Nilai agregat per jenis (putaran 310): titik signal
            # kini menilai domain Rx, jadi fake signal wajib
            # mengembalikan dBm sah, bukan 100.0 artefak yang
            # sebelumnya dipin apa adanya.
            if "'signal'" in sql:
                return _Res(rows=[(self.floor, -20.0, -24.0, 2, 2)])
            return _Res(rows=[(self.floor, 100.0, 50.0, 2, 2)])
        if "created_at" in sql:
            return _Res(rows=list(self.spans))
        return _Res(rows=[])

    async def scalar(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(sql)
        if "EXISTS" in sql:
            return False
        return 31  # OLT dalam cakupan (_onu_ids)


@pytest.fixture(autouse=True)
def _clean_graph_caches():
    gsvc._rollup_probe_cache.clear()
    gsvc._coverage_cache.clear()
    gsvc._fleet_cache.clear()
    yield
    gsvc._rollup_probe_cache.clear()
    gsvc._coverage_cache.clear()
    gsvc._fleet_cache.clear()


async def test_series_materializes_scope_once():
    db = _ScopedSeriesDb()
    admin = User(id=7, username="r48admin", full_name="r48",
                 password_hash="x", role="admin")
    traffic = await gsvc.series(db, admin, "traffic", "1m", 31)
    assert traffic.points[0].download_bps == 100
    assert traffic.points[0].onu_measured == 2
    assert traffic.points[0].onu_total == 2

    plain_scope = [s for s in db.records
                   if s.lstrip().startswith("SELECT onus.id")
                   and "EXISTS" not in s]
    assert len(plain_scope) == 1
    # Tidak ada tahap yang menempelkan subquery cakupan lagi:
    # bentuk lama mengevaluasinya di EXISTS cakupan rollup dan di
    # agregasi rollup (dua "IN (SELECT onus.id ...)" per request).
    # Anti-join putaran 117 juga berawal SELECT onus.id, tetapi
    # memakai daftar termaterialisasi ANY(ARRAY[...]), bukan
    # subquery cakupan yang dievaluasi ulang.
    assert not any("IN (SELECT onus.id" in s for s in db.records)

    # Request kedua (jenis lain, cakupan sama): materialisasi per
    # request tetap sekali, pemindaian fleet memakai cache kunci
    # yang sama seperti dari subquery.
    db.records.clear()
    signal = await gsvc.series(db, admin, "signal", "1m", 31)
    assert signal.points[0].rx_dbm == -20.0
    assert len([s for s in db.records
                if s.lstrip().startswith("SELECT onus.id")
                and "EXISTS" not in s]) == 1
    assert not any("IN (SELECT onus.id" in s for s in db.records)
    assert not any("created_at" in s for s in db.records)


# --- Seri Graph Data: paritas DB nyata ----------------------------------------


async def _seed_graph(tag: str) -> SimpleNamespace:
    base_port = 23000 + int(tag, 16) % 12000
    now = datetime.now(UTC)
    at = now - timedelta(minutes=30)
    async with SessionLocal() as db:
        admin = User(username=f"r48g_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        admin_b = User(username=f"r48gb_{tag}", full_name=tag,
                       password_hash="x", role="admin")
        db.add_all([admin, admin_b])
        await db.flush()

        def _olt(name: str, owner_id: int, port: int) -> Olt:
            return Olt(name=name, host="192.0.2.48", vendor="zte", model="C320",
                       cli_username="x", cli_password_enc=b"x",
                       snmp_community_enc=b"x", owner_id=owner_id,
                       pon_port_count=16, cli_port=port)

        olt = _olt(f"r48g_{tag}", admin.id, base_port)
        olt_empty = _olt(f"r48ge_{tag}", admin.id, base_port + 1)
        olt_b = _olt(f"r48gb_{tag}", admin_b.id, base_port + 2)
        db.add_all([olt, olt_empty, olt_b])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add_all([pon, pon_b])
        await db.flush()

        def _onu(olt_id, pon_id, index, suffix):
            return Onu(olt_id=olt_id, pon_port_id=pon_id, onu_index=index,
                       serial_number=f"R48G{tag.upper()}{suffix}",
                       name=f"R48G{tag}{suffix}")

        onu1 = _onu(olt.id, pon.id, 1, "A01")
        onu2 = _onu(olt.id, pon.id, 2, "A02")
        onu_b = _onu(olt_b.id, pon_b.id, 1, "B01")
        db.add_all([onu1, onu2, onu_b])
        await db.flush()

        def _hist(onu_id, in_bps, out_bps):
            return OnuTrafficHistory(
                onu_id=onu_id, sampled_at=at, in_octets=1000,
                out_octets=2000, in_bps=in_bps, out_bps=out_bps)

        db.add_all([_hist(onu1.id, 1000, 500), _hist(onu2.id, 3000, 1500),
                    _hist(onu_b.id, 999999, 999999)])
        await db.flush()
        ids = SimpleNamespace(
            admin_id=admin.id, admin_b_id=admin_b.id, olt_id=olt.id,
            olt_empty_id=olt_empty.id, olt_b_id=olt_b.id, pon_id=pon.id,
            pon_b_id=pon_b.id, onu_ids=[onu1.id, onu2.id, onu_b.id],
            serial1=onu1.serial_number, at=at)
        await db.commit()
        return ids


async def _cleanup_graph(ids: SimpleNamespace) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(ids.onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id.in_(
            [ids.pon_id, ids.pon_b_id])))
        await db.execute(delete(Olt).where(Olt.id.in_(
            [ids.olt_id, ids.olt_empty_id, ids.olt_b_id])))
        await db.execute(delete(User).where(User.id.in_(
            [ids.admin_id, ids.admin_b_id])))
        await db.commit()


async def test_series_scope_materialization_real_db_parity():
    await _require_db()
    ids = await _seed_graph(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            # Agregat OLT: rata-rata per ONU (1000+3000)/2, ONU Admin
            # lain tidak ikut walau sampelnya jauh lebih besar.
            result = await gsvc.series(db, admin, "traffic", "1m", ids.olt_id)
            assert len(result.points) == 1
            point = result.points[0]
            assert point.download_bps == 2000
            assert point.upload_bps == 1000
            assert point.onu_measured == 2
            assert point.onu_total == 2

            # Jalur serial: cakupan satu ONU.
            by_serial = await gsvc.series(
                db, admin, "traffic", "1m", None, ids.serial1)
            assert len(by_serial.points) == 1
            assert by_serial.points[0].download_bps == 1000
            assert by_serial.points[0].onu_total == 1

            # Seri PON memakai materialisasi yang sama.
            pon_result = await gsvc.pon_traffic_series(
                db, admin, ids.olt_id, 1, 1, "1m")
            assert len(pon_result.points) == 1
            assert pon_result.points[0].download_bps == 2000
            assert pon_result.points[0].onu_total == 2

            # Cakupan kosong (OLT tanpa ONU): titik kosong jujur,
            # bukan galat dari daftar id kosong.
            empty = await gsvc.series(db, admin, "traffic", "1m",
                                      ids.olt_empty_id)
            assert empty.points == []

            # Pratinjau hapus memakai cakupan termaterialisasi yang
            # sama: hanya 2 baris traffic OLT Admin ini.
            from app.schemas.graph_data import GraphDeleteRequest

            wib_today = (datetime.now(UTC) + timedelta(hours=7)).date()
            preview = await gsvc.preview_delete(db, GraphDeleteRequest(
                date_from=wib_today - timedelta(days=1), date_to=wib_today,
                kinds=["traffic"], olt_id=ids.olt_id), admin)
            assert preview.deleted == {"traffic": 2}
            assert preview.total == 2
            assert [row.olt_id for row in preview.by_olt] == [ids.olt_id]
    finally:
        await _cleanup_graph(ids)
