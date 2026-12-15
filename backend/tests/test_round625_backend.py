"""Putaran 625 backend: egress intrinsik VLAN dari peta uplink korup.

`vlan_egress_intrinsic` adalah satu definisi bukti egress untuk
gerbang require_vlan_egress, has_egress VlanOut, dan config-options.
Bentuk lama hanya menilai peta dict tak-kosong, padahal constraint DB
ck_vlans_uplink_ports hanya membatasi nilai mode, bukan kunci: peta
{"bukan-port": "tagged"} lolos constraint, disanitasi
_uplink_ports_out menjadi {} (tidak ada port tampil), tetapi tetap
dinilai egress terbukti. Operator bisa mengotorisasi ONU ke VLAN
tanpa port uplink nyata dan traffic-nya ter-blackhole, persis yang
gerbang egress dibuat untuk mencegah.

Bukti intrinsik wajib minimal satu pasangan yang lolos sanitasi
yang sama dengan jalur tampil: nama port uplink sah
(validate_uplink_name) bermode tagged/untagged.
"""

from types import SimpleNamespace

import pytest

from app.services import onu_service, vlan_service


def test_egress_intrinsik_menolak_peta_korup_semua():
    f = onu_service.vlan_egress_intrinsic
    # Kunci bukan nama port uplink: lolos constraint DB (hanya
    # mode yang dibatasi), sanitasi tampil mengosongkannya.
    assert f(3, {"bukan-port": "tagged"}) is False
    assert f(3, {"xgei-1/1": "tagged"}) is False
    assert f(3, {"gei_1/65/1": "tagged"}) is False
    assert f(3, {"gei_1/1/1": "banana"}) is False
    assert f(3, {5: "tagged"}) is False
    assert f(3, {"evil;cmd": "untagged",
                 "gei_1/1/2": "banana"}) is False


def test_egress_intrinsik_menerima_satu_pasangan_sah():
    f = onu_service.vlan_egress_intrinsic
    assert f(3, {"gei_1/1/1": "tagged"}) is True
    assert f(3, {"xgei-1/19/1": "untagged"}) is True
    # Campuran korup + sah: satu port nyata cukup membuktikan.
    assert f(3, {"bukan-port": "tagged",
                 "gei_1/1/1": "untagged"}) is True
    # Global dan bentuk lama tidak berubah.
    assert f(None, {}) is True
    assert f(3, {}) is False
    assert f(3, None) is False
    assert f(3, ["gei_1/1/1"]) is False


def test_egress_intrinsik_konsisten_dengan_sanitasi_tampil():
    # Invarian dua permukaan: has_egress intrinsik tidak boleh
    # True selagi peta yang ditampilkan kosong.
    for raw in ({"bukan-port": "tagged"},
                {"gei_1/1/1": "banana"},
                {"gei_1/1/1": "tagged"},
                {"gei-1/1/1": "tagged", "gei_1/1/1": "untagged"}):
        shown = vlan_service._uplink_ports_out(1, raw)
        assert onu_service.vlan_egress_intrinsic(3, raw) is bool(shown)


@pytest.mark.asyncio
async def test_require_egress_menolak_peta_korup_semua():
    # Gerbang memakai definisi yang sama: tanpa bukti pemakaian
    # ONU lain, peta korup semua ditolak, bukan diloloskan.
    from app.core.exceptions import ValidationAppError

    vlan = SimpleNamespace(id=5, vlan_id=500, olt_id=3,
                           uplink_ports={"bukan-port": "tagged"})

    class _Db:
        async def scalar(self, stmt):
            return None

        async def execute(self, stmt):
            return []

    with pytest.raises(ValidationAppError):
        await onu_service.require_vlan_egress(_Db(), vlan, 3)
