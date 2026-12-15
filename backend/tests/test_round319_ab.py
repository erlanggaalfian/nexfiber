"""Putaran 319 area A (API) + B (lapisan data).

B319-4: status ONU asing (TolerantEnum meneruskan nilai di luar
enum kode ini, mis. rollback sesudah deploy menambah nilai
onu_status) lolos mentah ke hitungan dashboard, jadi jumlah
kategori status sah tidak menjumlah ke total armada. Status
asing kini dikanonisasi menjadi unknown pada hitungan dan
baris perhatian dashboard.

B319-2: pemilik preset per OLT pada ganti nama speed profile
dihitung satu query UNION per OLT bernama sama. Satu statement
batch (olt_preset_owner_ids_many) menggantikannya; himpunan
pemilik per OLT identik.

B319-3: _preset_refs menghidrasi seluruh preset berfield arah
terisi ke Python pada tiap ganti nama/hapus/nonaktif/pindah
profile. Kandidat kini dipersempit di SQL (superset
clean_profile_name) dan hanya kolom yang dibaca yang dimuat;
penilaian akhir tetap clean_profile_name di Python.

B319-1: halaman + total daftar speed profile dan master
network (pool IP, ACL, VoIP) dibaca dari dua snapshot berbeda.
Keduanya kini satu statement CTE halaman+total (pola TR-069
putaran 308 B2), termasuk ekor paginasi kosong.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.core.rbac import olt_preset_owner_ids, olt_preset_owner_ids_many
from app.models.activity_log import ActivityLog
from app.models.network_masters import RemoteAcl
from app.models.olt import Olt, OltAccess
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.speed_profile import SpeedProfileUpdate
from app.services import network_master_service, speed_profile_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


class _QueryCounter:
    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t319{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, seed):
    return Olt(name=f"t319{suffix}_{tag}", host="192.0.2.119",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=26000 + seed % 7000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), type_ids=()):
    async with SessionLocal() as db:
        if user_ids:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id.in_(list(user_ids))))
        if olt_ids:
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.olt_id.in_(list(olt_ids))))
            await db.execute(delete(RemoteAcl).where(
                RemoteAcl.olt_id.in_(list(olt_ids))))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_(list(olt_ids))))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
            await db.execute(delete(OltAccess).where(
                OltAccess.user_id.in_(list(user_ids))))
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        if type_ids:
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(list(type_ids))))
        await db.commit()


# --- B319-4: status asing dikanonisasi unknown -------------------------

def test_b319_4_canonical_status():
    assert onu_repo._canonical_onu_status("online") == "online"
    assert onu_repo._canonical_onu_status("los") == "los"
    assert onu_repo._canonical_onu_status("status_baru") == "unknown"
    assert onu_repo._canonical_onu_status("") == "unknown"


def test_b319_4_active_dashboard_counts_foreign_status():
    rows = [
        (1, "online", "good", 3),
        (1, "status_baru", "weak", 2),
        (1, "status_baru", "los", 1),
        (1, "los", "los", 4),
        (2, "online", "good", 5),  # OLT nonaktif: tidak ikut
    ]
    by_status, by_signal, by_kind = onu_repo.active_dashboard_counts(
        rows, {1})
    assert by_status == {"online": 3, "unknown": 3, "los": 4}
    # Jumlah kategori menjumlah ke total OLT aktif.
    assert sum(by_status.values()) == 10
    # Perhatian status asing sama dengan unknown: hanya bucket.
    assert by_kind == {"los": 4, "weak": 2}


@pytest.mark.asyncio
async def test_b319_4_count_status_signal_attention_foreign_status():
    class _FakeDb:
        async def execute(self, _stmt):
            return [("online", "good", 1), ("asing", "critical", 2),
                    ("asing", "los", 3)]

    by_status, _by_signal, by_kind = \
        await onu_repo.count_status_signal_attention(_FakeDb(), None)
    assert by_status == {"online": 1, "unknown": 5}
    assert by_kind == {"critical": 2}


# --- B319-2: pemilik preset batch --------------------------------------

@pytest.mark.asyncio
async def test_b319_2_owner_ids_many_matches_per_olt_and_one_statement():
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        adm_b = _user(tag, "b")
        adm_c = _user(tag, "c")
        db.add_all([root, adm_a, adm_b, adm_c])
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        olt2 = _olt(tag, "2", adm_b.id, seed + 1)
        olt3 = _olt(tag, "3", adm_c.id, seed + 2)
        db.add_all([olt1, olt2, olt3])
        await db.flush()
        db.add(OltAccess(olt_id=olt2.id, user_id=adm_a.id))
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id, b=adm_b.id,
                              c=adm_c.id, olt1=olt1.id, olt2=olt2.id,
                              olt3=olt3.id)
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                many = await olt_preset_owner_ids_many(
                    db, [ids.olt1, ids.olt2, ids.olt3])
            assert counter.count == 1
            for olt_id in (ids.olt1, ids.olt2, ids.olt3):
                assert many[olt_id] == await olt_preset_owner_ids(
                    db, olt_id)
            # DB tes bersama bisa memuat Superadmin tes lain;
            # yang dinilai keanggotaan himpunan ini.
            assert {ids.root, ids.a, ids.b} <= many[ids.olt2]
            assert ids.c not in many[ids.olt2]
            assert {ids.root, ids.a} <= many[ids.olt1]
            assert ids.b not in many[ids.olt1]
    finally:
        await _cleanup(user_ids=(ids.root, ids.a, ids.b, ids.c),
                       olt_ids=(ids.olt1, ids.olt2, ids.olt3))


@pytest.mark.asyncio
async def test_b319_2_rename_ambiguous_across_three_olts():
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olts = [_olt(tag, str(i), adm.id, seed + i) for i in (1, 2, 3)]
        otype = OnuType(name=f"T319-{tag}")
        db.add_all([*olts, otype])
        await db.flush()
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olts=[o.id for o in olts],
                              otype=otype.id)
    try:
        name = f"P319DL-{tag}"
        async with SessionLocal() as db:
            profiles = []
            for olt_id in ids.olts:
                profile = SpeedProfile(name=name, direction="download",
                                       speed_kbps=10000, olt_id=olt_id)
                db.add(profile)
                profiles.append(profile)
            db.add(OnuPreset(name=f"Preset319-{tag}", owner_id=ids.a,
                             onu_type_id=ids.otype,
                             download_profile=name))
            await db.commit()
            first_id = profiles[0].id
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            with pytest.raises(ConflictError):
                await speed_profile_service.update_profile(
                    db, first_id, SpeedProfileUpdate(name=f"{name}X"), adm)
    finally:
        await _cleanup(user_ids=(ids.a,), olt_ids=tuple(ids.olts),
                       type_ids=(ids.otype,))


# --- B319-3: kandidat preset dipersempit di SQL ------------------------

@pytest.mark.asyncio
async def test_b319_3_preset_refs_narrowed_and_complete():
    tag = _tag()
    base = f"P319{tag}"
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        otype = OnuType(name=f"T319-{tag}")
        db.add(otype)
        await db.flush()
        profile = SpeedProfile(name=base, direction="download",
                               speed_kbps=10000, olt_id=None)
        profile_mbps = SpeedProfile(name=f"{base}-Mbps",
                                    direction="download",
                                    speed_kbps=10000, olt_id=None)
        db.add_all([profile, profile_mbps])
        await db.flush()
        values = [
            f"SMARTOLT-{base}",      # token vendor
            f"{base}_SmartOLT",      # token ekor
            f" {base} ",             # pemisah tepi
            base.lower(),            # beda huruf
            base,                    # persis
            f"{base}--Mbps",         # pemisah dobel -> -Mbps
            f"{base}0",              # bukan perujuk
            f"SMARTOLT-{base}0",     # bukan perujuk
        ]
        for i, value in enumerate(values):
            db.add(OnuPreset(name=f"Preset319-{i}-{tag}",
                             owner_id=adm.id, onu_type_id=otype.id,
                             download_profile=value))
        await db.commit()
        ids = SimpleNamespace(a=adm.id, otype=otype.id,
                              profile=profile.id,
                              profile_mbps=profile_mbps.id)
    try:
        async with SessionLocal() as db:
            profile = await db.get(SpeedProfile, ids.profile)
            with _QueryCounter() as counter:
                refs = await speed_profile_service._preset_refs(
                    db, profile, profile.name)
            assert sorted(p.download_profile for p in refs) == sorted([
                f"SMARTOLT-{base}", f"{base}_SmartOLT", f" {base} ",
                base.lower(), base])
            preset_sql = [s for s in counter.statements
                          if "onu_presets" in s]
            assert preset_sql, "query preset tidak ditemukan"
            # Saringan nama kini di SQL (LIKE token + regex
            # pemisah), bukan muat-semua; nilai smartolt adalah
            # parameter bind, jadi yang dinilai bentuk SQL-nya.
            assert "like" in preset_sql[0].lower()
            assert "~" in preset_sql[0]
            # load_only: kolom preset lain tidak ikut menyeberang.
            assert "onu_presets.wan_mode" not in preset_sql[0]

            profile_mbps = await db.get(SpeedProfile, ids.profile_mbps)
            refs = await speed_profile_service._preset_refs(
                db, profile_mbps, profile_mbps.name)
            assert [p.download_profile for p in refs] == [
                f"{base}--Mbps"]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id.in_([ids.profile, ids.profile_mbps])))
            await db.commit()
        await _cleanup(user_ids=(ids.a,), type_ids=(ids.otype,))


# --- B319-1: halaman + total satu statement ----------------------------

@pytest.mark.asyncio
async def test_b319_1_speed_profiles_page_one_statement():
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "1", adm.id, seed)
        db.add(olt)
        await db.flush()
        for i in range(3):
            db.add(SpeedProfile(name=f"P319-{i}-{tag}",
                                direction="download", speed_kbps=10000,
                                olt_id=olt.id))
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            # q=tag membatasi ke profil tes ini (profil global
            # tes lain ikut terlihat admin).
            with _QueryCounter() as counter:
                rows, total = await speed_profile_service.list_profiles_page(
                    db, None, adm, q=tag, limit=2, offset=0)
            assert total == 3
            assert len(rows) == 2
            assert counter.count == 1
            # Ekor paginasi kosong tetap membawa total snapshot sama.
            rows, total = await speed_profile_service.list_profiles_page(
                db, None, adm, q=tag, limit=2, offset=10)
            assert rows == []
            assert total == 3
            # Saringan q tanpa hasil: total 0, bukan hilang.
            rows, total = await speed_profile_service.list_profiles_page(
                db, None, adm, q="tidak-ada-319", limit=2, offset=0)
            assert (rows, total) == ([], 0)
    finally:
        await _cleanup(user_ids=(ids.a,), olt_ids=(ids.olt,))


@pytest.mark.asyncio
async def test_b319_1_network_masters_page_one_statement():
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "1", adm.id, seed)
        db.add(olt)
        await db.flush()
        for i in range(3):
            db.add(RemoteAcl(name=f"Acl319-{i}-{tag}",
                             cidr=f"192.0.2.{i}/32", purpose="wan",
                             olt_id=olt.id))
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.a)
            with _QueryCounter() as counter:
                rows, total = await network_master_service.list_acls_page(
                    db, adm, None, limit=2, offset=0)
            assert total == 3
            assert len(rows) == 2
            assert counter.count == 1
            rows, total = await network_master_service.list_acls_page(
                db, adm, None, limit=2, offset=10)
            assert rows == []
            assert total == 3
    finally:
        await _cleanup(user_ids=(ids.a,), olt_ids=(ids.olt,))
