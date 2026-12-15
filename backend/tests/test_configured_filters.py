"""Filter Configured tambahan (perintah pemilik 2026-12-09):
metode konfigurasi (TR-069/OMCI), profil TR-069, mode WAN,
mode ONU, status admin, port PON multi, keberadaan IP
manajemen, dan akses remote WAN.

Yang dikunci di sini:
- himpunan tertutup divalidasi 422 di service (not daftar
  kosong diam-diam), Value tak-terhash is not meledak;
- id profil TR-069 dan port PON dikanonisasi seperti filter
  master lain, keberadaannya diValue 404;
- kondisi repository benar-benar menyaring kolomnya
  (termasuk "none" = belum terisi dan OR gabungan).
"""

import pytest
from sqlalchemy import select

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo
from app.services import onu_service

_SUPER = User(id=3, username="uji3", full_name="Uji3", role="superadmin")


def _filters(**overrides):
    kwargs = dict(sort="serial", signal=None, q=None)
    kwargs.update(overrides)
    return onu_service._validate_search_filters(**kwargs)


# --- validasi himpunan tertutup ---------------------------------------------


@pytest.mark.parametrize("key,values", [
    ("config_methods", ["snmp"]),
    ("config_methods", ["TR069"]),
    ("wan_modes", ["l2tp"]),
    ("onu_modes", ["nat"]),
    ("admin_states", ["up"]),
    ("mgmt_ip", ["punya"]),
    ("wan_remote", ["ya"]),
    ("config_methods", [None]),
    ("wan_modes", [["pppoe"]]),
    ("mgmt_ip", [{"present": True}]),
])
def test_filter_layanan_nilai_asing_422(key, values):
    with pytest.raises(ValidationAppError):
        _filters(**{key: values})


@pytest.mark.parametrize("key", [
    "config_methods", "wan_modes", "onu_modes", "admin_states",
    "mgmt_ip", "wan_remote", "pon_port_ids", "tr069_profile_ids",
])
def test_filter_layanan_bukan_daftar_422(key):
    with pytest.raises(ValidationAppError):
        _filters(**{key: "tr069"})


def test_filter_layanan_kanonis_dedupe():
    f = _filters(config_methods=["tr069", "tr069", "omci"],
                 wan_modes=["pppoe", "none"],
                 mgmt_ip=["present", "present"],
                 pon_port_ids=[7, "7", 9],
                 tr069_profile_ids=["3", "none", "3"])
    assert f["config_methods"] == ["tr069", "omci"]
    assert f["wan_modes"] == ["pppoe", "none"]
    assert f["mgmt_ip"] == ["present"]
    assert f["pon_port_ids"] == [7, 9]
    # Putaran 425 E: multi-id ikut didedupe seperti filter lain.
    assert f["tr069_profile_ids"] == ["3", "none"]


@pytest.mark.parametrize("values", [[0], [-1], [True], ["x"], [1.5],
                                    ["9" * 25]])
def test_filter_pon_port_id_tidak_sah_422(values):
    with pytest.raises(ValidationAppError):
        _filters(pon_port_ids=values)


@pytest.mark.parametrize("values", [[0], ["-3"], ["x"], [None], [True]])
def test_filter_profil_tr069_tidak_sah_422(values):
    with pytest.raises(ValidationAppError):
        _filters(tr069_profile_ids=values)


# --- keberadaan -------------------------------------------------------------


class _QueueDb:
    def __init__(self, *row_lists):
        self.statements = []
        self._queue = list(row_lists)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        rows = self._queue.pop(0) if self._queue else []
        return iter(rows)


async def test_filter_profil_tr069_hantu_404():
    db = _QueueDb([])
    with pytest.raises(NotFoundError, match="TR-069 Profile 9 not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(tr069_profile_ids=["9"]))


async def test_filter_profil_tr069_none_tanpa_query():
    db = _QueueDb()
    await onu_service._validate_filter_existence(
        db, _SUPER, _filters(tr069_profile_ids=["none"]))
    assert db.statements == []


async def test_filter_pon_port_multi_hantu_404():
    db = _QueueDb([("PON", 5)])
    with pytest.raises(NotFoundError, match="PON port not found"):
        await onu_service._validate_filter_existence(
            db, _SUPER, _filters(pon_port_ids=[5, 6]))


async def test_filter_pon_port_multi_lolos():
    db = _QueueDb([("PON", 5), ("PON", 6)])
    await onu_service._validate_filter_existence(
        db, _SUPER, _filters(pon_port_ids=[5, 6]))
    assert len(db.statements) == 1


# --- kondisi repository -------------------------------------------------------


def _sql(**overrides):
    kwargs = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                  download_speed_profile_id=None,
                  upload_speed_profile_id=None)
    kwargs.update(overrides)
    stmt = onu_repo._apply_filters(select(Onu.id), **kwargs)
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


def test_repo_metode_tr069():
    assert "config_method IN ('tr069')" in _sql(config_methods=["tr069"])


def test_repo_profil_tr069_dan_none():
    sql = _sql(tr069_profile_ids=["3", "none"])
    assert "tr069_profile_id IN (3)" in sql
    assert "tr069_profile_id IS NULL" in sql


def test_repo_mode_wan_none():
    sql = _sql(wan_modes=["pppoe", "none"])
    assert "wan_mode IN ('pppoe')" in sql
    assert "wan_mode IS NULL" in sql


def test_repo_status_admin():
    sql = _sql(admin_states=["disabled"])
    assert "admin_state IN ('disabled')" in sql


def test_repo_pon_port_multi_menggantikan_tunggal():
    sql = _sql(pon_port_id=4, pon_port_ids=[5, 6])
    assert "pon_port_id IN (5, 6)" in sql
    assert "pon_port_id = 4" not in sql


def test_repo_ip_manajemen():
    ada = _sql(mgmt_ip=["present"])
    assert "ip_address IS NOT NULL" in ada
    tidak = _sql(mgmt_ip=["none"])
    assert "ip_address IS NULL" in tidak


def test_repo_akses_remote_wan():
    sql = _sql(wan_remote=["active"])
    assert "wan_remote_access IS true" in sql
