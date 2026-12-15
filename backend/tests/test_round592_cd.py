"""Putaran 592 C/D: sisa db.get(Olt) onu_action_service + authorize.

Tiga titik diaudit:

1. refresh_ip (onu_action_service): instance olt diteruskan ke
   _refresh_ip_from_device -> build_driver(olt), yang mendekripsi
   cli_password_enc/snmp_community_enc/cli_enable_password_enc dan
   membaca host/cli_username/cli_protocol/cli_port/snmp_port/
   snmp_version/model. Gerbang awal membaca deleted_at/is_active/
   vendor/id. Tidak ada mutasi olt. Entitas penuh SENGAJA dipertahankan:
   bacaan kolom sempit tetap harus memuat ulang kredensial untuk
   driver, dan load_only pada entitas yang sama meracuni identity map
   (kelas putaran 296). Tes penjaga mengunci keputusan ini.

2. run_action aksi langsung (onu_action_service): sama, olt diteruskan
   ke build_driver(olt) sesudah commit log niat, plus max_onu_per_port
   untuk kapasitas move/_identity_conflict dan host/cli_port/snmp_port
   untuk device_key + probe zombie. Tidak ada mutasi olt. Entitas
   penuh dipertahankan dengan alasan yang sama.

3. authorize_onu (onu_service): driver sudah disuntik worker, olt hanya
   dibaca max_onu_per_port (kapasitas awal, potret cadangan bacaan
   terkunci, potret cadangan pick) dan id. Bentuk lama db.get(Olt)
   memuat bytes kredensial terenkripsi dan JSONB cards/settings/
   capabilities/uplink di tiap job authorize/resync/replace tanpa
   pernah dibaca. Perbaikan: _olt_default_capacity yang sudah ada
   (putaran 587) membaca satu kolom; kolom NOT NULL 1..256 sehingga
   None persis berarti baris OLT hilang, paritas pemeriksaan
   olt is not None lama di ketiga cabang kapasitas.
"""

import contextlib
import inspect
from types import SimpleNamespace

import pytest

from app.core.exceptions import CommandRejectedError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.services import onu_action_service, onu_service

_SECRET_COLS = ("cli_password_enc", "cli_enable_password_enc",
                "snmp_community_enc", "snmp_community_rw_enc",
                "cli_username", "cards", "settings", "capabilities",
                "uplink_ports", "uplink_snapshot")


class _FakeDb:
    """Fake dua bentuk: get entitas (lama) dan execute kolom (baru)."""

    def __init__(self, *, olt_default=8, onu_index=10, pon_max_onus=None):
        self.olt_default = olt_default
        self.onu = SimpleNamespace(
            id=42, olt_id=7, pon_port_id=3, onu_index=onu_index,
            serial_number="ZTEGC0000592", deleted_at=None,
            config_state="initial")
        self.pon = SimpleNamespace(
            id=3, olt_id=7, slot=1, port=2, max_onus=pon_max_onus)
        self.get_calls = []
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    @property
    def no_autoflush(self):
        return contextlib.nullcontext()

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if model is Onu:
            return self.onu
        if model is PonPort:
            return self.pon
        if model is Olt:
            if self.olt_default is None:
                return None
            return SimpleNamespace(id=7,
                                   max_onu_per_port=self.olt_default)
        return None

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        sql = str(stmt.compile(
            compile_kwargs={"literal_binds": True})).lower()
        if "from pon_ports" in sql:
            row = (3, self.pon.max_onus)
        elif "olts.id" in sql and "olts.max_onu_per_port" in sql:
            row = (7, self.olt_default) \
                if self.olt_default is not None else None
        elif "olts.max_onu_per_port" in sql:
            row = (self.olt_default,) \
                if self.olt_default is not None else None
        else:
            row = None
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return None

    async def flush(self):
        pass

    async def begin_nested(self):
        db = self

        class _Nested:
            async def rollback(self):
                db.rollbacks += 1

        return _Nested()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _job():
    return SimpleNamespace(id=592, job_type="authorize_onu", onu_id=42,
                           olt_id=7, started_at=None)


