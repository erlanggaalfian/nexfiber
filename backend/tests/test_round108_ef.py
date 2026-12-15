"""Tes putaran 108 area E (kinerja) dan F (tes).

Yang dijaga:
- E1 auth: baris User + keadaan revokasi token dibaca dalam SATU
  statement per request terautentikasi (bentuk lama dua round trip:
  db.get(User) lalu SELECT settings revokasi), urutan penilaian
  galat 401 is not berubah, dan Value baris settings revokasi yang
  not dict (suntingan manual/korupsi) is not lagi meledakkan
  jalur autentikasi menjadi 500.
- E2 Configured/ekspor: keberadaan semua filter eksplisit (OLT,
  PON, master) diValue dalam SATU statement UNION ALL berlabel
  (bentuk lama sampai tiga round trip berurutan), urutan galat
  OLT -> PON -> master dan pesannya sama persis, filter kosong
  tanpa query.
- E3 _replacement_primary_vlan_id: kandidat semua nomor dibaca
  satu query ramping + satu kunci FOR SHARE atas profile (bentuk
  lama sampai dua query per nomor), urutan pilihan (nomor pertama,
  OLT sendiri di atas global, management dilewati) is not berubah,
  termasuk tipe yang changed to management di antara bacaan
  dan kunci.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from app.core.deps import _user_from_token
from app.core.exceptions import NotFoundError
from app.models.user import User
from app.services import auth_service, onu_action_service, onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


def _superadmin():
    return SimpleNamespace(id=1, role="superadmin", admin_id=None)


# --- E1: parse revokasi tahan nilai rusak ------------------------------------


def test_revocation_from_values_nilai_rusak_tidak_meledak():
    # Nilai settings bukan dict (list/string/angka hasil suntingan
    # manual) diperlakukan sebagai tidak ada revokasi: bentuk lama
    # `(value or {}).get(...)` melempar AttributeError sehingga satu
    # baris rusak membuat semua request terautentikasi 500.
    for rusak in ([1, 2], "teks", 42, None):
        values = {auth_service.REVOKED_TOKENS_KEY: rusak,
                  auth_service.REVOKED_BEFORE_KEY: rusak}
        assert auth_service._revocation_from_values(values, 7, "jti") == \
            (False, None)


def test_revocation_from_values_semantik_tetap():
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    past = (datetime.now(UTC) - timedelta(hours=1)).timestamp()
    values = {auth_service.REVOKED_TOKENS_KEY: {"hidup": future,
                                                "mati": past,
                                                "aneh": "bukan-angka"},
              auth_service.REVOKED_BEFORE_KEY: {"7": 1234.5, "8": "x"}}
    assert auth_service._revocation_from_values(values, 7, "hidup") == \
        (True, 1234.5)
    assert auth_service._revocation_from_values(values, 7, "mati") == \
        (False, 1234.5)
    assert auth_service._revocation_from_values(values, 7, "aneh") == \
        (False, 1234.5)
    # jti None (token tanpa klaim jti): bagian jti selalu False,
    # epoch tetap dibaca; epoch bukan angka -> None.
    assert auth_service._revocation_from_values(values, 8, None) == \
        (False, None)


class _AuthCaptureDb:
    """Sesi fake jalur auth: mencatat execute/get, menjawab satu baris."""

    def __init__(self, row):
        self._row = row
        self.statements = []
        self.get_calls = 0

    async def get(self, model, pk):
        self.get_calls += 1
        return self._row[0] if self._row else None

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self._row

        class _Result:
            def one_or_none(self):
                return row

            def all(self):
                return []

        return _Result()


def _auth_user(**overrides):
    fields = dict(id=7, username="u", full_name="U",
                  password_hash="hash", role="user", admin_id=None,
                  is_active=True, deleted_at=None,
                  must_change_password=False)
    fields.update(overrides)
    return User(**fields)


def _token(**claims):
    from app.core.config import settings

    payload = {"sub": "7", "iat": int(datetime.now(UTC).timestamp())}
    payload.update(claims)
    return jwt.encode(payload, settings.jwt_secret_key,
                      algorithm=settings.jwt_algorithm)


async def test_user_and_revocation_state_satu_statement():
    user = _auth_user()
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    # Skalar hasil ekstraksi SQL value -> kunci (putaran 459),
    # bukan dict settings utuh.
    db = _AuthCaptureDb((user, future, 99.0))
    found, revoked, epoch = await auth_service.user_and_revocation_state(
        db, 7, "jti-1")
    assert found is user
    assert (revoked, epoch) == (True, 99.0)
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # Satu statement membawa entitas User dan kedua subquery settings.
    assert "FROM users" in sql
    assert sql.count("FROM settings") == 2
    assert "'auth_revoked_tokens'" in sql
    assert "'auth_revoked_before'" in sql


async def test_user_and_revocation_state_pengguna_hilang():
    db = _AuthCaptureDb(None)
    assert await auth_service.user_and_revocation_state(db, 7, "jti") == \
        (None, False, None)
    assert len(db.statements) == 1


async def test_user_from_token_satu_execute_tanpa_get():
    db = _AuthCaptureDb((_auth_user(), None, None))
    user = await _user_from_token(db, _token())
    assert user.id == 7
    # Bentuk lama: db.get(User) + satu SELECT settings = 2 round trip.
    assert len(db.statements) == 1
    assert db.get_calls == 0


async def test_user_from_token_revokasi_dan_epoch_tetap_401():
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    db = _AuthCaptureDb((_auth_user(), future, None))
    with pytest.raises(HTTPException) as exc:
        await _user_from_token(db, _token(jti="jti-1"))
    assert exc.value.status_code == 401
    # Epoch logout sesudah iat token: token lama ditolak.
    iat = int(datetime.now(UTC).timestamp())
    db = _AuthCaptureDb((_auth_user(), None, float(iat + 60)))
    with pytest.raises(HTTPException) as exc:
        await _user_from_token(db, _token(iat=iat))
    assert exc.value.status_code == 401


async def test_user_from_token_settings_rusak_tetap_masuk():
    # Skalar revokasi rusak (list/string hasil suntingan manual):
    # request sah tidak boleh menjadi 500 karenanya.
    db = _AuthCaptureDb((_auth_user(), ["rusak"], "rusak"))
    assert (await _user_from_token(db, _token())).id == 7


async def test_user_from_token_nonaktif_tetap_401():
    db = _AuthCaptureDb((_auth_user(is_active=False), None, None))
    with pytest.raises(HTTPException) as exc:
        await _user_from_token(db, _token())
    assert exc.value.status_code == 401


# --- E2: validasi keberadaan filter Configured satu statement -----------------


class _CaptureDb:
    """Sesi fake yang mencatat statement dan menjawab baris preset."""

    def __init__(self, rows=()):
        self.statements = []
        self._rows = list(rows)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return iter(self._rows)


_ALL_FOUND = [("OLT", 3), ("PON", 9), ("VLAN", 11), ("Zone", 5)]


async def test_validate_filter_existence_satu_union_all():
    db = _CaptureDb(rows=_ALL_FOUND)
    await onu_service._validate_filter_existence(
        db, _superadmin(), {"vlan_ids": ["11"], "zone_ids": ["5"]},
        olt_ids=[3], pon_port_id=9)
    # Bentuk lama: probe OLT + probe PON + UNION master = 3 statement.
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert sql.count("UNION ALL") == 3
    for label in ("OLT", "PON", "VLAN", "Zone"):
        assert f"'{label}'" in sql


async def test_validate_filter_existence_urutan_galat_sama():
    # OLT dan master sama-sama hilang: OLT dilaporkan lebih dulu,
    # persis rangkaian lama (_validate_olt_filters sebelum master).
    db = _CaptureDb(rows=[("Zone", 5)])
    with pytest.raises(NotFoundError, match="OLT 4 not found"):
        await onu_service._validate_filter_existence(
            db, _superadmin(), {"zone_ids": ["5", "6"]},
            olt_ids=[8, 4], pon_port_id=9)
    # OLT ada, PON hilang: pesan PON mendahului galat master.
    db = _CaptureDb(rows=[("OLT", 4)])
    with pytest.raises(NotFoundError, match="PON port not found"):
        await onu_service._validate_filter_existence(
            db, _superadmin(), {"zone_ids": ["6"]},
            olt_ids=[4], pon_port_id=9)
    # OLT+PON ada, master hilang: pesan master seperti sebelumnya.
    db = _CaptureDb(rows=[("OLT", 4), ("PON", 9)])
    with pytest.raises(NotFoundError, match="Zone 6 not found"):
        await onu_service._validate_filter_existence(
            db, _superadmin(), {"zone_ids": ["6"]},
            olt_ids=[4], pon_port_id=9)


async def test_validate_filter_existence_kosong_tanpa_query():
    db = _CaptureDb()
    await onu_service._validate_filter_existence(db, _superadmin(), {})
    await onu_service._validate_filter_existence(
        db, _superadmin(), {"zone_ids": ["none"]}, olt_ids=[])
    assert db.statements == []


async def test_validate_filter_existence_admin_tetap_scoped():
    db = _CaptureDb(rows=[("OLT", 3), ("PON", 9)])
    admin = SimpleNamespace(id=3, role="admin", admin_id=None)
    await onu_service._validate_filter_existence(
        db, admin, {}, olt_ids=[3], pon_port_id=9)
    sql = _sql(db.statements[0])
    # Cabang OLT dan PON tetap lewat scope pemilik+akses tambahan.
    assert "olts.owner_id = 3" in sql
    assert "olt_access" in sql
    assert "pon_ports.olt_id IN" in sql


async def test_search_onus_anggaran_validasi_satu_statement(monkeypatch):
    # Jalur penuh search_onus berfilter: validasi keberadaan (1) +
    # query daftar repo; tidak ada probe validasi tambahan.
    db = _CaptureDb(rows=_ALL_FOUND)
    search_calls = []

    async def _fake_search(db_, scope, **kwargs):
        search_calls.append(kwargs)
        return [], 0

    monkeypatch.setattr(onu_service.onu_repo, "search", _fake_search)
    rows, total = await onu_service.search_onus(
        db, _superadmin(), q=None, sort="serial", page=1, size=20,
        olt_ids=[3], pon_port_id=9, vlan_ids=["11"], zone_ids=["5"])
    assert (rows, total) == ([], 0)
    assert len(db.statements) == 1
    assert len(search_calls) == 1


# --- E3: _replacement_primary_vlan_id dua statement ---------------------------


class _VlanDb:
    """Sesi fake: execute menjawab kandidat dan baris terkunci.

    Sejak putaran 205 penilaian ulang after kunci membaca
    (type, is_active) lewat execute().first(), not scalar tipe
    saja; fake menjawab kunci dari peta tipe dengan aktif True.
    """

    def __init__(self, candidates, locked_types):
        self._candidates = list(candidates)
        self._locked_types = dict(locked_types)
        self.execute_calls = 0
        self.scalar_calls = 0
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        sql = _sql(stmt)
        if "FOR SHARE" in sql:
            self.scalar_calls += 1
            # Id kandidat terbaca dari bindparam statement kunci.
            params = stmt.compile().params
            candidate_id = next(iter(params.values()))
            locked_type = self._locked_types.get(candidate_id)
            row = None if locked_type is None else (locked_type, True)

            class _LockResult:
                def first(self):
                    return row

            return _LockResult()
        self.execute_calls += 1
        rows = self._candidates

        class _Result:
            def all(self):
                return list(rows)

        return _Result()


def _onu(olt_id=3):
    return SimpleNamespace(olt_id=olt_id)


async def test_replacement_primary_satu_query_satu_kunci():
    # Kandidat hanya di nomor terakhir: bentuk lama menembak
    # 2 query x 3 nomor kosong + 1 = 7 scalar; bentuk baru 1+1.
    db = _VlanDb(candidates=[(42, 400, 3, "internet", True)], locked_types={42: "internet"})
    chosen = await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200, 300, 400])
    assert chosen == 42
    assert db.execute_calls == 1
    assert db.scalar_calls == 1
    sql = _sql(db.statements[0])
    # Bacaan kandidat ramping tanpa entitas Vlan penuh; sejak
    # putaran 232 tipe + status aktif ikut dibaca dan presedensi
    # dinilai service (bukan saringan tipe di SQL).
    assert "vlans.id, vlans.vlan_id, vlans.olt_id" in sql
    assert "vlans.type" in sql and "vlans.is_active" in sql
    # Kunci FOR SHARE atas baris terpilih tetap diambil.
    assert "FOR SHARE" in _sql(db.statements[1])


async def test_replacement_primary_urutan_pilihan_sama():
    # Nomor pertama menang atas nomor berikutnya; untuk nomor yang
    # sama master OLT sendiri menang atas global.
    db = _VlanDb(candidates=[(5, 100, None, "internet", True), (6, 200, 3, "internet", True), (7, 100, 3, "internet", True)],
                 locked_types={5: "internet", 6: "internet",
                               7: "internet"})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200]) == 7
    # Nomor pertama hanya punya global: global itu yang dipilih,
    # bukan master OLT sendiri di nomor berikutnya.
    db = _VlanDb(candidates=[(5, 100, None, "internet", True), (6, 200, 3, "internet", True)],
                 locked_types={5: "internet", 6: "internet"})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200]) == 5


async def test_replacement_primary_tipe_berubah_sesudah_baca_dilewati():
    # Master OLT sendiri berubah menjadi management di antara
    # bacaan kandidat dan kunci: penilaian ulang sesudah kunci
    # melewatinya ke kandidat global, sama seperti saringan tipe
    # di dalam query berkunci bentuk lama.
    db = _VlanDb(candidates=[(7, 100, 3, "internet", True), (5, 100, None, "internet", True)],
                 locked_types={7: "management", 5: "internet"})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100]) == 5
    assert db.execute_calls == 1
    assert db.scalar_calls == 2


async def test_replacement_primary_tanpa_kandidat():
    db = _VlanDb(candidates=[], locked_types={})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), [100, 200]) is None
    assert db.execute_calls == 1
    assert db.scalar_calls == 0
    # Daftar nomor kosong: tanpa query sama sekali.
    db = _VlanDb(candidates=[], locked_types={})
    assert await onu_action_service._replacement_primary_vlan_id(
        db, _onu(), []) is None
    assert db.execute_calls == 0
