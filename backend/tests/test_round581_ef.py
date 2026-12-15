"""Putaran 581 E/F: gerbang list_actions hanya keberadaan ONU.

list_actions hanya menilai ONU ada dalam scope pemanggil, lalu
daftar kind-nya murni dari tabel statis. Bentuk lama memakai
_onu_and_pon: join PonPort plus ~25 kolom Onu termasuk
pppoe_password_enc ikut dimuat dan dibuang pada tiap buka
Detail ONU. Gerbangnya cukup satu kolom id ter-scope.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError
from app.services import onu_action_service


class _Result:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _FakeDb:
    """Menjawab bentuk lama (execute().first()) dan bentuk
    gerbang ramping (scalar()) supaya kegagalan sebelum
    perbaikan adalah bentuk statement-nya, bukan crash fake."""

    def __init__(self, found=True):
        self.found = found
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        if not self.found:
            return _Result(None)
        return _Result((SimpleNamespace(), SimpleNamespace()))

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return 9 if self.found else None


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_list_actions_gerbang_satu_kolom_id_tanpa_kredensial():
    db = _FakeDb()
    user = SimpleNamespace(id=2, role="admin", admin_id=None)
    out = await onu_action_service.list_actions(db, 9, user)
    assert out["actions"]
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # Hanya keberadaan: tanpa join PonPort dan tanpa kolom
    # identitas/kredensial yang tidak pernah dibaca daftar kind.
    assert "pon_ports" not in sql
    assert "pppoe_password_enc" not in sql
    assert "serial_number" not in sql
    assert "service_vlan_ids" not in sql
    # Scope dan soft-delete tetap dinilai di statement yang sama.
    assert "owner_id" in sql
    assert "deleted_at IS NULL" in sql


async def test_list_actions_onu_tidak_ada_404():
    db = _FakeDb(found=False)
    user = SimpleNamespace(id=2, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await onu_action_service.list_actions(db, 9, user)
    assert len(db.statements) == 1


async def test_list_actions_id_bool_ditolak_tanpa_query():
    db = _FakeDb()
    user = SimpleNamespace(id=2, role="admin", admin_id=None)
    with pytest.raises(Exception):
        await onu_action_service.list_actions(db, True, user)
    assert db.statements == []
