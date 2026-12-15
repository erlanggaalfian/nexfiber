"""Putaran 475 A/B: admin_state asing (enum masa depan sesudah
rollback, diteruskan TolerantEnum) adalah keadaan belum terbaca.

Status ONU asing sudah dikanonisasi unknown di respons, filter,
dashboard, dan perhatian (putaran 353), tetapi admin_state asing
lolos mentah ke OnuRow/CSV/perhatian dan filter admin_state=none
hanya menangkap IS NULL, jadi baris itu tidak terjangkau filter
mana pun (enabled/disabled/none) dan tampil berlabel asing yang
tidak dikenal konsumen himpunan tertutup. Ekspor CSV jalur repo
juga melewatkan status asing mentah, menyimpang dari paritas
OnuRow yang dijanjikan komentarnya.
"""

from sqlalchemy import select

from app.models.onu import Onu
from app.repositories import onu_repo
from app.schemas.onu import OnuRow
from app.services import onu_service


def _row(**overrides):
    values = dict(
        id=1, serial_number="ZTEG00000001", name=None,
        customer_name=None, customer_id=None, olt_id=1,
        olt_name="OLT", slot=1, port=1, onu_index=1,
        onu_type=None, status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=-22.0,
        olt_rx_power_dbm=None, download_profile_name=None,
        upload_profile_name=None, vlan_number=None, zone_name=None,
        splitter_name=None, last_seen_at=None, last_down_at=None,
        last_down_reason=None)
    values.update(overrides)
    return OnuRow(**values)


def test_admin_state_asing_jadi_belum_terbaca():
    assert _row(admin_state="suspended").admin_state is None
    assert _row(admin_state="disabled").admin_state == "disabled"
    assert _row(admin_state=None).admin_state is None


def test_filter_admin_none_menangkap_asing():
    kwargs = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                  download_speed_profile_id=None,
                  upload_speed_profile_id=None,
                  admin_states=["none"])
    stmt = onu_repo._apply_filters(select(Onu.id), **kwargs)
    sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "admin_state IS NULL" in sql
    assert "admin_state NOT IN ('disabled', 'enabled')" in sql


def test_ekspor_csv_status_dan_admin_asing_kanonis():
    row = ("ZTEG00000001", None, None, None, "OLT", 1, 1, 1, None,
           "degraded", "suspended", -22.0, None, None, None, None,
           None, None, None, None, None)
    cells = onu_service._csv_cells_from_export_row(row)
    by_label = dict(zip(
        [label for _key, label in onu_service.CSV_COLUMNS], cells))
    assert by_label["Status"] == "unknown"
    assert by_label["Admin"] == ""
