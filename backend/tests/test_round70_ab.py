"""Putaran 70 (rotasi backend A API + B lapisan data).

Fokus audit permukaan A/B lanjutan putaran 67:

- Filter master eksplisit on daftar Configured dan ekspor CSV
  (vlan_id, zone_id, splitter_id, profil download speed/upload)
  wajib menunjuk baris master yang terlihat pemanggil. Putaran 67
  menutup filter OLT/PON; filter master masih menjawab daftar
  kosong for id hantu or milik tenant lain. Kini 404 dengan
  visibilitas yang sama seperti daftar master sumber dropdown
  filter (VLAN/profil global-atau-scope tanpa zombie OLT terhapus,
  zone/splitter owner-scoped, profil per arah filternya). Nilai
  "none" tetap not id dan is not memicu query validasi.
- Kata pencarian q/search dinormalisasi satu definisi
  (core.like.clean_search_term): spasi tepi dipangkas dan kata
  kosong berarti tanpa saringan teks. Sebelumnya q="  budi "
  menjadi pola '% budi %' yang is not cocok dengan nama berawalan
  "Budi", dan q berisi spasi saja menyaring baris ber-spasi.
- Validasi service daftar ONU diperketat di gerbang terakhir:
  sortir only mengenal satu tanda "-" ("--serial" ditolak),
  state/status di luar enum is rejected 422 (status tak sah
  sebelumnya meledak DataError 500 di kolom enum Postgres, state
  tak dikenal diabaikan diam-diam), id tunggal warisan wajib
  muat BIGINT, dan rentang histori signal/traffic di luar Literal
  dijawab 422 not KeyError 500.

Tes DB nyata skip bila Postgres mati (pola putaran sebelumnya).
"""

import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.like import clean_search_term
from app.models.activity_log import ActivityLog
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.services import (
    activity_log_service,
    master_data_service,
    olt_service,
    onu_service,
    onu_traffic_history_service,
)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _superadmin() -> User:
    return User(id=1, username="r70", full_name="R70",
                password_hash="x", role="superadmin")


def _admin() -> User:
    return User(id=7, username="r70a", full_name="R70A",
                password_hash="x", role="admin")


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _MasterDb:
    """DB palsu validasi master: execute menjawab (label, id) ditemukan.

    found memetakan nama tabel -> himpunan id yang "terlihat".
    Untuk speed_profiles, profiles memetakan arah -> himpunan id,
    supaya tes arah filter bisa membedakan download profile/upload.
    Validasi master kini satu statement UNION ALL berlabel
    (putaran 84 E): cabang yang labelnya ada di SQL menyumbang
    barisnya, persis hasil UNION cabang-cabang itu.
    """

    def __init__(self, found=None, profiles=None):
        self.found = found or {}
        self.profiles = profiles or {}
        self.scalars_stmts = []

    async def execute(self, stmt):
        self.scalars_stmts.append(stmt)
        sql = _sql(stmt)
        rows = []
        for label, ids in (
                ("VLAN", self.found.get("vlans", ())),
                ("Zone", self.found.get("zones", ())),
                ("Splitter", self.found.get("splitters", ())),
                ("Download speed profile",
                 self.profiles.get("download", ())),
                ("Upload speed profile",
                 self.profiles.get("upload", ()))):
            if f"'{label}'" in sql:
                rows += [(label, i) for i in ids]
        return iter(rows)


# --- A: normalisasi kata pencarian ------------------------------------------

def test_clean_search_term_memangkas_tepi_dan_kosong_jadi_none():
    assert clean_search_term(None) is None
    assert clean_search_term("") is None
    assert clean_search_term("   ") is None
    assert clean_search_term("  budi ") == "budi"
    assert clean_search_term("budi santoso") == "budi santoso"


