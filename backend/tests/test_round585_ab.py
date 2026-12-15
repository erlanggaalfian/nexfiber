"""Putaran 585 A/B: gerbang _require_olt_active tanpa entitas Olt penuh.

Gerbang ini hanya menilai deleted_at dan is_active, dan semua
pemanggilnya (push/create/delete VLAN, push/sync speed profile)
membuang nilai kembaliannya. Bentuk lama db.get(Olt) memuat
entitas utuh: bytes kredensial terenkripsi dan JSONB
cards/settings/capabilities/uplink ikut terbaca per gerbang,
padahal jalur bulk enqueue sudah memakai potret ramping
_olt_states (id, is_active, deleted_at) untuk penilaian yang sama.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import ConflictError, NotFoundError
from app.services import onu_service


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute baris (baru)."""

    def __init__(self, state):
        # state: (is_active, deleted_at) atau None untuk baris hilang.
        self.state = state
        self.get_calls = []
        self.statements = []

    async def get(self, entity, pk):
        self.get_calls.append((entity, pk))
        if self.state is None:
            return None
        return SimpleNamespace(
            id=pk, is_active=self.state[0], deleted_at=self.state[1])

    async def execute(self, stmt):
        self.statements.append(stmt)
        if self.state is None:
            return iter(())
        return iter(((5, self.state[0], self.state[1]),))


@pytest.mark.asyncio
async def test_require_olt_active_selects_only_gate_columns():
    db = _FakeDb((True, None))
    await onu_service._require_olt_active(db, 5)
    assert db.get_calls == [], "gerbang tidak boleh db.get entitas Olt penuh"
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    for column in ("olts.id", "olts.is_active", "olts.deleted_at"):
        assert column in sql
    for leaked in ("cli_password_enc", "cli_enable_password_enc",
                   "snmp_community_enc", "snmp_community_rw_enc",
                   "cli_username", "cards", "settings", "capabilities",
                   "uplink_ports", "uplink_snapshot"):
        assert leaked not in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [None, (True, datetime.now(UTC))])
async def test_require_olt_active_missing_or_deleted_is_404(state):
    db = _FakeDb(state)
    with pytest.raises(NotFoundError, match="OLT 5 not found"):
        await onu_service._require_olt_active(db, 5)


@pytest.mark.asyncio
async def test_require_olt_active_inactive_is_409():
    db = _FakeDb((False, None))
    with pytest.raises(ConflictError, match="OLT 5 is inactive"):
        await onu_service._require_olt_active(db, 5)
