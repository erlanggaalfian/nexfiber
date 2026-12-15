"""Putaran 187 (2026-12-08): audit A API + B lapisan data.

A187-1: pasangan tag_action/user_vlan VLAN diValue sebagai kesatuan.
user_vlan adalah target translate, tetapi sebelumnya pasangan tidak
pernah diValue bersama: translate tanpa target (atau target = nomor
sendiri) menyimpan master yang mengaku menerjemahkan padahal tidak,
dan user_vlan on tag/transparent adalah rujukan hantu yang
menghalangi hapus VLAN targetnya lewat _ensure_unused padahal tidak
ada translasi yang memakainya. Dikunci di tiga lapis dengan definisi
yang sama: validator skema VlanCreate, gerbang service keadaan
akhir (create + PATCH), dan check constraint DB
ck_vlans_tag_action_user_vlan (migrasi e2130a000036).

B187-1: check constraint himpunan tertutup for kolom String yang
selama ini only dijaga penulis aplikasi: onu_graph_rollup.kind dan
onu_graph_rollup_coarse.kind ('traffic'/'signal'; pembaca seri
menyaring kind persis, jadi kind asing adalah data tak terlihat),
serta onu_signal_history.source ('optical'/'status_change' atau
NULL). Produksi terverifikasi baca-saja 2026-12-08 is not memuat
baris melanggar. Sengaja tanpa constraint: pon_ports.admin_state/
oper_state (string device), speed_profiles.dba_type dan
onus.match_state (tanpa penulis), activity_logs.category (kolom
generated), jobs.error_code (himpunan bertumbuh).
"""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuGraphRollupCoarse, OnuSignalHistory
from app.models.user import User
from app.models.vlan import Vlan
from app.schemas.vlan import VlanCreate, VlanUpdate
from app.services import vlan_service


async def _noop_log(*_args, **_kwargs):
    return None


# --- A187-1: skema menolak pasangan tag_action/user_vlan mustahil -----

@pytest.mark.parametrize("overrides", [
    {"tag_action": "translate"},                              # tanpa target
    {"tag_action": "translate", "user_vlan": 100},            # target = sendiri
    {"tag_action": "tag", "user_vlan": 200},                  # rujukan hantu
    {"tag_action": "transparent", "user_vlan": 200},          # rujukan hantu
])
def test_a187_skema_pasangan_vlan_mustahil_422(overrides):
    values = {"vlan_id": 100, "name": "VLAN100", "tag_action": "tag",
              "user_vlan": None}
    values.update(overrides)
    with pytest.raises(ValidationError):
        VlanCreate(**values)


@pytest.mark.parametrize("overrides", [
    {"tag_action": "tag"},
    {"tag_action": "transparent"},
    {"tag_action": "translate", "user_vlan": 200},
])
def test_a187_skema_pasangan_vlan_sah_diterima(overrides):
    values = {"vlan_id": 100, "name": "VLAN100", "tag_action": "tag",
              "user_vlan": None}
    values.update(overrides)
    body = VlanCreate(**values)
    assert body.tag_action == overrides["tag_action"]


# --- A187-1: gerbang service (create + keadaan akhir PATCH) -----------

class _FakeResult:
    def first(self):
        return None

    def all(self):
        return []

    def scalars(self):
        return self


class _VlanDb:
    def __init__(self):
        self.added = []
        self.vlan = None
        self._scalar_calls = 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass

    async def get(self, _model, _pk):
        return self.vlan

    async def execute(self, _stmt, *_args, **_kwargs):
        return _FakeResult()

    async def scalar(self, _stmt, *_args, **_kwargs):
        # Panggilan pertama = kunci FOR UPDATE baris VLAN; probe
        # berikutnya menjawab kosong (pola putaran 136).
        self._scalar_calls += 1
        return self.vlan if self._scalar_calls == 1 else None


def _create_body(**overrides):
    values = {
        "olt_id": None, "vlan_id": 100, "name": "VLAN100",
        "type": "internet", "description": None, "gemport": None,
        "tag_action": "tag", "user_vlan": None,
    }
    values.update(overrides)
    return VlanCreate.model_construct(**values)


