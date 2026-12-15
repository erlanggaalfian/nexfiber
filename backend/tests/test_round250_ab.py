"""Putaran 250 rotasi A/B: token filter Configured berbahasa Inggris.

Seluruh aplikasi berlabel Inggris sejak 344c268, tetapi nilai filter
API mgmt_ip/wan_remote masih token Indonesia (ada/tidak,
aktif/nonaktif). Konversi berpasangan backend+frontend:

- mgmt_ip: "ada" -> "present", "tidak" -> "none"
- wan_remote: "aktif" -> "active", "nonaktif" -> "inactive"

Yang dikunci dua arah di sini:
- token Inggris diterima service dan menyaring kolom yang benar
  di repository (termasuk "inactive" yang belum pernah dites);
- token Indonesia lama ditolak 422 (ValidationAppError), bukan
  diterima diam-diam;
- Literal router kedua endpoint (daftar dan ekspor CSV) memakai
  token Inggris yang sama;
- opsi frontend Configured mengirim nilai Inggris yang sama
  persis, label tidak berubah.
"""

import inspect
from pathlib import Path
from typing import Literal, get_args, get_origin

import pytest
from sqlalchemy import select

from app.core.exceptions import ValidationAppError
from app.models.onu import Onu
from app.repositories import onu_repo
from app.routers import onus as onus_router
from app.services import onu_service


def _filters(**overrides):
    kwargs = dict(sort="serial", signal=None, q=None)
    kwargs.update(overrides)
    return onu_service._validate_search_filters(**kwargs)


# --- token Inggris diterima ---------------------------------------------------


def test_token_inggris_diterima_service():
    f = _filters(mgmt_ip=["present", "none"],
                 wan_remote=["active", "inactive"])
    assert f["mgmt_ip"] == ["present", "none"]
    assert f["wan_remote"] == ["active", "inactive"]


def test_token_inggris_dedupe():
    f = _filters(mgmt_ip=["present", "present"],
                 wan_remote=["inactive", "inactive"])
    assert f["mgmt_ip"] == ["present"]
    assert f["wan_remote"] == ["inactive"]


# --- token lama ditolak 422 ---------------------------------------------------


@pytest.mark.parametrize("key,values", [
    ("mgmt_ip", ["ada"]),
    ("mgmt_ip", ["tidak"]),
    ("mgmt_ip", ["present", "ada"]),
    ("wan_remote", ["aktif"]),
    ("wan_remote", ["nonaktif"]),
    ("wan_remote", ["active", "nonaktif"]),
])
def test_token_lama_ditolak_422(key, values):
    with pytest.raises(ValidationAppError):
        _filters(**{key: values})


# --- repository menyaring kolom yang benar ------------------------------------


def _sql(**overrides):
    kwargs = dict(q=None, olt_id=None, pon_port_id=None, state=None,
                  download_speed_profile_id=None,
                  upload_speed_profile_id=None)
    kwargs.update(overrides)
    stmt = onu_repo._apply_filters(select(Onu.id), **kwargs)
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


def test_repo_mgmt_ip_present_dan_none():
    assert "ip_address IS NOT NULL" in _sql(mgmt_ip=["present"])
    assert "ip_address IS NULL" in _sql(mgmt_ip=["none"])


def test_repo_wan_remote_active_dan_inactive():
    assert "wan_remote_access IS true" in _sql(wan_remote=["active"])
    assert "wan_remote_access IS false" in _sql(wan_remote=["inactive"])


def test_repo_token_lama_tidak_menyaring():
    """Repository tidak lagi mengenal token lama: tidak ada
    predikat yang terpasang (service sudah menolaknya lebih dulu,
    repository tidak boleh diam-diam menerjemahkannya)."""
    sql = _sql(mgmt_ip=["ada"], wan_remote=["aktif"])
    assert "ip_address IS" not in sql
    assert "wan_remote_access IS" not in sql


# --- Literal router kedua endpoint --------------------------------------------


def _literal_values(fn, param):
    ann = inspect.signature(fn).parameters[param].annotation
    # list[Literal[...]] | None -> ambil Literal di dalam list.
    for arg in get_args(ann):
        if get_origin(arg) is list:
            inner = get_args(arg)[0]
            assert get_origin(inner) is Literal
            return set(get_args(inner))
    raise AssertionError(f"{fn.__name__}.{param} bukan list[Literal] | None")


@pytest.mark.parametrize("fn", [onus_router.list_onus, onus_router.export_csv])
def test_literal_router_token_inggris(fn):
    assert _literal_values(fn, "mgmt_ip") == {"present", "none"}
    assert _literal_values(fn, "wan_remote") == {"active", "inactive"}


# --- paritas frontend ----------------------------------------------------------


def test_frontend_configured_mengirim_token_inggris():
    path = (Path(__file__).resolve().parents[2]
            / "frontend" / "src" / "pages" / "Configured.tsx")
    text = path.read_text(encoding="utf-8")
    for value in ("present", "none", "active", "inactive"):
        assert f'{{ value: "{value}"' in text, value
    for old in ("ada", "tidak", "aktif", "nonaktif"):
        assert f'{{ value: "{old}"' not in text, old
