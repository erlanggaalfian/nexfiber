"""Putaran 109 (Area A API + B lapisan data).

A1: Value optik non-finite (Decimal NaN/Infinity dari baris warisan
atau suntingan manual) is not boleh lolos ke respons JSON: token NaN
hasil serialisasi not JSON sah dan membuat seluruh respons gagal
di-parse klien. Jalur tulis sudah menolaknya; penjaga respons
(FiniteFloat, validator Rx OnuRow, finite_case SQL, saringan Tx
agregat Python, Rx daftar perhatian) menutup baris lama.

B1 (P6): seri traffic per PON mengatribusikan sampel ke PON tempat
sampel diambil (cap slot/port histori putaran 90 + kunci rollup
per posisi), not keanggotaan PON saat ini. Sampel lama tanpa cap
posisi jatuh ke keanggotaan saat ini. Armada penyebut seri PON
adalah interval kehadiran sampel on PON itu.

Tiga bug 2026-12-02 dipaku ulang: status perhatian Value enum
onu_status sah, rx_power_dbm angka not string Decimal, interval
date_bin berupa timedelta.

A2 (temuan auditor A): jalur saudara revokasi token (logout, gerbang
SSE) memakai parse tahan-rusak yang sama dengan jalur autentikasi
putaran 108; baris settings korup is not lagi membuat logout 500 dan
token yang dicabut tetap berlaku. Record rantai onboarding korup
dibaca sebagai is not ada record, dan pengaturan OLT/lanjutan
tersimpan dikoersi per kunci ke Value sah/default.

A3 (temuan auditor A): gema Value klien on pesan galat validasi
dipotong (short_repr/short_names) supaya badan 422 is not membengkak
sampai ukuran body.
"""

import json
import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.core.signal import finite_case
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuSignalHistory,
    OnuTrafficHistory,
)
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.base import FiniteFloat, finite_or_none
from app.schemas.graph_data import GraphSeriesPoint
from app.schemas.master_data import SplitterOut, ZoneOut
from app.schemas.olt import OltCardOut, OltDetail, OltRow, PonPortOut
from app.schemas.onu import OnuDetail, OnuRow, SignalPoint
from app.services import graph_data_service as gsvc
from app.services import onu_service

NAN = Decimal("NaN")
INF = Decimal("Infinity")


# --- A1: FiniteFloat dan validator Rx ---------------------------------------


def test_finite_or_none_decimal_dan_float():
    assert finite_or_none(None) is None
    assert finite_or_none(NAN) is None
    assert finite_or_none(INF) is None
    assert finite_or_none(Decimal("-Infinity")) is None
    assert finite_or_none(float("nan")) is None
    assert finite_or_none(float("inf")) is None
    assert finite_or_none(Decimal("-21.5")) == -21.5
    assert finite_or_none(3.5) == 3.5
    assert finite_or_none(7) == 7


def _onu_row(rx, olt_rx=None):
    return OnuRow(
        id=1, serial_number="HWTC00000001", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online", config_state="success",
        admin_state=None, rx_power_dbm=rx, olt_rx_power_dbm=olt_rx,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)


def test_onu_row_rx_nan_dan_artefak_jadi_tanpa_bacaan():
    # Decimal NaN: sebelumnya lolos menjadi float nan dan token NaN
    # di JSON daftar Configured.
    row = _onu_row(NAN, INF)
    assert row.rx_power_dbm is None and row.olt_rx_power_dbm is None
    # Artefak >= 0 dan sentinel < -40 adalah tanpa bacaan, sama
    # seperti SignalPoint dan bucket los.
    assert _onu_row(Decimal("0.00")).rx_power_dbm is None
    assert _onu_row(Decimal("-45.0")).rx_power_dbm is None
    # Bacaan sah tetap angka float, bukan string Decimal (bug 2026-12-02).
    ok = _onu_row(Decimal("-21.50"))
    assert ok.rx_power_dbm == -21.5 and isinstance(ok.rx_power_dbm, float)
    dumped = json.dumps(_onu_row(NAN).model_dump(mode="json"))
    assert "NaN" not in dumped


def test_signal_point_tx_nan_jadi_none():
    point = SignalPoint(
        sampled_at=datetime(2026, 12, 6, tzinfo=UTC),
        rx_power_dbm=Decimal("-22.0"), tx_power_dbm=NAN,
        olt_rx_power_dbm=Decimal("-30.0"), status="online")
    assert point.tx_power_dbm is None
    assert point.rx_power_dbm == -22.0


