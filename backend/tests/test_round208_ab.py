"""Tes putaran 208 area A (API) dan B (lapisan data).

Yang dijaga:
- A208-1 ganti nama tipe ONU: nama katalog adalah string tipe
  yang dikirim ke device saat authorize dan kunci pencocokan
  sinkron inventaris (get_or_create_onu_type mencari per nama
  dari tipe yang dilaporkan device). Mengganti nama baris
  yang masih used by an ONU/preset membuat sinkron berikutnya
  membuat baris katalog baru berlayout generik dan memindahkan
  seluruh ONU ke baris itu, dan preset lama mengotorisasi
  dengan nama yang is unknown device. Ganti nama seperti
  itu is rejected 409 (sejajar guard hapus/nonaktif); perubahan
  huruf besar/kecil saja tetap sah karena pencocokan sinkron
  case-insensitive. Baca tulisnya mengunci baris FOR UPDATE
  dan jalur authorize membaca katalog FOR SHARE sampai commit
  sisipan ONU, pola lock_vlan_share.
- B208-1 pencarian of splitter berkode sinkron: identitas manual
  adalah pasangan (code, label nama) menurut
  _check_splitter_code_unique, tetapi _find jalur berkode hanya
  mencocokkan awalan kode on nama. Splitter manual berkode
  yang namanya cannot hold awalan kode (nama "Barat", code
  WNG-01B0301) is not pernah ditemukan, sehingga token
  deskripsi membuat baris master kedua for ODP fisik yang
  sama. _find kini ikut mencocokkan kolom code bila nama tidak
  contains awalan kode; nama yang contains awalan kode lain tetap
  menang atas kolom code yang bertentangan.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ConflictError
from app.models.onu_type import OnuType
from app.schemas.master_data import OnuTypeUpdate
from app.schemas.onu import AuthorizeBody
from app.services import master_data_service, onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


def _type_row(name="HG8145V5"):
    row = OnuType(
        pon_type="gpon", name=name, eth_ports=4, wifi_ssids=4,
        voip_ports=1, catv=False, capability="bridging_routing",
        allow_custom_profiles=False, is_active=True)
    row.id = 7
    return row


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        rows = self._rows

        class _Scalars:
            def __iter__(self):
                return iter(rows)

            def all(self):
                return list(rows)

            def first(self):
                return rows[0] if rows else None

        return _Scalars()


class _TypeDb:
    """Sesi fake update_onu_type: kunci FOR UPDATE, probe nama
    terpakai, probe pemakaian UNION, dan baca-balik baris."""

    def __init__(self, type_row, hits=(), taken=False):
        self.type_row = type_row
        self.hits = set(hits)
        self.taken = taken
        self.statements = []

    async def scalar(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "FOR UPDATE" in sql and "onu_types" in sql:
            return self.type_row
        if "translate(btrim(onu_types.name)" in sql:  # ascii putaran 673
            return 99 if self.taken else None
        return 0

    async def get(self, _model, _id, **_kw):
        # Bentuk lama membaca baris lewat get: fake menjawab
        # baris yang sama supaya tes ini gagal lewat asersi
        # pada kode lama, bukan galat metode hilang.
        return self.type_row

    async def execute(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "UNION" in sql:
            return _Result([
                (label, 1 if label in self.hits else 0)
                for label in ("onu", "preset")])
        # Baris baca-balik (tipe, onu_count, preset_count):
        # preset_count ikut statement yang sama sejak putaran 556.
        return _Result([(self.type_row, 0, 0)])

    async def rollback(self):
        return None

    async def refresh(self, _obj, **_kw):
        return None

    async def commit(self):
        return None

    async def flush(self):
        return None

    def add(self, _obj):
        return None


_SUPERADMIN = SimpleNamespace(id=1, role="superadmin", admin_id=None)


# --- A208-1: ganti nama tipe ONU yang masih dirujuk ---------------------------


@pytest.mark.asyncio
async def test_rename_onu_type_in_use_by_onu_rejected():
    db = _TypeDb(_type_row(), hits={"onu"})
    with pytest.raises(ConflictError, match="used by an ONU"):
        await master_data_service.update_onu_type(
            db, 7, OnuTypeUpdate(name="F609"), _SUPERADMIN)
    # Baca tulisnya mengunci baris: cek pemakaian dan UPDATE
    # atomik terhadap authorize yang mengikat tipe ini.
    assert any("FOR UPDATE" in s and "onu_types" in s
               for s in db.statements)


@pytest.mark.asyncio
async def test_rename_onu_type_in_use_by_preset_rejected():
    db = _TypeDb(_type_row(), hits={"preset"})
    with pytest.raises(ConflictError, match="used by a preset"):
        await master_data_service.update_onu_type(
            db, 7, OnuTypeUpdate(name="F609"), _SUPERADMIN)


@pytest.mark.asyncio
async def test_rename_onu_type_unused_allowed():
    row = _type_row()
    db = _TypeDb(row, hits=set())
    out = await master_data_service.update_onu_type(
        db, 7, OnuTypeUpdate(name="F609"), _SUPERADMIN)
    assert out.name == "F609"
    assert row.name == "F609"


@pytest.mark.asyncio
async def test_rename_onu_type_case_only_allowed_in_use():
    # Pencocokan sinkron case-insensitive (lower(name)): ubah
    # huruf besar/kecil saja tidak mengubah identitas tipe.
    row = _type_row()
    db = _TypeDb(row, hits={"onu", "preset"})
    out = await master_data_service.update_onu_type(
        db, 7, OnuTypeUpdate(name="hg8145v5"), _SUPERADMIN)
    assert out.name == "hg8145v5"


@pytest.mark.asyncio
async def test_update_onu_type_other_fields_in_use_allowed():
    # Guard hanya untuk ganti nama: layout katalog tetap bisa
    # diperhalus operator selagi tipe used by an ONU.
    row = _type_row()
    db = _TypeDb(row, hits={"onu"})
    out = await master_data_service.update_onu_type(
        db, 7, OnuTypeUpdate(eth_ports=2), _SUPERADMIN)
    assert out.eth_ports == 2
    assert out.name == "HG8145V5"


class _AuthorizeDb:
    """Sesi fake _check_authorize: OLT aktif, pending ada, PON
    ada, katalog tipe aktif; semua probe lain kosong."""

    def __init__(self):
        self.olt = SimpleNamespace(
            id=3, deleted_at=None, is_active=True,
            max_onu_per_port=128, owner_id=1)
        self.pending = SimpleNamespace(
            id=11, olt_id=3, pon_port_id=9, onu_type=None,
            serial_number="HWTC12345678")
        self.pon = SimpleNamespace(
            id=9, olt_id=3, slot=1, port=1, max_onus=None)
        self.type_row = _type_row()
        self.statements = []

    async def scalar(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "onu_types" in sql:
            return self.type_row
        if "unconfigured_onus" in sql:
            return self.pending
        if "pon_ports" in sql:
            return self.pon
        if "olts" in sql:
            return self.olt
        return None

    async def get(self, model, _id, **_kw):
        # Bentuk lama membaca katalog/OLT lewat get.
        name = getattr(model, "__tablename__", "")
        if name == "onu_types":
            return self.type_row
        if name == "olts":
            return self.olt
        return None

    async def execute(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        # get_pending satu statement eksak-dulu (putaran 312 E)
        # membaca pending lewat execute, bukan scalar.
        if "unconfigured_onus" in sql:
            return _Result([self.pending])
        return _Result([])


@pytest.mark.asyncio
async def test_authorize_locks_catalog_type_for_share():
    db = _AuthorizeDb()
    body = AuthorizeBody(
        serial_number="HWTC12345678", customer_id="CUST-1",
        customer_name="Pelanggan Uji", olt_id=3, onu_type_id=7)
    pending = await onu_service._check_authorize(db, body, _SUPERADMIN)
    assert pending is db.pending
    # Katalog dibaca FOR SHARE sampai commit sisipan ONU:
    # ganti nama/hapus tipe tidak bisa mendarat di antaranya.
    assert any("FOR SHARE" in s and "onu_types" in s
               for s in db.statements)


# --- B208-1: pencarian splitter berkode ikut kolom code -----------------------


class _SplitterDb:
    """Sesi fake get_or_create_splitter: execute menjawab semua
    baris kandidat (penyempitan SQL is not ditiru; predikat
    Python _find yang dinilai), insert memberi id baru."""

    bind = None

    def __init__(self, rows):
        self.rows = list(rows)
        self.added = []
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        sql = _sql(stmt)
        self.statements.append(sql)
        # Penjaga ganti nama putaran 211 membaca kolom name saja:
        # proyeksi satu kolom dijawab nama baris, bukan entitas.
        if "ILIKE" not in sql:
            return _Result([r.name for r in self.rows])
        return _Result(self.rows)

    def begin_nested(self):
        outer = self

        class _Nested:
            async def __aenter__(self):
                return outer

            async def __aexit__(self, *_exc):
                return False

        return _Nested()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 99


def _splitter_row(id=7, name="Barat", code="WNG-01B0301"):
    return SimpleNamespace(
        id=id, name=name, code=code, olt_id=3, zone_id=5,
        pon_port_id=None, type="odp")


@pytest.mark.asyncio
async def test_coded_splitter_found_by_code_column():
    existing = _splitter_row()
    db = _SplitterDb([existing])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat", zone_id=5, olt_id=3)
    # Baris manual berkode yang sama ditemukan: tidak ada
    # baris master kedua untuk ODP fisik yang sama.
    assert found is existing
    assert db.added == []
    # Penyempitan SQL ikut kolom code, bukan awalan nama saja.
    assert any("upper(splitters.code)" in s for s in db.statements)


@pytest.mark.asyncio
async def test_coded_splitter_found_by_name_prefix_kept():
    existing = _splitter_row(name="WNG-01B0301-Barat", code=None)
    db = _SplitterDb([existing])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat", zone_id=5, olt_id=3)
    assert found is existing
    assert db.added == []
    # Kolom code kosong diisi dari token seperti sebelumnya.
    assert existing.code == "WNG-01B0301"


@pytest.mark.asyncio
async def test_coded_splitter_code_column_label_mismatch_not_matched():
    # Kode sama label berbeda penuh adalah master terpisah
    # (keputusan pemilik 2026-12-02): kolom code saja tidak
    # cukup, labelnya wajib cocok.
    existing = _splitter_row(name="Timur")
    db = _SplitterDb([existing])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat", zone_id=5, olt_id=3)
    assert found is not existing
    assert found.id == 99


@pytest.mark.asyncio
async def test_coded_splitter_name_code_wins_over_code_column():
    # Nama memuat awalan kode lain: identitas nama menang,
    # kolom code yang bertentangan tidak menyeberangkan cocok.
    existing = _splitter_row(name="WNG-01B9999-Barat")
    db = _SplitterDb([existing])
    found = await master_data_service.get_or_create_splitter(
        db, "WNG-01B0301-Barat", zone_id=5, olt_id=3)
    assert found is not existing
    assert found.id == 99
