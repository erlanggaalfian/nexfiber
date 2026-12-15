"""Putaran 246 backend (rotasi E kinerja + F tes).

E246-1: filter layanan/akses Configured (perintah pemilik
2026-12-09) menyaring config_method, wan_mode, onu_mode,
admin_state, wan_remote_access, dan keberadaan ip_address —
kolom tanpa indeks baca. CTE total pencarian menilai
saringannya lewat Bitmap Heap Scan atas seluruh himpunan
aktif (bitmap dari indeks parsial deleted_at mana pun,
lalu heap-fetch tiap baris hanya untuk membaca kolom
filternya). Terukur produksi 2026-12-09 (EXPLAIN ANALYZE
bentuk _search_ctes sortir serial, halaman 50, 2.604 ONU
aktif): total wan_modes=webpage 5,8-16,4 ms atas 1.317
blok heap, onu_modes=routing 16,4 ms, config_methods=omci
6,0 ms, wan_modes=pppoe 5,3 ms, wan_remote=aktif 5,2 ms,
admin_states=disabled 4,3 ms (halamannya sendiri 4,1 ms:
indeks serial + heap-fetch seluruh armada untuk 1 baris
cocok), mgmt_ip=tidak 4,1 ms; ter-scope satu OLT besar
(2.092 ONU) total yang sama 10,2 ms. Filter terindeks
mgmt_ip=ada menjawab totalnya 0,07 ms index-only.
Indeks penutup ix_onus_service_filter_active (olt_id,
config_method, wan_mode, onu_mode, admin_state,
wan_remote_access) INCLUDE (id, ip_address) WHERE
deleted_at IS NULL (migrasi e2130a000048) membuat keenam
saringan itu dinilai index-only: olt_id memimpin untuk
seek scope, bentuk efektif IS NULL/'' mode dan IS NULL
ip_address dinilai dari entri indeks, dan id INCLUDE
memberi CTE halaman selektif pilihan bitmap index-only.

F246-1: paritas saringan halaman=total dan scope untuk
filter layanan/akses baru dikunci tes SQL terkompilasi:
predikat tiap filter baru wajib muncul tepat dua kali
(CTE halaman + CTE total dari definisi _apply_filters
yang sama), predikat scope olt_id wajib muncul dua kali
pada bentuk ter-scope, dan CTE total wajib identik pada
offset berapa pun (total tidak menyusut mengikuti
halaman). Tanpa kunci ini, filter baru yang hanya
dipasang di satu CTE akan membuat total menyimpang dari
halaman atau membocorkan baris di luar scope pada
totalnya.
"""

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo

BASE = dict(q=None, olt_id=None, pon_port_id=None, state=None,
            download_speed_profile_id=None,
            upload_speed_profile_id=None)


