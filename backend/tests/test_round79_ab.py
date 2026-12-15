"""Putaran 79 (rotasi backend A API + B lapisan data).

- A1 Gerbang limit service list_faults TR-069: limit di luar
  1..200 is rejected 422 sebelum klien ACS created (sebelumnya limit
  negatif memotong daftar dari ujung yang salah dan limit 0
  menjawab kosong diam-diam bagi pemanggil non-router).
- A2 Gerbang serials history_batch: daftar di luar 1..12 dan item
  bukan-teks/kosong/>50 characters is rejected 422 sebelum query
  (sebelumnya daftar tak terbatas menjadi klausa IN sebesar
  daftarnya dan item bukan-teks meledak AttributeError).
- A3/B1 Gerbang filter search_logs: kategori di luar Literal,
  success bukan-bool, since/until bukan-datetime, dan id filter
  0/negatif/bool/raksasa is rejected 422 sebelum query; repository
  _apply_filters is not lagi melewati id 0 diam-diam lewat
  truthiness. Semantik anti-oracle user_id sah-tapi-tak-dikenal
  (daftar kosong) is not berubah.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.user import User
from app.repositories import activity_log_repo
from app.services import activity_log_service, tr069_service
from app.services import onu_traffic_history_service as hsvc


class _ExplodingDb:
    """DB palsu yang meledak bila disentuh: gerbang must be menolak
    sebelum query/klien apa pun created."""

    def __init__(self):
        self.touched = []

    async def execute(self, *args, **kwargs):
        self.touched.append("execute")
        raise AssertionError("execute is not boleh terpanggil")

    async def scalar(self, *args, **kwargs):
        self.touched.append("scalar")
        raise AssertionError("scalar is not boleh terpanggil")

    async def get(self, *args, **kwargs):
        self.touched.append("get")
        raise AssertionError("get is not boleh terpanggil")


def _superadmin() -> User:
    return User(id=1, username="r79", full_name="R79",
                password_hash="x", role="superadmin")


# --- A1: gerbang limit list_faults -------------------------------------------


@pytest.mark.parametrize("limit", [0, -1, -200, 201, 10_000, True, 1.5, "x", None])
async def test_list_faults_limit_asing_ditolak_422_tanpa_db(limit):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        (await tr069_service.list_faults_page(db, _superadmin(), limit))[0]
    assert db.touched == []


class _CommitDb:
    async def commit(self):
        return None


async def test_list_faults_limit_sah_melewati_gerbang(monkeypatch):
    seen = {}

    class _FakeClient:
        async def faults(self, limit, device_ids=None):
            seen["limit"] = limit
            return [{"_id": "f1", "device": "dev-a", "code": "9007",
                     "message": "m", "detail": None,
                     "timestamp": "2026-12-06T00:00:00Z", "retries": 1}]

    async def _fake_client(db):
        return _FakeClient()

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    rows = (await tr069_service.list_faults_page(_CommitDb(), _superadmin(), 50))[0]
    # Putaran 121: ambil himpunan besar lalu urutkan+potong di
    # service; limit tampilan 50 tidak lagi diteruskan mentah ke
    # NBI (awalan urutan ACS menyembunyikan fault terbaru).
    # Putaran 190: himpunan lengkap diminta eksplisit (None);
    # plafon 5000 lama memotong diam-diam di atas plafon itu.
    assert seen["limit"] is None
    assert [r["device_id"] for r in rows] == ["dev-a"]


# --- A2: gerbang serials history_batch ---------------------------------------


@pytest.mark.parametrize("serials", [
    [],
    [f"SN{i:04d}" for i in range(13)],
    ["  "],
    [""],
    [123],
    [None],
    ["x" * 51],
    "HWTC12345678",
    None,
])
async def test_history_batch_serials_asing_ditolak_422_tanpa_db(serials):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await hsvc.history_batch(db, serials, "24h", _superadmin())
    assert db.touched == []


async def test_history_batch_serials_sah_melewati_gerbang(monkeypatch):
    async def _fake_resolve(db, canonicals, scope):
        return {canonicals[0]: 7}

    async def _fake_points(db, onu_ids, range_):
        return {7: []}

    monkeypatch.setattr(hsvc.onu_repo, "get_onu_ids_by_serials", _fake_resolve)
    monkeypatch.setattr(hsvc, "_points_by_onu", _fake_points)
    rows = await hsvc.history_batch(
        object(), ["hwtc12345678", "HWTC12345678", "ZTEG87654321"],
        "24h", _superadmin())
    # Duplikat kanonis hanya muncul sekali dengan ejaan pertama.
    assert [r.serial_number for r in rows] == ["hwtc12345678", "ZTEG87654321"]


# --- A3/B1: gerbang filter search_logs ---------------------------------------


def _logs_kwargs(**over):
    base = dict(q=None, olt_id=None, user_id=None, category=None,
                since=None, until=None, page=1, size=50)
    base.update(over)
    return base


@pytest.mark.parametrize("over", [
    {"category": "bogus"},
    {"category": ""},
    {"category": "DELETE"},
    {"success": "false"},
    {"success": 1},
    {"success": 0},
    {"since": "2026-01-01"},
    {"until": 12345},
    {"user_id": 0},
    {"user_id": -3},
    {"user_id": True},
    {"user_id": 1.5},
    {"user_id": 10 ** 30},
    {"olt_id": 0},
    {"olt_id": True},
    {"olt_id": 10 ** 30},
])
async def test_search_logs_filter_asing_ditolak_422_tanpa_db(over):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await activity_log_service.search_logs(db, _superadmin(), **_logs_kwargs(**over))
    assert db.touched == []


async def test_search_logs_filter_sah_melewati_gerbang(monkeypatch):
    seen = {}

    async def _fake_search(db, scope, **kwargs):
        seen.update(kwargs)
        return [], 0

    monkeypatch.setattr(activity_log_service.activity_log_repo, "search", _fake_search)

    class _UserAdaDb:
        # Gerbang keberadaan user_id (putaran 163, bentuk
        # UNION berlabel putaran 318 E): baris USER menjawab
        # id pengguna yang ada.
        async def execute(self, stmt):
            return [("USER", 5)]

    page = await activity_log_service.search_logs(
        _UserAdaDb(), _superadmin(),
        **_logs_kwargs(category="delete", success=False, user_id="5",
                       since=datetime(2026, 12, 1, tzinfo=UTC)))
    assert page.total == 0
    assert seen["category"] == "delete"
    assert seen["success"] is False
    # String digit bulat diterima strict_int dan diteruskan sebagai int.
    assert seen["user_id"] == 5
    assert seen["since"] == datetime(2026, 12, 1, tzinfo=UTC)


def test_apply_filters_user_id_nol_tidak_dilewati_diam_diam():
    """Repository berdiri sendiri: user_id=0 must be menjadi predikat
    kesetaraan (hasil kosong), not tanpa saringan."""
    stmt = activity_log_repo._apply_filters(
        select(ActivityLog.id), q=None, olt_id=0, user_id=0,
        actions=None, category=None, since=None, until=None)
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "activity_logs.user_id =" in sql
    assert "activity_logs.olt_id =" in sql
