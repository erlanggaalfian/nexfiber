"""Tes putaran 81 area E (kinerja) dan F (tes).

Yang dijaga:
- speed_profile_service.list_profiles satu statement: is not ada lagi
  query id terizinkan terpisah (dan is not ada materialisasi entitas
  profil penuh only for id), kondisi global-or-scoped + zombie
  OLT terhapus + filter aktif diterapkan di statement yang sama,
  hitungan ONU tetap count(*) per arah, dan only kolom yang dibaca
  _row yang menyeberang (tanpa entitas Vlan penuh, tanpa kolom
  dba/tcont profil).
- graph_data_service._onu_id_in: daftar id termaterialisasi menjadi
  ANY(array) satu bind parameter di Postgres (seri mentah, armada,
  anti-join cakupan, rentang hapus), IN di sesi non-Postgres, dan
  subquery cakupan diteruskan apa adanya.
- Indeks jobs putaran 81: ix_jobs_olt_id_id baru dan INCLUDE pada
  ix_jobs_status_id/ix_jobs_onu_created ada di metadata model dan
  migrasi e2130a000020 berantai di atas e2130a000019.
- Paritas hasil list_profiles di Postgres nyata (dilewati bila DB
  is not terjangkau): global vs per-OLT, nonaktif, zombie OLT
  terhapus, hitungan per arah, dan scope Admin.
"""

import pathlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.services import graph_data_service, speed_profile_service


# --- speed profile: satu statement ------------------------------------------


class _CaptureDb:
    """Sesi fake yang mencatat statement dan menolak jalur lama."""

    def __init__(self):
        self.statements = []
        self.scalars_calls = 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        return iter(())

    async def scalars(self, _stmt):
        self.scalars_calls += 1
        return iter(())

    async def scalar(self, _stmt):
        return 1  # get_active OLT eksplisit: OLT ada


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


async def test_list_profiles_satu_statement_tanpa_query_id():
    db = _CaptureDb()
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    rows = (await speed_profile_service.list_profiles_page(db, None, user))[0]
    assert rows == []
    # Tepat satu statement daftar: bentuk lama menembak query id
    # terizinkan (scalars/entitas penuh) lalu query kedua IN (id).
    assert len(db.statements) == 1
    assert db.scalars_calls == 0
    sql = _sql(db.statements[0])
    # Hitungan per arah tetap count(*) (indeks parsial FK tidak
    # memuat id), bukan count(onus.id).
    assert "count(*)" in sql
    assert "count(onus.id)" not in sql
    # Filter aktif jalur bawaan + zombie OLT terhapus di statement
    # yang sama.
    assert "speed_profiles.is_active IS true" in sql
    assert "olts.deleted_at IS NULL" in sql
    # Hanya kolom tampilan: entitas Vlan penuh dan kolom dba/tcont
    # profil tidak ikut menyeberang.
    assert "vlans.vlan_id" in sql
    assert "vlans.description" not in sql
    assert "vlans.uplink_ports" not in sql
    assert "speed_profiles.dba_profile_id" not in sql
    assert "speed_profiles.tcont_id" not in sql


async def test_list_profiles_include_inactive_tanpa_filter_aktif():
    db = _CaptureDb()
    user = SimpleNamespace(id=1, role="admin", admin_id=None)
    (await speed_profile_service.list_profiles_page(
        db, None, user, include_inactive=True))[0]
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "speed_profiles.is_active IS true" not in sql
    # Scope Admin tetap diterapkan (baris global atau OLT dalam
    # scope), bukan daftar tanpa saringan.
    assert "speed_profiles.olt_id IS NULL" in sql


async def test_list_profiles_role_user_tidak_melihat_nonaktif():
    # include_inactive eksplisit peran user ditolak 422
    # (putaran 296), bukan diturunkan diam-diam; tanpa flag
    # daftar user tetap aktif saja.
    db = _CaptureDb()
    user = SimpleNamespace(id=2, role="user", admin_id=1)
    with pytest.raises(ValidationAppError, match="include_inactive"):
        (await speed_profile_service.list_profiles_page(
            db, None, user, include_inactive=True))[0]
    (await speed_profile_service.list_profiles_page(db, None, user))[0]
    sql = _sql(db.statements[0])
    assert "speed_profiles.is_active IS true" in sql


