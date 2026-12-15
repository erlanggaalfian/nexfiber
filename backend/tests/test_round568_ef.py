"""Putaran 568 E: daftar master config_options satu statement.

config_options (dibuka tiap Detail ONU) membaca zones, splitters,
dan onu_types sebagai tiga statement berurutan yang independen:
saringan dan plafon tiap daftar sudah final sebelum query-nya,
tidak ada daftar yang membaca hasil daftar lain. Ketiganya kini
satu UNION ALL berlabel dengan LIMIT plafon per cabang, jadi dua
round trip hilang per muat tanpa mengubah isi, urutan, saringan
pemilik/OLT/PON, maupun penanda truncated per daftar.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core import pagination
from app.services import onu_action_service


async def test_config_options_master_lists_one_statement(monkeypatch):
    onu = SimpleNamespace(
        id=9, olt_id=3, pon_port_id=4, splitter_id=None,
        zone_id=None, onu_type_id=None, vlan_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None)

    async def fake_onu_and_pon(_db, _onu_id, _user):
        return onu, SimpleNamespace(id=4)

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlan_options",
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_speed_profile_options",
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)

    statements = []

    class _Db:
        async def execute(self, stmt):
            sql = str(stmt.compile())
            statements.append(sql)
            if "UNION ALL" in sql:
                return iter([
                    ("splitter", 5, "ODP-1", 1, 8),
                    ("type", 7, "HG8145V5", None, None),
                    ("type", 8, "TypeB", None, None),
                    ("type", 9, "TypeC", None, None),
                    ("zone", 1, "Zone A", None, None),
                    ("zone", 2, "Zone B", None, None),
                    ("zone", 3, "Zone C", None, None),
                ])
            if "FROM zones" in sql:
                return iter([(1, "Zone A"), (2, "Zone B"), (3, "Zone C")])
            if "FROM splitters" in sql:
                return iter([(5, "ODP-1", 1, 8)])
            if "FROM onu_types" in sql:
                return iter([(7, "HG8145V5"), (8, "TypeB"), (9, "TypeC")])
            return iter([])

    out = await onu_action_service.config_options(
        _Db(), 9, SimpleNamespace(id=1, role="superadmin", admin_id=None))

    # Tepat satu statement master: ketiga tabel di dalamnya, plafon
    # per cabang (tiga LIMIT untuk cap=3).
    assert len(statements) == 1
    sql = statements[0]
    assert "FROM zones" in sql and "FROM splitters" in sql
    assert "FROM onu_types" in sql
    assert sql.count("LIMIT") == 3
    # Isi, urutan, dan penanda truncated per daftar tidak berubah.
    assert out["zones"] == [{"id": 1, "name": "Zone A"},
                            {"id": 2, "name": "Zone B"}]
    assert out["zones_truncated"] is True
    assert out["splitters"] == [
        {"id": 5, "name": "ODP-1", "zone_id": 1, "ports": 8}]
    assert out["splitters_truncated"] is False
    assert out["onu_types"] == [{"id": 7, "name": "HG8145V5"},
                                {"id": 8, "name": "TypeB"}]
    assert out["onu_types_truncated"] is True
