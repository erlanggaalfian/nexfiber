"""Putaran 114 paket E/F.

- E1: ekspor CSV tanpa hidrasi entitas dan tanpa OnuRow per baris
  (statement kolom polos _export_rows_stmt + sel langsung di
  service), byte identik dengan jalur lama.
- E2: hitungan stats Graph Data kedua jenis dalam satu pernyataan;
  jenis segar dari cache is not dihitung ulang.
- F: cabang tipis putaran 112-113 yang belum terpaku (bentuk string
  sub token, Value counter mustahil) dan regresi tiga bug
  2026-12-02.
"""

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import DriverError
from app.core.security import token_user_id
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu import OnuRow
from app.services import graph_data_service as graph_svc
from app.services import onu_service, onu_traffic_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


# --- E1: ekspor CSV ----------------------------------------------------------


def _onu_ns(**over):
    base = dict(
        id=1, serial_number="ZTEGC1234567", name="Rumah A",
        customer_name="Budi", customer_id="C-001", olt_id=8,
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


def test_csv_export_baru_identik_byte_dengan_jalur_lama():
    cases = [
        _onu_ns(),
        # Rx NaN warisan + sel formula: kosong dan ternetralkan.
        _onu_ns(id=2, rx_power_dbm=Decimal("NaN"),
                customer_name="=SUM(A1:A9)"),
        # Artefak Rx >= 0 dan di bawah lantai sentinel: kosong.
        _onu_ns(id=3, rx_power_dbm=Decimal("3.5"),
                olt_rx_power_dbm=Decimal("-41.0"), last_seen_at=None),
        _onu_ns(id=4, rx_power_dbm=None, name="Café Müller",
                last_down_reason=" LOS "),
        _onu_ns(id=5, rx_power_dbm=Decimal("-29.00"),
                customer_name=" +cmd|calc"),
    ]
    old_rows = [_old_tuple(o) for o in cases]
    new_rows = [_export_tuple(o) for o in cases]
    # Fallback zone/splitter dari description (master kosong).
    old_rows.append(_old_tuple(_onu_ns(id=6), zone=None, splitter=None))
    new_rows.append(_export_tuple(_onu_ns(id=6), zone=None, splitter=None))
    # Master zone ada, splitter kosong: hanya splitter dari token.
    old_rows.append(_old_tuple(_onu_ns(id=7), zone="Zone Master",
                               splitter=None))
    new_rows.append(_export_tuple(_onu_ns(id=7), zone="Zone Master",
                                  splitter=None))

    old_bytes = onu_service.csv_chunk_bytes(
        [OnuRow(**onu_service._row(*r, fields=OnuRow.model_fields))
         for r in old_rows], include_header=True, bom=True)
    new_bytes = onu_service.csv_chunk_bytes_from_export(
        new_rows, include_header=True, bom=True)
    assert new_bytes == old_bytes
    text = new_bytes.decode("utf-8-sig")
    assert "-26.5" in text  # float polos, bukan string Decimal -26.50
    assert "-26.50" not in text
    assert "'=SUM(A1:A9)" in text
    assert "WNG-01B0102" in text  # fallback token description


def test_csv_export_baru_potongan_lanjutan_tanpa_header_dan_bom():
    rows = [_export_tuple(_onu_ns())]
    first = onu_service.csv_chunk_bytes_from_export(
        rows, include_header=True, bom=True)
    rest = onu_service.csv_chunk_bytes_from_export(
        rows, include_header=False, bom=False)
    assert first.startswith(b"\xef\xbb\xbf")
    assert not rest.startswith(b"\xef\xbb\xbf")
    assert b"Serial Number" not in rest
    assert first.split(b"\r\n", 1)[1] == rest


def test_export_stmt_kolom_csv_saja_tanpa_entitas_dan_kbps():
    sql = _sql(onu_repo._export_stmt(None, {}, "serial", 50000, 1000))
    # Satu statement CTE halaman+total + limit yang sama
    # seperti search() (putaran 222 E mengganti window count).
    assert "count(*) over" not in sql
    assert "page as" in sql and "total as" in sql
    assert "limit" in sql
    # Kolom yang tidak pernah masuk CSV tidak ikut dipilih.
    assert "speed_kbps" not in sql
    assert "config_state" not in sql
    assert "last_down_at" not in sql
    assert "last_sync_at" not in sql
    # Kolom CSV + description fallback tetap ada.
    assert "serial_number" in sql
    assert "description" in sql
    assert "rx_power_dbm" in sql
    # Join tampilan yang sama dengan daftar (profil/VLAN/master).
    assert "speed_profiles" in sql
    assert "vlans" in sql
    assert "zones" in sql
    assert "splitters" in sql


# --- E2: stats Graph Data ----------------------------------------------------


class _StatsDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, counts=(41, 7)):
        self.counts = counts
        self.statements: list[str] = []

    async def execute(self, stmt):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "count(*)" in sql:
            counts = self.counts
            return SimpleNamespace(one=lambda: counts)
        return SimpleNamespace(one=lambda: (None, None, None, None))


async def test_stats_counts_satu_pernyataan_dua_jenis():
    graph_svc._invalidate_stats_counts()
    db = _StatsDb()
    out = await graph_svc._stats_counts(db, None)
    assert out == {"traffic": 41, "signal": 7}
    # Satu statement count untuk dua jenis, didahului penalaan
    # paralel lokal transaksi (putaran 144).
    assert len(db.statements) == 2
    assert "set_config" in db.statements[0]
    assert "onu_traffic_history" in db.statements[1]
    assert "onu_signal_history" in db.statements[1]
    # Panggilan kedua dalam TTL: nol statement.
    db2 = _StatsDb()
    assert await graph_svc._stats_counts(db2, None) == out
    assert db2.statements == []


