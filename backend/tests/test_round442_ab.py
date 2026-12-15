"""Putaran 442 rotasi A/B — tipe ONU tersimpan ber-spasi tepi.

Filter tipe ONU meng-strip nilai kiriman (_canon_type) dan
type-options mengembalikan nilai tersimpan apa adanya, tetapi
probe keberadaan membandingkan lower(onu_type) tanpa btrim.
Baris warisan/suntingan manual ber-onu_type " F609 " (constraint
DB tidak melarang spasi tepi; _clip sync juga bisa menyisakan
spasi ekor sesudah pemotongan 50 karakter) ditawarkan sebagai
opsi filter, lalu memilih opsi itu menjawab 404 "ONU type F609
not found" padahal barisnya ada. Varian "F609" dan " F609 "
juga terhitung dua opsi berbeda, dan filter "none" melewatkan
baris ber-spasi saja padahal type-options mengecualikannya
sebagai bukan opsi (btrim != '').

Perbaikan: perbandingan keberadaan dan pengelompokan opsi
menilai lower(btrim(...)), wakil opsi adalah ejaan ter-trim,
kanonisasi filter mempertahankan ejaan tersimpan mentah supaya
saringan persis repository tetap cocok, dan "none" mencakup
btrim(onu_type) = ''.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import union_all

from app.core.exceptions import NotFoundError
from app.models.onu import Onu
from app.repositories.onu_repo import _apply_filters
from app.services import onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _CaptureDb:
    def __init__(self, rows=None):
        self.statements = []
        self._rows = rows or []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self._rows)


def test_filter_result_accepts_spaced_stored_spelling():
    filters = {"onu_types": ["F609"], "onu_type": None}
    onu_service._apply_onu_type_filter_result(
        filters, ["F609"], [" F609 "])
    # Ejaan tersimpan mentah diteruskan: saringan persis
    # repository (onu_type IN (...)) harus cocok dengan barisnya.
    assert filters["onu_types"] == [" F609 "]


def test_filter_result_merges_catalog_and_spaced_device_spellings():
    filters = {"onu_types": ["f609"], "onu_type": None}
    onu_service._apply_onu_type_filter_result(
        filters, ["f609"], ["F609", " f609"])
    assert filters["onu_types"] == [" f609", "F609"]


def test_filter_result_still_404_for_ghost_type():
    filters = {"onu_types": ["GHOST"], "onu_type": None}
    with pytest.raises(NotFoundError):
        onu_service._apply_onu_type_filter_result(
            filters, ["GHOST"], [" F609 "])


def test_existence_branches_compare_trimmed_lower():
    sql = _sql(union_all(*onu_service._onu_type_branches(
        None, ["f609"])))
    assert "translate(btrim(onu_types.name)" in sql  # ascii putaran 673
    assert "translate(btrim(onus.onu_type)" in sql


@pytest.mark.asyncio
async def test_type_options_group_and_representative_trimmed():
    db = _CaptureDb(rows=[("F609", 1)])
    rows, total = await onu_service.list_onu_type_options(
        db, SimpleNamespace(id=1, role="superadmin", admin_id=None),
        limit=1000, offset=0)
    assert rows == ["F609"] and total == 1
    sql = _sql(db.statements[-1])
    assert "min(btrim(onus.onu_type))" in sql
    assert "GROUP BY translate(btrim(onus.onu_type)" in sql


def test_onu_type_none_covers_whitespace_only():
    stmt = _apply_filters(
        select(Onu), q=None, olt_id=None, pon_port_id=None,
        state=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, onu_types=["none"])
    sql = _sql(stmt)
    assert "onus.onu_type IS NULL" in sql
    assert "btrim(onus.onu_type) = ''" in sql