def test_skema_respons_float_nonfinite_jadi_none():
    pon = PonPortOut(id=1, slot=1, port=1, ifindex=None, oper_state=None,
                     onu_count=0, capacity=128, last_sync_at=None,
                     tx_power_dbm=NAN, temperature_c=INF, avg_rx_dbm=NAN)
    assert pon.tx_power_dbm is None
    assert pon.temperature_c is None
    assert pon.avg_rx_dbm is None
    card = OltCardOut(slot=1, cpu_pct=NAN, ram_pct=Decimal("55.5"))
    assert card.cpu_pct is None and card.ram_pct == 55.5
    zone = ZoneOut(id=1, owner_id=1, name="Z", external_id=None,
                   latitude=NAN, longitude=Decimal("110.8"),
                   splitter_count=0, onu_count=0)
    assert zone.latitude is None and zone.longitude == 110.8
    point = GraphSeriesPoint(sampled_at=datetime(2026, 12, 6, tzinfo=UTC),
                             rx_dbm=NAN, olt_rx_dbm=Decimal("-31.0"))
    assert point.rx_dbm is None and point.olt_rx_dbm == -31.0


def test_finite_case_sql_menyaring_nan_dan_infinity():
    from sqlalchemy.dialects import postgresql

    stmt = select(finite_case(OnuSignalHistory.tx_power_dbm))
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "abs(" in sql and "'Infinity'::numeric" in sql


def test_agregat_sinyal_python_tx_nan_tidak_meracuni_rata_rata():
    base = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    rows = [
        SimpleNamespace(sampled_at=base, rx_power_dbm=Decimal("-20"),
                        tx_power_dbm=Decimal("2.0"),
                        olt_rx_power_dbm=Decimal("-30"),
                        status="online", source=None),
        SimpleNamespace(sampled_at=base + timedelta(minutes=5),
                        rx_power_dbm=Decimal("-22"),
                        tx_power_dbm=NAN,
                        olt_rx_power_dbm=Decimal("-32"),
                        status="online", source=None),
    ]
    points = onu_service.aggregate_signal_points(rows, timedelta(hours=1))
    assert len(points) == 1
    assert points[0].tx_power_dbm == 2.0
    assert points[0].rx_power_dbm == -21.0


# --- B1/P6: predikat PON dan armada kehadiran -------------------------------