@pytest.mark.parametrize("overrides", [
    {"tag_action": "translate"},
    {"tag_action": "translate", "user_vlan": 100},
    {"tag_action": "tag", "user_vlan": 200},
    {"tag_action": "transparent", "user_vlan": 200},
])
async def test_a187_create_vlan_pasangan_mustahil_422(monkeypatch, overrides):
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    # Validator keberadaan target dinetralkan supaya penolakan
    # hanya bisa datang dari gerbang pasangan (di kode lama kasus
    # tag+user_vlan ikut tertolak validator target karena target
    # fiktif not found, menutupi ketiadaan gerbang pasangan).
    monkeypatch.setattr(vlan_service, "_validate_user_vlan_target",
                        _noop_log)
    user = SimpleNamespace(id=1, role="superadmin")
    db = _VlanDb()
    with pytest.raises(ValidationAppError):
        await vlan_service.create_vlan(db, _create_body(**overrides), user)
    assert db.added == []


async def test_a187_create_vlan_translate_sah_diterima(monkeypatch):
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    # Keberadaan target dinilai _validate_user_vlan_target (sudah
    # teruji putaran sebelumnya); di sini pasangan sah harus lolos
    # gerbang pasangan dan mencapai pembuatan baris.
    monkeypatch.setattr(vlan_service, "_validate_user_vlan_target",
                        _noop_log)
    user = SimpleNamespace(id=1, role="superadmin")
    db = _VlanDb()
    vlan, job_id = await vlan_service.create_vlan(
        db, _create_body(tag_action="translate", user_vlan=200), user)
    assert job_id is None
    assert vlan.tag_action == "translate"
    assert vlan.user_vlan == 200


def _update_setup(monkeypatch, **vlan_overrides):
    values = {"id": 5, "olt_id": 1, "vlan_id": 100, "name": "VLAN100",
              "type": "internet", "description": None, "gemport": None,
              "tag_action": "tag", "user_vlan": None}
    values.update(vlan_overrides)
    vlan = SimpleNamespace(**values)

    async def fake_get_scoped(_db, _vid, _user, **_kw):
        return vlan

    monkeypatch.setattr(vlan_service, "_get_scoped", fake_get_scoped)
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    db = _VlanDb()
    db.vlan = vlan
    user = SimpleNamespace(id=1, role="admin")
    return vlan, db, user


@pytest.mark.parametrize("patch", [
    {"tag_action": "translate"},                 # translate tanpa target
    {"user_vlan": 200},                          # target pada baris tag
    {"tag_action": "translate", "user_vlan": 100},  # target = sendiri
])
async def test_a187_update_vlan_pasangan_mustahil_422(monkeypatch, patch):
    vlan, db, user = _update_setup(monkeypatch)
    monkeypatch.setattr(vlan_service, "_validate_user_vlan_target",
                        _noop_log)
    body = VlanUpdate.model_construct(_fields_set=set(patch), **patch)
    with pytest.raises(ValidationAppError):
        await vlan_service.update_vlan(db, 5, body, user)
    assert vlan.tag_action == "tag"
    assert vlan.user_vlan is None


async def test_a187_update_vlan_pasangan_sah_diterima(monkeypatch):
    vlan, db, user = _update_setup(monkeypatch)
    monkeypatch.setattr(vlan_service, "_validate_user_vlan_target",
                        _noop_log)
    patch = {"tag_action": "translate", "user_vlan": 200}
    body = VlanUpdate.model_construct(_fields_set=set(patch), **patch)
    out = await vlan_service.update_vlan(db, 5, body, user)
    assert out.tag_action == "translate"
    assert out.user_vlan == 200


async def test_a187_update_vlan_tanpa_sentuh_pasangan_tidak_terperangkap(
        monkeypatch):
    # Baris lama yang tidak konsisten (mis. suntingan manual DB)
    # tidak terperangkap PATCH yang tidak menyentuh pasangan:
    # gerbang pasangan hanya menilai keadaan akhir bila salah satu
    # field pasangan ikut dikirim.
    vlan, db, user = _update_setup(monkeypatch, user_vlan=200)
    body = VlanUpdate.model_construct(_fields_set={"name"},
                                      name="VLAN100-BARU")
    out = await vlan_service.update_vlan(db, 5, body, user)
    assert out.name == "VLAN100-BARU"


# --- B187-1: constraint model = migrasi, satu head --------------------