async def test_search_onus_q_dinormalisasi(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    await onu_service.search_onus(
        None, _superadmin(), q="   ", sort="serial", page=1, size=10)
    assert captured["q"] is None
    await onu_service.search_onus(
        None, _superadmin(), q="  Budi ", sort="serial", page=1, size=10)
    assert captured["q"] == "Budi"


async def test_search_logs_q_dinormalisasi(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kw):
        captured.update(kw)
        return [], 0

    monkeypatch.setattr(activity_log_service.activity_log_repo,
                        "search", fake_search)
    await activity_log_service.search_logs(
        None, _superadmin(), q="  ", olt_id=None, user_id=None,
        category=None, since=None, until=None, page=1, size=10)
    assert captured["q"] is None
    await activity_log_service.search_logs(
        None, _superadmin(), q=" onu ", olt_id=None, user_id=None,
        category=None, since=None, until=None, page=1, size=10)
    assert captured["q"] == "onu"


async def test_daftar_master_q_dinormalisasi(monkeypatch):
    captured = {}

    async def fake_zones(db, owner_id, q, *, limit, offset, scope=None):
        captured["zones"] = q
        return [], 0

    async def fake_types(db, q, active_only, scope=None,
                         pon_type=None, *, limit, offset, preset_owner_id=None):
        captured["types"] = q
        return [], 0

    async def fake_splitters(db, owner_id, q, zone_id, scope=None,
                             *, limit, offset):
        captured["splitters"] = q
        return [], 0

    monkeypatch.setattr(master_data_service.repo,
                        "list_zones_with_total", fake_zones)
    monkeypatch.setattr(master_data_service.repo,
                        "list_onu_types_with_total", fake_types)
    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_splitters)
    (await master_data_service.list_zones_page(None, _superadmin(), "  "))[0]
    (await master_data_service.list_onu_types_page(None, " F609 ", False))[0]
    (await master_data_service.list_splitters_page(None, _superadmin(), " ", None))[0]
    assert captured == {"zones": None, "types": "F609", "splitters": None}


async def test_quick_search_olt_kosong_tanpa_query(monkeypatch):
    async def explode(*_a, **_k):
        raise AssertionError("repo is not boleh dipanggil for q kosong")

    monkeypatch.setattr(olt_service.olt_repo, "quick_search", explode)
    assert await olt_service.quick_search(None, _superadmin(), "   ") == []


async def test_list_rows_olt_search_dinormalisasi(monkeypatch):
    captured = {}

    async def fake_rows(db, scope, search):
        captured["search"] = search
        return []

    monkeypatch.setattr(olt_service.olt_repo, "list_rows", fake_rows)
    assert await olt_service.list_rows(None, _superadmin(), "  ") == []
    assert captured["search"] is None


# --- A/B: validasi sortir, state, status, id tunggal -------------------------

async def test_sortir_dua_tanda_minus_ditolak(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, _superadmin(), q=None, sort="--serial", page=1, size=10)
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, _superadmin(), q=None, sort="-", page=1, size=10)
    rows, total = await onu_service.search_onus(
        None, _superadmin(), q=None, sort="-serial", page=1, size=10)
    assert (rows, total) == ([], 0)


async def test_state_dan_status_di_luar_enum_ditolak(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, _superadmin(), q=None, sort="serial", page=1, size=10,
            state="bogus")
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            None, _superadmin(), q=None, sort="serial", page=1, size=10,
            status=["bogus"])
    rows, total = await onu_service.search_onus(
        None, _superadmin(), q=None, sort="serial", page=1, size=10,
        state="rx_warn", status=["online", "los"])
    assert (rows, total) == ([], 0)


async def test_id_tunggal_di_luar_bigint_ditolak():
    for kwargs in ({"vlan_id": 0}, {"zone_id": -3},
                   {"pon_port_id": 2**63}, {"splitter_id": 2**63}):
        with pytest.raises(ValidationAppError):
            await onu_service.search_onus(
                None, _superadmin(), q=None, sort="serial", page=1,
                size=10, **kwargs)


