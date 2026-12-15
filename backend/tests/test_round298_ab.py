"""Putaran 298 backend A/B — tes unit kunci balapan master.

B298-1: exists_active_share mengunci baris OLT FOR SHARE pada
sesi Postgres dan membaca polos pada sesi non-Postgres;
_check_olt_scope master network memakai jalur terkunci itu.
B298-3: update/delete ACL, VoIP, dan delete IP pool membaca
baris FOR UPDATE + populate_existing (satu helper
_get_master_for_update), bukan db.get polos.
Paku tiga bug 2026-12-02: status perhatian nilai enum
onu_status sah, rx_power_dbm angka, interval date_bin
timedelta.
"""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.models.network_masters import RemoteAcl
from app.models.onu import OnuStatus
from app.repositories import olt_repo
from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES
from app.schemas.network_masters import RemoteAclPatch
from app.schemas.onu import OnuRow
from app.services import graph_data_service, network_master_service


class _PgBind:
    dialect = SimpleNamespace(name="postgresql")


class _FakeDb:
    """Sesi palsu Postgres: mencatat statement scalar."""

    bind = _PgBind()

    def __init__(self, rows):
        self.rows = rows
        self.statements = []
        self.committed = False

    async def scalar(self, stmt):
        self.statements.append(stmt)
        text = str(stmt)
        for key, value in self.rows.items():
            if key in text:
                return value
        return None

    async def get(self, model, row_id):
        raise AssertionError("jalur tulis tidak boleh db.get polos")

    def add(self, obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


def _compiled(stmt):
    return str(stmt.compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
async def test_b298_1_exists_active_share_for_share():
    db = _FakeDb({"olts": 7})
    assert await olt_repo.exists_active_share(db, 7, None) is True
    assert "FOR SHARE" in _compiled(db.statements[-1])


@pytest.mark.asyncio
async def test_b298_1_check_olt_scope_terkunci_dan_404():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = _FakeDb({"olts": None})
    with pytest.raises(NotFoundError):
        await network_master_service._check_olt_scope(db, 7, user)
    assert "FOR SHARE" in _compiled(db.statements[-1])


@pytest.mark.asyncio
async def test_b298_3_get_master_for_update_mengunci():
    row = SimpleNamespace(id=3, olt_id=7)
    db = _FakeDb({"remote_acls": row})
    out = await network_master_service._get_master_for_update(
        db, RemoteAcl, 3)
    assert out is row
    compiled = _compiled(db.statements[-1])
    assert "FOR UPDATE" in compiled


@pytest.mark.asyncio
async def test_b298_3_update_acl_membaca_terkunci(monkeypatch):
    row = RemoteAcl(id=3, name="ACL", cidr="10.0.0.0/24",
                    purpose="wan", olt_id=7, note=None)
    db = _FakeDb({"remote_acls": row, "olts": 7})
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)

    async def _noop_log(db_arg, **kwargs):
        return None

    monkeypatch.setattr(network_master_service, "log_activity",
                        _noop_log)
    out = await network_master_service.update_acl(
        db, 3, RemoteAclPatch(note="baru"), user)
    assert out.note == "baru"
    assert db.committed
    compiled = [_compiled(s) for s in db.statements]
    assert any("FOR UPDATE" in c and "remote_acls" in c
               for c in compiled), compiled
    assert any("FOR SHARE" in c and "olts" in c for c in compiled), compiled


def test_paku_status_perhatian_enum_sah():
    valid = set(OnuStatus.enums)
    assert set(ATTENTION_DOWN_STATUSES) <= valid


def test_paku_rx_power_dbm_angka():
    base = {name: None for name in OnuRow.model_fields}
    base.update({
        "id": 1, "serial_number": "HWTC00000001", "olt_id": 1,
        "olt_name": "OLT", "slot": 1, "port": 1, "status": "online",
        "config_state": "configured",
        "rx_power_dbm": Decimal("-24.70"),
    })
    row = OnuRow.model_validate(base)
    dumped = row.model_dump(mode="json")
    assert dumped["rx_power_dbm"] == -24.7
    assert isinstance(dumped["rx_power_dbm"], float)


def test_paku_interval_date_bin_timedelta():
    assert isinstance(graph_data_service.ROLLUP_BUCKET, timedelta)
