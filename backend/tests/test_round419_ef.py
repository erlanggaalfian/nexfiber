"""Putaran 419 E/F: plafon panjang daftar filter Configured/ekspor.

Router GET /api/onus dan /export.csv membatasi tiap filter
multi-nilai max_length=200, tetapi gerbang service
_validate_search_filters (satu definisi untuk daftar dan ekspor)
tidak mencerminkan plafon itu: pemanggil non-router bisa mengirim
daftar id/tipe/nilai tertutup sepanjang apa pun, dan seluruhnya
menjadi parameter IN (...) pada CTE halaman+total serta probe
keberadaan. Daftar raksasa menembus batas parameter Postgres
(65535) sebagai galat 500 dan membuat planner menilai IN yang
tidak pernah bisa diminta lewat kontrak HTTP. Plafon service kini
200 per daftar, cermin persis router, dinilai sebelum query apa
pun; tepat 200 tetap sah.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import onu_service

_MAX = 200


def _filters(**kwargs):
    kwargs.setdefault("sort", "serial")
    kwargs.setdefault("signal", None)
    return onu_service._validate_search_filters(**kwargs)


@pytest.mark.parametrize("key,values", [
    ("olt_ids", list(range(1, _MAX + 2))),
    ("pon_port_ids", list(range(1, _MAX + 2))),
    ("vlan_ids", [str(i) for i in range(1, _MAX + 2)]),
    ("zone_ids", [str(i) for i in range(1, _MAX + 2)]),
    ("splitter_ids", [str(i) for i in range(1, _MAX + 2)]),
    ("download_speed_profile_ids",
     [str(i) for i in range(1, _MAX + 2)]),
    ("upload_speed_profile_ids",
     [str(i) for i in range(1, _MAX + 2)]),
    ("tr069_profile_ids", [str(i) for i in range(1, _MAX + 2)]),
    ("onu_types", [f"TYPE-{i}" for i in range(_MAX + 1)]),
    ("signal", ["good"] * (_MAX + 1)),
    ("status", ["online"] * (_MAX + 1)),
    ("config_methods", ["omci"] * (_MAX + 1)),
    ("wan_modes", ["pppoe"] * (_MAX + 1)),
    ("onu_modes", ["routing"] * (_MAX + 1)),
    ("admin_states", ["enabled"] * (_MAX + 1)),
    ("mgmt_ip", ["present"] * (_MAX + 1)),
    ("wan_remote", ["active"] * (_MAX + 1)),
])
def test_daftar_filter_melebihi_plafon_router_ditolak_422(key, values):
    with pytest.raises(ValidationAppError):
        _filters(**{key: values})


def test_daftar_filter_tepat_plafon_tetap_sah():
    result = _filters(
        olt_ids=list(range(1, _MAX + 1)),
        zone_ids=[str(i) for i in range(1, _MAX + 1)],
        onu_types=[f"TYPE-{i}" for i in range(_MAX)],
        status=["online"] * _MAX,
    )
    assert len(result["olt_ids"]) == _MAX
    assert len(result["zone_ids"]) == _MAX
    assert len(result["onu_types"]) == _MAX