def test_predikat_pon_bentuk_sql():
    from sqlalchemy.dialects import postgresql

    m = OnuTrafficHistory
    pred = gsvc._pon_predicate(None, m.slot, m.port, m.onu_id, (1, 2, [5, 6]))
    sql = str(select(m.onu_id).where(pred).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "slot = 1" in sql and "port = 2" in sql
    assert "slot IS NULL" in sql and "IN (5, 6)" in sql
    # Tanpa anggota warisan: hanya cabang cap posisi.
    pred = gsvc._pon_predicate(None, m.slot, m.port, m.onu_id, (1, 2, []))
    sql = str(select(m.onu_id).where(pred).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "IS NULL" not in sql


def test_armada_dari_interval_kehadiran():
    base = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    width = timedelta(hours=1)
    rows = [(base + timedelta(hours=h), 1, 1, 1, 1) for h in range(4)]
    intervals = {
        # Hadir sepanjang jendela.
        1: [(base - timedelta(hours=2), base + timedelta(hours=5))],
        # Pindah masuk di tengah bucket 1, keluar sesudah bucket 2.
        2: [(base + timedelta(minutes=90), base + timedelta(hours=3))],
        # Hanya bucket terakhir.
        3: [(base + timedelta(hours=3), base + timedelta(hours=4))],
        # Keluar-masuk dalam bucket 1 yang sama: terhitung sekali.
        4: [(base + timedelta(minutes=70), base + timedelta(minutes=80)),
            (base + timedelta(minutes=100), base + timedelta(minutes=110))],
    }
    by_bucket, fleet = gsvc._fleet_from_intervals(intervals, rows, width)
    assert by_bucket[base] == 1
    assert by_bucket[base + timedelta(hours=1)] == 3
    assert by_bucket[base + timedelta(hours=2)] == 2
    assert by_bucket[base + timedelta(hours=3)] == 2
    assert fleet == 2
    assert gsvc._fleet_from_intervals(intervals, [], width) == ({}, 0)


def test_segmen_run_posisi_down_tetap_armada():
    base = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    end = base + timedelta(hours=6)
    segments = gsvc._segments_from_boundaries(
        # ONU 1: di PON ini sebelum rentang, keluar jam 3, kembali jam 5.
        # ONU 2: di PON lain sebelum rentang, masuk jam 1, lalu down
        # (tidak ada sampel posisi lain): segmen terbuka sampai akhir.
        {1: (base - timedelta(hours=2), 1), 2: (base - timedelta(hours=1), 0)},
        {1: [(base, 1), (base + timedelta(hours=3), 0),
             (base + timedelta(hours=5), 1)],
         2: [(base + timedelta(hours=1), 1)],
         # ONU 3: tanpa keadaan awal, masuk jam 2 keluar jam 4.
         3: [(base + timedelta(hours=2), 1),
             (base + timedelta(hours=4), 0)]},
        end)
    assert segments[1] == [(base - timedelta(hours=2),
                            base + timedelta(hours=3)),
                           (base + timedelta(hours=5), end)]
    assert segments[2] == [(base + timedelta(hours=1), end)]
    assert segments[3] == [(base + timedelta(hours=2),
                            base + timedelta(hours=4))]


def test_kunci_unik_rollup_memuat_posisi():
    idx = next(i for i in OnuGraphRollup.__table__.indexes
               if i.name == "uq_onu_graph_rollup_onu_kind_hour_pos")
    assert [c.name for c in idx.columns] == [
        "onu_id", "kind", "hour_start", "slot", "port"] and idx.unique
    assert idx.dialect_options["postgresql"]["nulls_not_distinct"] is True


# --- tiga bug 2026-12-02 -----------------------------------------------------


def test_tiga_bug_20261202_tidak_regresi():
    # 1. Status perhatian adalah nilai enum onu_status yang sah.
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= {
        "online", "offline", "los", "dying_gasp", "power_off", "unknown"}
    # 2. rx_power_dbm respons angka, bukan string Decimal.
    assert isinstance(_onu_row(Decimal("-20")).rx_power_dbm, float)
    # 3. Interval date_bin berupa timedelta (bentuk SQL bucketed).
    from sqlalchemy.dialects import postgresql

    bucket = onu_repo.func.date_bin(
        timedelta(minutes=30), OnuSignalHistory.sampled_at,
        onu_repo._SIGNAL_EPOCH)
    sql = str(select(bucket).compile(dialect=postgresql.dialect()))
    assert "date_bin" in sql


# --- DB nyata ----------------------------------------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed_pon(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r109_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r109_{tag}", host="192.0.2.109", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=32000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pons = []
        for port in (1, 2):
            pon = PonPort(olt_id=olt.id, slot=1, port=port)
            db.add(pon)
            pons.append(pon)
        await db.flush()
        onus = []
        # ONU A kini di PON 2 (pindah dari PON 1), ONU B di PON 1,
        # ONU C di PON 1 dengan sampel lama tanpa cap posisi.
        for i, pon in enumerate((pons[1], pons[0], pons[0])):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                      serial_number=f"R109{tag.upper()}{i:04d}",
                      status="online", config_state="success")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        ids = SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id,
            pon_ids=[p.id for p in pons], onu_ids=[o.id for o in onus])
        await db.commit()
        return ids


async def _cleanup_pon(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(ids.onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(ids.onu_ids)))
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id.in_(ids.onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id.in_(ids.pon_ids)))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


async def test_db_seri_pon_mengikuti_cap_posisi_sampel():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    a_id, b_id, c_id = ids.onu_ids
    base = gsvc._floor_bucket(datetime.now(UTC)) - timedelta(hours=6)
    try:
        async with SessionLocal() as db:
            for hour in range(4):
                at = base + timedelta(hours=hour)
                # A di PON 1 pada 2 jam pertama (bps 1M), lalu pindah
                # ke PON 2 (bps 3M).
                db.add(OnuTrafficHistory(
                    onu_id=a_id, in_octets=1, out_octets=2,
                    in_bps=1_000_000 if hour < 2 else 3_000_000,
                    out_bps=500_000, sampled_at=at,
                    slot=1, port=1 if hour < 2 else 2, onu_index=1))
                # B tetap di PON 1 (bps 2M).
                db.add(OnuTrafficHistory(
                    onu_id=b_id, in_octets=1, out_octets=2,
                    in_bps=2_000_000, out_bps=1_000_000, sampled_at=at,
                    slot=1, port=1, onu_index=2))
                # C sampel lama tanpa cap posisi (bps 4M): jatuh ke
                # keanggotaan PON 1 saat ini.
                db.add(OnuTrafficHistory(
                    onu_id=c_id, in_octets=1, out_octets=2,
                    in_bps=4_000_000, out_bps=2_000_000, sampled_at=at))
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            pon1 = await gsvc.pon_traffic_series(db, admin, ids.olt_id, 1, 1, "1d")
            pon2 = await gsvc.pon_traffic_series(db, admin, ids.olt_id, 1, 2, "1d")
        by_time1 = {p.sampled_at: p for p in pon1.points}
        by_time2 = {p.sampled_at: p for p in pon2.points}
        # PON 1 jam awal: A(1M)+B(2M)+C(4M) rata-rata per ONU.
        first = by_time1[base]
        assert first.download_bps == 2_333_333 or first.download_bps == 2333333
        assert first.onu_measured == 3 and first.onu_total == 3
        # PON 1 jam akhir: A sudah pindah, tinggal B+C.
        last1 = by_time1[base + timedelta(hours=3)]
        assert last1.download_bps == 3_000_000
        assert last1.onu_measured == 2 and last1.onu_total == 2
        # PON 2: hanya sampel A sesudah pindah.
        assert base not in by_time2
        last2 = by_time2[base + timedelta(hours=3)]
        assert last2.download_bps == 3_000_000
        assert last2.onu_measured == 1 and last2.onu_total == 1
    finally:
        await _cleanup_pon(ids)


