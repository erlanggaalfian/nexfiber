"""Urutan bawaan Configured: auth date terbaru dulu (permintaan pemilik
2026-12-12). Auth date = registered_at, diisi waktu authorize atau
tanggal _authd_ perangkat untuk ONU warisan SmartOLT.
"""

from app.models.onu import Onu
from app.repositories import onu_repo
from app.services.onu_service import _validate_search_filters


def test_auth_date_sort_maps_to_registered_at():
    assert onu_repo.SORT_COLUMNS["auth_date"] is Onu.registered_at
    column, order = onu_repo._search_order("-auth_date")
    assert column is Onu.registered_at
    assert "DESC" in str(order)
    assert "NULLS LAST" in str(order)


def test_auth_date_sort_accepted_by_validation():
    filters = _validate_search_filters(sort="-auth_date", signal=None)
    assert isinstance(filters, dict)


def test_auth_date_default_sort_tidak_dimaterialisasi():
    # Sortir bawaan Configured sejak 2026-12-12 berjalan pada tiap
    # muat halaman: ia wajib punya indeks urutan seperti serial,
    # bukan masuk himpunan sortir tanpa indeks yang memaksa CTE
    # MATERIALIZED membaca + mengurutkan seluruh armada sebelum
    # LIMIT (terukur produksi 2026-12-12: 2.601 baris, 1.326
    # buffer, 17,2 ms untuk halaman 50, berbanding 102 buffer dan
    # 2,0 ms bentuk berindeks serial).
    from sqlalchemy.dialects import postgresql

    assert "auth_date" not in onu_repo._SORTS_WITHOUT_ORDER_INDEX
    filters = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    page_cte, total_cte = onu_repo._search_ctes(
        None, filters, "-auth_date", 0, 50)
    sql = str(onu_repo._search_rows_cte_stmt(
        page_cte, total_cte, "-auth_date").compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True}))
    assert "MATERIALIZED" not in sql
    assert "LIMIT 50" in sql


def test_indeks_urutan_auth_date_ada_di_model():
    index = next(
        (i for i in Onu.__table__.indexes
         if i.name == "ix_onus_registered_at_active"), None)
    assert index is not None
    ddl = str(index.dialect_options["postgresql"]["where"])
    assert ddl == "deleted_at IS NULL"
    exprs = [str(e) for e in index.expressions]
    assert exprs[0] == "registered_at DESC NULLS LAST"
    assert exprs[1] == "onus.id"
    assert index.dialect_options["postgresql"]["include"] == [
        "olt_id", "status", "rx_power_dbm"]


def test_auth_date_naik_dimaterialisasi():
    # Indeks urutan auth date adalah (registered_at DESC NULLS
    # LAST, id): sapuan mundurnya menghasilkan ASC NULLS FIRST
    # dengan id menurun, bukan ASC NULLS LAST + id menaik yang
    # diminta sort=auth_date. Halaman sortir naik itu tidak bisa
    # berhenti dini di LIMIT lewat urutan indeks, jadi ia masuk
    # jalur termaterialisasi putaran 318 seperti sortir tanpa
    # indeks urutan lain: saringan dinilai sekali untuk halaman
    # dan total, bukan dua kali. Arah turun (bawaan Configured)
    # tetap jalur berhenti-di-LIMIT (tes di atas).
    from sqlalchemy.dialects import postgresql

    filters = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                   download_speed_profile_id=None,
                   upload_speed_profile_id=None)
    page_cte, total_cte = onu_repo._search_ctes(
        None, filters, "auth_date", 0, 50)
    sql = str(onu_repo._search_rows_cte_stmt(
        page_cte, total_cte, "auth_date").compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True}))
    assert "filtered AS MATERIALIZED" in sql
    assert "LIMIT 50" in sql