async def test_rentang_histori_di_luar_literal_422():
    with pytest.raises(ValidationAppError):
        await onu_service.signal_history(None, "ABC123", "1y", _superadmin())
    with pytest.raises(ValidationAppError):
        await onu_traffic_history_service.history(
            None, "ABC123", "1y", _superadmin())
    with pytest.raises(ValidationAppError):
        await onu_traffic_history_service.history_batch(
            None, ["ABC123"], "1y", _superadmin())


# --- A: filter master eksplisit ----------------------------------------------

def test_master_filter_ids_melewatkan_none_dan_mendedup():
    assert onu_service._master_filter_ids(["007", "none", "7"], 9) == [7, 9]
    assert onu_service._master_filter_ids([], None) == []
    assert onu_service._master_filter_ids(["NONE"], None) == []


async def test_filter_master_hantu_404(monkeypatch):
    async def explode(*_a, **_k):
        raise AssertionError("pencarian is not boleh jalan after 404")

    monkeypatch.setattr(onu_service.onu_repo, "search", explode)
    cases = (
        ({"vlan_ids": ["999"]}, "VLAN 999"),
        ({"zone_ids": ["999"]}, "Zone 999"),
        ({"splitter_ids": ["999"]}, "Splitter 999"),
        ({"download_speed_profile_ids": ["999"]},
         "Download speed profile 999"),
        ({"upload_speed_profile_ids": ["999"]},
         "Upload speed profile 999"),
    )
    for kwargs, message in cases:
        with pytest.raises(NotFoundError, match=message):
            await onu_service.search_onus(
                _MasterDb(), _superadmin(), q=None, sort="serial",
                page=1, size=10, **kwargs)


