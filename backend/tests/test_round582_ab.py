"""Putaran 582 A/B: card_reboot hanya butuh id dan cards OLT.

card_reboot menilai keberadaan slot dari PonPort atau daftar
kartu, lalu menjawab 501. Bentuk lama memakai get_olt: entitas
Olt penuh ikut dimuat, termasuk empat kolom kredensial
terenkripsi dan JSONB settings/capabilities, padahal yang
dibaca hanya id dan cards.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import NotFoundError, NotSupportedError
from app.services import olt_service


class _FakeDb:
    def __init__(self, pon_count=0):
        self.pon_count = pon_count
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        # Statement pertama gerbang OLT, berikutnya hitung PonPort.
        if len(self.statements) == 1:
            return SimpleNamespace(
                id=3, cards=[{"slot": 2, "status": "normal"}])
        return self.pon_count


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_card_reboot_gerbang_hanya_id_dan_cards():
    db = _FakeDb()
    user = SimpleNamespace(id=5, role="admin", admin_id=None)
    with pytest.raises(NotSupportedError):
        await olt_service.card_reboot(db, 3, 2, user)
    sql = _sql(db.statements[0])
    assert "cards" in sql
    for kolom in ("cli_password_enc", "cli_enable_password_enc",
                  "snmp_community_enc", "snmp_community_rw_enc",
                  "settings", "capabilities", "uplink_snapshot"):
        assert kolom not in sql
    # Scope dan soft-delete tetap dinilai di statement yang sama.
    assert "owner_id" in sql
    assert "deleted_at IS NULL" in sql


async def test_card_reboot_slot_tidak_ada_404():
    db = _FakeDb()
    user = SimpleNamespace(id=5, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await olt_service.card_reboot(db, 3, 999, user)


async def test_card_reboot_olt_tidak_ada_404_tanpa_pon_query():
    db = SimpleNamespace(scalar=AsyncMock(return_value=None))
    user = SimpleNamespace(id=5, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await olt_service.card_reboot(db, 3, 2, user)
    assert db.scalar.await_count == 1
