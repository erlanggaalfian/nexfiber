"""Putaran 587 E/F: kapasitas PON tanpa entitas Olt penuh.

pon_capacity hanya membaca olt.max_onu_per_port, tetapi jalur
enqueue (_reject_if_pon_full, cabang move _validate_job_payload)
dan worker (_validate_reauthorize_prereqs, _move_after_prereqs,
pick authorize_onu) memuat entitas Olt utuh: bytes kredensial
terenkripsi dan JSONB cards/settings/capabilities ikut terbaca
padahal tidak pernah dibaca. Perbaikan: satu helper
_olt_default_capacity membaca kolom max_onu_per_port saja
(bacaan kolom tidak menyentuh identity map, jadi tetap segar
di bawah kunci PON seperti populate_existing bentuk lama).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError, ConflictError
from app.services import onu_service

_SECRET_COLS = ("cli_password_enc", "cli_enable_password_enc",
                "snmp_community_enc", "snmp_community_rw_enc",
                "cli_username", "cards", "settings", "capabilities")


class _FakeDb:
    """Fake dua bentuk: entitas penuh (lama) dan baris kolom (baru)."""

    def __init__(self, *, default=2, claimed=2, olt_exists=True):
        self.default = default
        self.claimed = claimed
        self.olt_exists = olt_exists
        self.statements = []
        self.get_calls = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if not self.olt_exists:
            return None
        return SimpleNamespace(max_onu_per_port=self.default)

    async def scalar(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        text = str(stmt)
        if "count(" in text:
            return self.claimed
        if "FROM olts" in text:
            if not self.olt_exists:
                return None
            return SimpleNamespace(max_onu_per_port=self.default)
        # select(PonPort)
        return SimpleNamespace(id=9, olt_id=7, slot=1, port=1,
                               max_onus=None)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        if "pon_ports" in str(stmt):
            # Bacaan kolom PON _reject_if_pon_full (putaran 595).
            pon = SimpleNamespace(id=9, olt_id=7, slot=1, port=1,
                                  max_onus=None)
            return SimpleNamespace(first=lambda: pon)
        row = (self.default,) if self.olt_exists else None
        return SimpleNamespace(first=lambda: row)


def _assert_column_only(db):
    assert db.get_calls == []
    texts = [str(s) for s in db.statements]
    assert any("olts.max_onu_per_port" in t for t in texts)
    for text in texts:
        for col in _SECRET_COLS:
            assert col not in text, f"kolom {col} ikut terbaca: {text}"


@pytest.mark.asyncio
async def test_reject_if_pon_full_tanpa_entitas_olt_penuh():
    db = _FakeDb(default=2, claimed=2)
    onu = SimpleNamespace(id=5, pon_port_id=9)
    with pytest.raises(ConflictError):
        await onu_service._reject_if_pon_full(db, onu)
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_reject_if_pon_full_olt_hilang_diam():
    db = _FakeDb(olt_exists=False)
    onu = SimpleNamespace(id=5, pon_port_id=9)
    await onu_service._reject_if_pon_full(db, onu)  # tanpa galat
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_validate_reauthorize_tanpa_entitas_olt_penuh():
    db = _FakeDb(default=2)
    onu = SimpleNamespace(id=5, olt_id=7, onu_index=3)
    pon = SimpleNamespace(id=9, slot=1, port=1, max_onus=None)
    with pytest.raises(CommandRejectedError):
        await onu_service._validate_reauthorize_prereqs(
            db, onu, pon, driver=None, need_free_index=False)
    _assert_column_only(db)
