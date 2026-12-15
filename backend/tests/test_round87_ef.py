"""Tes putaran 87 area E (kinerja) dan F (tes).

Yang dijaga:
- speed_profile_service.list_profiles: hitungan ONU per profil
  memakai dua tabel turunan GROUP BY kolom FK arah (not dua
  subquery skalar berkorelasi per profil), tetap satu statement,
  profil tanpa ONU aktif tampil 0 lewat coalesce.
- user_repo daftar user: hitungan OLT per pemilik memakai tabel
  turunan GROUP BY owner_id (not subquery skalar count(olts.id)
  per user), user tanpa OLT aktif tampil 0.
- Hitungan kapasitas PON (olt_service._pon_capacity_facts dan
  gerbang pindah ONU di onu_action_service) memakai
  count(onus.pon_port_id) yang bisa index-only lewat
  uq_onu_ponport_index, not count(onus.id); pengecualian diri
  on cek bentrok pindah dihitung di Python dengan semantik
  yang sama seperti filter id lama.
- graph_data_service.pon_traffic_series menolak rentang asing
  dengan 422 seperti series(), not jatuh diam-diam ke 1d
  sambil mengklaim rentang yang diminta.
- Paritas hasil ketiganya di Postgres nyata (dilewati bila DB
  is not terjangkau): hitungan profil per arah termasuk ONU
  ter-soft-delete yang is not ikut, hitungan OLT per user
  termasuk OLT ter-soft-delete yang is not ikut, dan fakta
  kapasitas PON (jumlah + largest existing ONU ID).
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.repositories import user_repo
from app.services import graph_data_service, olt_service, onu_action_service, speed_profile_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _CaptureDb:
    """Sesi fake yang mencatat statement dan menjawab baris preset."""

    def __init__(self, rows=()):
        self.statements = []
        self._rows = list(rows)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return _Result(self._rows)

    async def scalar(self, _stmt, *_a, **_kw):
        return 1


# --- speed profile: turunan GROUP BY per arah --------------------------------


async def test_list_profiles_dua_turunan_group_by():
    db = _CaptureDb()
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    assert (await speed_profile_service.list_profiles_page(db, None, user))[0] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "GROUP BY onus.download_speed_profile_id" in sql
    assert "GROUP BY onus.upload_speed_profile_id" in sql
    assert "coalesce" in sql.lower()
    # count(*) tetap (indeks parsial FK tidak memuat id), bukan
    # count(onus.id), dan tidak ada lagi subquery skalar berkorelasi
    # per profil (korelasi = speed_profiles.id di dalam subquery
    # hitungan; turunan hanya di-join di luar).
    assert "count(*)" in sql
    assert "count(onus.id)" not in sql
    # Turunan di-join per profil (alias anon), bukan korelasi
    # subquery skalar lama.
    assert ".profile_id = speed_profiles.id" in sql
    assert sql.count("LEFT OUTER JOIN") >= 2
    # ONU ter-soft-delete tidak ikut hitungan kedua arah.
    assert sql.count("onus.deleted_at IS NULL") >= 2


# --- daftar user: turunan GROUP BY owner_id -----------------------------------


async def test_daftar_user_turunan_group_by_owner():
    db = _CaptureDb()
    viewer = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    assert (await user_repo.list_visible_with_total(
        db, viewer, None, limit=5000, offset=0))[0] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "GROUP BY olts.owner_id" in sql
    assert "coalesce" in sql.lower()
    assert "count(olts.id)" not in sql
    assert "olts.deleted_at IS NULL" in sql
    # User tanpa OLT aktif tetap muncul: LEFT JOIN turunan.
    assert "LEFT OUTER JOIN" in sql


async def test_get_user_turunan_yang_sama():
    db = _CaptureDb()
    viewer = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    assert await user_repo.get_visible(db, 7, viewer) is None
    sql = _sql(db.statements[0])
    assert "GROUP BY olts.owner_id" in sql
    assert "count(olts.id)" not in sql


# --- kapasitas PON: count kolom PON -------------------------------------------


class _FactsDb:
    def __init__(self, row):
        self.statements = []
        self._row = row

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self._row
        return SimpleNamespace(one=lambda: row)


async def test_pon_capacity_facts_count_kolom_pon():
    db = _FactsDb((3, 17))
    assert await olt_service._pon_capacity_facts(db, 42) == (3, 17)
    sql = _sql(db.statements[-1])
    assert "count(onus.pon_port_id)" in sql
    assert "max(onus.onu_index)" in sql
    assert "count(onus.id)" not in sql


class _MoveDb:
    """Fake for _identity_conflict jalur move: db.get PON tujuan
    dan satu execute hitungan kapasitas."""

    def __init__(self, used_all):
        self.statements = []
        self._used_all = used_all
        self.target = SimpleNamespace(id=7, max_onus=2, slot=1, port=1)

    async def get(self, _model, _id):
        return self.target

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        if "pon_ports" in str(stmt):
            target = self.target
            return SimpleNamespace(first=lambda: target)
        used = self._used_all
        return SimpleNamespace(scalar_one=lambda: used)


def _move_onu(pon_port_id):
    return SimpleNamespace(id=5, olt_id=1, pon_port_id=pon_port_id,
                           onu_index=None, deleted_at=None,
                           serial_number="R87MOVE1")


async def test_bentrok_pindah_diri_di_pon_tujuan_tidak_dihitung():
    # PON tujuan berisi 2 ONU termasuk ONU yang pindah itu sendiri
    # (kapasitas 2): pengecualian diri membuat used=1, tidak penuh.
    db = _MoveDb(used_all=2)
    olt = SimpleNamespace(max_onu_per_port=128)
    result = await onu_action_service._identity_conflict(
        db, "move", _move_onu(pon_port_id=7), {}, 7, olt)
    assert result is None
    sql = _sql(db.statements[-1])
    assert "count(onus.pon_port_id)" in sql
    assert "count(onus.id)" not in sql
    # Pengecualian diri tidak lagi predikat id di SQL.
    assert "onus.id !=" not in sql


async def test_bentrok_pindah_pon_penuh_ditolak():
    # ONU dari PON lain: used=2 mencapai kapasitas 2, ditolak.
    db = _MoveDb(used_all=2)
    olt = SimpleNamespace(max_onu_per_port=128)
    result = await onu_action_service._identity_conflict(
        db, "move", _move_onu(pon_port_id=9), {}, 7, olt)
    assert result is not None and "full (2/2 ONU)" in result


# --- seri PON: rentang asing ditolak ------------------------------------------


async def test_pon_traffic_series_rentang_asing_422():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError,
                       match="Unknown graph data range"):
        await graph_data_service.pon_traffic_series(
            SimpleNamespace(), user, 31, 1, 1, "3d")


async def test_pon_traffic_series_rentang_sah_melewati_gerbang():
    # Rentang sah lolos gerbang dan menyentuh DB (sentinel), bukan
    # ditolak sebagai rentang asing.
    class _SentinelDb:
        async def execute(self, *_a, **_kw):
            raise RuntimeError("sentinel-db")

        async def scalar(self, *_a, **_kw):
            raise RuntimeError("sentinel-db")

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(RuntimeError, match="sentinel-db"):
        await graph_data_service.pon_traffic_series(
            _SentinelDb(), user, 31, 1, 1, "1d")


# --- paritas Postgres nyata ----------------------------------------------------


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


async def test_paritas_hitungan_postgres():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    created: dict[str, list[int]] = {
        "onus": [], "speed_profiles": [], "pon_ports": [],
        "olts": [], "users": [],
    }
    try:
        async with SessionLocal() as db:
            root = User(username=f"r87root_{tag}", full_name=tag,
                        password_hash="x", role="superadmin")
            owner = User(username=f"r87own_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            lonely = User(username=f"r87lon_{tag}", full_name=tag,
                          password_hash="x", role="admin")
            db.add_all([root, owner, lonely])
            await db.flush()
            created["users"] += [root.id, owner.id, lonely.id]

            def _olt(name, port, **kw):
                return Olt(name=name, host="192.0.2.87", vendor="zte",
                           model="C320", cli_username="x",
                           cli_password_enc=b"x", snmp_community_enc=b"x",
                           owner_id=owner.id, pon_port_count=16,
                           cli_port=port, status="online", **kw)

            base_port = 46000 + int(tag, 16) % 9000
            olt = _olt(f"r87_{tag}", base_port)
            olt_dead = _olt(f"r87d_{tag}", base_port + 1,
                            deleted_at=datetime.now(UTC))
            db.add_all([olt, olt_dead])
            await db.flush()
            created["olts"] += [olt.id, olt_dead.id]
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            created["pon_ports"].append(pon.id)

            dl = SpeedProfile(name=f"R87DL{tag}", direction="download",
                              speed_kbps=10000)
            ul = SpeedProfile(name=f"R87UL{tag}", direction="upload",
                              speed_kbps=5000)
            empty = SpeedProfile(name=f"R87EM{tag}", direction="download",
                                 speed_kbps=1000)
            db.add_all([dl, ul, empty])
            await db.flush()
            created["speed_profiles"] += [dl.id, ul.id, empty.id]

            def _onu(serial, idx, **kw):
                return Onu(olt_id=olt.id, pon_port_id=pon.id,
                           serial_number=serial, onu_index=idx, **kw)

            onus = [
                _onu(f"R87A{tag}1", 1, download_speed_profile_id=dl.id,
                     upload_speed_profile_id=ul.id),
                _onu(f"R87A{tag}2", 2, download_speed_profile_id=dl.id),
                _onu(f"R87A{tag}3", 3, upload_speed_profile_id=ul.id),
                # Ter-soft-delete: tidak ikut hitungan profil maupun
                # kapasitas PON.
                _onu(f"R87D{tag}1", 9, download_speed_profile_id=dl.id,
                     upload_speed_profile_id=ul.id,
                     deleted_at=datetime.now(UTC)),
            ]
            db.add_all(onus)
            await db.commit()
            created["onus"] += [o.id for o in onus]

            # Hitungan profil per arah: dl=2, ul=2, kosong=0.
            profiles = {p.id: p.onu_count for p in
                        (await speed_profile_service.list_profiles_page(
                            db, None, root))[0]}
            assert profiles[dl.id] == 2
            assert profiles[ul.id] == 2
            assert profiles[empty.id] == 0

            # Hitungan OLT per user: owner=1 (OLT terhapus tidak
            # ikut), lonely=0, root=0.
            users = {u.id: n for u, _parent, n in
                     (await user_repo.list_visible_with_total(
                         db, root, None, limit=5000, offset=0))[0]}
            assert users[owner.id] == 1
            assert users[lonely.id] == 0
            assert users[root.id] == 0
            one = await user_repo.get_visible(db, owner.id, root)
            assert one is not None and one[2] == 1

            # Fakta kapasitas PON: 3 aktif, largest existing ONU ID 3 (baris
            # terhapus berindeks 9 tidak ikut).
            assert await olt_service._pon_capacity_facts(db, pon.id) == (3, 3)
    finally:
        async with SessionLocal() as db:
            for table, model in (("onus", Onu),
                                 ("speed_profiles", SpeedProfile),
                                 ("pon_ports", PonPort),
                                 ("olts", Olt), ("users", User)):
                if created[table]:
                    await db.execute(
                        delete(model).where(model.id.in_(created[table])))
            await db.commit()
