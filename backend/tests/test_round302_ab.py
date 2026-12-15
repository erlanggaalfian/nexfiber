"""Putaran 302 A/B — pencarian server daftar master + opsi tipe legacy.

A302-1: GET /api/users tidak punya parameter q; q yang dikirim
klien diabaikan diam-diam FastAPI dan daftar kembali tanpa
saringan, sedangkan frontend mencari username/full_name di
klien atas daftar terplafon MASTER_LIST_MAX. User di luar
plafon tidak pernah ketemu dan X-Total-Count menilai himpunan
tanpa saringan. Kini q menyaring username ATAU full_name di
server (ILIKE ter-escape, clean_search_term), total memakai
saringan yang sama.

A302-2: GET /api/speed-profiles tidak punya q maupun direction;
tab arah dan pencarian nama frontend hanya menyaring baris
termuat. Kini q (nama) dan direction (download/upload)
menyaring di server lewat satu definisi _apply_profile_filters
untuk baris, halaman, dan total; direction asing 422 juga
untuk pemanggil non-router.

A302-3: GET /api/onu-presets tidak punya q; pencarian nama
preset frontend hanya atas baris termuat. Kini q menyaring
nama preset di server, total sama saringannya.

A302-4: GET /api/onu-types punya q tetapi filter PON Type
frontend hanya menyaring baris termuat. Kini pon_type
(gpon/epon/xgpon/xgspon) menyaring di server; nilai asing 422.

A302-5: q zone server hanya menilai nama, sedangkan pencarian
frontend menilai nama ATAU external_id. Mengadopsi q server
apa adanya akan menghilangkan pencarian external_id. Kini q
zone menilai keduanya.

A302-6: opsi filter ONU Type Configured adalah gabungan
katalog + nilai baris halaman aktif; tipe legacy perangkat
(mis. ALL-ONT) yang hanya ada di halaman lain tidak bisa
dipilih. Endpoint baru GET /api/onus/type-options
mengembalikan nilai onu_type tersimpan yang berbeda
(dedupe tanpa peka huruf) dari ONU aktif ter-scope pemanggil,
terplafon dengan X-Total-Count jujur.

B302-1: permukaan ILIKE baru (users.full_name,
speed_profiles.name, onu_presets.name, zones.external_id)
mendapat indeks GIN pg_trgm lewat migrasi satu head
e2130a000064, pola d1820b000002.
"""

import inspect
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ValidationAppError
from app.repositories import master_data_repo, user_repo
from app.routers import onu_presets, onu_types, onus, speed_profiles, users
from app.services import (
    master_data_service,
    onu_service,
    speed_profile_service,
    user_service,
)


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _CaptureDb:
    def __init__(self, rows=None, scalar=None):
        self.statements = []
        self._rows = rows if rows is not None else []
        self._scalar = scalar

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self._rows)

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self._scalar


def _superadmin():
    return SimpleNamespace(id=1, role="superadmin", admin_id=None)


def _admin():
    return SimpleNamespace(id=2, role="admin", admin_id=None)


# --- A302-1 users q ----------------------------------------------------------


def test_a302_1_router_users_punya_q():
    assert "q" in inspect.signature(users.list_users).parameters


@pytest.mark.asyncio
async def test_a302_1_users_q_menyaring_username_dan_full_name():
    db = _CaptureDb(rows=[], scalar=0)
    rows, total = await user_service.list_users_page(
        db, _superadmin(), None, q="budi", limit=10, offset=0)
    assert rows == [] and total == 0
    sqls = [_sql(s) for s in db.statements]
    # Putaran 321 E321-2: halaman + total satu statement CTE;
    # saringan q yang sama menilai id halaman dan total.
    assert len(sqls) == 1
    sql = sqls[0]
    assert sql.count("users.username ILIKE '%%budi%%'") >= 2
    assert sql.count("users.full_name ILIKE '%%budi%%'") >= 2
    assert "OR" in sql
    assert "count" in sql.lower()


@pytest.mark.asyncio
async def test_a302_1_users_q_wildcard_terescape_dan_kontrol_422():
    db = _CaptureDb(rows=[], scalar=0)
    await user_service.list_users_page(db, _superadmin(), None, q="a%b_c")
    sql = _sql(db.statements[0])
    assert r"a\\%%b\\_c" in sql
    with pytest.raises(ValidationAppError):
        await user_service.list_users_page(
            _CaptureDb(), _superadmin(), None, q="a\x00b")


