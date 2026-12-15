"""Putaran 39 paket 4 (audit putaran 36 E-05, E-06, E-07).

- E-05: ekspor CSV di-stream per partisi (StreamingResponse + cursor
  server), isi identik byte-per-byte dengan csv_bytes lama, total dan
  penanda terpotong tetap jujur, validasi filter satu sumber dengan
  daftar Configured.
- E-06: daftar log membawa raw terbatas (substr di SQL) + penanda
  has_raw/raw_truncated, dashboard dan daftar log per ONU ramping
  tanpa raw, detail per id mengembalikan raw utuh ber-scope, dan
  redaksi kredensial berjalan lagi di jalur baca (daftar, detail,
  hasil job).
- E-07: badge pending punya jalur count-only ber-scope; statement
  count is not men-join PonPort dan satu definisi dengan hitungan
  dashboard.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.job import Job
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo
from app.schemas.onu import OnuRow
from app.services import activity_log_service, job_service, onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


def _superadmin() -> User:
    return User(id=1, username="uji", full_name="Uji", password_hash="x",
                role="superadmin")


def _admin() -> User:
    return User(id=7, username="admin7", full_name="Admin", password_hash="x",
                role="admin")


# ---------------------------------------------------------------- E-05 CSV

def _onu_ns(**over):
    base = dict(
        id=1, serial_number="ZTEGC1234567", name="Rumah A",
        customer_name="Budi", customer_id="C-001", olt_id=8, onu_index=11,
        onu_type="F660", status="online", config_state="success",
        admin_state="enabled", rx_power_dbm=-26.5, olt_rx_power_dbm=-18.2,
        last_seen_at=None, last_down_at=None, last_down_reason=None,
        description="",
    )
    return SimpleNamespace(**{**base, **over})


def _repo_row(onu):
    return (onu, "OLT-A", 4, 1, "PAKET20_DN", "PAKET20_UP", 100,
            "Zone 1", "SPL-01", None, "admin", 20000, 10000, "online", None)


def _export_row(onu):
    # Bentuk baris ekspor repo putaran 114 (_export_rows_stmt):
    # kolom polos urutan CSV + description, tanpa entitas Onu.
    return (onu.serial_number, onu.name, onu.customer_id,
            onu.customer_name, "OLT-A", 4, 1, onu.onu_index,
            onu.onu_type, onu.status, onu.admin_state,
            onu.rx_power_dbm, onu.olt_rx_power_dbm,
            "PAKET20_DN", "PAKET20_UP", 100, "Zone 1", "SPL-01",
            onu.last_seen_at, onu.last_down_reason, onu.description)


def _expected_row(onu) -> OnuRow:
    return OnuRow(**onu_service._row(*_repo_row(onu), fields=OnuRow.model_fields))


def _fake_export_stream(partitions, record):
    def factory(db, scope, *, sort, limit, chunk_size, filters):
        record.update(sort=sort, limit=limit, chunk_size=chunk_size,
                      filters=filters, scope=scope)

        async def gen():
            for rows, total in partitions:
                record["fetches"] += 1
                yield rows, total

        return gen()

    return factory


async def test_csv_export_streams_partitions_and_matches_legacy_bytes(monkeypatch):
    onus = [
        _onu_ns(),
        _onu_ns(id=2, serial_number="ZTEGC7654321", rx_power_dbm=None,
                customer_name="=SUM(A1:A9)"),
        _onu_ns(id=3, serial_number="ZTEGC1111111", rx_power_dbm=-29.0,
                customer_name="Café Müller"),
    ]
    rows = [_export_row(o) for o in onus]
    record = {"fetches": 0}
    monkeypatch.setattr(onu_repo, "search_export", _fake_export_stream(
        [(rows[:2], 3), (rows[2:], 3)], record))

    export = await onu_service.open_csv_export(
        db=None, user=_superadmin(), q=None, pon_port_id=None, state=None,
        sort="serial")
    # Total diketahui dari partisi pertama. Putaran 124: semua
    # partisi diambil sebelum respons dibuka (koneksi/snapshot
    # tidak tertahan download klien), jadi fetches sudah 2 di sini.
    assert export.total == 3
    assert record["fetches"] == 2
    assert record["limit"] == onu_service.CSV_MAX
    assert record["chunk_size"] == onu_service.CSV_CHUNK_ROWS
    assert record["scope"] is None  # superadmin tanpa batasan scope

    chunks = []
    async for chunk in export.chunks:
        chunks.append(chunk)
    assert record["fetches"] == 2
    assert len(chunks) == 2
    assert chunks[0].startswith(b"\xef\xbb\xbf")  # BOM hanya di potong pertama
    assert not chunks[1].startswith(b"\xef\xbb\xbf")
    assert chunks[0].count(b"Serial Number") == 1
    assert b"Serial Number" not in chunks[1]

    body = b"".join(chunks)
    assert body == onu_service.csv_bytes([_expected_row(o) for o in onus])
    text = body.decode("utf-8-sig")
    assert "'=SUM(A1:A9)" in text  # injeksi formula tetap dinetralkan
    assert "Café Müller" in text
    assert "-26.5" in text  # Rx angka polos, bukan string Decimal
    lines = text.strip().split("\r\n")
    assert lines[2].split(",")[10] == ""  # Rx kosong tampil kosong, bukan None


async def test_csv_export_empty_result_is_header_only(monkeypatch):
    record = {"fetches": 0}
    monkeypatch.setattr(onu_repo, "search_export",
                        _fake_export_stream([([], 0)], record))
    export = await onu_service.open_csv_export(
        db=None, user=_superadmin(), q=None, pon_port_id=None, state=None,
        sort="serial")
    assert export.total == 0
    body = b"".join([c async for c in export.chunks])
    assert body == onu_service.csv_bytes([])


async def test_csv_export_rejects_bad_filter_before_query(monkeypatch):
    record = {"fetches": 0}
    monkeypatch.setattr(onu_repo, "search_export",
                        _fake_export_stream([], record))
    with pytest.raises(ValidationAppError):
        await onu_service.open_csv_export(
            db=None, user=_superadmin(), q=None, pon_port_id=None, state=None,
            sort="bogus")
    assert record["fetches"] == 0
    assert "limit" not in record  # stream tidak pernah dibuka


def test_csv_rows_does_not_model_dump():
    row = SimpleNamespace(
        serial_number="ZTEGC1234567", name="Rumah A", customer_id="C-001",
        customer_name="Budi", olt_name="OLT-A", slot=4, port=1, onu_index=11,
        onu_type="F660", status="online", admin_state="enabled",
        rx_power_dbm=-26.5, olt_rx_power_dbm=-18.2,
        download_profile_name="PAKET20_DN", upload_profile_name="PAKET20_UP",
        vlan_number=100, zone_name="Zone 1", splitter_name="SPL-01",
        last_seen_at=None, last_down_reason=None)
    rows = list(onu_service.csv_rows([row]))
    assert rows[1][0] == "ZTEGC1234567"
    assert rows[1][rows[0].index("Signal")] == "fair"
    # Tanpa header untuk potong lanjutan.
    assert list(onu_service.csv_rows([row], include_header=False)) == rows[1:]


class _FakeStreamResult:
    def __init__(self, partitions):
        self._partitions = partitions
        self.closed = False

    async def partitions(self, _n):
        for partition in self._partitions:
            yield partition

    async def close(self):
        self.closed = True


class _FakeStreamDb:
    def __init__(self, partitions):
        self.result = _FakeStreamResult(partitions)
        self.stmt = None

    async def stream(self, stmt):
        self.stmt = stmt
        return self.result


async def test_search_export_yields_partitions_with_window_total():
    db = _FakeStreamDb([[("a", 42), ("b", 42)], [("c", 42)]])
    got = [item async for item in onu_repo.search_export(
        db, None, sort="serial", limit=onu_service.CSV_MAX,
        chunk_size=1000, filters={})]
    assert got == [([("a",), ("b",)], 42), ([("c",)], 42)]
    assert db.result.closed is True
    assert db.stmt._execution_options.get("yield_per") == 1000


async def test_search_export_empty_yields_zero_total():
    db = _FakeStreamDb([])
    got = [item async for item in onu_repo.search_export(
        db, None, sort="serial", limit=10, chunk_size=5, filters={})]
    assert got == [([], 0)]


def test_export_stmt_is_one_window_count_statement_with_limit():
    # Putaran 222 E: window count diganti CTE halaman+total
    # satu statement; kontraknya sama (satu statement, limit).
    sql = _sql(onu_repo._export_stmt(None, {}, "serial", 50000, 1000))
    assert "count(*) over" not in sql
    assert "page as" in sql and "total as" in sql
    assert "limit" in sql


async def test_export_router_streams_and_marks_truncation(monkeypatch):
    from app.routers import onus as onus_router
    from app.services.onu_service import CsvExport

    async def fake_open(_db, _user, **_kwargs):
        async def _chunks():
            yield b"a,b\r\n"

        return CsvExport(total=onu_service.CSV_MAX + 5, chunks=_chunks())

    monkeypatch.setattr(onus_router.onu_service, "open_csv_export", fake_open)
    response = await onus_router.export_csv(db=None, user=_superadmin())
    assert isinstance(response, StreamingResponse)
    assert response.headers["X-Total-Count"] == str(onu_service.CSV_MAX + 5)
    assert response.headers["X-Truncated"] == "true"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.media_type.startswith("text/csv")


# --------------------------------------------------------------- E-06 raw log

def _log_ns(**over):
    base = dict(id=5, created_at=datetime(2026, 12, 5, tzinfo=UTC),
                action="onu.reboot", olt_id=8, onu_id=3, entity_type="onu",
                entity_id="3", success=True, job_id=11)
    return SimpleNamespace(**{**base, **over})


def test_bounded_raw_truncates_with_marker_and_redacts():
    text, truncated = activity_log_service._bounded_raw("x" * 5000, 4000)
    assert truncated is True
    assert text.startswith("x" * 4000)
    assert "truncated" in text

    text, truncated = activity_log_service._bounded_raw(
        "pppoe 1 nat enable user budi password Rahasia123", 4000)
    assert truncated is False
    assert "Rahasia123" not in text
    assert "<REDACTED>" in text

    # Rahasia yang terpotong di batas kepala (substr limit+1) tetap
    # tersensor: token parsialnya tertangkap regex.
    head = ("x" * 3980 + " password Rahasia123456789")[:4001]
    text, truncated = activity_log_service._bounded_raw(head, 4000)
    assert truncated is True
    assert "Rahasia" not in text

    assert activity_log_service._bounded_raw(None, 4000) == (None, False)


def test_log_row_slim_mode_omits_raw_but_keeps_has_raw():
    row = activity_log_service._row(
        _log_ns(), "admin", "OLT-A", "ZTEGC1234567",
        "reboot", "ok", True, include_raw=False)
    assert row.raw_command is None and row.raw_output is None
    assert row.has_raw is True
    assert row.raw_truncated is False


async def test_search_logs_list_truncates_and_redacts(monkeypatch):
    captured = {}

    async def fake_search(db, scope, **kwargs):
        captured.update(kwargs)
        return [(_log_ns(), "admin", "OLT-A", "ZTEGC1234567",
                 "show x password Rahasia123", "y" * 5000, True)], 1

    monkeypatch.setattr(activity_log_repo, "search", fake_search)
    page = await activity_log_service.search_logs(
        db=None, user=_superadmin(), q=None, olt_id=None, user_id=None,
        category=None, since=None, until=None, page=1, size=50)
    assert captured["include_raw"] is True
    item = page.items[0]
    assert "Rahasia123" not in item.raw_command
    assert item.raw_truncated is True
    assert len(item.raw_output) <= 4000 + 60
    assert item.has_raw is True

    page = await activity_log_service.search_logs(
        db=None, user=_superadmin(), q=None, olt_id=None, user_id=None,
        category=None, since=None, until=None, page=1, size=10,
        include_raw=False)
    assert captured["include_raw"] is False
    assert page.items[0].raw_output is None
    assert page.items[0].has_raw is True


async def test_get_log_returns_full_raw_scoped_and_redacted(monkeypatch):
    captured = {}

    async def fake_get_by_id(db, scope, log_id, viewer_id=None):
        captured.update(scope=scope, log_id=log_id, viewer_id=viewer_id)
        return (_log_ns(), "admin", "OLT-A", "ZTEGC1234567",
                "show running-config", "z" * 5000 + " password Rahasia123", True)

    monkeypatch.setattr(activity_log_repo, "get_by_id", fake_get_by_id)
    row = await activity_log_service.get_log(db=None, user=_admin(), log_id=5)
    assert captured["log_id"] == 5
    assert captured["viewer_id"] == 7
    assert captured["scope"] is not None  # admin ter-scope, bukan global
    # Detail tidak dipotong di batas daftar (5000 > 4000 tetap utuh).
    assert row.raw_output.startswith("z" * 5000)
    assert row.raw_truncated is False
    assert "Rahasia123" not in row.raw_output


async def test_get_log_out_of_scope_is_404(monkeypatch):
    async def fake_get_by_id(db, scope, log_id, viewer_id=None):
        return None

    monkeypatch.setattr(activity_log_repo, "get_by_id", fake_get_by_id)
    with pytest.raises(NotFoundError):
        await activity_log_service.get_log(db=None, user=_admin(), log_id=99)


class _FakeLogDb:
    def __init__(self, row):
        self.row = row
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return SimpleNamespace(first=lambda: self.row)


async def test_get_by_id_sql_is_scoped_substr_detail():
    row = (_log_ns(), "admin", "OLT-A", "ZTEGC1234567", "cmd", "out", True)
    db = _FakeLogDb(row)
    got = await activity_log_repo.get_by_id(db, None, 5, viewer_id=1)
    assert got == row
    sql = _sql(db.stmt)
    assert "substr(activity_logs.raw_output" in sql
    assert "activity_logs.id =" in sql

    db = _FakeLogDb(None)
    scope = onu_repo.scoped  # placeholder supaya linter tidak protes
    del scope
    from app.core.rbac import scope_olt_ids

    got = await activity_log_repo.get_by_id(
        db, scope_olt_ids(_admin()), 5, viewer_id=7)
    assert got is None
    sql = _sql(db.stmt)
    assert "in (select" in sql  # scope OLT admin ikut di statement


def test_log_base_slim_sql_touches_no_raw_text():
    slim = _sql(activity_log_repo._base(0))
    # Kepala raw tidak diambil di mode ramping: substr yang
    # ada hanya irisan satu karakter penanda has_raw.
    assert slim.count("substr(activity_logs.raw_command") == 1
    assert "as raw_command_head" in slim
    # Mode ramping hanya menyentuh irisan substr satu karakter
    # untuk penanda has_raw, bukan isinya dan bukan length()
    # yang mendetoast raw utuh (putaran 318 E).
    assert "substr(activity_logs.raw_command," in slim
    assert "length(activity_logs.raw_command)" not in slim
    listed = _sql(activity_log_repo._base(activity_log_repo.RAW_LIST_LIMIT))
    assert "substr(activity_logs.raw_command" in listed
    # Entitas tidak memuat kolom raw utuh sebagai kolom entitas.
    assert "as activity_logs_raw_command" not in listed
    assert "as activity_logs_raw_output" not in listed


async def test_onu_logs_are_slim_with_has_raw(monkeypatch):
    async def fake_id(db, serial, scope):
        return 3

    async def fake_logs(db, onu_id, limit, offset=0):
        assert onu_id == 3
        return [(_log_ns(), "admin", True), (_log_ns(id=6), None, False)], 2

    monkeypatch.setattr(onu_repo, "get_onu_id_by_serial", fake_id)
    monkeypatch.setattr(onu_repo, "logs_with_total", fake_logs)
    rows = await onu_service.onu_logs(db=None, serial="ZTEGC1234567",
                                      limit=50, user=_superadmin())
    assert rows[0].raw_command is None and rows[0].raw_output is None
    assert rows[0].has_raw is True
    assert rows[1].has_raw is False


async def test_onu_logs_sql_does_not_select_raw_columns():
    class _Db:
        def __init__(self):
            self.stmt = None

        async def execute(self, stmt):
            self.stmt = stmt
            return []

    db = _Db()
    await onu_repo.logs(db, 3, 50)
    sql = _sql(db.stmt)
    assert "substr(activity_logs.raw_output," in sql
    assert "length(activity_logs.raw_output)" not in sql
    assert "as activity_logs_raw_output" not in sql
    assert "as activity_logs_raw_command" not in sql


def _job(**over) -> Job:
    base = dict(id=9, job_type="authorize_onu", status="success", priority=100,
                payload={}, result={}, olt_id=8, onu_id=3, created_by=1,
                attempts=1, max_attempts=3,
                created_at=datetime(2026, 12, 5, tzinfo=UTC),
                started_at=None, finished_at=None, duration_ms=None,
                error_message=None, error_code=None)
    return Job(**{**base, **over})


def test_redact_job_scrubs_raw_command_for_every_viewer():
    job = _job(result={
        "raw_command": "pppoe 1 nat enable user budi password Rahasia123"})
    for viewer in (_admin(), _superadmin(),
                   User(id=9, username="u", full_name="U", password_hash="x",
                        role="user")):
        out = job_service.redact_job(job, viewer)
        assert "Rahasia123" not in out.result["raw_command"]
        assert "<REDACTED>" in out.result["raw_command"]


def test_redact_job_keeps_manager_running_output_but_redacts_command():
    job = _job(job_type="read_onu_running_config", result={
        "raw_command": "show onu running config gpon-onu_1/4/1:11",
        "output": "pon-onu-mng gpon-onu_1/4/1:11\n pppoe 1 nat enable"})
    out = job_service.redact_job(job, _admin())
    assert out.result["output"].startswith("pon-onu-mng")
    out_user = job_service.redact_job(
        job, User(id=9, username="u", full_name="U", password_hash="x",
                  role="user"))
    assert out_user.result["output"] is None


# -------------------------------------------------------------- E-07 badge

def test_pending_count_stmt_has_no_pon_join_but_list_does():
    # Putaran 43: daftar pending memilih halaman sebagai subquery
    # id-saja; join PonPort hanya di statement baris halaman, bukan
    # di subquery halaman maupun statement count. Putaran 159:
    # halaman+total menjadi CTE atas himpunan terfilter
    # termaterialisasi; sifat id-saja dan tanpa join PonPort di
    # saringan dipertahankan.
    count_sql = _sql(onu_repo._pending_count_stmt(None, None))
    filtered_cte = onu_repo._pending_filtered_cte(None, None)
    page_cte = onu_repo._pending_page_cte(filtered_cte, 10, 0)
    total_cte = onu_repo._pending_total_cte(filtered_cte)
    page_sql = _sql(select(page_cte))
    list_sql = _sql(onu_repo._pending_rows_stmt(page_cte, total_cte))
    assert "pon_ports" not in count_sql
    assert "pon_ports" not in page_sql
    assert "pon_ports" in list_sql
    for sql in (count_sql, page_sql):
        assert "exists" in sql  # anti-join serial terdaftar tetap ada
        assert "is_active" in sql


async def test_count_pending_delegates_to_filtered_count(monkeypatch):
    captured = {}

    async def fake_filtered(db, olt_id, scope):
        captured.update(olt_id=olt_id, scope=scope)
        return 7

    monkeypatch.setattr(onu_repo, "count_pending_filtered", fake_filtered)
    assert await onu_repo.count_pending(db=None, scope=None) == 7
    assert captured == {"olt_id": None, "scope": None}


async def test_count_pending_filtered_uses_pending_stmt():
    class _Db:
        def __init__(self):
            self.stmt = None

        async def scalar(self, stmt):
            self.stmt = stmt
            return 150

    db = _Db()
    assert await onu_repo.count_pending_filtered(db, None, None) == 150
    assert _sql(db.stmt) == _sql(onu_repo._pending_count_stmt(None, None))


async def test_pending_count_service_passes_scope_and_olt(monkeypatch):
    captured = {}

    async def fake_filtered(db, olt_id, scope):
        captured.update(olt_id=olt_id, scope=scope)
        return 150

    class _Db:
        # Putaran 67: filter olt_id eksplisit divalidasi keberadaannya
        # dalam scope (404 untuk OLT hantu); scalar menjawab id OLT
        # yang diminta seolah OLT 8 ada dalam scope admin ini.
        async def scalar(self, stmt):
            return 8

    monkeypatch.setattr(onu_repo, "count_pending_filtered", fake_filtered)
    assert await onu_service.count_pending(db=_Db(), olt_id=8,
                                           user=_admin()) == 150
    assert captured["olt_id"] == 8
    assert captured["scope"] is not None  # admin ter-scope
    await onu_service.count_pending(db=_Db(), olt_id=None, user=_superadmin())
    assert captured["scope"] is None  # superadmin global


async def test_pending_count_router_returns_count_only(monkeypatch):
    from app.routers import onus as onus_router

    async def fake_count(db, olt_id, user):
        return 150

    monkeypatch.setattr(onus_router.onu_service, "count_pending", fake_count)
    # Putaran 294: router kini menerima Response untuk no-store.
    from fastapi import Response

    out = await onus_router.pending_count(Response(), db=None, user=_superadmin())
    assert out.count == 150
    paths = [r.path for r in onus_router.router.routes]
    assert paths.index("/api/onus/pending/count") < paths.index("/api/onus/{serial}")


# ------------------------------------------------- DB nyata (skip bila PG mati)

async def _db_up() -> bool:
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed_db(tag: str):
    from app.core.db import SessionLocal
    from app.models.olt import Olt, PonPort

    async with SessionLocal() as db:
        admin_a = User(username=f"r39_{tag}_a", full_name="a",
                       password_hash="x", role="admin")
        admin_b = User(username=f"r39_{tag}_b", full_name="b",
                       password_hash="x", role="admin")
        db.add_all([admin_a, admin_b])
        await db.flush()
        olt = Olt(name=f"r39_{tag}_olt", host="192.0.2.1", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin_a.id,
                  pon_port_count=16,
                  cli_port=21000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return admin_a, admin_b, olt, pon


async def _cleanup_db(admin_a, admin_b, olt, pon):
    from sqlalchemy import delete, select

    from app.core.db import SessionLocal, engine
    from app.models.activity_log import ActivityLog
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.unconfigured_onu import UnconfiguredOnu

    async with SessionLocal() as db:
        onu_ids = list((await db.execute(
            select(Onu.id).where(Onu.olt_id == olt.id))).scalars().all())
        await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt.id))
        if onu_ids:
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id == olt.id))
        await db.execute(delete(PonPort).where(PonPort.id == pon.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(
            User.id.in_([admin_a.id, admin_b.id])))
        await db.commit()
    await engine.dispose()


def _headers(user) -> dict:
    from app.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user.id, user.role)}"}


async def test_db_log_list_truncates_detail_full_and_scoped() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import uuid

    from httpx import ASGITransport, AsyncClient

    from app.core.db import SessionLocal
    from app.main import app
    from app.models.activity_log import ActivityLog

    tag = uuid.uuid4().hex[:8]
    admin_a, admin_b, olt, pon = await _seed_db(tag)
    try:
        async with SessionLocal() as db:
            # Insert ORM langsung melewati redaksi titik-simpan:
            # mensimulasikan baris lama ber-rahasia, jalur baca wajib
            # tetap menyensornya.
            log = ActivityLog(
                created_at=datetime.now(UTC), action="onu.reboot",
                entity_type="onu", entity_id="1", success=True,
                olt_id=olt.id, user_id=admin_a.id,
                raw_command="reboot",
                raw_output="z" * 5000 + " password RahasiaDb123")
            db.add(log)
            await db.commit()
            log_id = log.id
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            r_list = await c.get("/api/logs", params={"olt_id": olt.id},
                                 headers=_headers(admin_a))
            r_detail = await c.get(f"/api/logs/{log_id}",
                                   headers=_headers(admin_a))
            r_other = await c.get(f"/api/logs/{log_id}",
                                  headers=_headers(admin_b))
            r_dash = await c.get("/api/dashboard", headers=_headers(admin_a))
        assert r_list.status_code == 200
        item = next(i for i in r_list.json()["items"] if i["id"] == log_id)
        assert item["raw_truncated"] is True
        assert item["has_raw"] is True
        assert "RahasiaDb123" not in item["raw_output"]
        assert len(item["raw_output"]) <= 4000 + 60

        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["raw_output"].startswith("z" * 5000)
        assert detail["raw_truncated"] is False
        assert "RahasiaDb123" not in detail["raw_output"]

        assert r_other.status_code == 404  # tenant lain tidak melihat log ini

        assert r_dash.status_code == 200
        recent = next(i for i in r_dash.json()["recent_activity"]
                      if i["id"] == log_id)
        assert recent["raw_output"] is None
        assert recent["has_raw"] is True
    finally:
        await _cleanup_db(admin_a, admin_b, olt, pon)


async def test_db_pending_count_matches_list_total() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import uuid

    from httpx import ASGITransport, AsyncClient

    from app.core.db import SessionLocal
    from app.main import app
    from app.models.onu import Onu
    from app.models.unconfigured_onu import UnconfiguredOnu

    tag = uuid.uuid4().hex[:8]
    admin_a, admin_b, olt, pon = await _seed_db(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"R39{tag}REG", config_state="success"))
            for serial in (f"R39{tag}REG", f"R39{tag}NEW1", f"R39{tag}NEW2"):
                db.add(UnconfiguredOnu(
                    olt_id=olt.id, pon_port_id=pon.id, serial_number=serial,
                    first_seen_at=now, last_seen_at=now))
            await db.commit()
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            r_count = await c.get("/api/onus/pending/count",
                                  headers=_headers(admin_a))
            r_list = await c.get("/api/onus/pending",
                                 headers=_headers(admin_a))
            r_other = await c.get("/api/onus/pending/count",
                                  headers=_headers(admin_b))
        assert r_count.status_code == 200
        assert r_count.json() == {"count": 2}  # serial terdaftar dikecualikan
        assert r_list.headers["X-Total-Count"] == "2"
        assert len(r_list.json()) == 2
        assert r_other.json() == {"count": 0}  # scope tenant lain
    finally:
        await _cleanup_db(admin_a, admin_b, olt, pon)


async def test_db_export_csv_streams_seeded_rows() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import uuid

    from httpx import ASGITransport, AsyncClient

    from app.core.db import SessionLocal
    from app.main import app
    from app.models.onu import Onu

    tag = uuid.uuid4().hex[:8]
    admin_a, admin_b, olt, pon = await _seed_db(tag)
    try:
        async with SessionLocal() as db:
            for i in (1, 2, 3):
                db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                           serial_number=f"R39{tag}S{i}",
                           config_state="success", status="online",
                           rx_power_dbm=-20.5))
            await db.commit()
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            r = await c.get("/api/onus/export.csv",
                            params={"olt_id": olt.id},
                            headers=_headers(admin_a))
            r_other = await c.get("/api/onus/export.csv",
                                  params={"olt_id": olt.id},
                                  headers=_headers(admin_b))
        assert r.status_code == 200
        assert r.headers["X-Total-Count"] == "3"
        assert r.headers["X-Truncated"] == "false"
        assert r.headers["Cache-Control"] == "no-store"
        assert r.content.startswith(b"\xef\xbb\xbf")
        lines = r.content.decode("utf-8-sig").strip().split("\r\n")
        assert len(lines) == 4  # header + 3 baris
        assert f"R39{tag}S2" in r.content.decode("utf-8-sig")
        assert "-20.5" in r.content.decode("utf-8-sig")
        # Scope: admin lain mengekspor OLT ini ditolak 404 (putaran 67:
        # filter olt_id di luar cakupan = 404, bukan ekspor kosong
        # 200 yang terbaca berkas lengkap tanpa isi).
        assert r_other.status_code == 404
    finally:
        await _cleanup_db(admin_a, admin_b, olt, pon)
