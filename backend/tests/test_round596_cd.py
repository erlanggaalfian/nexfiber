"""Putaran 596 C/D: Splitter/Zone/OnuType baca-sedikit-kolom.

Sisa putaran 595: keluarga Splitter/Zone/OnuType masih memuat
entitas utuh padahal hanya sedikit kolom dibaca (lokasi/catatan/
koordinat splitter, external_id/koordinat zone, layout katalog
tipe ikut terbaca lalu dibuang). Semantik dipertahankan: scope,
pesan 404/409/422, nilai kembalian, kunci FOR UPDATE/FOR SHARE,
urutan flush/commit.

Yang SENGAJA tetap entitas penuh, dikunci tes penjaga di bawah:
bacaan terkunci FOR UPDATE/FOR SHARE populate_existing
(_zone_for_write jalur kunci, update/delete OnuType, kunci
splitter update, preset OnuType, transfer OLT zone, aksi
onu-type, authorize splitter/zone/tipe, edit-info splitter),
segarkan populate_existing transfer (_clone_shared_splitters,
semesta splitter terkunci), dan baris tampilan repo
master_data (daftar/detail zone/splitter/tipe membaca semua
kolom non-timestamp untuk *_out).
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone

_SPLITTER_ABSENT = ("splitters.location", "splitters.notes",
                    "splitters.latitude", "splitters.longitude",
                    "splitters.insertion_loss_db",
                    "splitters.created_at", "splitters.updated_at")
_ZONE_ABSENT = ("zones.external_id", "zones.latitude",
                "zones.longitude", "zones.created_at",
                "zones.updated_at")
_TYPE_ABSENT = ("onu_types.eth_ports", "onu_types.wifi_ssids",
                "onu_types.voip_ports", "onu_types.catv",
                "onu_types.capability",
                "onu_types.allow_custom_profiles",
                "onu_types.created_at", "onu_types.updated_at")


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


def _assert_cols(sql, present, absent):
    for col in present:
        assert col in sql, f"kolom {col} hilang: {sql}"
    for col in absent:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


class _Result:
    def __init__(self, row=None, rows=()):
        self._row = row
        self._rows = list(rows or ())

    def first(self):
        return self._row

    def all(self):
        return list(self._rows)

    def scalars(self):
        return iter(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """Fake antrean: execute/scalar hasil berurutan, get entitas lama."""

    def __init__(self, *, execute=(), scalar_values=(),
                 get_entities=None):
        self.execute_queue = list(execute)
        self.scalar_values = list(scalar_values)
        self.get_entities = get_entities or {}
        self.get_calls = []
        self.statements = []
        self.scalar_statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        ent = self.get_entities.get(model)
        return ent() if callable(ent) else ent

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        item = self.execute_queue.pop(0) if self.execute_queue else None
        if isinstance(item, tuple) and len(item) == 2 \
                and isinstance(item[1], list):
            return _Result(row=item[0], rows=item[1])
        rows = item if isinstance(item, list) else []
        return _Result(row=item, rows=rows)

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_statements.append(stmt)
        return self.scalar_values.pop(0) if self.scalar_values else None


def _row(**kw):
    return SimpleNamespace(**kw)


def _no_get(db, *models):
    assert [m for m, _ in db.get_calls if m in models] == []


# --- sync_service._detach_splitter_if_pon_mismatch ------------------------


@pytest.mark.asyncio
async def test_detach_splitter_pon_port_id_saja():
    from app.services import sync_service as svc

    db = _Db(scalar_values=[11],
             get_entities={Splitter: _row(pon_port_id=11)})
    onu = _row(splitter_id=5, splitter_port=3, pon_port_id=10)
    assert await svc._detach_splitter_if_pon_mismatch(db, onu) is True
    assert onu.splitter_id is None and onu.splitter_port is None
    _no_get(db, Splitter)
    _assert_cols(_sql(db.scalar_statements[0]),
                 ("splitters.pon_port_id",),
                 _SPLITTER_ABSENT + ("splitters.name",
                                     "splitters.capacity"))


@pytest.mark.asyncio
async def test_detach_splitter_hilang_atau_tanpa_pon_tetap():
    from app.services import sync_service as svc

    for pon in (None, 10):
        db = _Db(scalar_values=[pon])
        onu = _row(splitter_id=5, splitter_port=3, pon_port_id=10)
        assert await svc._detach_splitter_if_pon_mismatch(
            db, onu) is False
        assert onu.splitter_id == 5


# --- onu_service.splitter_pon_conflict ------------------------------------


@pytest.mark.asyncio
async def test_splitter_pon_conflict_name_pon_saja():
    from app.services import onu_service as svc

    db = _Db(
        execute=[_row(name="SPL-A", pon_port_id=10),
                 _row(slot=1, port=2), _row(slot=1, port=3)],
        get_entities={Splitter: _row(name="SPL-A", pon_port_id=10)})
    onu = _row(splitter_id=5)
    msg = await svc.splitter_pon_conflict(db, onu, 11)
    assert "Splitter SPL-A is bound to PON 1/2" in msg
    assert "target PON 1/3" in msg
    _no_get(db, Splitter)
    _assert_cols(_sql(db.statements[0]),
                 ("splitters.name", "splitters.pon_port_id"),
                 _SPLITTER_ABSENT + ("splitters.capacity",
                                     "splitters.zone_id"))


# --- master_data_service._zone_for_write lock=None ------------------------


@pytest.mark.asyncio
async def test_zone_for_write_tanpa_kunci_id_owner_saja():
    from app.services import master_data_service as svc

    zone = _row(id=3, owner_id=7)
    db = _Db(scalar_values=[zone], get_entities={Zone: zone})
    user = _row(id=7, role="admin", admin_id=None)
    out = await svc._zone_for_write(db, 3, user, lock=None)
    assert out is zone
    _no_get(db, Zone)
    _assert_cols(_sql(db.scalar_statements[0]),
                 ("zones.id", "zones.owner_id"),
                 _ZONE_ABSENT + ("zones.name",))


# --- get_or_create_*: _find load_only --------------------------------------


@pytest.mark.asyncio
async def test_get_or_create_zone_id_saja():
    from app.services import master_data_service as svc

    zone = _row(id=3)
    db = _Db(scalar_values=[zone])
    out = await svc.get_or_create_zone(db, 7, "Kecamatan Selogiri")
    assert out is zone
    _assert_cols(_sql(db.scalar_statements[0]), ("zones.id",),
                 _ZONE_ABSENT)


@pytest.mark.asyncio
async def test_get_or_create_onu_type_id_saja():
    from app.services import master_data_service as svc

    type_row = _row(id=4)
    db = _Db(scalar_values=[type_row])
    out = await svc.get_or_create_onu_type(db, "HG8145V5")
    assert out is type_row
    _assert_cols(_sql(db.scalar_statements[0]), ("onu_types.id",),
                 _TYPE_ABSENT + ("onu_types.is_active",
                                 "onu_types.pon_type"))


@pytest.mark.asyncio
async def test_get_or_create_splitter_berkode_kolom_identitas():
    from app.services import master_data_service as svc

    cand = _row(id=5, name="WNG-01B0301-Barat", code="WNG-01B0301",
                olt_id=3, zone_id=2, pon_port_id=10)
    db = _Db(execute=[(None, [cand])])
    out = await svc.get_or_create_splitter(
        db, "WNG-01B0301-Barat", zone_id=2, olt_id=3)
    assert out is cand
    _assert_cols(_sql(db.statements[0]),
                 ("splitters.id", "splitters.name", "splitters.code",
                  "splitters.olt_id", "splitters.zone_id",
                  "splitters.pon_port_id"),
                 _SPLITTER_ABSENT + ("splitters.capacity",
                                     "splitters.ratio",
                                     "splitters.type",
                                     "splitters.parent_id"))


@pytest.mark.asyncio
async def test_get_or_create_splitter_tanpa_kode_kolom_identitas():
    from app.services import master_data_service as svc

    existing = _row(id=6, name="ODP Barat", code=None, olt_id=3,
                    zone_id=2, pon_port_id=None)
    db = _Db(scalar_values=[existing])
    out = await svc.get_or_create_splitter(
        db, "ODP Barat", zone_id=2, olt_id=3)
    assert out is existing
    _assert_cols(_sql(db.scalar_statements[0]),
                 ("splitters.id", "splitters.name", "splitters.code",
                  "splitters.olt_id", "splitters.zone_id",
                  "splitters.pon_port_id"),
                 _SPLITTER_ABSENT + ("splitters.capacity",
                                     "splitters.ratio"))


# --- penjaga sumber --------------------------------------------------------


def _src(rel):
    return (Path(__file__).resolve().parents[1] / rel).read_text()


def test_sumber_nol_db_get_keluarga_ini():
    root = Path(__file__).resolve().parents[1] / "app"
    hits = []
    for path in sorted(root.rglob("*.py")):
        code = "\n".join(
            line for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#"))
        for match in re.finditer(
                r"await db\.get\((Splitter|Zone|OnuType)\b", code):
            hits.append((path.name, match.group(1)))
    # Seluruh db.get keluarga ini sudah bacaan kolom/load_only.
    assert hits == [], hits


def test_sumber_situs_kolom_tidak_kembali_entitas():
    onu = _src("app/services/onu_service.py")
    assert "select(Zone.owner_id)" in onu
    assert "select(OnuType.name)" in onu
    assert "Splitter.name, Splitter.pon_port_id" in onu
    action = _src("app/services/onu_action_service.py")
    assert "OnuType.name, OnuType.is_active" in action
    master = _src("app/services/master_data_service.py")
    assert "Splitter.id, Splitter.parent_id" in master
    olt = _src("app/services/olt_service.py")
    assert "select(Zone.id, Zone.name)" in olt


def test_sumber_terkunci_dan_tampilan_tetap_entitas_penuh():
    master = _src("app/services/master_data_service.py")
    # Kunci zone/tipe/splitter/preset tetap select entitas
    # FOR UPDATE/FOR SHARE populate_existing.
    assert master.count("select(Zone).where(Zone.id == zone_id)") == 1
    assert master.count("select(OnuType).where(OnuType.id ==") == 3
    assert "select(Splitter).where(\n            Splitter.id == splitter_id)" \
        in master
    onu = _src("app/services/onu_service.py")
    assert onu.count("select(Splitter).where(") == 2
    assert "select(Zone).where(Zone.id == body.zone_id)" in onu
    assert "select(OnuType).where(OnuType.id == body.onu_type_id)" in onu
    action = _src("app/services/onu_action_service.py")
    assert "select(OnuType).where(OnuType.id == type_id)" in action
    olt = _src("app/services/olt_service.py")
    assert "select(Zone).where(Zone.id == body.zone_id)" in olt
    # Segarkan populate_existing transfer tetap entitas penuh.
    assert olt.count(".execution_options(populate_existing=True)") >= 2
    repo = _src("app/repositories/master_data_repo.py")
    # Baris tampilan daftar/detail membaca semua kolom *_out.
    assert "select(Zone, func.coalesce" in repo
    assert "select(OnuType, func.count" in repo
    assert "select(Splitter, Zone.name" in repo
