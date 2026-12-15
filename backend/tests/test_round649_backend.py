"""Putaran 649: plafon map port uplink VLAN di gerbang service.

Skema router VlanPorts membatasi ports maks 64 entri, tetapi
vlan_service._normalize_ports (gerbang enqueue set_ports dan
worker push_ports untuk pemanggil/payload non-router) tidak
menegakkan plafon itu. Map sah berukuran berapa pun lolos menjadi
payload job, lalu driver menjalankan satu show + perintah
interface per port: nama uplink sah punya ratusan ribu kombinasi
rack/slot/port, jadi satu job bisa mengantre perintah ke port
mustahil jauh melampaui sasis mana pun dan menggantung sesi CLI
OLT, padahal API menolak map yang sama 422.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.services import vlan_service


def _ports(count: int) -> dict[str, str]:
    return {f"gei_{i // 64 + 1}/{i % 64 + 1}/1": "tagged"
            for i in range(count)}


def test_normalize_ports_di_batas_plafon_sah():
    assert len(vlan_service._normalize_ports(_ports(64))) == 64


def test_normalize_ports_melewati_plafon_ditolak():
    with pytest.raises(ValidationAppError):
        vlan_service._normalize_ports(_ports(65))


def test_normalize_ports_raksasa_ditolak():
    with pytest.raises(ValidationAppError):
        vlan_service._normalize_ports(_ports(500))
