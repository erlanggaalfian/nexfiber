"""Putaran 202 A/B: filter mode efektif, refresh TR-069, sinkron admin PON.

A202-1: filter Mode WAN/Mode ONU Configured menyaring kolom mentah,
padahal Value yang ditampilkan Detail ONU for kolom NULL adalah
default efektif pemilik (webpage/routing, DECISIONS.md "Mode ONU /
WAN setup mode"). Memfilter "Halaman web" or "Routing" melewatkan
semua ONU yang belum terbaca CLI-nya padahal tampilannya persis mode
itu. Value default wajib ikut mencakup NULL; "none" tetap berarti
belum terisi.

A202-2: refresh TR-069 per kartu (3e97390). _refresh_paths tidak
mendedup path: path ganda terkirim sebagai tugas ACS ganda dan label
job mengulang segmen yang sama. Di enqueue, body yang contains paths
dan path bersamaan diam-diam mengabaikan path. Keduanya wajib jujur:
dedup urutan-terjaga dan penolakan ambiguitas.

B202-1: sinkron ifAdminStatus/ifOperStatus (c1c2632) bisa menimpa
keadaan yang baru ditulis job pon_port_admin: bacaan SNMP diambil
sebelum shutdown device diterapkan, UPDATE-nya mendarat sesudah
job menulis disabled, sehingga port tampil enabled lagi sampai
sinkron berikutnya. Port dengan job pon_port_admin aktif wajib
dilewati sinkron keadaan sampai jobnya selesai.
"""

import pytest
from sqlalchemy import select

from app.core.exceptions import ValidationAppError
from app.models.onu import Onu
from app.repositories import onu_repo
from app.services import sync_service, tr069_service

_IGD = "InternetGatewayDevice"
_PATH_A = f"{_IGD}.DeviceInfo"
_PATH_B = f"{_IGD}.LANDevice.1.Hosts"


def _sql(**overrides):
    kwargs = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                  download_speed_profile_id=None,
                  upload_speed_profile_id=None)
    kwargs.update(overrides)
    stmt = onu_repo._apply_filters(select(Onu.id), **kwargs)
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


# --- A202-1: filter mode mengikuti nilai efektif ---------------------------

def test_filter_wan_webpage_mencakup_null():
    sql = _sql(wan_modes=["webpage"])
    assert "wan_mode IN ('webpage')" in sql
    assert "wan_mode IS NULL" in sql


def test_filter_onu_routing_mencakup_null():
    sql = _sql(onu_modes=["routing"])
    assert "onu_mode IN ('routing')" in sql
    assert "onu_mode IS NULL" in sql


def test_filter_wan_nondefault_tanpa_null():
    sql = _sql(wan_modes=["pppoe"])
    assert "wan_mode IN ('pppoe')" in sql
    assert "wan_mode IS NULL" not in sql


def test_filter_wan_webpage_dan_pppoe():
    sql = _sql(wan_modes=["webpage", "pppoe"])
    assert "wan_mode IN ('webpage', 'pppoe')" in sql
    assert "wan_mode IS NULL" in sql


def test_filter_admin_state_tetap_tanpa_default():
    sql = _sql(admin_states=["enabled"])
    assert "admin_state IN ('enabled')" in sql
    assert "admin_state IS NULL" not in sql


def test_filter_wan_none_tetap_null_saja():
    sql = _sql(wan_modes=["none"])
    assert "wan_mode IS NULL" in sql
    assert "wan_mode IN" not in sql


# --- A202-2: refresh TR-069 dedup + ambiguitas paths/path ------------------

def test_refresh_paths_dedup_urutan_terjaga():
    paths = tr069_service._refresh_paths(
        {"paths": [_PATH_A, _PATH_A, _PATH_B, _PATH_A]})
    assert paths == [_PATH_A, _PATH_B]


def test_refresh_paths_tanpa_ganda_tidak_berubah():
    paths = tr069_service._refresh_paths({"paths": [_PATH_B, _PATH_A]})
    assert paths == [_PATH_B, _PATH_A]


def test_resolve_refresh_paths_paths_dan_path_bersamaan_422():
    with pytest.raises(ValidationAppError):
        tr069_service._resolve_refresh_paths(
            {"paths": [_PATH_A], "path": _PATH_B})


def test_resolve_refresh_paths_path_tunggal():
    assert tr069_service._resolve_refresh_paths(
        {"path": _PATH_A}) == [_PATH_A]


def test_resolve_refresh_paths_kosong_tetap_kosong():
    assert tr069_service._resolve_refresh_paths({}) == []
    assert tr069_service._resolve_refresh_paths({"paths": []}) == []


# --- B202-1: sinkron keadaan PON melewati port berjob admin aktif ----------

class _Result:
    def __init__(self, rows=None, rowcount=0):
        self._rows = rows or []
        self.rowcount = rowcount

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    """Fake sesi: payload job admin aktif for PonPort id 10 (1/2),
    baris PonPort (1, 2) for id itu, UPDATE dicatat apa adanya."""

    bind = None

    def __init__(self):
        self.updates = []

    async def execute(self, stmt):
        text = str(stmt)
        if text.startswith("UPDATE"):
            self.updates.append(
                str(stmt.compile(compile_kwargs={"literal_binds": True})))
            return _Result(rowcount=1)
        if "jobs" in text:
            return _Result(rows=[{"pon_port_id": 10}])
        if "pon_ports" in text:
            return _Result(rows=[(1, 2)])
        return _Result()


class _FakeDriver:
    async def fetch_pon_oper_states(self):
        return {(1, 2): "up", (1, 3): "up"}

    async def fetch_pon_admin_states(self):
        return {(1, 2): "enabled", (1, 3): "enabled"}


class _Olt:
    id = 7


@pytest.mark.asyncio
async def test_sinkron_pon_melewati_port_berjob_admin_aktif():
    db = _FakeDb()
    await sync_service._refresh_pon_oper_states(db, _Olt(), _FakeDriver())
    assert db.updates, "sinkron must be tetap menulis port yang is not sibuk"
    joined = "\n".join(db.updates)
    assert "(1, 2)" not in joined
    assert "(1, 3)" in joined


@pytest.mark.asyncio
async def test_sinkron_pon_tanpa_job_aktif_menulis_semua():
    class _DbSepi(_FakeDb):
        async def execute(self, stmt):
            if "jobs" in str(stmt):
                return _Result(rows=[])
            return await super().execute(stmt)

    db = _DbSepi()
    await sync_service._refresh_pon_oper_states(db, _Olt(), _FakeDriver())
    joined = "\n".join(db.updates)
    assert "(1, 2)" in joined
    assert "(1, 3)" in joined