def _compile(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _search_sql(filters, scope=None, offset=0, size=50):
    page_cte, total_cte = onu_repo._search_ctes(
        scope, filters, "serial", offset, size)
    return _compile(onu_repo._search_rows_cte_stmt(
        page_cte, total_cte, "serial"))


# ------------------------------------------------------------------- E246-1

def test_indeks_penutup_filter_layanan_terdaftar_di_model():
    from app.models.onu import Onu

    index = next(i for i in Onu.__table__.indexes
                 if i.name == "ix_onus_service_filter_active")
    assert [c.name for c in index.columns] == [
        "olt_id", "config_method", "wan_mode", "onu_mode",
        "admin_state", "wan_remote_access"]
    include = list(index.dialect_options["postgresql"]["include"])
    assert include == ["id", "ip_address"]
    where = str(index.dialect_options["postgresql"]["where"])
    assert "deleted_at IS NULL" in where


def test_indeks_penutup_menutupi_kolom_filter_baru():
    """Kolom yang disaring _apply_filters untuk filter
    layanan/akses wajib hidup di indeks penutup (kolom
    kunci atau INCLUDE), supaya CTE total bisa index-only
    dan tidak kembali ke heap-fetch per baris."""
    from app.models.onu import Onu

    index = next(i for i in Onu.__table__.indexes
                 if i.name == "ix_onus_service_filter_active")
    covered = {c.name for c in index.columns} | set(
        index.dialect_options["postgresql"]["include"])
    assert {"config_method", "wan_mode", "onu_mode",
            "admin_state", "wan_remote_access",
            "ip_address", "id", "olt_id"} <= covered


def test_migrasi_048_satu_head_dan_downgrade_memulihkan():
    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        revision = down = None
        for line in path.read_text().splitlines():
            if line.startswith("revision") and "=" in line:
                revision = line.split("=", 1)[1].strip().strip('"\'')
            if line.startswith("down_revision") and "=" in line:
                down = line.split("=", 1)[1].strip().strip('"\'')
        if revision:
            revisions[revision] = down
            if down and down != "None":
                downs.add(down)
    assert revisions.get("e2130a000048") == "e2130a000047"
    heads = set(revisions) - downs
    assert heads == {"e2130a000085"}, heads  # head indeks nama speed profile ASCII putaran 676
    migration = (versions
                 / "e2130a000048_onus_service_filter_covering_index.py")
    text = migration.read_text()
    assert '"ix_onus_service_filter_active"' in text
    assert 'postgresql_include=["id", "ip_address"]' in text
    # Downgrade membuang indeksnya: bentuk lama pulih persis.
    assert 'op.drop_index("ix_onus_service_filter_active"' in text


# ------------------------------------------------------------------- F246-1

def test_filter_layanan_paritas_halaman_dan_total():
    """Tiap predikat filter baru dinilai CTE halaman DAN
    CTE total (dua kemunculan): satu definisi
    _apply_filters, total tidak pernah menyimpang dari
    halaman yang ditampilkan."""
    cases = [
        ({**BASE, "wan_modes": ["webpage"]}, "wan_mode IS NULL"),
        ({**BASE, "onu_modes": ["routing"]}, "onu_mode IS NULL"),
        # Literal nilai, bukan nama kolom: admin_state juga
        # kolom tampilan baris daftar (kemunculan ketiga yang
        # sah di SELECT luar), literalnya hanya ada di dua
        # predikat CTE.
        ({**BASE, "admin_states": ["disabled"]}, "'disabled'"),
        ({**BASE, "config_methods": ["omci"]}, "config_method"),
        ({**BASE, "wan_remote": ["active"]}, "wan_remote_access"),
        ({**BASE, "mgmt_ip": ["none"]}, "ip_address IS NULL"),
        ({**BASE, "mgmt_ip": ["present"]}, "ip_address IS NOT NULL"),
    ]
    for filters, fragment in cases:
        sql = _search_sql(filters)
        assert sql.count(fragment) == 2, (fragment, sql.count(fragment))
        # Tanpa q tidak ada materialisasi: halaman tetap
        # berhenti di LIMIT seperti putaran 150/243.
        assert "MATERIALIZED" not in sql
        assert "LIMIT 50" in sql


def test_filter_layanan_ter_scope_di_kedua_cte():
    """Scope pemanggil (olt_id IN) wajib menilai CTE
    halaman dan CTE total: total filter baru tidak boleh
    menghitung ONU tenant lain (di luar cakupan = tidak
    terlihat, termasuk di angka total)."""
    sql = _search_sql({**BASE, "wan_modes": ["webpage"]}, scope=[7, 9])
    assert sql.count("olt_id IN") == 2
    assert sql.count("wan_mode IS NULL") == 2


def test_total_tidak_berubah_mengikuti_offset():
    """CTE total identik pada offset berapa pun: halaman
    jauh di belakang tetap membawa total himpunan
    terfilter yang sama, bukan total yang menyusut."""
    filters = {**BASE, "wan_modes": ["webpage"]}
    totals = []
    for offset in (0, 5000):
        _page, total_cte = onu_repo._search_ctes(
            None, filters, "serial", offset, 50)
        totals.append(_compile(select(total_cte)))
    assert totals[0] == totals[1]
    sql = _search_sql(filters, offset=5000)
    assert "LIMIT 50 OFFSET 5000" in sql
    assert "count(*) AS n" in sql


def test_ekspor_filter_layanan_paritas_sama():
    """Ekspor CSV memakai _search_ctes yang sama: predikat
    filter baru dinilai halaman ekspor dan totalnya,
    tanpa materialisasi jalur q."""
    filters = {**BASE, "onu_modes": ["bridging"]}
    sql = _compile(onu_repo._export_stmt(None, filters, "serial", 5000, 500))
    assert sql.count("onu_mode") >= 2
    assert "MATERIALIZED" not in sql