async def test_stats_counts_setengah_segar_hanya_jenis_kedaluwarsa():
    graph_svc._invalidate_stats_counts()
    now = time.monotonic()
    graph_svc._stats_count_cache[("traffic", (5,))] = (now, 99)
    graph_svc._stats_count_cache[("signal", (5,))] = (
        now - graph_svc._STATS_COUNT_TTL_S - 1, 3)
    db = _StatsDb(counts=(7,))
    out = await graph_svc._stats_counts(db, (5,))
    assert out == {"traffic": 99, "signal": 7}
    # Penalaan paralel (putaran 144) + satu statement count yang
    # hanya memuat jenis kedaluwarsa.
    assert len(db.statements) == 2
    assert "onu_signal_history" in db.statements[1]
    assert "onu_traffic_history" not in db.statements[1]
    # Jenis segar tidak ditimpa; jenis kedaluwarsa tersimpan segar.
    assert graph_svc._stats_count_cache[("traffic", (5,))][1] == 99
    assert graph_svc._stats_count_cache[("signal", (5,))][1] == 7


async def test_stats_counts_scope_terbawa_ke_subquery():
    graph_svc._invalidate_stats_counts()
    db = _StatsDb()
    await graph_svc._stats_counts(db, (5, 9))
    # Statement count sesudah penalaan paralel (putaran 144).
    sql = db.statements[-1]
    # Cakupan OLT menyaring kedua hitungan lewat subquery onus.
    assert sql.count("olt_id in") == 2


# --- F: cabang tipis 112-113 -------------------------------------------------


def test_token_user_id_bentuk_string_lain():
    # strict_int memangkas spasi tepi dan menerima tanda + serta
    # nol di depan; bentuk itu id yang sama, bukan pengguna lain.
    assert token_user_id({"sub": " 5 "}) == 5
    assert token_user_id({"sub": "+5"}) == 5
    assert token_user_id({"sub": "007"}) == 7
    # Nol bertanda dan pecahan string tetap bukan id sah.
    assert token_user_id({"sub": "-0"}) is None
    assert token_user_id({"sub": "5.0"}) is None
    assert token_user_id({"sub": "5e2"}) is None
    assert token_user_id({"sub": ["5"]}) is None
    assert token_user_id({"sub": {"id": 5}}) is None


def test_counter_value_menolak_nilai_mustahil():
    counter = onu_traffic_service._counter_value
    assert counter("1.2.3", 0) == (0, 32)
    assert counter("1.2.3", (1 << 32) - 1) == ((1 << 32) - 1, 32)
    # Nilai >= 2^32 pada tipe bukan Counter64 adalah mustahil.
    with pytest.raises(DriverError):
        counter("1.2.3", 1 << 32)
    with pytest.raises(DriverError):
        counter("1.2.3", -1)
    with pytest.raises(DriverError):
        counter("1.2.3", "bukan-angka")
    with pytest.raises(DriverError):
        counter("1.2.3", "1.5")
    with pytest.raises(DriverError):
        counter("1.2.3", None)
    with pytest.raises(DriverError):
        counter("1.2.3", True)


def test_counter_value_counter64_lebar_penuh():
    from fakes_onu_traffic import Counter64

    counter = onu_traffic_service._counter_value
    big = (1 << 64) - 1
    assert counter("1.2.3", Counter64(big)) == (big, 64)
    assert counter("1.2.3", Counter64(1 << 32)) == (1 << 32, 64)


# --- Regresi tiga bug 2026-12-02 ---------------------------------------------


def test_tiga_bug_20261202_tidak_regresi_114():
    row = OnuRow(id=1, serial_number="R114", name=None, customer_name=None,
                 customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
                 onu_index=1, onu_type=None, status="online",
                 config_state="success", admin_state=None,
                 rx_power_dbm=Decimal("-21.50"),
                 olt_rx_power_dbm=Decimal("-30.00"),
                 download_profile_name=None, upload_profile_name=None,
                 vlan_number=None, zone_name=None, splitter_name=None,
                 last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    # Sel CSV jalur baru juga float polos, bukan string Decimal.
    cells = onu_service._csv_cells_from_export_row(
        _export_tuple(_onu_ns(rx_power_dbm=Decimal("-21.50"))))
    header = [label for _, label in onu_service.CSV_COLUMNS]
    assert cells[header.index("RX ONU (dBm)")] == "-21.5"
    # Status perhatian hanya nilai enum onu_status yang sah.
    from app.models.onu import OnuStatus

    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
    # Interval date_bin statement bucket signal berupa timedelta:
    # parameter terikatnya timedelta, bukan string (bug 2026-12-02
    # ketiga). Statement ditangkap dari fake db lalu parameter
    # kompilasinya diperiksa tipenya.
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return []

    import asyncio

    asyncio.run(onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 1, tzinfo=UTC), timedelta(hours=1)))
    params = captured["stmt"].compile(
        dialect=postgresql.dialect()).params
    assert any(isinstance(v, timedelta) for v in params.values())
    assert not any(isinstance(v, str) and "hour" in v
                   for v in params.values())