def _migration_checks():
    import importlib.util
    import sys
    import types

    path = (Path(__file__).resolve().parent.parent / "alembic" /
            "versions" /
            "e2130a000036_check_constraints_kind_source_vlan_pair.py")
    stub = types.ModuleType("alembic")
    stub.op = SimpleNamespace()
    saved = sys.modules.get("alembic")
    sys.modules["alembic"] = stub
    try:
        spec = importlib.util.spec_from_file_location("mig036", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is not None:
            sys.modules["alembic"] = saved
        else:
            del sys.modules["alembic"]
    return {(table, name): " ".join(cond.split())
            for table, name, cond in module._CHECKS}


def test_b187_model_memuat_semua_constraint_migrasi():
    from app.core.db import Base
    import app.models  # noqa: F401

    expected = _migration_checks()
    assert len(expected) == 4
    found = {}
    for table in Base.metadata.tables.values():
        for constraint in table.constraints:
            key = (table.name, constraint.name)
            if key in expected:
                found[key] = " ".join(str(constraint.sqltext).split())
    assert found == expected


def test_b187_satu_head_alembic():
    import re

    versions = (Path(__file__).resolve().parent.parent /
                "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676


# --- B187-1 + A187-1: DB menolak nilai di luar himpunan/pasangan -------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _fixture(tag):
    async with SessionLocal() as db:
        user = User(username=f"t187_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"t187_{tag}", host="192.0.2.63", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  cli_port=27000 + int(tag, 16) % 8000,
                  pon_port_count=1, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                  serial_number=f"T187{tag}OK")
        db.add(onu)
        await db.flush()
        ids = SimpleNamespace(user=user.id, olt=olt.id, pon=pon.id,
                              onu=onu.id)
        await db.commit()
        return ids


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id == ids.onu))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id == ids.onu))
        await db.execute(delete(OnuGraphRollupCoarse).where(
            OnuGraphRollupCoarse.onu_id == ids.onu))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(Vlan).where(
            Vlan.name.like(f"t187_{ids.tag}%")))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id == ids.user))
        await db.commit()


async def _expect_rejected(make_row):
    async with SessionLocal() as db:
        db.add(make_row())
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


@pytest.mark.asyncio
async def test_b187_db_menolak_kind_source_dan_pasangan_vlan_asing():
    await _require_db()
    tag = _tag()
    ids = await _fixture(tag)
    ids.tag = tag
    now = datetime.now(UTC)
    # Nomor VLAN unik per run: indeks unik VLAN global membuat
    # nomor tetap bentrok dengan sisa run gagal sebelumnya.
    base = 3000 + int(tag, 16) % 900
    try:
        await _expect_rejected(lambda: OnuGraphRollup(
            onu_id=ids.onu, kind="bogus", hour_start=now))
        await _expect_rejected(lambda: OnuGraphRollupCoarse(
            onu_id=ids.onu, kind="bogus", bucket_start=now))
        await _expect_rejected(lambda: OnuSignalHistory(
            onu_id=ids.onu, sampled_at=now, status="online",
            source="manual"))
        await _expect_rejected(lambda: Vlan(
            vlan_id=base, name=f"t187_{tag}a", tag_action="translate"))
        await _expect_rejected(lambda: Vlan(
            vlan_id=base + 1, name=f"t187_{tag}b", tag_action="tag",
            user_vlan=base))
        await _expect_rejected(lambda: Vlan(
            vlan_id=base + 2, name=f"t187_{tag}c",
            tag_action="translate", user_vlan=base + 2))
        # Nilai sah tetap diterima, termasuk source NULL.
        # Bucket disejajarkan ke grid 30/240 menit epoch seperti
        # penulis rollup (CHECK keselarasan putaran 241).
        bucket30 = now.replace(minute=now.minute // 30 * 30, second=0,
                               microsecond=0)
        bucket240 = now.replace(hour=now.hour // 4 * 4, minute=0,
                                second=0, microsecond=0)
        async with SessionLocal() as db:
            db.add(OnuGraphRollup(onu_id=ids.onu, kind="signal",
                                  hour_start=bucket30))
            db.add(OnuGraphRollupCoarse(onu_id=ids.onu, kind="traffic",
                                        bucket_start=bucket240))
            db.add(OnuSignalHistory(onu_id=ids.onu, sampled_at=now,
                                    status="online", source="optical"))
            db.add(OnuSignalHistory(onu_id=ids.onu, sampled_at=now,
                                    status="online", source=None))
            db.add(Vlan(vlan_id=base + 3, name=f"t187_{tag}d",
                        tag_action="translate", user_vlan=base))
            db.add(Vlan(vlan_id=base + 4, name=f"t187_{tag}e",
                        tag_action="transparent"))
            await db.commit()
        async with SessionLocal() as db:
            kinds = set((await db.execute(select(OnuGraphRollup.kind).where(
                OnuGraphRollup.onu_id == ids.onu))).scalars())
            assert kinds == {"signal"}
    finally:
        await _cleanup(ids)
