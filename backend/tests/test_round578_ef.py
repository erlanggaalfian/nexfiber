"""Putaran 578 E: pencocokan device TR-069 ter-scope satu statement.

_match_devices (dipakai status, daftar device, dan faults TR-069
untuk Admin ter-scope) mematerialisasi id OLT scope sebagai
statement tersendiri sebelum query kandidat ONU global, padahal
keanggotaan scope tiap kandidat bisa dinilai kolom boolean
``olt_id IN (scope)`` pada statement kandidat yang sama.
Bentuk lama juga membayar statement scope itu walau tidak ada
device berserial sama sekali. Superadmin (scope None) tidak
berubah: satu statement kandidat bentuk lama.
"""
from types import SimpleNamespace

import pytest

from app.models.user import User
from app.services import tr069_service


def _device(device_id, serial):
    return {
        "_id": device_id,
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": serial}},
        },
    }


def _onu(onu_id, serial, olt_id, bound=None):
    return SimpleNamespace(
        id=onu_id, serial_number=serial, ip_address=None,
        name=f"ONU {onu_id}", config_method="tr069", olt_id=olt_id,
        genieacs_device_id=bound)


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def scalars(self):
        rows = self._rows
        return SimpleNamespace(all=lambda: list(rows))

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """Fake pencatat statement: statement scope murni (olts tanpa
    onus) menjawab id scope, statement kandidat menjawab baris
    (onu, in_scope) bila kolom in_scope diminta, selain itu
    entitas ONU polos (bentuk lama)."""

    def __init__(self, candidates, scope_ids):
        self._candidates = candidates  # list[(onu, in_scope)]
        self._scope_ids = scope_ids
        self.statements = []

    async def execute(self, stmt):
        sql = str(stmt).lower()
        self.statements.append(sql)
        if "in_scope" in sql:
            return _Result(self._candidates)
        if "from olts" in sql and "from onus" not in sql:
            return _Result(self._scope_ids)
        return _Result([onu for onu, _flag in self._candidates])


@pytest.mark.asyncio
async def test_match_devices_ter_scope_satu_statement():
    onu_in = _onu(1, "HWTC11111111", olt_id=1)
    onu_out = _onu(2, "HWTC22222222", olt_id=2, bound="dev-out")
    db = _Db([(onu_in, True), (onu_out, False)], scope_ids=[1])
    admin = User(id=2, username="a", role="admin")
    devices = [_device("dev-in", "HWTC11111111"),
               _device("dev-out", "HWTC22222222")]
    matched = await tr069_service._match_devices(db, admin, devices)
    # Satu statement total: kandidat global + kolom in_scope.
    assert len(db.statements) == 1
    assert "from onus" in db.statements[0]
    assert "in_scope" in db.statements[0]
    # Semantik putaran 316 tidak berubah: device dalam scope
    # teratribusi, device terikat tenant lain tidak.
    assert matched == {"HWTC11111111": onu_in}


@pytest.mark.asyncio
async def test_match_devices_tanpa_serial_tanpa_statement():
    db = _Db([], scope_ids=[1])
    admin = User(id=2, username="a", role="admin")
    matched = await tr069_service._match_devices(db, admin, [])
    assert matched == {}
    assert db.statements == []