# --- graph: ANY untuk daftar id termaterialisasi -----------------------------


class _PgDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


class _FakeDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))


def test_onu_id_in_any_di_postgres():
    cond = graph_data_service._onu_id_in(
        _PgDb(), Onu.id, [3, 1, 2], "uji_onu_ids")
    sql = str(select(Onu.id).where(cond).compile(
        dialect=postgresql.dialect()))
    assert "ANY" in sql
    # Satu bind parameter array, bukan tiga parameter IN.
    assert sql.count("%(") == 1 or "uji_onu_ids" in sql
    assert "IN (" not in sql


def test_onu_id_in_tetap_in_di_sesi_non_postgres():
    cond = graph_data_service._onu_id_in(_FakeDb(), Onu.id, [1, 2])
    sql = str(select(Onu.id).where(cond).compile())
    assert "IN (" in sql
    assert "ANY" not in sql


def test_onu_id_in_subquery_diteruskan():
    sub = select(Onu.id).where(Onu.olt_id == 7)
    cond = graph_data_service._onu_id_in(_PgDb(), Onu.id, sub)
    sql = str(select(Onu.id).where(cond).compile(
        dialect=postgresql.dialect()))
    assert "IN (SELECT" in sql


def test_range_filter_memakai_any_dengan_db_postgres():
    from app.models.onu import OnuTrafficHistory

    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    conds = graph_data_service._range_filter(
        OnuTrafficHistory, start, end, [5, 6, 7], _PgDb())
    sql = str(select(OnuTrafficHistory.id).where(*conds).compile(
        dialect=postgresql.dialect()))
    assert "ANY" in sql


# --- indeks jobs --------------------------------------------------------------


def test_indeks_jobs_putaran81_di_metadata():
    indexes = {ix.name: ix for ix in Job.__table__.indexes}
    olt_id_ix = indexes["ix_jobs_olt_id_id"]
    assert [c.name for c in olt_id_ix.columns] == ["olt_id", "id"]
    assert set(olt_id_ix.dialect_options["postgresql"]["include"]) == {
        "job_type", "status", "onu_id"}
    status_ix = indexes["ix_jobs_status_id"]
    assert [c.name for c in status_ix.columns] == ["status", "id"]
    assert set(status_ix.dialect_options["postgresql"]["include"]) == {
        "olt_id", "onu_id"}
    onu_ix = indexes["ix_jobs_onu_created"]
    assert set(onu_ix.dialect_options["postgresql"]["include"]) == {
        "id", "job_type", "status", "olt_id"}


