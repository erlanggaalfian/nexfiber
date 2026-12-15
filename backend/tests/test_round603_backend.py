"""Putaran 603 (lapisan data: kejujuran cap kesegaran).

Cap last_sync_at/last_seen_at hanya ditulis ulang bila menua
melewati ambang (SYNC/SEEN_STAMP_MAX_AGE) supaya armada tidak
di-UPDATE tiap siklus, dengan janji cap tidak pernah berbohong
lebih dari ambang itu. Penilaian menua hanya melihat arah
belakang (stamp < now - ambang): cap masa depan jauh (jam
melompat mundur sesudah cap ditulis, suntingan manual) tidak
pernah memenuhi syarat itu sampai masa depannya ditambah
ambang lewat, jadi tampilan/sortir/ekspor mengklaim sinkron
yang belum terjadi selama jauhnya cap, persis kelas cap masa
depan yang sudah ditutup di dashboard (487), scrub (427), dan
sapuan cleanup ACS (307).

Perbaikan: sync_stamp_stale menilai dua arah dengan toleransi
satu ambang (selisih jam kecil tidak memicu UPDATE tiap
siklus), dan klausa SQL-nya satu definisi stamp_stale_clause
dipakai kelima situs UPDATE massal sync_service (PonPort,
still-online, cap massal adopsi dua cap, pending
Unconfigured), menggantikan salinan or_(is_(None), < now -
ambang) yang menyimpang dari helper Python-nya.
"""

import inspect
from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects import postgresql

from app.core.signal import (
    SEEN_STAMP_MAX_AGE,
    SYNC_STAMP_MAX_AGE,
    stamp_stale_clause,
    sync_stamp_stale,
)
from app.models.onu import Onu
from app.services import sync_service

NOW = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)


def test_cap_masa_depan_jauh_stale():
    assert sync_stamp_stale(
        NOW + timedelta(days=30), NOW, SYNC_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(
        NOW + timedelta(hours=2), NOW, SEEN_STAMP_MAX_AGE) is True
    # Cap naive masa depan dibaca sebagai UTC, sama seperti
    # arah belakangnya.
    assert sync_stamp_stale(
        datetime(2027, 1, 15, 4, 0), NOW, SYNC_STAMP_MAX_AGE) is True


def test_cap_masa_depan_dalam_toleransi_tidak_stale():
    # Selisih jam kecil (cap beberapa menit di depan) tidak
    # boleh memicu penulisan ulang tiap siklus.
    assert sync_stamp_stale(
        NOW + timedelta(minutes=5), NOW, SEEN_STAMP_MAX_AGE) is False
    # Tepat satu ambang di depan: cermin batas tepat ambang di
    # belakang yang tidak stale (putaran 144).
    assert sync_stamp_stale(
        NOW + SEEN_STAMP_MAX_AGE, NOW, SEEN_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(
        NOW + SEEN_STAMP_MAX_AGE + timedelta(microseconds=1),
        NOW, SEEN_STAMP_MAX_AGE) is True


def test_arah_belakang_tidak_berubah():
    assert sync_stamp_stale(None, NOW, SYNC_STAMP_MAX_AGE) is True
    assert sync_stamp_stale(
        NOW - timedelta(minutes=10), NOW, SYNC_STAMP_MAX_AGE) is False
    assert sync_stamp_stale(
        NOW - timedelta(hours=2), NOW, SYNC_STAMP_MAX_AGE) is True


def test_klausa_sql_dua_arah():
    clause = stamp_stale_clause(Onu.last_seen_at, NOW, SEEN_STAMP_MAX_AGE)
    sql = str(clause.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "last_seen_at IS NULL" in sql
    assert "last_seen_at <" in sql
    assert "last_seen_at >" in sql


def test_situs_sql_sync_memakai_klausa_bersama():
    source = inspect.getsource(sync_service)
    # Lima situs UPDATE massal: PonPort, still-online, dua cap
    # massal adopsi, pending Unconfigured.
    assert source.count("stamp_stale_clause(") >= 5
    # Salinan penilaian satu arah lama tidak tersisa.
    assert "last_sync_at < now -" not in source
    assert "last_seen_at < now -" not in source