async def test_db_rollup_terpisah_per_posisi_dan_armada_tidak_ganda():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    a_id = ids.onu_ids[0]
    base = gsvc._floor_bucket(datetime.now(UTC)) - timedelta(hours=3)
    try:
        async with SessionLocal() as db:
            # Pindah PON di tengah satu bucket 30 menit yang sama.
            db.add(OnuTrafficHistory(
                onu_id=a_id, in_octets=1, out_octets=2,
                in_bps=1_000_000, out_bps=500_000, sampled_at=base,
                slot=1, port=1, onu_index=1))
            db.add(OnuTrafficHistory(
                onu_id=a_id, in_octets=1, out_octets=2,
                in_bps=3_000_000, out_bps=1_500_000,
                sampled_at=base + timedelta(minutes=10),
                slot=1, port=2, onu_index=1))
            await db.commit()
            await gsvc.recompute_rollup(
                db, base, base + timedelta(hours=1), onu_ids=[a_id],
                kinds=("traffic",))
            await db.commit()
            rows = (await db.execute(
                select(OnuGraphRollup.slot, OnuGraphRollup.port,
                       OnuGraphRollup.sum_a, OnuGraphRollup.n_a)
                .where(OnuGraphRollup.onu_id == a_id,
                       OnuGraphRollup.kind == "traffic")
                .order_by(OnuGraphRollup.port))).all()
            assert [(r.port, int(r.sum_a), r.n_a) for r in rows] == [
                (1, 1_000_000, 1), (2, 3_000_000, 1)]
            # Seri armada bucket 30 menit: ONU pindah dihitung sekali
            # dengan rata-rata gabungan kedua posisinya.
            admin = await db.get(User, ids.admin_id)
            fleet = await gsvc.series(db, admin, "traffic", "1d", ids.olt_id)
            point = next(p for p in fleet.points if p.sampled_at == base)
            assert point.onu_measured == 1 and point.onu_total == 1
            assert point.download_bps == 2_000_000
            # Seri PON 1 hanya memuat sampel posisi PON 1.
            pon1 = await gsvc.pon_traffic_series(db, admin, ids.olt_id, 1, 1, "1d")
            p1 = next(p for p in pon1.points if p.sampled_at == base)
            assert p1.download_bps == 1_000_000 and p1.onu_total == 1
    finally:
        await _cleanup_pon(ids)


async def test_db_tx_nan_tidak_meracuni_bucket_sinyal():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    onu_id = ids.onu_ids[1]
    base = gsvc._floor_bucket(datetime.now(UTC)) - timedelta(hours=2)
    try:
        async with SessionLocal() as db:
            for minute, tx in ((0, Decimal("2.0")), (5, NAN), (10, Decimal("4.0"))):
                db.add(OnuSignalHistory(
                    onu_id=onu_id, rx_power_dbm=Decimal("-22.0"),
                    tx_power_dbm=tx, olt_rx_power_dbm=Decimal("-30.0"),
                    status="online", sampled_at=base + timedelta(minutes=minute)))
            await db.commit()
            rows = await onu_repo.signal_history_bucketed(
                db, onu_id, base - timedelta(hours=1), timedelta(hours=1))
        assert rows
        _start, rx, tx_avg, _olt_rx, _status, _count = rows[0]
        assert rx == -22.0
        assert tx_avg == 3.0  # NaN disaring, bukan meracuni avg
        assert math.isfinite(tx_avg)
    finally:
        await _cleanup_pon(ids)


