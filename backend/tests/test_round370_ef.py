"""Putaran 370 E/F: _vlan_out tanpa validasi VlanOut ganda per baris.

Daftar VLAN (dropdown Authorize, tab VLANs Detail OLT, plafon
5.000 baris) membangun dict lewat VlanOut.model_validate(payload)
.model_dump() per baris, lalu FastAPI response_model=list[VlanOut]
memvalidasi dict yang sama sekali lagi (pola putaran 364 OltOut).
_vlan_out cukup menyusun dict mentah; validasi akhir tetap di
response_model / VlanCreated.
"""
from types import SimpleNamespace

from app.schemas.onu import VlanOut
from app.services import vlan_service


def _vlan(**kw):
    base = dict(
        id=3, olt_id=7, vlan_id=100, name="internet", type="internet",
        description=None, gemport=1, tag_action="tag", user_vlan=None,
        uplink_ports={"gei_1/1/1": "tagged"}, is_active=True)
    base.update(kw)
    return SimpleNamespace(**base)


def test_vlan_out_tidak_memvalidasi_model_per_baris(monkeypatch):
    calls = []
    orig = VlanOut.model_validate.__func__

    def counting(cls, *a, **kw):
        calls.append(1)
        return orig(cls, *a, **kw)

    monkeypatch.setattr(VlanOut, "model_validate", classmethod(counting))
    rows = [vlan_service._vlan_out(_vlan(id=i), set(), True)
            for i in range(50)]
    assert calls == []
    assert rows[0] == {
        "id": 0, "olt_id": 7, "vlan_id": 100, "name": "internet",
        "type": "internet", "description": None, "gemport": 1,
        "tag_action": "tag", "user_vlan": None,
        "uplink_ports": {"gei_1/1/1": "tagged"}, "is_active": True,
        "push_state": "active", "has_egress": True}
    # Kontrak akhir tetap tervalidasi skema yang sama.
    assert VlanOut(**rows[0]).push_state == "active"


def test_vlan_out_semantik_push_state_dan_default():
    # Nonaktif milik OLT: pending bila job push berjalan, selain
    # itu failed; global selalu active.
    assert vlan_service._vlan_out(
        _vlan(is_active=False), {3})["push_state"] == "pending"
    assert vlan_service._vlan_out(
        _vlan(is_active=False), set())["push_state"] == "failed"
    assert vlan_service._vlan_out(
        _vlan(is_active=False, olt_id=None), set())["push_state"] == "active"
    # Uplink korup tetap disanitasi, has_egress diteruskan.
    item = vlan_service._vlan_out(
        _vlan(uplink_ports={"gei_1/1/1": "tagged", "gei_1/1/2": 5}),
        set(), has_egress=True)
    assert item["uplink_ports"] == {"gei_1/1/1": "tagged"}
    assert item["has_egress"] is True
    # Atribut opsional yang tidak ada memakai default skema lama.
    bare = SimpleNamespace(
        id=1, olt_id=None, vlan_id=10, name="mgmt", type="management",
        description="d")
    item = vlan_service._vlan_out(bare, set())
    assert item["gemport"] is None
    assert item["tag_action"] == "tag"
    assert item["user_vlan"] is None
    assert item["uplink_ports"] == {}
    assert item["is_active"] is True
    assert VlanOut(**item).name == "mgmt"
