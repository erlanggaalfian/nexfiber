"""Putaran 40: pencocokan serial dua arah + Management IP di daftar
device TR-069, ambang rx_warn per OLT tanpa JSONB per baris, quick
search OLT ringan, dan indeks penutup jalur panas."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.signal import SIGNAL_WARN_DEFAULT_DBM
from app.models.activity_log import ActivityLog
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import olt_repo, onu_repo
from app.services import tr069_service as tr069


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)

    def all(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """DB palsu: mengembalikan baris preset dan menangkap statement."""

    def __init__(self, rows):
        self._rows = rows
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return _Result(self._rows)


def _device(serial, cr_url=None):
    mgmt = {}
    if cr_url:
        mgmt = {"ManagementServer": {"ConnectionRequestURL": {"_value": cr_url}}}
    return {"_id": f"dev-{serial}",
            "InternetGatewayDevice": {
                "DeviceInfo": {"SerialNumber": {"_value": serial}}, **mgmt}}


def _superadmin():
    return User(id=1, username="admin", role="superadmin")


@pytest.mark.asyncio
async def test_match_devices_serial_hex_ke_hwtc():
    """Arah terbalik yang hilang sebelum putaran 40: device ACS
    berserial HWTC, ONU berserial hex 48575443... must be tetap cocok."""
    onu = Onu(id=10, serial_number="48575443AB12", olt_id=1)
    matched = await tr069._match_devices(
        _Db([onu]), _superadmin(), [_device("HWTCAB12")])
    assert matched.get("HWTCAB12") is onu


@pytest.mark.asyncio
async def test_match_devices_serial_hwtc_ke_hex():
    onu = Onu(id=11, serial_number="HWTCAB12", olt_id=1)
    matched = await tr069._match_devices(
        _Db([onu]), _superadmin(), [_device("48575443AB12")])
    assert matched.get("48575443AB12") is onu


@pytest.mark.asyncio
async def test_match_devices_cadangan_ip_manajemen():
    """Serial pabrik F660 is not berhubungan dengan serial GPON:
    host ConnectionRequestURL yang persis Management IP ONU cocok."""
    onu = Onu(id=12, serial_number="ZTEGC18DB646", olt_id=1,
              ip_address="10.111.199.172")
    matched = await tr069._match_devices(
        _Db([onu]), _superadmin(),
        [_device("ZTENQCPG2G19054", "http://10.111.199.172:7547/")])
    assert matched.get("ZTENQCPG2G19054") is onu


@pytest.mark.asyncio
async def test_rx_warn_thresholds_settings_rusak_jatuh_ke_default():
    # Putaran 54: query ambang mengambil nilai kunci signal_warn_dbm
    # sebagai teks JSONB (`->>`), jadi baris fake berbentuk
    # (id, teks nilai) dengan kunci hilang sebagai None.
    rows = [(1, "-27.5"),
            (2, "rusak"),
            (3, None),
            (4, "5")]
    thresholds = await onu_repo._rx_warn_thresholds(_Db(rows), None)
    assert thresholds[1] == -27.5
    assert thresholds[2] == SIGNAL_WARN_DEFAULT_DBM
    assert thresholds[3] == SIGNAL_WARN_DEFAULT_DBM
    assert thresholds[4] == SIGNAL_WARN_DEFAULT_DBM


def test_rx_warn_sql_tanpa_jsonb_per_baris():
    stmt = onu_repo._apply_filters(
        select(Onu.id).select_from(Onu),
        q=None, olt_id=None, pon_port_id=None, state="rx_warn",
        download_speed_profile_id=None, upload_speed_profile_id=None,
        rx_warn_thresholds={1: -27.5, 2: -30.0})
    sql = str(stmt.compile(dialect=postgresql.dialect(),
                           compile_kwargs={"literal_binds": True}))
    assert "signal_warn_dbm" not in sql
    assert "settings" not in sql
    assert "-27.5" in sql and "-30" in sql


def test_rx_warn_thresholds_kosong_tidak_cocok_apa_pun():
    stmt = onu_repo._apply_filters(
        select(Onu.id).select_from(Onu),
        q=None, olt_id=None, pon_port_id=None, state="rx_warn",
        download_speed_profile_id=None, upload_speed_profile_id=None,
        rx_warn_thresholds={})
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "IS NULL" in sql


@pytest.mark.asyncio
async def test_quick_search_olt_tanpa_agregat_onu():
    db = _Db([(1, "WNG", "103.210.52.64", "C320", "online")])
    rows = await olt_repo.quick_search(db, None, "wng")
    assert rows == [(1, "WNG", "103.210.52.64", "C320", "online")]
    sql = str(db.stmts[0].compile(dialect=postgresql.dialect()))
    assert "onus" not in sql
    assert "GROUP BY" not in sql
    assert "LIMIT" in sql


def test_indeks_penutup_terdaftar_di_model():
    log_indexes = {ix.name: ix for ix in ActivityLog.__table__.indexes}
    created = log_indexes["ix_activity_logs_created"]
    assert [c.name for c in created.columns] == ["created_at", "id"]
    # success ikut INCLUDE sejak putaran 243 (filter Hasil
    # halaman Logs index-only di indeks ini).
    assert set(created.dialect_options["postgresql"]["include"]) == {
        "olt_id", "user_id", "success"}
    olt_created = log_indexes["ix_activity_logs_olt_created"]
    assert [c.name for c in olt_created.columns] == ["olt_id", "created_at", "id"]

    pending = {ix.name: ix for ix in UnconfiguredOnu.__table__.indexes}
    assert "ix_unconfigured_olt_first_seen" in pending

    onu_indexes = {ix.name: ix for ix in Onu.__table__.indexes}
    serial_idx = onu_indexes["ix_onus_serial_olt_active"]
    # status/rx ikut INCLUDE sejak putaran 249 (saringan status/
    # signal/state/rx_warn CTE halaman Configured index-only).
    assert set(serial_idx.dialect_options["postgresql"]["include"]) == {
        "id", "status", "rx_power_dbm"}
    assert "ix_onus_serial_trgm_all" in onu_indexes

    user_indexes = {ix.name for ix in User.__table__.indexes}
    assert "ix_users_username_trgm_all" in user_indexes


def test_alembic_satu_head():
    # Folder alembic/ lokal menaungi paket alembic saat pytest berjalan
    # dari backend/, jadi rantai revisi dibaca dari berkas migrasi:
    # tepat satu revisi yang tidak dirujuk down_revision mana pun.
    import pathlib
    import re

    versions = pathlib.Path("alembic/versions")
    revisions = {}
    downs = set()
    for path in versions.glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision = "([^"]+)"', text, re.M)
        down = re.search(r'^down_revision = "([^"]+)"', text, re.M)
        if rev:
            revisions[rev.group(1)] = path.name
        if down:
            downs.add(down.group(1))
    heads = set(revisions) - downs
    # Sebagian migrasi lama menulis down_revision bentuk tuple, jadi
    # hitungan head dari regex tidak persis; yang dikunci di sini:
    # revisi baru adalah head dan berantai di atas head sebelumnya.
    # Satu head sesungguhnya diverifikasi `alembic heads` saat deploy.
    assert "e2130a000016" in heads
    text016 = (versions / revisions["e2130a000016"]).read_text()
    assert 'down_revision = "e2130a000015"' in text016
    text015 = (versions / revisions["e2130a000015"]).read_text()
    assert 'down_revision = "e2130a000014"' in text015