async def test_db_perhatian_rx_nan_jadi_tanpa_bacaan():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    onu_id = ids.onu_ids[1]
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            onu.status = "los"
            onu.rx_power_dbm = NAN
            await db.commit()
            # Scope satu OLT tes: basis data bersama server memuat
            # ONU perhatian lain yang bisa menggeser baris ini dari
            # 8 teratas cakupan global.
            scope = select(Olt.id).where(Olt.id == ids.olt_id)
            rows, _total, _kinds = await onu_repo.attention_onus(
                db, scope)
        mine = [r for r in rows if r["onu_id"] == onu_id]
        assert mine and mine[0]["rx_power_dbm"] is None
        assert "NaN" not in json.dumps(rows, default=str)
    finally:
        await _cleanup_pon(ids)


# --- A2: parse revokasi dan settings tahan nilai rusak -----------------------


class _SettingDb:
    """Sesi fake baris settings: get/scalar menjawab satu baris."""

    def __init__(self, row):
        self.row = row
        self.added = []

    async def get(self, _model, _pk):
        return self.row

    async def scalar(self, _stmt):
        return self.row

    def add(self, obj):
        self.added.append(obj)


async def test_revokasi_jalur_tulis_tahan_baris_rusak():
    from app.models.setting import Setting
    from app.services import auth_service

    # Nilai bukan dict (suntingan manual/korupsi): bentuk lama
    # dict(row.value)/(value or {}).get meledak, logout 500 dan
    # revokasi tidak tercatat. Kini baris rusak tertimpa keadaan sah.
    for rusak in ([1, 2], "teks", 42):
        row = Setting(key=auth_service.REVOKED_BEFORE_KEY, value=rusak)
        db = _SettingDb(row)
        assert await auth_service.revocation_epoch(db, 7) is None
        assert await auth_service.is_token_jti_recorded(
            db, auth_service.REVOKED_TOKENS_KEY, "jti") is False
        await auth_service.record_revocation_epoch(db, 7, epoch=1000.0)
        assert row.value == {"7": 1000.0}
        assert await auth_service.revocation_epoch(db, 7) == 1000.0

        row2 = Setting(key=auth_service.REVOKED_TOKENS_KEY, value=rusak)
        db2 = _SettingDb(row2)
        future = datetime.now(UTC).timestamp() + 3600
        await auth_service.record_token_jti(
            db2, auth_service.REVOKED_TOKENS_KEY, "jti-1", future)
        assert row2.value == {"jti-1": future}
        assert await auth_service.consume_sse_token(db2, "sse-1", future)
        assert await auth_service.consume_sse_token(db2, "sse-1", future) \
            is False


async def test_load_rantai_onboarding_rusak_jadi_tidak_ada_record():
    from app.models.setting import Setting
    from app.services import olt_onboarding

    for rusak in ([1], "teks", 42, {"state": 1, "stages": []},
                  {"state": "running", "stages": "bukan-list"},
                  {"state": "running", "stages": [{"key": "x"}]}):
        db = _SettingDb(Setting(key="olt_sync:1", value=rusak))
        assert await olt_onboarding._load(db, 1) is None
    # Bentuk sah = bentuk _blank: sejak putaran 131 tahap wajib
    # membawa semua field yang diindeks pemakai record.
    from datetime import UTC, datetime

    sah = olt_onboarding._blank(datetime.now(UTC), "test")
    sah["state"] = "running"
    db = _SettingDb(Setting(key="olt_sync:1", value=sah))
    assert await olt_onboarding._load(db, 1) == sah


def test_koersi_pengaturan_lanjutan_rusak_ke_default():
    from app.services.olt_service import ADVANCED_DEFAULTS, _coerce_advanced

    assert _coerce_advanced({}) == ADVANCED_DEFAULTS
    rusak = {"polling_status_seconds": "abc",
             "polling_optical_seconds": -5,
             "traffic_sample_minutes": True,
             "auto_save_config_enabled": "ya",
             "auto_delete_missing_enabled": False,
             "polling_metadata_seconds": 120}
    out = _coerce_advanced(rusak)
    assert out["polling_status_seconds"] == 60
    assert out["polling_optical_seconds"] == 900
    assert out["traffic_sample_minutes"] == 5
    assert out["auto_save_config_enabled"] is True
    assert out["auto_delete_missing_enabled"] is False
    assert out["polling_metadata_seconds"] == 120


