"""Putaran 472 A/B: daftar port uplink JSONB berplafon.

Nama port uplink sah mempunyai 524.288 kombinasi kanonis
(gei/xgei x rack 1..64 x slot 1..64 x port 1..64), sedangkan
constraint JSONB OLT/VLAN tidak membatasi jumlah entri. Pembaca
sanitasi sebelumnya hanya membuang nama tidak sah dan duplikat,
jadi baris korup berisi ribuan nama sah berbeda tetap lolos utuh
ke Detail OLT dan tiap baris daftar VLAN. Potret interfaces
sudah memakai plafon 2.048 baris untuk domain fisik yang sama;
daftar OLT dan peta VLAN harus memakai batas yang sama.
"""

import logging

from app.services import olt_service, vlan_service


def _valid_names(count=3000):
    names = []
    for i in range(count):
        rack = i // 4096 + 1
        rest = i % 4096
        slot = rest // 64 + 1
        port = rest % 64 + 1
        names.append(f"gei_{rack}/{slot}/{port}")
    return names


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_uplink_ports_olt_sah_raksasa_berplafon_2048(caplog):
    names = _valid_names()
    with caplog.at_level(logging.WARNING,
                         logger="app.services.olt_service"):
        out = olt_service._uplink_ports_out(7, names)
    assert out == names[:2048]
    assert len(_warnings(caplog)) == 1


def test_uplink_ports_vlan_sah_raksasa_berplafon_2048(caplog):
    names = _valid_names()
    raw = {name: "tagged" for name in names}
    with caplog.at_level(logging.WARNING,
                         logger="app.services.vlan_service"):
        out = vlan_service._uplink_ports_out(9, raw)
    assert list(out) == names[:2048]
    assert set(out.values()) == {"tagged"}
    assert len(_warnings(caplog)) == 1