def test_migrasi_jobs_putaran81_berantai():
    versions = pathlib.Path("alembic/versions")
    text020 = (versions / "e2130a000020_jobs_list_indexes.py").read_text()
    assert 'revision: str = "e2130a000020"' in text020
    assert 'down_revision: Union[str, None] = "e2130a000019"' in text020
    for name in ("ix_jobs_olt_id_id", "ix_jobs_status_id",
                 "ix_jobs_onu_created"):
        assert name in text020
    # Rantai revisi tertulis: 020 berantai di atas 019 (head kini
    # 022 sejak putaran 91, jadi 020 dan 021 ikut menjadi
    # down_revision).
    # Sebagian migrasi lama menulis down_revision bentuk tuple
    # sehingga hitungan head regex tidak persis (catatan yang sama
    # di tes putaran 40); satu head sesungguhnya diverifikasi
    # `alembic heads` dan upgrade head conftest saat deploy/tes DB.
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        body = path.read_text()
        rev = re.search(r'^revision(?:: str)? = "([^"]+)"', body, re.M)
        down = re.search(
            r'^down_revision(?:: Union\[str, None\])? = "([^"]+)"',
            body, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert "e2130a000020" in downs
    assert "e2130a000019" in downs
    assert "e2130a000021" in downs
    assert "e2130a000023" in downs
    assert "e2130a000024" in downs
    assert "e2130a000026" in downs
    # Head kini 028 (putaran 124 membuang dua indeks onus mati berikutnya).
    assert "e2130a000028" in downs
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler


# --- paritas list_profiles di Postgres nyata ---------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _fresh_pool():
    await engine.dispose()
    yield
    await engine.dispose()


async def test_list_profiles_paritas_postgres():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin = olt = pon = zombie = None
    profiles, onus, vlans = [], [], []
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r81_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r81_{tag}", host="192.0.2.81", vendor="zte",
                      model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=43000 + int(tag, 16) % 9000, status="online")
            zombie = Olt(name=f"r81z_{tag}", host="192.0.2.82", vendor="zte",
                         model="C320", cli_username="x",
                         cli_password_enc=b"x", snmp_community_enc=b"x",
                         owner_id=admin.id, pon_port_count=16,
                         cli_port=44000 + int(tag, 16) % 9000,
                         status="online", deleted_at=datetime.now(UTC))
            db.add_all([olt, zombie])
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            vlan = Vlan(olt_id=olt.id, vlan_id=100, name=f"R81V{tag}")
            db.add(vlan)
            await db.flush()
            vlans.append(vlan)
            dl = SpeedProfile(name=f"R81DL{tag}", direction="download",
                              speed_kbps=10000, olt_id=olt.id,
                              vlan_db_id=vlan.id)
            ul = SpeedProfile(name=f"R81UL{tag}", direction="upload",
                              speed_kbps=5000, olt_id=None)
            off = SpeedProfile(name=f"R81OFF{tag}", direction="download",
                               speed_kbps=1000, olt_id=olt.id,
                               is_active=False)
            zomb = SpeedProfile(name=f"R81Z{tag}", direction="download",
                                speed_kbps=1000, olt_id=zombie.id)
            db.add_all([dl, ul, off, zomb])
            await db.flush()
            profiles = [dl, ul, off, zomb]
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"R81{tag}1", status="online",
                      download_speed_profile_id=dl.id,
                      upload_speed_profile_id=ul.id)
            dead = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                       serial_number=f"R81{tag}2", status="online",
                       download_speed_profile_id=dl.id,
                       deleted_at=datetime.now(UTC))
            db.add_all([onu, dead])
            await db.flush()
            onus = [onu, dead]
            await db.commit()
        async with SessionLocal() as db:
            active = (await speed_profile_service.list_profiles_page(
                db, None, admin))[0]
            mine = {r.name: r for r in active if tag in r.name}
            assert set(mine) == {f"R81DL{tag}", f"R81UL{tag}"}
            # Hitungan per arah: ONU ter-soft-delete tidak dihitung.
            assert mine[f"R81DL{tag}"].onu_count == 1
            assert mine[f"R81UL{tag}"].onu_count == 1
            assert mine[f"R81DL{tag}"].vlan_id == 100
            assert mine[f"R81DL{tag}"].vlan_name == f"R81V{tag}"
            assert mine[f"R81DL{tag}"].olt_name == olt.name
            all_rows = (await speed_profile_service.list_profiles_page(
                db, None, admin, include_inactive=True))[0]
            names = {r.name for r in all_rows if tag in r.name}
            # Nonaktif tampil untuk manager, zombie OLT terhapus tidak.
            assert names == {f"R81DL{tag}", f"R81UL{tag}", f"R81OFF{tag}"}
            scoped = (await speed_profile_service.list_profiles_page(
                db, olt.id, admin))[0]
            scoped_names = {r.name for r in scoped if tag in r.name}
            assert scoped_names == {f"R81DL{tag}", f"R81UL{tag}"}
    finally:
        async with SessionLocal() as db:
            if onus:
                await db.execute(delete(Onu).where(
                    Onu.id.in_([o.id for o in onus])))
            if profiles:
                await db.execute(delete(SpeedProfile).where(
                    SpeedProfile.id.in_([p.id for p in profiles])))
            if vlans:
                await db.execute(delete(Vlan).where(
                    Vlan.id.in_([v.id for v in vlans])))
            if pon is not None:
                await db.execute(delete(PonPort).where(PonPort.id == pon.id))
            for row in (olt, zombie):
                if row is not None:
                    await db.execute(delete(Olt).where(Olt.id == row.id))
            if admin is not None:
                await db.execute(delete(User).where(User.id == admin.id))
            await db.commit()