def test_settings_out_olt_rusak_tidak_422():
    from app.services.olt_service import _settings_out

    olt = SimpleNamespace(
        id=1, name="OLT", host="192.0.2.1", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="u",
        cli_password_enc="x", cli_enable_password_enc=None,
        snmp_version="v2c", snmp_port=161, snmp_community_enc="x",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version=None, firmware_version=None,
        settings={"connection_note": 42, "ntp_servers": "10.0.0.1",
                  "iptv_enabled": "false", "max_igmp_channels": "banyak",
                  "snmp_traps_enabled": 0})
    out = _settings_out(olt)
    assert out.connection_note is None
    assert out.ntp_servers == []
    assert out.iptv_enabled is True
    assert out.max_igmp_channels is None
    assert out.snmp_traps_enabled is True

    olt.settings = {"ntp_servers": ["10.0.0.1", 7, "10.0.0.2"],
                    "max_igmp_channels": 64, "iptv_enabled": False}
    out = _settings_out(olt)
    assert out.ntp_servers == ["10.0.0.1", "10.0.0.2"]
    assert out.max_igmp_channels == 64
    assert out.iptv_enabled is False


# --- A3: gema galat terpotong ------------------------------------------------


def test_short_repr_dan_short_names_terpotong():
    from app.core.exceptions import short_names, short_repr

    assert short_repr(7) == "7"
    assert short_repr("abc") == "'abc'"
    raksasa = "x" * 5000
    gema = short_repr(raksasa)
    assert len(gema) < 120 and "5002 characters" in gema
    names = short_names([f"kunci_{i}" for i in range(50)])
    assert "(+42 more)" in names and len(names) < 200
    assert short_names(["a" * 100]).startswith("a" * 40)


def test_gema_validator_aksi_terbatas():
    from app.core.exceptions import ValidationAppError
    from app.services import onu_action_service as oas

    with pytest.raises(ValidationAppError) as exc:
        oas._int_field({"vlan": ["x" * 5000]}, "vlan", lo=1, hi=4094)
    assert len(str(exc.value)) < 200
    with pytest.raises(ValidationAppError) as exc:
        oas._reject_foreign_action_fields(
            "wifi-port", {f"asing_{i}": 1 for i in range(100)})
    assert "(+92 more)" in str(exc.value)


async def test_db_armada_pon_down_tetap_terhitung_dan_segmen_keluar_masuk():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    a_id, b_id, c_id = ids.onu_ids
    base = gsvc._floor_bucket(datetime.now(UTC)) - timedelta(hours=6)
    half = timedelta(minutes=30)
    try:
        async with SessionLocal() as db:
            for k in range(6):
                at = base + half * k
                # A selalu di PON 1 (1M).
                db.add(OnuTrafficHistory(
                    onu_id=a_id, in_octets=1, out_octets=2,
                    in_bps=1_000_000, out_bps=500_000, sampled_at=at,
                    slot=1, port=1, onu_index=1))
                # B hanya bucket pertama lalu down (tanpa sampel
                # posisi lain): tetap armada PON 1.
                if k == 0:
                    db.add(OnuTrafficHistory(
                        onu_id=b_id, in_octets=1, out_octets=2,
                        in_bps=2_000_000, out_bps=1_000_000, sampled_at=at,
                        slot=1, port=1, onu_index=2))
                # C: PON 1 bucket 0-1, PON 2 bucket 2-3, kembali
                # PON 1 bucket 4-5 (3M).
                db.add(OnuTrafficHistory(
                    onu_id=c_id, in_octets=1, out_octets=2,
                    in_bps=3_000_000, out_bps=1_500_000, sampled_at=at,
                    slot=1, port=2 if k in (2, 3) else 1, onu_index=3))
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            pon1 = await gsvc.pon_traffic_series(
                db, admin, ids.olt_id, 1, 1, "1d")
        by_time = {p.sampled_at: p for p in pon1.points}
        first = by_time[base]
        assert first.onu_measured == 3 and first.onu_total == 3
        # Bucket 2 (C di PON 2, B down): terukur hanya A, tetapi
        # armada tetap A+B karena B tidak pindah, hanya berhenti
        # bersampel. Bentuk lama mengeluarkan B dari penyebut dan
        # bucket ini tampil sebagai cakupan penuh 1/1.
        gap = by_time[base + half * 2]
        assert gap.onu_measured == 1 and gap.onu_total == 2
        assert gap.download_bps == 1_000_000
        # Bucket 4 (C kembali): armada A+B+C, terukur A+C.
        back = by_time[base + half * 4]
        assert back.onu_measured == 2 and back.onu_total == 3
        assert back.download_bps == 2_000_000
    finally:
        await _cleanup_pon(ids)