@pytest.fixture(autouse=True)
def _patch_seams(monkeypatch):
    async def _no_serial(*_a, **_kw):
        return False

    async def _owned(*_a, **_kw):
        return True

    monkeypatch.setattr(onu_service.onu_repo, "exists_serial",
                        _no_serial)
    monkeypatch.setattr(onu_service.job_repo, "claim_owned", _owned)


def _assert_no_full_olt(db):
    assert [c for c in db.get_calls if c[0] is Olt] == [], \
        "authorize tidak boleh db.get entitas Olt penuh"
    capacity_sql = [
        str(s.compile(compile_kwargs={"literal_binds": True})).lower()
        for s in db.statements
        if "olts.max_onu_per_port" in str(
            s.compile(compile_kwargs={"literal_binds": True})).lower()
        and "olts.id," not in str(
            s.compile(compile_kwargs={"literal_binds": True})).lower()]
    assert capacity_sql, "bacaan kapasitas satu kolom tidak ditemukan"
    for sql in capacity_sql:
        assert "where olts.id = 7" in sql
        for col in _SECRET_COLS:
            assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


@pytest.mark.asyncio
async def test_authorize_kapasitas_satu_kolom_tanpa_entitas_olt():
    # Index eksplisit 10 > default OLT 8: ditolak sebelum CLI,
    # kapasitas dinilai dari bacaan satu kolom, bukan entitas penuh.
    db = _FakeDb(olt_default=8, onu_index=10)
    with pytest.raises(CommandRejectedError, match=r"exceeds the capacity"):
        await onu_service.authorize_onu(db, _job(), driver=object())
    _assert_no_full_olt(db)
    assert db.onu.config_state == "failed"
    assert db.commits == 1


@pytest.mark.asyncio
async def test_authorize_olt_hilang_kapasitas_dari_override_pon():
    # Baris OLT hilang (None dari helper): paritas bentuk lama,
    # kapasitas jatuh ke override PON saja, index 10 > 8 ditolak.
    db = _FakeDb(olt_default=None, onu_index=10, pon_max_onus=8)
    with pytest.raises(CommandRejectedError, match=r"\(8\)"):
        await onu_service.authorize_onu(db, _job(), driver=object())
    _assert_no_full_olt(db)


@pytest.mark.asyncio
async def test_authorize_olt_hilang_tanpa_override_tidak_menolak():
    # OLT hilang dan PON tanpa override: kapasitas 0 berarti gerbang
    # kapasitas tidak menolak (paritas lama), job lanjut ke tahap
    # berikutnya yang di fake ini berhenti di bacaan VLAN/profil.
    db = _FakeDb(olt_default=None, onu_index=10, pon_max_onus=None)
    db.onu.vlan_id = None
    with pytest.raises(Exception) as exc_info:
        await onu_service.authorize_onu(db, _job(), driver=object())
    assert "exceeds the capacity" not in str(exc_info.value)
    _assert_no_full_olt(db)


def test_authorize_memakai_helper_bukan_db_get_olt():
    source = inspect.getsource(onu_service.authorize_onu)
    assert "db.get(Olt" not in source
    assert "_olt_default_capacity(db, onu.olt_id)" in source


def test_refresh_ip_tetap_entitas_penuh_untuk_driver():
    # olt diteruskan ke _refresh_ip_from_device -> build_driver(olt)
    # yang mendekripsi kredensial CLI/SNMP dari instance itu;
    # mempersempit bacaan ini mengubah perilaku (lihat docstring).
    source = inspect.getsource(onu_action_service.refresh_ip)
    assert "olt = await db.get(Olt, onu.olt_id)" in source
    assert "_refresh_ip_from_device(db, onu, pon, olt, user)" in source
    device_source = inspect.getsource(
        onu_action_service._refresh_ip_from_device)
    assert "driver = build_driver(olt)" in device_source


def test_run_action_tetap_entitas_penuh_untuk_driver():
    # Aksi langsung menulis ke perangkat lewat build_driver(olt) yang
    # sama; kapasitas move dan probe zombie membaca kolom lain dari
    # instance yang sama. Entitas penuh dipertahankan.
    source = inspect.getsource(onu_action_service.run_action)
    assert "olt = await db.get(Olt, onu.olt_id)" in source
    assert "driver = build_driver(olt)" in source
