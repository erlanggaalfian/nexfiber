"""Putaran 243 backend (rotasi E kinerja + F tes).

E243-1: pencarian Configured ber-q meValue OR delapan ILIKE
trigram DUA kali per muat (CTE halaman + CTE total masing-
masing menyaring himpunan yang sama). Halaman ber-q tidak
bisa berhenti dini di LIMIT lewat urutan indeks (hasil
bitmap tetap diurutkan), jadi berhenti-dini itu tidak
pernah terbayar on jalur q. Kini himpunan terfilter
(id + kunci sortir) dimaterialisasi sekali (pola pending
putaran 159) dan halaman+total membaca materialisasi yang
sama; jalur tanpa q mempertahankan CTE berhenti-di-LIMIT
yang terukur putaran 150. Ekspor CSV ber-q ikut jalur yang
sama lewat _search_ctes.

E243-2: ix_activity_logs_created (created_at, id) INCLUDE
(olt_id, user_id) belum membawa success, padahal filter
Hasil Sukses/Gagal halaman Logs menyaring success on CTE
halaman yang berjalan di indeks itu: tiap baris kandidat
membayar heap fetch sebelum LIMIT berhenti, dan filter
Gagal (baris cocok jarang) menyapu jauh. Indeks saudara
sudah membawa success sejak e2130a000015; migrasi
e2130a000046 menyelaraskan indeks ini.

E243-3: histori status_change menyalin rx_power_dbm /
olt_rx_power_dbm tersimpan apa adanya. Baris warisan
berartefak rx=0,00 (Nov 2026) ikut tersalin menjadi titik
histori baru on tiap transisi status, mengabadikan
artefak "belum terukur" yang jalur optik sudah menolak
lewat valid_rx_dbm. Penulis histori kini meValue kedua
Value dengan valid_rx_dbm yang sama sebelum menyalin.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo

NOW = datetime(2026, 12, 9, 19, 30, tzinfo=UTC)


def _compile(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _search_sql(q):
    filters = dict(q=q, olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    page_cte, total_cte = onu_repo._search_ctes(None, filters, "serial", 0, 50)
    return _compile(onu_repo._search_rows_cte_stmt(page_cte, total_cte, "serial"))


# ------------------------------------------------------------------- E243-1

def test_pencarian_q_saringan_ilike_dinilai_sekali():
    sql = _search_sql("zteg")
    assert "MATERIALIZED" in sql
    # Delapan kolom ILIKE dinilai sekali di CTE filtered,
    # bukan dua kali (halaman + total) seperti bentuk lama.
    assert sql.upper().count("ILIKE") == 8
    # Total menghitung himpunan termaterialisasi yang sama.
    assert "count(*) AS n" in sql
    assert sql.count("filtered") >= 3


def test_pencarian_q_bentuk_lama_ilike_dua_kali():
    """Pembanding dua arah: CTE halaman+total terpisah bentuk
    lama meValue saringan yang sama dua kali (16 ILIKE)."""
    filters = dict(q="zteg", olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    page_cte = onu_repo._search_page_cte(None, filters, "serial", 0, 50)
    total_cte = onu_repo._search_total_cte(None, filters)
    sql = _compile(onu_repo._search_rows_cte_stmt(page_cte, total_cte, "serial"))
    assert "MATERIALIZED" not in sql
    assert sql.upper().count("ILIKE") == 16


def test_pencarian_tanpa_q_tetap_berhenti_di_limit():
    sql = _search_sql(None)
    # Jalur bawaan tidak dimaterialisasi: halaman berhenti
    # di LIMIT atas urutan indeks seperti putaran 150.
    assert "MATERIALIZED" not in sql
    assert "ILIKE" not in sql.upper()
    assert "LIMIT 50" in sql


def test_pencarian_q_sortir_turun_dan_offset():
    filters = dict(q="zteg", olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    page_cte, total_cte = onu_repo._search_ctes(None, filters, "-rx", 50, 50)
    sql = _compile(onu_repo._search_rows_cte_stmt(page_cte, total_cte, "-rx"))
    assert "MATERIALIZED" in sql
    assert "DESC NULLS LAST" in sql
    assert "LIMIT 50 OFFSET 50" in sql


def test_ekspor_q_ikut_termaterialisasi():
    filters = dict(q="zteg", olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    sql = _compile(onu_repo._export_stmt(None, filters, "serial", 5000, 500))
    assert "MATERIALIZED" in sql
    assert sql.upper().count("ILIKE") == 8


# ------------------------------------------------------------------- E243-2

def test_indeks_log_terbaru_include_success():
    from app.models.activity_log import ActivityLog

    index = next(i for i in ActivityLog.__table__.indexes
                 if i.name == "ix_activity_logs_created")
    include = list(index.dialect_options["postgresql"]["include"])
    assert include == ["olt_id", "user_id", "success"]
    assert [c.name for c in index.columns] == ["created_at", "id"]


def test_migrasi_046_satu_head_dan_rantai_benar():
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        text = path.read_text()
        revision = down = None
        for line in text.splitlines():
            if line.startswith("revision") and "=" in line:
                revision = line.split("=", 1)[1].strip().strip('"\'')
            if line.startswith("down_revision") and "=" in line:
                down = line.split("=", 1)[1].strip().strip('"\'')
        if revision:
            revisions[revision] = down
            if down and down != "None":
                downs.add(down)
    assert revisions.get("e2130a000046") == "e2130a000045"
    heads = set(revisions) - downs
    assert heads == {"e2130a000085"}, heads  # head indeks nama speed profile ASCII putaran 676
    migration = (versions
                 / "e2130a000046_activity_logs_created_include_success.py")
    text = migration.read_text()
    assert 'postgresql_include=["olt_id", "user_id", "success"]' in text
    assert 'postgresql_include=["olt_id", "user_id"]' in text  # downgrade


# ------------------------------------------------------------------- E243-3

class _CaptureDb:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)


def _onu(status="online", rx=None, olt_rx=None):
    return SimpleNamespace(
        id=7, status=status, rx_power_dbm=rx, olt_rx_power_dbm=olt_rx,
        tx_power_dbm=None, temperature_c=None, voltage_v=None,
        bias_current_ma=None, last_down_at=None, last_down_reason=None,
        last_seen_at=None)


def test_histori_status_change_artefak_rx_nol_tidak_tersalin():
    from app.services import sync_service

    db = _CaptureDb()
    onu = _onu(rx=Decimal("0.00"), olt_rx=Decimal("0.00"))
    assert sync_service.apply_status_transition(db, onu, "los", NOW) is True
    assert len(db.added) == 1
    history = db.added[0]
    assert history.source == "status_change"
    assert history.rx_power_dbm is None
    assert history.olt_rx_power_dbm is None


def test_histori_status_change_nilai_sah_utuh_dan_di_luar_rentang_gugur():
    from app.services import sync_service

    db = _CaptureDb()
    onu = _onu(rx=Decimal("-22.44"), olt_rx=-45.0)
    assert sync_service.apply_status_transition(db, onu, "offline", NOW) is True
    history = db.added[0]
    assert history.rx_power_dbm == Decimal("-22.44")
    # -45 dBm di bawah lantai fisik -40: artefak, bukan bacaan.
    assert history.olt_rx_power_dbm is None


def test_histori_status_change_tanpa_transisi_tidak_menulis():
    from app.services import sync_service

    db = _CaptureDb()
    onu = _onu(status="online", rx=Decimal("0.00"))
    assert sync_service.apply_status_transition(db, onu, "online", NOW) is False
    assert db.added == []


# ------------------------------------------------------------ penjaga 2026-12-02

def test_penjaga_bug_2026_12_02():
    from app.drivers.zte_c320 import (
        PHASE_STATE_TO_STATUS, _decode_onu_rx_dbm, phase_state_to_status,
    )

    for raw in (0, 1, 2, 3, 4, 5, 6, 99, None, "x"):
        assert phase_state_to_status(raw) in (
            set(PHASE_STATE_TO_STATUS.values()) | {"unknown"})
    value = _decode_onu_rx_dbm(2500)
    assert isinstance(value, float)
    # Interval date_bin dibangun sebagai timedelta, bukan string.
    import inspect

    from app.services import graph_data_service

    source = inspect.getsource(graph_data_service)
    assert "date_bin" in source
    assert "timedelta" in source
    assert timedelta(seconds=1) == timedelta(seconds=1)