@pytest.mark.asyncio
async def test_a302_1_users_q_tetap_tervisibilitas_admin():
    db = _CaptureDb(rows=[], scalar=0)
    await user_service.list_users_page(db, _admin(), None, q="budi")
    for sql in [_sql(s) for s in db.statements]:
        assert "users.admin_id = 2" in sql
        assert "users.deleted_at IS NULL" in sql


def test_a302_1_repo_users_q_opsional_kompatibel():
    assert "q" in inspect.signature(
        user_repo.list_visible_with_total).parameters


# --- A302-2 speed profiles q + direction -------------------------------------


def test_a302_2_router_speed_punya_q_dan_direction():
    params = inspect.signature(speed_profiles.list_profiles).parameters
    assert "q" in params and "direction" in params


@pytest.mark.asyncio
async def test_a302_2_speed_q_dan_direction_di_semua_statement():
    db = _CaptureDb(rows=[], scalar=0)
    rows, total = await speed_profile_service.list_profiles_page(
        db, None, _superadmin(), q="gold", direction="download",
        limit=10, offset=0)
    assert rows == [] and total == 0
    sqls = [_sql(s) for s in db.statements]
    # Statement id halaman, baris, dan total menilai saringan sama.
    joined = "\n".join(sqls)
    assert joined.count("speed_profiles.name ILIKE '%%gold%%'") >= 2
    assert joined.count("speed_profiles.direction = 'download'") >= 2


@pytest.mark.asyncio
async def test_a302_2_speed_direction_asing_422_tanpa_query():
    db = _CaptureDb()
    with pytest.raises(ValidationAppError):
        await speed_profile_service.list_profiles_page(
            db, None, _superadmin(), direction="sideways")
    assert db.statements == []
    with pytest.raises(ValidationAppError):
        await speed_profile_service.list_profiles_page(
            _CaptureDb(), None, _superadmin(), q="a\x07b")


# --- A302-3 presets q ---------------------------------------------------------


def test_a302_3_router_preset_punya_q():
    assert "q" in inspect.signature(onu_presets.list_presets).parameters


@pytest.mark.asyncio
async def test_a302_3_preset_q_menyaring_nama_dan_total():
    db = _CaptureDb(rows=[], scalar=0)
    rows, total = await master_data_service.list_presets_page(
        db, _superadmin(), q="rumah", limit=10, offset=0)
    assert rows == [] and total == 0
    sqls = [_sql(s) for s in db.statements]
    # Putaran 321 E321-1: satu statement CTE halaman+total.
    assert len(sqls) == 1
    assert sqls[0].count("onu_presets.name ILIKE '%%rumah%%'") >= 2
    assert "count" in sqls[0].lower()


# --- A302-4 onu types pon_type ------------------------------------------------


def test_a302_4_router_onu_types_punya_pon_type():
    assert "pon_type" in inspect.signature(
        onu_types.list_onu_types).parameters


@pytest.mark.asyncio
async def test_a302_4_pon_type_menyaring_dan_total():
    db = _CaptureDb(rows=[], scalar=0)
    rows, total = await master_data_service.list_onu_types_page(
        db, None, False, _superadmin(), pon_type="xgpon",
        limit=10, offset=0)
    assert rows == [] and total == 0
    for sql in [_sql(s) for s in db.statements]:
        assert "onu_types.pon_type = 'xgpon'" in sql


@pytest.mark.asyncio
async def test_a302_4_pon_type_asing_422_tanpa_query():
    db = _CaptureDb()
    with pytest.raises(ValidationAppError):
        await master_data_service.list_onu_types_page(
            db, None, False, _superadmin(), pon_type="docsis")
    assert db.statements == []


# --- A302-5 zone q external_id ------------------------------------------------


@pytest.mark.asyncio
async def test_a302_5_zone_q_menilai_nama_atau_external_id():
    db = _CaptureDb(rows=[], scalar=0)
    rows, total = await master_data_service.list_zones_page(
        db, _superadmin(), "selogiri", limit=10, offset=0)
    assert rows == [] and total == 0
    for sql in [_sql(s) for s in db.statements]:
        assert "zones.name ILIKE '%%selogiri%%'" in sql
        assert "zones.external_id ILIKE '%%selogiri%%'" in sql