async def test_filter_master_terlihat_lolos_dan_none_tanpa_query(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    db = _MasterDb(found={"vlans": {5}, "zones": {6}, "splitters": {7}},
                   profiles={"download": {8}, "upload": {9}})
    rows, total = await onu_service.search_onus(
        db, _superadmin(), q=None, sort="serial", page=1, size=10,
        vlan_ids=["5", "none"], zone_ids=["6"], splitter_ids=["7"],
        download_speed_profile_ids=["8"], upload_speed_profile_ids=["9"])
    assert (rows, total) == ([], 0)
    # Satu statement UNION ALL lima cabang (putaran 84 E), bukan
    # lima query terpisah.
    assert len(db.scalars_stmts) == 1
    assert _sql(db.scalars_stmts[0]).count("UNION ALL") == 4
    # "none" saja bukan id: tidak ada query validasi sama sekali.
    db_none = _MasterDb()
    await onu_service.search_onus(
        db_none, _superadmin(), q=None, sort="serial", page=1, size=10,
        vlan_ids=["none"], splitter_ids=["none"])
    assert db_none.scalars_stmts == []


async def test_filter_profil_arah_salah_404(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    # Profil 8 ada tetapi arahnya download: filter upload ke id itu
    # bukan upload profile yang ada.
    db = _MasterDb(profiles={"download": {8}, "upload": set()})
    with pytest.raises(NotFoundError, match="Upload speed profile 8"):
        await onu_service.search_onus(
            db, _superadmin(), q=None, sort="serial", page=1, size=10,
            upload_speed_profile_ids=["8"])
    rows, _total = await onu_service.search_onus(
        db, _superadmin(), q=None, sort="serial", page=1, size=10,
        download_speed_profile_ids=["8"])
    assert rows == []


async def test_validasi_master_memakai_visibilitas_daftar_master(monkeypatch):
    async def fake_search(db, scope, **kw):
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", fake_search)
    db = _MasterDb(found={"vlans": {5}, "zones": {6}, "splitters": {7}})
    await onu_service.search_onus(
        db, _admin(), q=None, sort="serial", page=1, size=10,
        vlan_ids=["5"], zone_ids=["6"], splitter_ids=["7"])
    by_table = {}
    for stmt in db.scalars_stmts:
        sql = _sql(stmt)
        for table in ("vlans", "zones", "splitters"):
            if f"FROM {table}" in sql:
                by_table[table] = sql
    # VLAN: global-atau-scope dan zombie OLT terhapus tersaring.
    assert "vlans.olt_id IS NULL" in by_table["vlans"]
    assert "olts.deleted_at IS NULL" in by_table["vlans"]
    # Zone/splitter: owner-scoped untuk Admin.
    assert "zones.owner_id" in by_table["zones"]
    assert "zones.owner_id" in by_table["splitters"]


async def test_ekspor_csv_filter_master_hantu_404_sebelum_stream(monkeypatch):
    def explode(*_a, **_k):
        raise AssertionError("stream ekspor is not boleh dibuka after 404")

    monkeypatch.setattr(onu_service.onu_repo, "search_export", explode)
    with pytest.raises(NotFoundError, match="Zone 999"):
        await onu_service.open_csv_export(
            _MasterDb(), _superadmin(), q=None, pon_port_id=None,
            state=None, sort="serial", zone_ids=["999"])


# --- DB nyata: visibilitas owner dan global ----------------------------------

@pytest.mark.asyncio
async def test_filter_master_db_nyata_owner_dan_global():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        admin_a = User(username=f"r70a_{tag}", full_name=tag,
                       password_hash="x", role="admin")
        admin_b = User(username=f"r70b_{tag}", full_name=tag,
                       password_hash="x", role="admin")
        db.add_all([admin_a, admin_b])
        await db.flush()
        zone_a = Zone(owner_id=admin_a.id, name=f"r70a-{tag}")
        zone_b = Zone(owner_id=admin_b.id, name=f"r70b-{tag}")
        db.add_all([zone_a, zone_b])
        await db.flush()
        splitter_a = Splitter(name=f"ODP-R70-{tag}", type="odp",
                              zone_id=zone_a.id)
        vlan_global = Vlan(vlan_id=3900 + (int(tag, 16) % 90),
                           name=f"r70-{tag}", type="internet")
        db.add_all([splitter_a, vlan_global])
        await db.commit()
        ids = (admin_a.id, admin_b.id, zone_a.id, zone_b.id,
               splitter_a.id, vlan_global.id)
    admin_a_id, admin_b_id, zone_a_id, zone_b_id, splitter_a_id, \
        vlan_id = ids
    try:
        async with SessionLocal() as db:
            viewer_a = User(id=admin_a_id, username=f"r70a_{tag}",
                            full_name=tag, password_hash="x", role="admin")
            # Master sendiri + VLAN global: lolos (daftar kosong,
            # belum ada ONU yang cocok, tetapi bukan 404).
            rows, total = await onu_service.search_onus(
                db, viewer_a, q=None, sort="serial", page=1, size=10,
                zone_ids=[str(zone_a_id)], splitter_ids=[str(splitter_a_id)],
                vlan_ids=[str(vlan_id)])
            assert (rows, total) == ([], 0)
            # Zone tenant lain: 404, sama seperti tidak ada.
            with pytest.raises(NotFoundError, match="Zone"):
                await onu_service.search_onus(
                    db, viewer_a, q=None, sort="serial", page=1, size=10,
                    zone_ids=[str(zone_b_id)])
            await db.rollback()
            # Id hantu: 404.
            with pytest.raises(NotFoundError, match="VLAN"):
                await onu_service.search_onus(
                    db, viewer_a, q=None, sort="serial", page=1, size=10,
                    vlan_ids=["999999999"])
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_([admin_a_id, admin_b_id])))
            await db.execute(delete(Splitter).where(
                Splitter.id == splitter_a_id))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_id))
            await db.execute(delete(Zone).where(
                Zone.id.in_([zone_a_id, zone_b_id])))
            await db.execute(delete(User).where(
                User.id.in_([admin_a_id, admin_b_id])))
            await db.commit()