# --- B2: recheck worker job tulis menunda saat kunci OLT tidak terpegang ----


async def test_worker_job_tulis_ditunda_saat_kunci_olt_sibuk(monkeypatch):
    from app.models.job import Job
    from app.models.olt import Olt
    from app.worker import main as worker_main

    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=11, job_type="authorize_onu", status="running",
        started_at=token, created_at=now, created_by=None,
        onu_id=5, olt_id=8)
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            return None

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_try_lock(_db, _olt_id, timeout_ms=None):
        return olt, False  # kunci sibuk: baca tanpa kunci

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_defer_expired(*_a, **_kw):
        return False

    async def fake_requeue(_db, _job, _delay, reason, started_at=None):
        captured["requeued"] = reason

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_try_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_defer_expired", fake_defer_expired)
    monkeypatch.setattr(worker_main.job_repo, "requeue_unpenalized",
                        fake_requeue)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    await worker_main.run_job(11, 8, token)
    assert "requeued" in captured
    assert "executed" not in captured


# --- B6: kunci settings bersama ----------------------------------------------


class _PgFakeDb:
    """Sesi fake berdielek Postgres: mencatat execute, menjawab get."""

    def __init__(self, row=None):
        self.row = row
        self.statements = []
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(str(stmt))

        class _Result:
            def scalars(self):
                return SimpleNamespace(all=lambda: [])

        return _Result()

    async def get(self, _model, _pk):
        return self.row

    async def scalar(self, _stmt):
        # Putaran 276: get_settings membaca kolom value saja.
        return getattr(self.row, "value", None)

    def add(self, obj):
        self.row = obj

    async def commit(self):
        pass


async def test_kunci_settings_advisory_per_kunci():
    from app.repositories import setting_repo

    db = _PgFakeDb()
    await setting_repo.lock_setting(db, "vpn_settings")
    assert any("pg_advisory_xact_lock" in s for s in db.statements)


async def test_tr069_update_settings_mengunci_dan_upsert():
    from app.services import tr069_service

    db = _PgFakeDb()
    user = SimpleNamespace(id=7, role="superadmin")
    out = await tr069_service.update_settings(db, {"enabled": False}, user)
    assert out["enabled"] is False
    assert any("pg_advisory_xact_lock" in s for s in db.statements)
    assert any("INSERT INTO settings" in s for s in db.statements)


async def test_vpn_api_token_membaca_ulang_di_bawah_kunci():
    import base64

    from app.core.security import encrypt_secret
    from app.models.setting import Setting
    from app.services import vpn_service

    # Snapshot pemanggil kosong (download pertama), tetapi penulis
    # bersamaan sudah membuat token: baca ulang di bawah kunci
    # mengembalikan token yang ada, bukan membuat induk kedua.
    existing = "token-induk-yang-sudah-ada"
    row = Setting(key=vpn_service.SETTING_KEY, value={
        **vpn_service.DEFAULTS,
        "api_token_enc": base64.b64encode(
            encrypt_secret(existing)).decode()})
    db = _PgFakeDb(row)
    token = await vpn_service.api_token(db, cfg=dict(vpn_service.DEFAULTS))
    assert token == existing
    assert any("pg_advisory_xact_lock" in s for s in db.statements)
    assert not any("INSERT INTO settings" in s for s in db.statements)


# --- B7: enqueue menolak baris ter-soft-delete --------------------------------


async def test_enqueue_menolak_onu_terhapus_kecuali_delete():
    from contextlib import asynccontextmanager

    from app.core.exceptions import ValidationAppError
    from app.models.onu import Onu
    from app.services import job_service

    deleted_onu = SimpleNamespace(
        id=5, olt_id=8, deleted_at=datetime.now(UTC))

    class _Db:
        def __init__(self):
            self.added = []

        async def get(self, model, _id):
            if model is Onu:
                return deleted_onu
            return SimpleNamespace(id=8, deleted_at=None, is_active=True)

        def add(self, obj):
            self.added.append(obj)

        @asynccontextmanager
        async def begin_nested(self):
            yield

        async def flush(self):
            pass

        def __contains__(self, obj):
            return obj in self.added

    db = _Db()
    with pytest.raises(ValidationAppError, match="not found"):
        await job_service.enqueue(
            db, "resync_onu", olt_id=8, onu_id=5)
    # delete_onu tetap sah: handlernya mengakui baris terhapus
    # sebagai sukses idempoten.
    job = await job_service.enqueue(db, "delete_onu", olt_id=8, onu_id=5)
    assert job.job_type == "delete_onu"


