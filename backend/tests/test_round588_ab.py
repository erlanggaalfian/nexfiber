"""Putaran 588 A/B: hapus speed profile zombie tanpa entitas Olt penuh.

_get(allow_deleted_olt=True) jalur hapus cleanup hanya membaca
olt.deleted_at untuk memutuskan baris zombie OLT terhapus boleh
dijangkau pemilik scope-nya, tetapi bentuk lama memuat entitas
Olt utuh lewat db.get: bytes kredensial terenkripsi dan JSONB
cards/settings/capabilities ikut terbaca padahal tidak pernah
dibaca. Ini sisa pola putaran 583 (vlan_service._olt_column) dan
581-587 di jalur speed profile. Perbaikan: baca satu kolom
deleted_at saja; baris hilang (first() None) dibedakan dari
deleted_at NULL seperti penilaian keberadaan bentuk lama, dan
keduanya jatuh ke _check_refs yang sama.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError
from app.models.olt import Olt
from app.models.speed_profile import SpeedProfile
from app.services import speed_profile_service

_SECRET_COLS = ("cli_password_enc", "cli_enable_password_enc",
                "snmp_community_enc", "snmp_community_rw_enc",
                "cli_username", "cards", "settings", "capabilities",
                "uplink_ports", "uplink_snapshot")

_DELETED_AT = datetime(2026, 12, 1, tzinfo=UTC)


class _FakeDb:
    """Fake dua bentuk: entitas penuh (lama) dan baris kolom (baru)."""

    def __init__(self, *, deleted_at=_DELETED_AT, olt_exists=True,
                 in_scope=True):
        self.deleted_at = deleted_at
        self.olt_exists = olt_exists
        self.in_scope = in_scope
        self.profile = SimpleNamespace(id=11, olt_id=7)
        self.statements = []
        self.get_calls = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if model is SpeedProfile:
            return self.profile
        if model is Olt:
            if not self.olt_exists:
                return None
            return SimpleNamespace(deleted_at=self.deleted_at)
        return None

    async def scalar(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return 7 if self.in_scope else None

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = (self.deleted_at,) if self.olt_exists else None
        return SimpleNamespace(first=lambda: row)


def _assert_column_only(db):
    assert [m for m, _pk in db.get_calls if m is Olt] == []
    texts = [str(s) for s in db.statements]
    assert any("olts.deleted_at" in t for t in texts)
    for text in texts:
        for col in _SECRET_COLS:
            assert col not in text, f"kolom {col} ikut terbaca: {text}"


def _user(role):
    return SimpleNamespace(id=3, role=role, admin_id=None)


@pytest.mark.asyncio
async def test_get_zombie_superadmin_tanpa_entitas_olt_penuh():
    db = _FakeDb()
    profile = await speed_profile_service._get(
        db, 11, _user("superadmin"), allow_deleted_olt=True)
    assert profile is db.profile
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_get_zombie_admin_luar_scope_404():
    db = _FakeDb(in_scope=False)
    with pytest.raises(NotFoundError):
        await speed_profile_service._get(
            db, 11, _user("admin"), allow_deleted_olt=True)
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_get_olt_belum_terhapus_jatuh_ke_check_refs():
    db = _FakeDb(deleted_at=None)
    profile = await speed_profile_service._get(
        db, 11, _user("admin"), allow_deleted_olt=True)
    assert profile is db.profile
    _assert_column_only(db)


@pytest.mark.asyncio
async def test_get_olt_hilang_jatuh_ke_check_refs_404():
    db = _FakeDb(olt_exists=False, in_scope=False)
    with pytest.raises(NotFoundError):
        await speed_profile_service._get(
            db, 11, _user("admin"), allow_deleted_olt=True)
    _assert_column_only(db)
