"""Putaran 583 C/D: jalur VLAN hanya membaca satu kolom OLT.

sync_vlan_uplink_ports, _get_scoped jalur cleanup,
set_ports, dan delete_vlan sebelumnya memuat entitas Olt
penuh hanya untuk uplink_ports atau deleted_at, termasuk
empat kolom kredensial terenkripsi dan JSONB
cards/settings/capabilities.
"""

from types import SimpleNamespace

from app.models.olt import Olt
from app.services import vlan_service


class _Result:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows or []

    def first(self):
        return self._row

    def scalars(self):
        return SimpleNamespace(all=lambda: self._rows)


class _FakeDb:
    def __init__(self, results):
        self.results = list(results)
        self.statements = []
        self.flushed = False

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self.results.pop(0) if self.results else _Result()

    async def flush(self):
        self.flushed = True


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_olt_column_hanya_id_dan_kolom_diminta():
    db = _FakeDb([_Result(row=(3, ["xgei-0/1/1"]))])
    exists, value = await vlan_service._olt_column(
        db, 3, Olt.uplink_ports)
    assert (exists, value) == (True, ["xgei-0/1/1"])
    sql = _sql(db.statements[0])
    assert "uplink_ports" in sql
    for kolom in ("cli_password_enc", "cli_enable_password_enc",
                  "snmp_community_enc", "snmp_community_rw_enc",
                  "settings", "capabilities", "cards"):
        assert kolom not in sql


async def test_olt_column_baris_tidak_ada_beda_dari_null():
    db = _FakeDb([_Result(row=None), _Result(row=(3, None))])
    assert await vlan_service._olt_column(db, 3, Olt.deleted_at) == (False, None)
    assert await vlan_service._olt_column(db, 3, Olt.deleted_at) == (True, None)


async def test_sync_uplink_ports_update_satu_kolom_saat_berubah():
    db = _FakeDb([
        _Result(rows=[]),
        _Result(row=(3, ["lama"])),
        _Result(),
    ])
    changed = await vlan_service.sync_vlan_uplink_ports(
        db, 3, {}, port_names=["xgei-0/1/1"])
    assert changed == 0
    assert db.flushed
    sql = str(db.statements[2].compile())
    assert sql.startswith("UPDATE olts SET uplink_ports=")
    for kolom in ("cli_password_enc", "settings", "capabilities"):
        assert kolom not in sql


async def test_sync_uplink_ports_olt_tidak_ada_tanpa_update():
    db = _FakeDb([_Result(rows=[]), _Result(row=None)])
    changed = await vlan_service.sync_vlan_uplink_ports(
        db, 3, {}, port_names=["xgei-0/1/1"])
    assert changed == 0
    assert len(db.statements) == 2