# --- B8: fase PowerOff punya produsen ------------------------------------------


def test_fase_poweroff_memetakan_power_off():
    from app.drivers.zte_c320 import PHASE_TEXT_TO_STATUS

    assert PHASE_TEXT_TO_STATUS["poweroff"] == "power_off"


# --- B3/B5: balapan kunci PON dan default OLT (DB server) ---------------------


async def test_db_move_menolak_sebelum_delete_saat_slot_terklaim(
        monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import asyncio

    from app.core.exceptions import CommandRejectedError
    from app.drivers.types import DriverResult

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    ids = await _seed_pon(uuid.uuid4().hex[:6])
    _a_id, b_id, c_id = ids.onu_ids
    pon1_id, pon2_id = ids.pon_ids
    driver_calls = {"delete": 0}

    class _Driver:
        async def list_onu_ids(self, _slot, port):
            return {1} if port == 2 else {2, 3}

        async def delete(self, *_a):
            driver_calls["delete"] += 1
            return DriverResult(success=True, raw_command="no onu",
                                raw_output="ok")

    try:
        async with SessionLocal() as db:
            pon2 = await db.get(PonPort, pon2_id)
            pon2.max_onus = 2  # A mengisi 1, tersisa 1 slot
            await db.commit()
        job = SimpleNamespace(
            id=990109, job_type="move_onu", onu_id=b_id,
            olt_id=ids.olt_id, payload={"pon_port_id": pon2_id},
            created_by=ids.admin_id)

        async def run_move():
            async with SessionLocal() as db:
                return await onu_service.move_onu(db, job, _Driver())

        async with SessionLocal() as holder:
            # Transaksi lain memegang kunci baris PON tujuan.
            await holder.scalar(select(PonPort).where(
                PonPort.id == pon2_id).with_for_update())
            task = asyncio.create_task(run_move())
            await asyncio.sleep(1.0)
            assert driver_calls["delete"] == 0  # move tertahan kunci
            # Klaim slot terakhir di transaksi pemegang kunci yang
            # sama: sesi terpisah akan tertahan kunci KEY SHARE FK
            # onus.pon_port_id melawan FOR UPDATE holder dan
            # mengunci mati tes (terbukti di DB server 2026-12-06).
            c_onu = await holder.get(Onu, c_id)
            c_onu.pon_port_id = pon2_id
            c_onu.onu_index = 2
            c_onu.config_state = "configuring"
            await holder.commit()
            with pytest.raises(CommandRejectedError, match="full"):
                await task
        assert driver_calls["delete"] == 0
        async with SessionLocal() as db:
            b_onu = await db.get(Onu, b_id)
            assert b_onu.pon_port_id == pon1_id
            assert b_onu.onu_index == 2
            assert b_onu.config_state == "success"
    finally:
        await _cleanup_pon(ids)


async def test_db_kosongkan_override_menilai_default_segar():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import asyncio

    from app.core.exceptions import ConflictError
    from app.schemas.olt import PonPortUpdate
    from app.services import olt_service

    ids = await _seed_pon(uuid.uuid4().hex[:6])
    pon1_id = ids.pon_ids[0]
    try:
        async with SessionLocal() as db:
            pon1 = await db.get(PonPort, pon1_id)
            pon1.max_onus = 100  # override; PON berisi B dan C
            await db.commit()

        async def run_clear():
            async with SessionLocal() as db:
                admin = await db.get(User, ids.admin_id)
                return await olt_service.update_pon_port(
                    db, ids.olt_id, 1, 1,
                    PonPortUpdate(max_onus=None), admin)

        async with SessionLocal() as holder:
            # Penurunan default OLT ter-commit di antara baca awal
            # dan kunci PON pada jalur pengosongan override.
            olt = await holder.scalar(select(Olt).where(
                Olt.id == ids.olt_id).with_for_update())
            olt.max_onu_per_port = 1
            task = asyncio.create_task(run_clear())
            await asyncio.sleep(1.0)
            await holder.commit()
            with pytest.raises(ConflictError):
                await task
        async with SessionLocal() as db:
            pon1 = await db.get(PonPort, pon1_id)
            assert pon1.max_onus == 100  # override tidak hilang
    finally:
        await _cleanup_pon(ids)
