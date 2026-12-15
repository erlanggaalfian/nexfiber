"""Putaran 117 area E (kinerja) + F (tes).

E117-1: fallback zone/splitter daftar dan ekspor CSV memakai parse
ringan dua token (parse_zone_splitter), not parse metadata penuh
per rows; hasilnya dipaku setara parse penuh dan byte CSV tetap
identik jalur OnuRow.

E117-2: seri Graph Data is not lagi jatuh ke agregasi mentah seluruh
armada only karena segelintir ONU belum ter-rollup after refresh
15-minute time limit. Anti-join cakupan mengembalikan id tak tercakup sebatas
plafon; jalur hibrida menggabungkan tingkat dalam rollup dengan
tingkat dalam mentah terbatas id itu. Signal bucket 30-minute time limit
diagregasi langsung per hour_start (rollup signal satu baris per
ONU per bucket), traffic tetap dua tingkat. Probe refresh rollup
enam ujung menjadi satu statement dan tumpang tindih jendelanya
satu bucket. Validasi filter job dua probe menjadi satu UNION ALL.

E117-3: migrasi autovacuum rapat on tabel panas index-only.

F117-1: deadlock/serialization failure on jalur API dijawab 409
jujur lewat satu definisi klasifikasi bersama worker, not 500.

F117-2/F117-3: pin cabang tipis putaran 115/116 (klasifikasi
deadlock varian, hasil job sekali-percobaan, urutan kunci
pon_change_zone, upsert PON tanpa baris OLT, PPPoE pohon segar,
penanda deleting refresh, tulis-ulang penanda purge, kontras log
S14, OPTIONS path dikenal, batas koordinat) dan regresi tiga bug
2026-12-02.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import json
import pathlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    NotFoundError,
    ValidationAppError,
    is_deadlock_or_serialization,
)
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import (
    Onu,
    OnuGraphRollup,
    OnuSignalHistory,
    OnuStatus,
    OnuTrafficHistory,
)
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.repositories import onu_repo
from app.schemas.graph_data import GraphRetention
from app.schemas.olt import PonZoneChange
from app.schemas.onu import OnuRow
from app.services import genieacs_service as acs
from app.services import graph_data_service as svc
from app.services import (
    job_service,
    olt_service,
    onu_service,
    sync_service,
    tr069_service,
    vpn_service,
)
from app.services.onu_device_metadata import (
    parse_device_description,
    parse_zone_splitter,
)
from app.worker import main as worker_main

BASE = datetime(2026, 12, 6, tzinfo=UTC)


def _compile(stmt):
    compiled = stmt.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


def _sql(stmt) -> str:
    return _compile(stmt)[0].lower()


class _Scalars:
    def __init__(self, values=()):
        self._values = list(values)

    def all(self):
        return list(self._values)

    def __iter__(self):
        return iter(self._values)


class _Result:
    def __init__(self, rows=None, one_value=None, scalars_values=()):
        self._rows = list(rows or [])
        self._one = one_value
        self._scalars = list(scalars_values)

    def all(self):
        return list(self._rows)

    def one(self):
        return self._one

    def scalars(self):
        return _Scalars(self._scalars)

    def __iter__(self):
        return iter(self._rows)


# --- E117-1: parse ringan zone/splitter -------------------------------------


def test_parse_zone_splitter_setara_parse_penuh():
    cases = [
        None,
        "",
        "teks bebas tanpa token",
        "name_Rumah zone_WNG descr_Jl. A odb_WNG-01B0102 authd_20260101",
        "ZONE_WNG ODB_ODP WNG-01B0102 lat -7.1 long 110.2",
        "zone_None odb_None",
        "zone_WNG\r\nodb_WNG-01B0102_auth",
        "descr_Alamat_zone_WNG_odb_WNG-01B0102_contact_0800_extid_X1",
        "odb_WNG-01B0102_authd_20260101 zone_WNG",
        "zone_WNG_timur odb_WNG-01B0102",
        "zone_WNG odb_ODP WNG-01B0102 lat -7 long 110 sisa",
        "name_A zone_WNG odb_WNG-01B0102_auth",
        "zone_WNG odb_",
        "zone_ odb_WNG-01B0102",
    ]
    for desc in cases:
        meta = parse_device_description(desc)
        assert parse_zone_splitter(desc) == (meta.zone, meta.splitter), desc


def _onu_ns(**over):
    base = dict(
        id=1, serial_number="R117SERIAL1", name="Rumah A",
        customer_name="Budi", customer_id="C-117", olt_id=8,
        onu_index=11, onu_type="F660", status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-26.50"), olt_rx_power_dbm=Decimal("-18.20"),
        last_seen_at=datetime(2026, 12, 6, 1, 2, 3, tzinfo=UTC),
        last_down_at=None, last_down_reason=None,
        description="zone_WNG odb_WNG-01B0102",
        ip_address=None, wan_ip_address=None,
    )
    return SimpleNamespace(**{**base, **over})


def _old_tuple(onu, zone="Zone 1", splitter="SPL-01"):
    return (onu, "OLT-A", 4, 1, "SMARTOLT-10M", "10M", 100,
            zone, splitter, None, None, 10240, 10240, "online", None, None)


def _export_tuple(onu, zone="Zone 1", splitter="SPL-01"):
    return (onu.serial_number, onu.name, onu.customer_id,
            onu.customer_name, "OLT-A", 4, 1, onu.onu_index,
            onu.onu_type, onu.status, onu.admin_state,
            onu.rx_power_dbm, onu.olt_rx_power_dbm,
            "SMARTOLT-10M", "10M", 100, zone, splitter,
            onu.last_seen_at, onu.last_down_reason, onu.description)


def test_fallback_daftar_dan_csv_tanpa_parse_penuh(monkeypatch):
    def _boom(*_a, **_k):
        raise AssertionError("parse penuh is not boleh dipanggil jalur ringan")

    monkeypatch.setattr(onu_service, "parse_device_description", _boom)
    structured = _onu_ns(
        description="name_Rumah_zone_WNG_descr_Jl._A_odb_WNG-01B0102_authd_20260101")
    row = onu_service._row(
        *_old_tuple(structured, zone=None, splitter=None),
        fields=OnuRow.model_fields)
    assert row["zone_name"] == "WNG"
    assert row["splitter_name"] == "WNG-01B0102"
    cells = onu_service._csv_cells_from_export_row(
        _export_tuple(structured, zone=None, splitter=None))
    header = [label for _, label in onu_service.CSV_COLUMNS]
    assert cells[header.index("Zone")] == "WNG"
    assert cells[header.index("Splitter")] == "WNG-01B0102"


def test_csv_parse_ringan_byte_identik_dengan_onurow():
    descriptions = [
        "zone_WNG odb_WNG-01B0102",
        "name_Rumah zone_WNG descr_Jl. A odb_ODP WNG-01B0102 lat -7 long 110",
        "teks bebas",
        "zone_None odb_None",
    ]
    old_rows, new_rows = [], []
    for i, desc in enumerate(descriptions, start=1):
        onu = _onu_ns(id=i, description=desc)
        old_rows.append(_old_tuple(onu, zone=None, splitter=None))
        new_rows.append(_export_tuple(onu, zone=None, splitter=None))
    old_bytes = onu_service.csv_chunk_bytes(
        [OnuRow(**onu_service._row(*r, fields=OnuRow.model_fields))
         for r in old_rows], include_header=True, bom=True)
    new_bytes = onu_service.csv_chunk_bytes_from_export(
        new_rows, include_header=True, bom=True)
    assert new_bytes == old_bytes


# --- E117-2: seri hibrida + jalur langsung signal ----------------------------


class _SeriesDb:
    """DB palsu seri: penanda kosong, probe segar, anti-join dan
    agregat dibedakan dari bentuk SQL-nya."""

    bind = None

    def __init__(self, uncovered=(), hi=None):
        self.lo = BASE - timedelta(days=40)
        self.hi = hi or BASE + timedelta(hours=23, minutes=30)
        self.raw_min = self.lo
        self.uncovered = list(uncovered)
        self.statements: list[str] = []
        self.params: list[dict] = []
        self.coverage_calls = 0

    async def execute(self, stmt, *args, **kwargs):
        sql, params = _compile(stmt)
        lower = sql.lower()
        self.statements.append(sql)
        self.params.append(params)
        if "settings" in lower:
            return _Result(rows=[])
        if "exists" in lower:
            self.coverage_calls += 1
            return _Result(scalars_values=self.uncovered)
        if "min(" in lower and "max(" in lower:
            return _Result(one_value=(self.lo, self.hi, self.raw_min))
        if "union all" in lower:
            return _Result(rows=[(BASE + timedelta(minutes=30),
                                  20.0, 10.0, 3, 3)])
        if "onu_graph_rollup" in lower:
            return _Result(rows=[(BASE + timedelta(minutes=30),
                                  15.0, 7.0, 2, 2)])
        return _Result(rows=[(BASE + timedelta(minutes=30),
                              30.0, 15.0, 3, 3)])


class _PgSeriesDb(_SeriesDb):
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


@pytest.mark.asyncio
async def test_series_rollup_murni_bila_semua_tercakup():
    # hi mencapai akhir rentang: rollup segar penuh, jadi
    # tanpa ekor mentah putaran 288 dan bentuknya murni rollup.
    db = _SeriesDb(uncovered=[], hi=BASE + timedelta(hours=24))
    rows, source = await svc._series_rows_with_source(
        db, "traffic", BASE + timedelta(minutes=10),
        BASE + timedelta(hours=24), [1, 2], 30)
    assert source == "rollup"
    assert rows[0][3] == 2
    sql = db.statements[-1].lower()
    assert "onu_graph_rollup" in sql
    assert "union all" not in sql
    assert "onu_traffic_history" not in sql


@pytest.mark.asyncio
async def test_series_hibrida_satu_onu_tak_tercakup():
    db = _SeriesDb(uncovered=[7])
    rows, source = await svc._series_rows_with_source(
        db, "traffic", BASE + timedelta(minutes=10),
        BASE + timedelta(hours=24), [1, 2, 7], 30)
    # Hibrida melaporkan sumber mentah supaya penyebut armada PON
    # mencakup ONU tak tercakup yang barisnya ikut dilayani.
    assert source == "raw"
    assert rows[0][3] == 3
    sql = db.statements[-1].lower()
    assert "union all" in sql
    assert "onu_graph_rollup" in sql
    assert "onu_traffic_history" in sql
    params = db.params[-1]
    # Bagian mentah mulai dari tepi bucket rollup (ceil), bukan
    # awal rentang tak selaras: semantik tepi kiri identik rollup.
    assert BASE + timedelta(minutes=30) in params.values()
    assert BASE + timedelta(minutes=10) not in params.values()


@pytest.mark.asyncio
async def test_series_melewati_plafon_hibrida_jatuh_mentah():
    db = _SeriesDb(uncovered=list(range(1, 502)))
    rows, source = await svc._series_rows_with_source(
        db, "traffic", BASE, BASE + timedelta(hours=24), None, 30)
    assert source == "raw"
    sql = db.statements[-1].lower()
    assert "onu_traffic_history" in sql
    assert "union all" not in sql
    assert "onu_graph_rollup" not in sql


@pytest.mark.asyncio
async def test_series_gerbang_gagal_tanpa_antijoin():
    db = _SeriesDb(uncovered=[], hi=BASE)
    rows, source = await svc._series_rows_with_source(
        db, "signal", BASE, BASE + timedelta(hours=24), [1], 30)
    assert source == "raw"
    assert db.coverage_calls == 0
    assert "onu_signal_history" in db.statements[-1].lower()


@pytest.mark.asyncio
async def test_rollup_ready_tetap_ketat():
    db = _SeriesDb(uncovered=[7])
    assert await svc._rollup_ready(
        db, "traffic", BASE, BASE + timedelta(hours=24), [1, 7]) is False
    db2 = _SeriesDb(uncovered=[])
    assert await svc._rollup_ready(
        db2, "traffic", BASE, BASE + timedelta(hours=24), [1, 7]) is True


@pytest.mark.asyncio
async def test_uncovered_plafon_urutan_dan_cakupan_kosong():
    db = _SeriesDb(uncovered=[1, 3])
    assert await svc._uncovered_onu_ids(
        db, "signal", BASE, BASE + timedelta(hours=1), [3, 1]) == [1, 3]
    db_cap = _SeriesDb(uncovered=list(range(1, 502)))
    assert await svc._uncovered_onu_ids(
        db_cap, "signal", BASE, BASE + timedelta(hours=1), None) is None
    db_empty = _SeriesDb(uncovered=[9])
    assert await svc._uncovered_onu_ids(
        db_empty, "signal", BASE, BASE + timedelta(hours=1), []) == []
    assert db_empty.statements == []


@pytest.mark.asyncio
async def test_uncovered_pon_memakai_predikat_posisi_dan_cache_terpisah():
    db = _SeriesDb(uncovered=[7])
    await svc._uncovered_onu_ids(
        db, "traffic", BASE, BASE + timedelta(hours=1), [7, 8],
        pon=(1, 2, [7]))
    sql = db.statements[-1].lower()
    assert "onu_traffic_history.slot" in sql
    assert "onu_graph_rollup.slot" in sql
    assert 1 in db.params[-1].values()
    assert 2 in db.params[-1].values()

    pg = _PgSeriesDb(uncovered=[7])
    await svc._uncovered_onu_ids(
        pg, "traffic", BASE, BASE + timedelta(hours=1), [7, 8],
        pon=(1, 1, [7]))
    await svc._uncovered_onu_ids(
        pg, "traffic", BASE, BASE + timedelta(hours=1), [7, 8],
        pon=(1, 1, [7]))
    assert pg.coverage_calls == 1  # PON sama: cache daftar
    await svc._uncovered_onu_ids(
        pg, "traffic", BASE, BASE + timedelta(hours=1), [7, 8],
        pon=(1, 2, [7]))
    assert pg.coverage_calls == 2  # PON lain: anti-join sendiri


@pytest.mark.asyncio
async def test_rollup_sinyal_30m_langsung_trafik_dua_tingkat():
    db = _SeriesDb()
    await svc._series_rows_rollup(
        db, "signal", BASE, BASE + timedelta(hours=1), [1, 2], 30)
    sql = db.statements[-1].lower()
    assert "date_bin" not in sql
    assert "group by onu_graph_rollup.hour_start" in sql
    assert "anon_1" not in sql

    db2 = _SeriesDb()
    await svc._series_rows_rollup(
        db2, "traffic", BASE, BASE + timedelta(hours=1), [1, 2], 30)
    sql2 = db2.statements[-1].lower()
    # Putaran 126: tingkat dalam traffic bucket 30 mengelompokkan
    # hour_start langsung (setara date_bin, mengalir atas indeks),
    # tetap dua tingkat karena baris posisi bisa ganda per bucket.
    assert "date_bin" not in sql2
    assert "group by onu_graph_rollup.hour_start, onu_graph_rollup.onu_id" in sql2
    assert sql2.count("group by") >= 2


def test_date_bin_interval_timedelta_di_tingkat_dalam():
    fake = SimpleNamespace(bind=None)
    for stmt in (
            svc._raw_inner_stmt(fake, "traffic", BASE,
                                BASE + timedelta(hours=1), [1], 30),
            svc._rollup_inner_stmt(fake, "signal", BASE,
                                   BASE + timedelta(hours=1), [1], 60)):
        _sql_text, params = _compile(stmt)
        assert any(isinstance(v, timedelta) for v in params.values())
        assert not any(isinstance(v, str) and "minute" in v.lower()
                       for v in params.values())


# --- E117-4: refresh rollup ---------------------------------------------------


class _RefreshDb:
    def __init__(self, probe_row):
        self.probe_row = probe_row
        self.statements: list[str] = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(_compile(stmt)[0])
        return _Result(one_value=self.probe_row)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _patch_refresh(monkeypatch, markers=()):
    calls = []
    coarse_calls = []

    async def recompute(db, start, end, onu_ids=None,
                        kinds=("traffic", "signal")):
        calls.append((start, end, onu_ids, tuple(kinds)))
        return 2

    async def recompute_coarse(db, start, end, onu_ids=None,
                               kinds=("traffic", "signal")):
        coarse_calls.append((start, end, onu_ids, tuple(kinds)))
        return 2

    monkeypatch.setattr(svc, "_ensure_rollup_granularity",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(svc, "_ensure_rollup_position",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(svc, "_ensure_rollup_bps_cap",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(svc, "_dirty_markers",
                        AsyncMock(return_value=list(markers)))
    monkeypatch.setattr(svc, "recompute_rollup", recompute)
    monkeypatch.setattr(svc, "recompute_coarse_rollup", recompute_coarse)
    return SimpleNamespace(fine=calls, coarse=coarse_calls)


@pytest.mark.asyncio
async def test_refresh_probe_satu_statement_dan_overlap_satu_bucket(monkeypatch):
    calls = _patch_refresh(monkeypatch)
    # Per jenis: (rollup_hi, raw_min, gap_min, coarse_hi) dalam
    # satu statement (coarse_hi putaran 183).
    probe = (BASE + timedelta(hours=1), BASE - timedelta(days=1), None,
             BASE + timedelta(hours=1),
             None, BASE + timedelta(minutes=15), BASE - timedelta(hours=2),
             None)
    db = _RefreshDb(probe)
    out = await svc.refresh_rollup(db, now=BASE + timedelta(hours=2))
    assert out == {"traffic": 2, "signal": 2}
    assert len(db.statements) == 1
    sql = db.statements[0].lower()
    assert "onu_traffic_history" in sql
    assert "onu_signal_history" in sql
    assert "onu_graph_rollup_coarse" in sql
    # Traffic: bucket terakhir 01:00 -> mulai 00:30 (satu bucket).
    # Signal: belum ada rollup, celah ONU baru menarik ke 22:00.
    assert calls.fine == [
        (BASE + timedelta(minutes=30), BASE + timedelta(hours=2),
         None, ("traffic",)),
        (BASE - timedelta(hours=2), BASE + timedelta(hours=2),
         None, ("signal",)),
    ]
    # Kasar mengikuti jendela halus, ditarik mundur ke ujung
    # kasarnya: traffic coarse_hi 01:00 -> mulai -3 jam (satu
    # bucket kasar tumpang tindih), signal kasar kosong -> mulai
    # dari lantai kasar celahnya (BASE-4 jam). Ujung kasar
    # ceil240(BASE+2 jam) = BASE+4 jam.
    assert calls.coarse == [
        (BASE - timedelta(hours=3), BASE + timedelta(hours=4),
         None, ("traffic",)),
        (BASE - timedelta(hours=4), BASE + timedelta(hours=4),
         None, ("signal",)),
    ]


@pytest.mark.asyncio
async def test_refresh_jenis_tanpa_sampel_mentah_dilewati(monkeypatch):
    calls = _patch_refresh(monkeypatch)
    probe = (BASE, BASE, None, BASE,
             BASE, None, BASE - timedelta(days=1), BASE)
    db = _RefreshDb(probe)
    out = await svc.refresh_rollup(db, now=BASE + timedelta(hours=1))
    assert out == {"traffic": 2, "signal": 0}
    assert calls.fine == [(BASE - timedelta(minutes=30),
                      BASE + timedelta(hours=1), None, ("traffic",))]
    # Jenis tanpa sampel mentah dilewati kasarnya juga.
    assert calls.coarse == [(BASE - timedelta(hours=4),
                             BASE + timedelta(hours=4), None, ("traffic",))]


def _deleting_marker(updated_at):
    marker = svc._parse_dirty_marker({
        "start": BASE.isoformat(),
        "end": (BASE + timedelta(hours=1)).isoformat(),
        "kinds": ["traffic"], "onu_ids": None, "phase": "deleting",
        "updated_at": updated_at.isoformat()})
    assert marker is not None
    return marker


@pytest.mark.asyncio
async def test_refresh_penanda_deleting_segar_dilewati_basi_disembuhkan(monkeypatch):
    now = BASE + timedelta(hours=2)
    clear = AsyncMock()
    monkeypatch.setattr(svc, "_clear_dirty_marker", clear)
    calls = _patch_refresh(
        monkeypatch,
        markers=[("graph_rollup_dirty:uji",
                  _deleting_marker(now - timedelta(minutes=10)))])
    db = _RefreshDb((None,) * 8)
    out = await svc.refresh_rollup(db, now=now)
    assert out == {"traffic": 0, "signal": 0}
    assert calls.fine == []
    assert calls.coarse == []
    clear.assert_not_called()

    calls.fine.clear()
    _patch_refresh(
        monkeypatch,
        markers=[("graph_rollup_dirty:uji",
                  _deleting_marker(now - timedelta(minutes=31)))])
    # _patch_refresh memasang recompute baru yang menulis ke calls
    # lamanya sendiri; ambil daftar segar dari pemanggilan kedua.
    calls2 = _patch_refresh(
        monkeypatch,
        markers=[("graph_rollup_dirty:uji",
                  _deleting_marker(now - timedelta(minutes=31)))])
    db2 = _RefreshDb((None,) * 8)
    await svc.refresh_rollup(db2, now=now)
    assert calls2.fine == [(BASE, BASE + timedelta(hours=1), None, ("traffic",))]
    # Penyembuhan penanda ikut menurunkan ulang tingkat kasar
    # jendela penanda yang sama (putaran 183).
    assert calls2.coarse == [
        (BASE, BASE + timedelta(hours=1), None, ("traffic",))]
    clear.assert_called_once()


class _PurgeDb:
    def __init__(self, marker_exists):
        self.marker_exists = marker_exists
        self.commits = 0
        self.rollbacks = 0

    def add(self, _obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def get(self, _model, _key):
        return SimpleNamespace(value={}) if self.marker_exists else None

    async def execute(self, _stmt, *args, **kwargs):
        return SimpleNamespace(rowcount=0)


def _patch_purge(monkeypatch):
    writes, ready = [], []

    async def batched(_db, _model, _conds, progress=None, heartbeat=None):
        if progress is not None:
            progress["total"] = 5
        return 5

    async def recompute_fails(*_a, **_k):
        raise RuntimeError("recompute gagal")

    async def write(_db, start, end, kinds, onu_ids, purge_before=None):
        writes.append((start, end, tuple(kinds), onu_ids, purge_before))
        return f"graph_rollup_dirty:{len(writes)}"

    async def mark_ready(_db, key):
        ready.append(key)

    monkeypatch.setattr(svc, "get_retention",
                        AsyncMock(return_value=GraphRetention(
                            traffic=30, signal=0)))
    monkeypatch.setattr(svc, "_delete_batched", batched)
    monkeypatch.setattr(svc, "recompute_rollup", recompute_fails)
    monkeypatch.setattr(svc, "_write_dirty_marker", write)
    monkeypatch.setattr(svc, "_mark_dirty_ready", mark_ready)
    return writes, ready


@pytest.mark.asyncio
async def test_purge_recompute_gagal_penanda_hilang_ditulis_ulang(monkeypatch):
    writes, ready = _patch_purge(monkeypatch)
    purged = await svc.purge_expired(
        _PurgeDb(marker_exists=False), now=BASE + timedelta(minutes=30))
    assert purged == {"traffic": 5, "signal": 0}
    assert len(writes) == 2
    assert writes[0] == writes[1]
    assert ready == ["graph_rollup_dirty:1", "graph_rollup_dirty:2"]


@pytest.mark.asyncio
async def test_purge_recompute_gagal_penanda_ada_tidak_ditulis_ulang(monkeypatch):
    writes, ready = _patch_purge(monkeypatch)
    purged = await svc.purge_expired(
        _PurgeDb(marker_exists=True), now=BASE + timedelta(minutes=30))
    assert purged == {"traffic": 5, "signal": 0}
    assert len(writes) == 1
    assert ready == ["graph_rollup_dirty:1"]


# --- E117-5: validasi filter job satu statement ------------------------------


class _JobDb:
    """Fake sesi bentuk putaran 543: satu statement halaman
    menjawab baris (job, total, gerbang_olt, gerbang_onu)."""

    def __init__(self, page_rows=(), total=0):
        self.page_rows = list(page_rows)
        self.total = total
        self.execute_sql: list[str] = []
        self.scalar_sql: list[str] = []

    async def execute(self, stmt, *args, **kwargs):
        self.execute_sql.append(_sql(stmt))
        return list(self.page_rows)

    async def scalar(self, stmt, *args, **kwargs):
        self.scalar_sql.append(_sql(stmt))
        return self.total


@pytest.mark.asyncio
async def test_validasi_job_satu_statement_dan_tanpa_filter_tanpa_gerbang():
    # Putaran 543: gerbang keberadaan ikut statement halaman
    # sebagai EXISTS, bukan probe UNION terpisah (putaran 117).
    db = _JobDb(page_rows=[(None, 0, True, True)])
    rows, total = await job_service.list_jobs_with_total(
        db, None, olt_id=5, onu_id=9)
    assert rows == [] and total == 0
    assert len(db.execute_sql) == 1
    assert "exists" in db.execute_sql[0]
    assert "olts" in db.execute_sql[0]
    assert "onus" in db.execute_sql[0]
    assert "union all" not in db.execute_sql[0]
    assert db.scalar_sql == []

    db2 = _JobDb(page_rows=[(None, 0, True, True)])
    await job_service.list_jobs_with_total(db2, None)
    assert len(db2.execute_sql) == 1
    assert "exists" not in db2.execute_sql[0]


@pytest.mark.asyncio
async def test_validasi_job_urutan_galat_tetap():
    # Bentuk olt_id rusak: 422 sebelum statement apa pun.
    db = _JobDb()
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            db, None, olt_id="x", onu_id=9)
    assert db.execute_sql == []

    # OLT hilang mengalahkan bentuk onu_id rusak: 404 OLT dulu.
    db = _JobDb(page_rows=[(None, 0, False, True)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, onu_id=True)
    assert len(db.execute_sql) == 1
    assert "onus" not in db.execute_sql[0]

    # OLT ada, bentuk onu_id rusak: 422 sesudah gerbang.
    db = _JobDb(page_rows=[(None, 0, True, True)])
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, onu_id=True)
    assert len(db.execute_sql) == 1

    # ONU hilang: 404 ONU.
    db = _JobDb(page_rows=[(None, 0, True, False)])
    with pytest.raises(NotFoundError, match="ONU not found"):
        await job_service.list_jobs_with_total(
            db, None, olt_id=5, onu_id=9)


@pytest.mark.asyncio
async def test_list_jobs_ekor_paginasi_tanpa_validasi_ulang():
    # Bentuk CTE putaran 126: ekor paginasi menjawab satu baris
    # (job NULL, total, gerbang) dari statement halaman+total
    # yang sama (gerbang ikut sejak putaran 543).
    db = _JobDb(page_rows=[(None, 37, True, True)], total=37)
    rows, total = await job_service.list_jobs_with_total(
        db, None, olt_id=5, onu_id=9, limit=10, offset=50)
    assert rows == [] and total == 37
    # Satu statement CTE halaman+total+gerbang; hitungan ekor
    # tidak membayar validasi kedua kalinya.
    assert len(db.execute_sql) == 1
    assert db.scalar_sql == []
    assert "page as" in db.execute_sql[0]
    assert "total as" in db.execute_sql[0]
    assert "count" in db.execute_sql[0]

    # Filter hantu tetap 404 dari gerbang statement yang sama.
    db2 = _JobDb(page_rows=[(None, 0, False, True)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await job_service.list_jobs_with_total(db2, None, olt_id=5)
    assert db2.scalar_sql == []


# --- F117-1: deadlock jalur API ----------------------------------------------


class _Orig(Exception):
    def __init__(self, sqlstate=None, pgcode=None):
        super().__init__("galat basis data")
        if sqlstate is not None:
            self.sqlstate = sqlstate
        if pgcode is not None:
            self.pgcode = pgcode


class _Wrap(Exception):
    def __init__(self, orig):
        super().__init__("bungkus")
        self.orig = orig


class DeadlockDetectedError(Exception):
    pass


class SerializationFailureError(Exception):
    pass


def test_klasifikasi_deadlock_varian():
    assert is_deadlock_or_serialization(_Orig(pgcode="40001"))
    assert is_deadlock_or_serialization(_Orig(sqlstate=40001))
    assert is_deadlock_or_serialization(_Wrap(_Wrap(_Orig("40P01"))))
    cause = RuntimeError("luar")
    cause.__cause__ = _Orig("40P01")
    assert is_deadlock_or_serialization(cause)
    assert is_deadlock_or_serialization(DeadlockDetectedError())
    assert is_deadlock_or_serialization(SerializationFailureError())
    cycle = _Wrap(None)
    cycle.orig = cycle
    assert not is_deadlock_or_serialization(cycle)
    assert not is_deadlock_or_serialization(_Orig("23505"))
    assert not is_deadlock_or_serialization(RuntimeError("boom"))
    # Satu definisi bersama worker (alias nama lama worker).
    assert worker_main._is_deadlock_or_serialization is \
        is_deadlock_or_serialization


@pytest.mark.asyncio
async def test_handler_api_deadlock_409_lain_500():
    from app import main as main_module

    request = SimpleNamespace(
        method="POST",
        url=SimpleNamespace(path="/api/olts/1/pon/1/1/zone"))
    resp = await main_module.dbapi_error_handler(
        request, DBAPIError("select", {}, _Orig("40P01")))
    assert resp.status_code == 409
    assert json.loads(resp.body) == {
        "detail": "Temporary database lock conflict; try again"}

    resp = await main_module.dbapi_error_handler(
        request, DBAPIError("select", {}, _Orig("08006")))
    assert resp.status_code == 500
    assert json.loads(resp.body) == {"detail": "Internal server error"}

    # Handler yang lebih spesifik tetap terdaftar untuk kelasnya.
    assert main_module.app.exception_handlers[DBAPIError] is \
        main_module.dbapi_error_handler
    assert main_module.app.exception_handlers[IntegrityError] is \
        main_module.integrity_error_handler
    resp = await main_module.integrity_error_handler(
        request, IntegrityError("insert", {}, _Orig("23505")))
    assert resp.status_code == 409


class _OutcomeDb:
    async def get(self, *_a, **_kw):
        return None


@pytest.mark.asyncio
async def test_deadlock_hasil_job_sekali_percobaan_dan_batas():
    exc = DBAPIError("select", {}, _Orig("40P01"))
    job = SimpleNamespace(
        id=1, job_type="reboot_onu", attempts=1, max_attempts=1,
        olt_id=None, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job, exc)
    assert "Transient database lock conflict" in message
    assert job.attempts == 1

    job2 = SimpleNamespace(
        id=2, job_type="authorize_onu", attempts=3, max_attempts=3,
        olt_id=None, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job2, exc)
    assert "Transient database lock conflict" in message
    assert job2.attempts == 3

    job3 = SimpleNamespace(
        id=3, job_type="sync_unconfigured", attempts=1, max_attempts=3,
        olt_id=None, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job3, exc)
    assert "Transient database lock conflict" in message
    assert job3.attempts == 3  # berkala: tick berikutnya pengulangannya


# --- F117-2: kunci PON + PPPoE pohon segar ------------------------------------


class _PonZoneDb:
    def __init__(self):
        self.events: list[str] = []
        self.sql: list[str] = []

    async def scalar(self, stmt, *args, **kwargs):
        sql = _sql(stmt)
        self.sql.append(sql)
        if "pon_ports" in sql and "for update" in sql:
            self.events.append("pon_lock")
            return 44
        if "count" in sql:
            return 0
        return None

    async def execute(self, stmt, *args, **kwargs):
        sql = _sql(stmt)
        self.sql.append(sql)
        if "splitters" in sql and "for update" in sql:
            self.events.append("splitter_lock")
            return SimpleNamespace(rowcount=0)
        if sql.startswith("update onus"):
            self.events.append("update")
            return SimpleNamespace(rowcount=2)
        return SimpleNamespace(rowcount=0)

    async def get(self, _model, _key):
        return None

    async def commit(self):
        self.events.append("commit")


@pytest.mark.asyncio
async def test_pon_change_zone_kunci_olt_sebelum_ponport(monkeypatch):
    db = _PonZoneDb()

    async def lock_olt(db_, olt_id):
        db_.events.append("lock_olt")
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_service, "_get_pon",
                        AsyncMock(return_value=SimpleNamespace(id=44, olt_id=5, slot=1, port=1)))
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", lock_olt)
    log = AsyncMock()
    monkeypatch.setattr(olt_service, "log_activity", log)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    out = await olt_service.pon_change_zone(
        db, 5, 1, 1, PonZoneChange(zone_id=None), user)
    assert out.affected == 2
    assert db.events == ["lock_olt", "pon_lock", "splitter_lock",
                         "update", "commit"]
    log.assert_called_once()


@pytest.mark.asyncio
async def test_pon_change_zone_404_tanpa_kunci_olt(monkeypatch):
    lock = AsyncMock()
    monkeypatch.setattr(
        olt_service, "_get_pon",
        AsyncMock(side_effect=NotFoundError("PON port not found")))
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", lock)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(NotFoundError):
        await olt_service.pon_change_zone(
            _PonZoneDb(), 5, 1, 1, PonZoneChange(zone_id=None), user)
    lock.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_pon_ports_olt_hilang_tetap_insert():
    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def __init__(self):
            self.statements: list[str] = []

        async def execute(self, stmt, *args, **kwargs):
            self.statements.append(_sql(stmt))
            return SimpleNamespace(rowcount=0)

    db = _Db()
    await sync_service._upsert_pon_ports(db, 999, {(1, 1): 10}, BASE)
    assert "for update" in db.statements[0]
    assert "olts" in db.statements[0]
    assert "insert into pon_ports" in db.statements[1]
    assert db.statements[2].startswith("update olts")


def _ppp_tree(usernames):
    entries = {}
    for i, name in enumerate(usernames, start=1):
        node = {"ExternalIPAddress": {"_value": "172.29.0.10"}}
        if name is not None:
            node["Username"] = {"_value": name}
        entries[str(i)] = node
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": entries}}}}}}


def _pppoe_client(fresh_tree, *, serial_fails=False):
    state = {"refreshed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and "/tasks" in url:
            state["refreshed"] = True
            return httpx.Response(200, json={
                "_id": "t1", "name": "refreshObject", "device": "D1"})
        if "/faults" in url or "/tasks" in url:
            return httpx.Response(200, json=[])
        if "SerialNumber" in url:
            return httpx.Response(500, json={}) if serial_fails \
                else httpx.Response(200, json=[])
        if "Username" in url:
            return httpx.Response(200, json=[{"_id": "D1"}])
        if "D1" in url:
            tree = fresh_tree if state["refreshed"] \
                else _ppp_tree(["pelanggan-lama"])
            return httpx.Response(200, json=[{"_id": "D1", **tree}])
        return httpx.Response(200, json=[])

    return acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_pppoe_pohon_segar_dua_ppp_salah_satu_cocok():
    client = _pppoe_client(_ppp_tree(["pelanggan-lain", "pelanggan-lama"]))
    found = await client.find_device_id(
        "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert found == "D1"
    assert client.verified_raw("D1") is not None  # cocok: dimemo


@pytest.mark.asyncio
async def test_pppoe_pohon_segar_tanpa_username_diterima():
    # Putaran 266 D6: pohon segar tanpa username terbaca bukan
    # bukti kepemilikan; jalur tulis menolak kandidat.
    # Putaran 269 D1: penolakan tidak diketahui itu AcsError
    # transient, bukan None bersih.
    client = _pppoe_client(_ppp_tree([None]))
    with pytest.raises(acs.AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert excinfo.value.transient is True
    assert client.verified_raw("D1") is None  # tidak konklusif: tanpa memo


@pytest.mark.asyncio
async def test_pppoe_konflik_dengan_galat_serial_diteruskan():
    client = _pppoe_client(_ppp_tree(["pelanggan-lain"]), serial_fails=True)
    with pytest.raises(acs.AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert excinfo.value.transient is True


# --- F117-3: kontras S14, OPTIONS, koordinat ----------------------------------


@pytest.mark.asyncio
async def test_tr069_update_perubahan_tepat_satu_log(monkeypatch):
    p = Tr069Profile()
    p.id = 3
    p.name = "Profil Uji"
    p.acs_url = "http://192.0.2.1:7547"
    p.username = None
    p.password_enc = None
    p.periodic_inform_interval = 300
    p.mgmt_vlan = None
    p.mgmt_priority = 2
    p.vlan_mode = "management"
    p.is_default = False
    p.is_active = True
    p.description = None
    p.created_at = None
    p.updated_at = None
    log = AsyncMock()
    monkeypatch.setattr(tr069_service, "log_activity", log)
    db = SimpleNamespace(scalar=AsyncMock(return_value=p),
                         commit=AsyncMock(), rollback=AsyncMock(),
                         refresh=AsyncMock())
    actor = SimpleNamespace(id=1, role="superadmin")
    out = await tr069_service.update_profile(
        db, 3, {"name": "Profil Baru"}, actor)
    assert out["name"] == "Profil Baru"
    log.assert_called_once()
    db.commit.assert_called_once()
    # Mengulang nilai yang sama bukan perubahan efektif kedua.
    await tr069_service.update_profile(db, 3, {"name": "Profil Baru"}, actor)
    log.assert_called_once()
    db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_vpn_update_password_berubah_tidak_early_return(monkeypatch):
    t = VpnTunnel()
    t.id = 1
    t.username = "mikrotik-uji"
    t.password_enc = b"lama"
    t.routes = ["10.0.0.0/24"]
    t.status = "disconnected"
    t.client_ip = None
    t.tunnel_ip = None
    t.last_seen_at = None
    t.cert_issued_at = None
    t.created_at = None
    t.updated_at = None
    run = AsyncMock()
    monkeypatch.setattr(vpn_service, "_run", run)
    monkeypatch.setattr(vpn_service, "_sync_chap_secrets", AsyncMock())
    log = AsyncMock()
    monkeypatch.setattr(vpn_service, "log_activity", log)
    db = SimpleNamespace(get=AsyncMock(return_value=t),
                         flush=AsyncMock(), commit=AsyncMock(),
                         rollback=AsyncMock())
    out = await vpn_service.update_tunnel(
        db, 1, {"password": "rahasia-baru-117"},
        SimpleNamespace(id=1, role="superadmin"))
    assert out["username"] == "mikrotik-uji"
    assert t.password_enc != b"lama"
    run.assert_called_once()
    assert run.call_args.args[0][2] == "ccd-write"
    log.assert_called_once()
    db.commit.assert_called_once()
    db.rollback.assert_not_called()


def test_options_dan_head_path_dikenal_405_bukan_404():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    # Path dikenal tetapi metode tidak diizinkan: 405, bukan 404
    # yang menyamarkan keberadaan endpoint-nya.
    assert client.options("/api/onus").status_code == 405
    # HEAD pada rute GET kini seperti GET tanpa body (putaran
    # 338 A338-2): /api/onus ber-auth, jadi 401, bukan 405.
    assert client.head("/api/onus").status_code == 401
    assert client.options("/api/tidak-ada").status_code == 404


def test_coordinate_pair_batas_persis():
    from app.schemas.base import check_coordinate_pair

    check_coordinate_pair(90, 180)
    check_coordinate_pair(-90, -180)
    for lat, lon in ((90.0001, 0), (0, -180.0001), (0, float("-inf")),
                     (float("-inf"), 0)):
        with pytest.raises(ValueError):
            check_coordinate_pair(lat, lon)


# --- Regresi tiga bug 2026-12-02 ----------------------------------------------


def test_tiga_bug_20261202_tidak_regresi_117():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
    row = OnuRow(
        id=1, serial_number="R117", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state=None,
        rx_power_dbm=Decimal("-21.50"), olt_rx_power_dbm=Decimal("-30.00"),
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    payload = row.model_dump_json()
    assert '"rx_power_dbm":-21.5' in payload.replace(" ", "")
    cells = onu_service._csv_cells_from_export_row(
        _export_tuple(_onu_ns(rx_power_dbm=Decimal("-21.50"))))
    header = [label for _, label in onu_service.CSV_COLUMNS]
    assert cells[header.index("RX ONU (dBm)")] == "-21.5"
    fake = SimpleNamespace(bind=None)
    _text, params = _compile(svc._raw_inner_stmt(
        fake, "signal", BASE, BASE + timedelta(hours=1), [1], 30))
    assert any(isinstance(v, timedelta) for v in params.values())


# --- E117-3: migrasi autovacuum ------------------------------------------------


def test_migrasi_autovacuum_berantai_dan_head_baru():
    versions = pathlib.Path(__file__).parent.parent / "alembic" / "versions"
    body = (versions / "e2130a000025_autovacuum_hot_tables.py").read_text()
    assert 'revision: str = "e2130a000025"' in body
    assert 'down_revision: Union[str, None] = "e2130a000024"' in body
    for table in ("onu_signal_history", "onu_traffic_history",
                  "onu_graph_rollup", "onus", "jobs", "activity_logs"):
        assert table in body
    assert "autovacuum_vacuum_insert_scale_factor" in body
    assert "RESET" in body
    # activity_logs terpartisi: parameter dipasang per partisi,
    # bukan ke induk (deploy 2026-12-07 gagal tanpa ini).
    assert "pg_inherits" in body
    schedules = (pathlib.Path(__file__).parent.parent / "app" / "worker"
                 / "schedules.py").read_text()
    assert "ALTER TABLE {name} SET" in schedules
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_body = path.read_text()
        rev = re.search(r'^revision(?:: str)? = "([^"]+)"', text_body, re.M)
        down = re.search(
            r'^down_revision(?:: Union\[str, None\])? = "([^"]+)"',
            text_body, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert "e2130a000024" in downs
    assert "e2130a000026" in downs
    assert "e2130a000028" in downs
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler


# --- Tes DB server (wajib di server saat deploy) --------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _assert_rows_equal(raw_rows, other_rows):
    assert len(raw_rows) == len(other_rows)
    for raw, other in zip(raw_rows, other_rows):
        assert raw[0] == other[0]
        assert raw[3] == other[3]
        assert raw[4] == other[4]
        for a, b in ((raw[1], other[1]), (raw[2], other[2])):
            if a is None:
                assert b is None
            else:
                assert float(a) == pytest.approx(float(b), rel=1e-9)


async def _seed_graph(tag: str):
    base = svc._floor_bucket(datetime.now(UTC) - timedelta(days=2))
    async with SessionLocal() as db:
        admin = User(username=f"r117_{tag}", full_name=tag,
                     password_hash="x", role="admin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r117_{tag}", host="192.0.2.117", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, is_active=True,
                  cli_port=31000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in (1, 2):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R117{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        for idx, onu in enumerate(onus):
            for step in range(2):
                at = base + timedelta(minutes=30 * step)
                db.add(OnuSignalHistory(
                    onu_id=onu.id, status="online",
                    rx_power_dbm=-20 - idx * 4 - step * 2,
                    olt_rx_power_dbm=-30, sampled_at=at, source="optical"))
                db.add(OnuTrafficHistory(
                    onu_id=onu.id, in_octets=1, out_octets=2,
                    in_bps=1000 + idx * 1000 + step * 2000,
                    out_bps=500 + idx * 500 + step * 1000,
                    sampled_at=at, slot=1, port=1))
        await db.commit()
    return admin, olt, onus, base


async def _cleanup_graph(admin, olt, onus):
    async with SessionLocal() as db:
        onu_ids = [o.id for o in onus]
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == admin.id))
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


@pytest.mark.asyncio
async def test_db_hibrida_setara_mentah_dan_sinyal_langsung_setara_dua_tingkat():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed_graph(tag)
    try:
        a, b = onus
        ids = [a.id, b.id]
        end = base + timedelta(hours=1)
        async with SessionLocal() as db:
            # Rollup hanya ONU A: B adalah straggler tak tercakup.
            await svc.recompute_rollup(db, base, end, onu_ids=[a.id])
            await db.commit()
            for kind in ("signal", "traffic"):
                assert await svc._uncovered_onu_ids(
                    db, kind, base, end, ids) == [b.id]
                hybrid = await svc._series_rows_hybrid(
                    db, kind, base, end, ids, 30, [b.id])
                raw = await svc._series_rows_raw(
                    db, kind, base, end, ids, 30)
                _assert_rows_equal(raw, hybrid)
            # Sesudah rollup lengkap, jalur langsung signal sama
            # persis dengan agregasi dua tingkat manual.
            await svc.recompute_rollup(
                db, base, end, onu_ids=ids, kinds=("signal",))
            await db.commit()
            direct = await svc._series_rows_rollup(
                db, "signal", base, end, ids, 30)
            inner = svc._rollup_inner_stmt(
                db, "signal", base, end, ids, 30).subquery()
            manual = list(await db.execute(svc._outer_series_stmt(inner)))
            _assert_rows_equal(manual, direct)
    finally:
        await _cleanup_graph(admin, olt, onus)


@pytest.mark.asyncio
async def test_db_autovacuum_reloptions_tabel_panas():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tables = ("onu_signal_history", "onu_traffic_history",
              "onu_graph_rollup", "onus", "jobs", "activity_logs")
    async with SessionLocal() as db:
        for table in tables:
            kind = await db.scalar(text(
                "SELECT relkind::text FROM pg_class WHERE relname = :t"),
                {"t": table})
            if isinstance(kind, bytes):
                kind = kind.decode()
            if kind == "p":
                # Induk terpartisi menolak parameter autovacuum;
                # migrasi memasangnya per partisi.
                names = list(await db.scalars(text(
                    "SELECT inhrelid::regclass::text FROM pg_inherits "
                    "WHERE inhparent = (SELECT oid FROM pg_class "
                    "WHERE relname = :t)"), {"t": table}))
                assert names, table
            else:
                names = [table]
            for name in names:
                options = await db.scalar(text(
                    "SELECT c.reloptions FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = :t"),
                    {"t": name})
                assert options is not None, name
                joined = ",".join(options)
                if table == "onu_graph_rollup":
                    # Migrasi e2130a000030 (putaran 138) merapatkan
                    # rollup: vacuum 0,005 dan insert 0,002;
                    # analyze tetap 0,02 dari putaran 117.
                    assert "autovacuum_vacuum_scale_factor=0.005" in joined, name
                    assert "autovacuum_vacuum_insert_scale_factor=0.002" in joined, name
                else:
                    assert "autovacuum_vacuum_scale_factor=0.02" in joined, name
                    assert "autovacuum_vacuum_insert_scale_factor=0.02" in joined, name
                assert "autovacuum_analyze_scale_factor=0.02" in joined, name
