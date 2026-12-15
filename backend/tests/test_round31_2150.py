"""Putaran 31 (A API + B lapisan data): dua cacat terbukti.

1. Agregasi pool IP is not konsisten dengan next_free_ip:
   - gateway .1 + satu ONU di .2 on /30 menjawab free_addresses=1
     padahal next_free_ip None (tidak ada host yang bisa diberikan);
   - gateway saja menjawab free=2 padahal only satu host bebas;
   - alamat network/broadcast yang tercatat sebagai IP ONU dihitung
     sebagai alamat terpakai sehingga free mengecil palsu.
   Perbaikan: used/free dihitung atas alamat host yang sama dengan
   yang bisa ditawarkan next_free_ip, gateway menempati satu host.

2. config-options menawarkan of splitter milik OLT/PON lain:
   dropdown lokasi Detail ONU menerima of splitter terikat OLT/PON lain
   (payload is not membawa olt_id/pon_port_id splitter), lalu simpan
   lokasi menolaknya 422 ("The of splitter does not belong to this ONU OLT").
   Perbaikan: config_options only menawarkan of splitter tak terikat
   or terikat OLT+PON ONU ini, ditambah of splitter yang sedang
   installed (baris lama bisa melanggar invariant itu).
"""

import ipaddress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.models.network_masters import IpPool
from app.repositories import onu_repo
from app.services import onu_action_service
from app.services.network_master_service import _pool_out


# ------------------------------------------------------------ pool IP

def _pool(cidr, gateway=None):
    return IpPool(id=1, name="P", cidr=cidr, kind="wan", olt_id=None,
                  gateway=gateway, note=None)


def test_pool_gateway_and_used_fill_slash30():
    out = _pool_out(_pool("10.0.0.0/30", "10.0.0.1"),
                    {ipaddress.ip_address("10.0.0.2")})
    assert out.total_addresses == 2
    # Putaran 178: used menghitung semua host ditempati (gateway
    # + ONU) supaya used+free = total.
    assert out.used_addresses == 2
    # Gateway menempati .1 dan ONU memakai .2: tidak ada host bebas,
    # free dan next_free_ip wajib sepakat.
    assert out.free_addresses == 0
    assert out.next_free_ip is None


def test_pool_gateway_alone_occupies_one_host():
    out = _pool_out(_pool("10.0.0.0/30", "10.0.0.1"), set())
    # Gateway sendiri menempati satu host: used=1, used+free=total.
    assert out.used_addresses == 1
    assert out.free_addresses == 1
    assert out.next_free_ip == "10.0.0.2"


def test_pool_network_and_broadcast_artifacts_not_used():
    for artifact in ("10.0.1.0", "10.0.1.255"):
        out = _pool_out(_pool("10.0.1.0/24"),
                        {ipaddress.ip_address(artifact)})
        assert out.used_addresses == 0
        assert out.free_addresses == 254
        assert out.next_free_ip == "10.0.1.1"


@pytest.mark.parametrize("cidr,gateway,used", [
    ("10.0.0.0/30", "10.0.0.1", {"10.0.0.1"}),
    ("10.0.0.0/30", None, {"10.0.0.1", "10.0.0.2"}),
    ("10.0.0.0/31", "10.0.0.0", set()),
    ("10.0.0.5/32", "10.0.0.5", set()),
    ("10.0.0.5/32", None, {"10.0.0.5"}),
    ("10.0.2.0/24", "10.0.2.1", {"10.0.2.10", "10.0.2.11"}),
])
def test_pool_free_and_next_free_agree(cidr, gateway, used):
    out = _pool_out(_pool(cidr, gateway),
                    {ipaddress.ip_address(u) for u in used})
    assert (out.free_addresses == 0) == (out.next_free_ip is None)
    assert out.used_addresses + out.free_addresses <= out.total_addresses


# ------------------------------------------------- config-options splitter

class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        # Putaran 159: config_options membaca baris proyeksi kolom
        # lewat iterasi hasil, bukan scalars().all().
        return iter(self._rows)

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _OptionsDb:
    """Fake sesi config_options: satu execute UNION ALL master
    berlabel (putaran 568; vlans/profiles dimonkeypatch di repo)."""

    def __init__(self, zones):
        self.statements = []
        self._results = [_Result(
            [("zone", z_id, name, None, None) for z_id, name in zones])]

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self._results.pop(0)


@pytest.mark.asyncio
async def test_config_options_splitters_filtered_to_onu_olt_pon(monkeypatch):
    onu = SimpleNamespace(id=7, olt_id=3, pon_port_id=9, splitter_id=55)
    pon = SimpleNamespace(id=9, slot=1, port=2)
    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        AsyncMock(return_value=(onu, pon)))
    monkeypatch.setattr(onu_repo, "list_vlan_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_repo, "list_speed_profile_options",
                        AsyncMock(return_value=[]))
    # Baris proyeksi kolom (id, name), bukan entitas Zone (putaran 159).
    zone = (4, "Wonogiri")
    db = _OptionsDb([zone])
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)

    out = await onu_action_service.config_options(db, 7, user)

    assert out["zones"] == [{"id": 4, "name": "Wonogiri"}]
    splitter_stmt = db.statements[0]
    sql = str(splitter_stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Splitter tak terikat atau terikat OLT+PON ONU ini saja, plus
    # splitter yang sedang terpasang (id 55) apa pun ikatannya.
    assert "splitters.olt_id IS NULL" in sql
    assert "splitters.olt_id = 3" in sql
    assert "splitters.pon_port_id IS NULL" in sql
    assert "splitters.pon_port_id = 9" in sql
    assert "splitters.id = 55" in sql