@pytest.mark.asyncio
async def test_a302_5_zone_q_jalur_tanpa_paginasi_sama():
    db = _CaptureDb(rows=[])
    await master_data_repo.list_zones_with_total(db, None, "selogiri", limit=5000, offset=0)
    sql = _sql(db.statements[0])
    assert "zones.external_id ILIKE '%%selogiri%%'" in sql


# --- A302-6 type-options ------------------------------------------------------


def test_a302_6_router_type_options_ada():
    paths = {r.path for r in onus.router.routes}
    assert "/api/onus/type-options" in paths


@pytest.mark.asyncio
async def test_a302_6_type_options_distinct_terscope_aktif():
    # Putaran 308 B2: total kolom CTE statement yang sama.
    db = _CaptureDb(rows=[("ALL-ONT", 2), ("F609", 2)])
    rows, total = await onu_service.list_onu_type_options(
        db, _superadmin(), limit=1000, offset=0)
    assert rows == ["ALL-ONT", "F609"] and total == 2
    sql = _sql(db.statements[-1])
    # Putaran 442: pengelompokan ter-trim, ejaan ber-spasi tepi
    # menyatu dengan ejaan bersihnya.
    assert "translate(btrim(onus.onu_type)" in sql  # ascii putaran 673
    assert "onus.deleted_at IS NULL" in sql
    assert "onus.onu_type IS NOT NULL" in sql
    assert "GROUP BY" in sql.upper()
    assert "LIMIT 1000" in sql


@pytest.mark.asyncio
async def test_a302_6_type_options_scope_user_terbatas():
    db = _CaptureDb(rows=[], scalar=0)
    user = SimpleNamespace(id=9, role="user", admin_id=2)
    await onu_service.list_onu_type_options(db, user)
    sql = _sql(db.statements[-1])
    # Scope user = OLT pemilik admin induknya; tanpa baris akses
    # statement tetap membatasi olt_id, bukan fleet-wide.
    assert "onus.olt_id IN" in sql


@pytest.mark.asyncio
async def test_a302_6_type_options_limit_asing_422():
    with pytest.raises(ValidationAppError):
        await onu_service.list_onu_type_options(
            _CaptureDb(), _superadmin(), limit=0)
    with pytest.raises(ValidationAppError):
        await onu_service.list_onu_type_options(
            _CaptureDb(), _superadmin(), limit=1001)


# --- B302-1 indeks trigram ----------------------------------------------------


def test_b302_1_model_menyatakan_indeks_trgm_baru():
    from app.models.onu_preset import OnuPreset
    from app.models.speed_profile import SpeedProfile
    from app.models.user import User
    from app.models.zone import Zone

    def names(model):
        return {ix.name for ix in model.__table__.indexes}

    assert "ix_users_full_name_trgm" in names(User)
    assert "ix_speed_profiles_name_trgm" in names(SpeedProfile)
    assert "ix_onu_presets_name_trgm" in names(OnuPreset)
    assert "ix_zones_external_id_trgm" in names(Zone)


def test_b302_1_migrasi_satu_head():
    # Direktori alembic/ lokal menaungi paket alembic saat
    # pytest berjalan dari backend/, jadi graf revisi dibaca
    # dari berkas migrasi: head = revisi yang tidak dirujuk
    # down_revision revisi lain.
    import pathlib
    import re

    revisions = {}
    downs = set()
    for path in pathlib.Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision\s*(?::[^\n=]*)?=\s*"([^"]+)"', text, re.M)
        down = re.search(
            r'^down_revision\s*(?::[^\n=]*)?=\s*(?:"([^"]+)"|None|\(([^)]*)\))',
            text, re.M)
        if rev:
            single = down.group(1) if down else None
            revisions[rev.group(1)] = single
            if single:
                downs.add(single)
            if down and down.group(2):
                downs.update(re.findall(r'"([^"]+)"', down.group(2)))
    heads = sorted(set(revisions) - downs)
    # Head bergerak ke 065 pada putaran 304 B1.
    assert heads == ["e2130a000085"]  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000064"] == "e2130a000063"
