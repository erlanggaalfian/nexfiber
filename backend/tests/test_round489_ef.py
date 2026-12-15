"""Putaran 489 E: predikat rx_warn mengelompokkan OLT berambang sama.

Ambang peringatan Rx per OLT hampir selalu nilai default yang sama
untuk seluruh armada. Bentuk lama menulis satu cabang
``(olt_id = X AND rx < t)`` per OLT, dan predikat itu dinilai di
kedua CTE Configured/ekspor (halaman + total), jadi statement dan
parameternya tumbuh 2 x jumlah OLT x 2 CTE hanya untuk menyatakan
satu ambang yang sama. OLT berambang sama cukup satu cabang
``olt_id IN (...) AND rx < t``; ambang berbeda tetap cabang
terpisah dengan nilai persisnya.
"""

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.models.onu import Onu
from app.repositories import onu_repo


def _rx_warn_sql(thresholds):
    stmt = onu_repo._apply_filters(
        select(Onu.id).select_from(Onu),
        q=None, olt_id=None, pon_port_id=None, state="rx_warn",
        download_speed_profile_id=None, upload_speed_profile_id=None,
        rx_warn_thresholds=thresholds)
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def test_rx_warn_ambang_sama_satu_cabang_in():
    sql = _rx_warn_sql({olt_id: -27.0 for olt_id in range(1, 121)})
    # Satu perbandingan ambang dan satu IN untuk 120 OLT, bukan
    # 120 cabang OR berpasangan olt_id/rx.
    assert sql.count("rx_power_dbm < -27") == 1
    assert sql.count("olt_id IN") == 1
    assert "olt_id =" not in sql
    assert " OR " not in sql


def test_rx_warn_ambang_berbeda_tetap_terpisah():
    sql = _rx_warn_sql({1: -27.5, 2: -27.5, 3: -30.0})
    assert sql.count("rx_power_dbm < -27.5") == 1
    assert sql.count("rx_power_dbm < -30") == 1
    assert sql.count("olt_id IN") == 2
    # Id tiap kelompok utuh: kelompok -27.5 berisi 1 dan 2,
    # kelompok -30 berisi 3 saja.
    assert "(1, 2)" in sql
    assert "(3)" in sql or "IN (3)" in sql
