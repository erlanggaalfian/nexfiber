"""Filter "none" di Configured: ONU yang kolomnya belum terisi bisa difilter.

Permintaan pemilik 2026-12-03: filter ditambah pilihan None, contoh ODP
(splitter) None. Value "none" on filter multi-Value berarti IS NULL dan
bisa digabung dengan ID nyata (OR).
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ValidationAppError
from app.models.onu import Onu
from app.repositories.onu_repo import _apply_filters
from app.services import onu_service


def _sql(**overrides) -> str:
    kwargs = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                  download_speed_profile_id=None, upload_speed_profile_id=None,
                  rx_warn_dbm=-27.0)
    kwargs.update(overrides)
    stmt = _apply_filters(select(Onu), **kwargs)
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


def test_splitter_none_filters_is_null():
    sql = _sql(splitter_ids=["none"])
    assert "onus.splitter_id IS NULL" in sql


def test_splitter_none_combines_with_ids():
    sql = _sql(splitter_ids=["none", "5"])
    assert "onus.splitter_id IS NULL" in sql
    assert "onus.splitter_id IN (5)" in sql
    assert " OR " in sql


def test_zone_and_vlan_and_profiles_none():
    sql = _sql(zone_ids=["none"], vlan_ids=["none"],
               download_speed_profile_ids=["none"],
               upload_speed_profile_ids=["none"])
    for column in ("zone_id", "vlan_id", "download_speed_profile_id",
                   "upload_speed_profile_id"):
        assert f"onus.{column} IS NULL" in sql


def test_onu_type_none_covers_null_and_empty():
    sql = _sql(onu_types=["none"])
    assert "onus.onu_type IS NULL" in sql
    # Putaran 442: kosong dan spasi saja sama-sama belum terisi.
    assert "btrim(onus.onu_type) = ''" in sql


def test_plain_ids_still_filter_in():
    sql = _sql(splitter_ids=["3", "7"])
    assert "onus.splitter_id IN (3, 7)" in sql
    assert "IS NULL" not in sql


async def test_search_rejects_invalid_filter_value():
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            SimpleNamespace(), SimpleNamespace(id=1, role="superadmin"),
            q=None, sort="serial", page=1, size=10, splitter_ids=["abc"])
