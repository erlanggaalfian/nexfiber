"""Putaran 111 area E (kinerja) + F (tes).

E1: armada seri PON (_fleet_from_intervals) dihitung dengan bisect
atas jendela bucket + larik selisih, not sapuan bucket x ONU x
segmen. Terukur lokal: 2056 ONU x 48 bucket 42,12 ms menjadi
1,10 ms per panggilan, hasil identik dengan bentuk brute-force.
E2: pemindaian batas segmen PON (_pon_segments) only menyentuh
ONU kandidat (penyumbang seri + keadaan awal on PON ini), bukan
seluruh armada OLT; ONU di luar kandidat segmennya pasti kosong.
E3: Dashboard menurunkan hitungan status OLT aktif dan sinkron
terakhir dari baris OLT yang sudah dibaca, membuang satu GROUP BY
atas himpunan yang sama (7 menjadi 6 statement data per muat).
E4: baris daftar Configured/ekspor membuang tiga outerjoin yang
only melayani Detail ONU (preset, user pendaftar, profil
TR-069); bentuk tuple baris is not berubah.

F: cabang tipis putaran 109-110 dikunci: kenaikan job metrik
manual (penuh aktif, balapan rowcount 0, payload not dict, job
aktif hilang), SNMP GET balasan varbind kosong, penanda posisi
rollup, dan petunjuk scrub community/pin.
"""

import random
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, DriverError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories import olt_repo, onu_repo
from app.schemas.onu import OnuRow
from app.services import dashboard_service, onu_service
from app.services import graph_data_service as gsvc


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _flat_params(stmt) -> list:
    compiled = stmt.compile(dialect=postgresql.dialect())
    flat: list = []
    for value in compiled.params.values():
        if isinstance(value, list | tuple):
            flat.extend(value)
        else:
            flat.append(value)
    return flat


# --- E1: armada dari interval dengan bisect ----------------------------------


def _brute_fleet(intervals, rows, width):
    starts = sorted({r[0] for r in rows if r[0] is not None})
    ends = [min(ts + width, starts[i + 1]) if i + 1 < len(starts)
            else ts + width for i, ts in enumerate(starts)]
    return {ts: sum(1 for segs in intervals.values()
                    if any(f < e and l > ts for f, l in segs))
            for ts, e in zip(starts, ends, strict=True)}


def test_armada_interval_identik_brute_force():
    rng = random.Random(111)
    start = datetime(2026, 12, 1, tzinfo=UTC)
    width = timedelta(minutes=30)
    # Bucket berurutan dengan satu celah (bucket 10 hilang).
    rows = [(start + width * i, 1.0, 1.0, 5, 5)
            for i in range(24) if i != 10]
    intervals = {}
    for onu in range(60):
        segs = []
        cur = start - timedelta(hours=rng.randint(0, 5))
        for _ in range(rng.randint(0, 3)):
            end = cur + timedelta(minutes=rng.randint(5, 400))
            segs.append((cur, end))
            cur = end + timedelta(minutes=rng.randint(1, 200))
        intervals[onu] = segs
    # Segmen ganda dalam bucket yang sama (keluar-masuk tengah
    # bucket) terhitung sekali; segmen tepat di batas bucket
    # [awal, akhir) tidak menyentuh bucket sesudahnya.
    intervals[1000] = [(start + timedelta(minutes=5),
                        start + timedelta(minutes=10)),
                       (start + timedelta(minutes=20),
                        start + timedelta(minutes=25))]
    intervals[1001] = [(start - timedelta(hours=1), start)]
    intervals[1002] = [(start + width * 23, start + width * 24)]
    intervals[1003] = []
    by_bucket, fleet = gsvc._fleet_from_intervals(intervals, rows, width)
    assert by_bucket == _brute_fleet(intervals, rows, width)
    assert fleet == by_bucket[rows[-1][0]]
    assert by_bucket[start] >= 1  # ONU 1000 terhitung sekali di bucket 0
    assert gsvc._fleet_from_intervals(intervals, [], width) == ({}, 0)


# --- E2: batas segmen PON hanya kandidat -------------------------------------


def _segment_db(batches):
    """DB palsu _pon_segments: hasil execute per queue urutan
    panggilan (keadaan awal, [penyumbang], batas, deleted_at)."""
    class Db:
        def __init__(self):
            self._batches = list(batches)
            self.stmts = []

        async def execute(self, stmt):
            self.stmts.append(stmt)
            rows = self._batches.pop(0) if self._batches else []
            result = SimpleNamespace(rows=list(rows))
            result.scalars = lambda rows=rows: SimpleNamespace(
                all=lambda: list(rows))
            result.all = lambda rows=rows: list(rows)
            return _Rows(rows)

    class _Rows:
        def __init__(self, rows):
            self._rows = list(rows)

        def __iter__(self):
            return iter(self._rows)

        def scalars(self):
            rows = self._rows
            return SimpleNamespace(all=lambda: list(rows))

        def all(self):
            return list(self._rows)

    return Db()


@pytest.mark.asyncio
async def test_batas_segmen_pon_hanya_kandidat():
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(hours=4)
    t1, t2, t3 = (start + timedelta(hours=h) for h in (1, 2, 3))
    pon = (1, 1, [])
    fleet = list(range(1, 101))
    db = _segment_db([
        # Penyumbang pernah (putaran 147): 5, 6, 7 pernah di PON
        # ini sebelum akhir rentang; 8 dan sisa armada tidak pernah.
        [5, 6, 7],
        # Keadaan awal kandidat pernah: 5 di luar (0), 7 di PON
        # ini (1); 6 tanpa baris sebelum start.
        [(5, start - timedelta(hours=1), 0),
         (7, start - timedelta(hours=2), 1)],
        # Batas kandidat: 5 masuk lalu keluar, 6 masuk.
        [(5, t1, 1), (5, t3, 0), (6, t2, 1)],
        [],  # deleted_at: tidak ada
    ])
    segments = await gsvc._pon_segments(
        db, "raw", pon, fleet, start, end, contributors=[5, 6])
    # Kandidat = penyumbang {5,6} + keadaan awal 1 {7}. ONU 8 dan
    # sisa armada tidak ikut pemindaian batas, dan probe keadaan
    # awal hanya membawa kandidat pernah, bukan seluruh armada.
    assert len(db.stmts) == 4
    initial_params = _flat_params(db.stmts[1])
    assert {5, 6, 7} <= set(initial_params)
    assert 8 not in initial_params and 99 not in initial_params
    boundary_params = _flat_params(db.stmts[2])
    assert {5, 6, 7} <= set(boundary_params)
    assert 8 not in boundary_params and 99 not in boundary_params
    assert segments == {
        5: [(t1, t3)],
        6: [(t2, end)],
        7: [(start - timedelta(hours=2), end)],
    }


@pytest.mark.asyncio
async def test_batas_segmen_pon_tanpa_kandidat_tanpa_query_batas():
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(hours=4)
    # Penyumbang pernah kosong: tidak ada ONU yang pernah di PON
    # ini, jadi keadaan awal tidak mungkin berpenanda 1.
    db = _segment_db([[]])
    segments = await gsvc._pon_segments(
        db, "raw", (1, 1, []), [8, 9], start, end, contributors=[])
    assert segments == {}
    # Hanya loose scan penyumbang pernah: tidak ada probe keadaan
    # awal, pemindaian batas, dan query deleted_at untuk himpunan
    # kosong.
    assert len(db.stmts) == 1
    assert "pon_contrib_scan" in _sql(db.stmts[0])


@pytest.mark.asyncio
async def test_batas_segmen_rollup_penyumbang_dari_rollup():
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(hours=4)
    t1 = start + timedelta(hours=1)
    db = _segment_db([
        # Pasangan penyumbang rentang/pernah rollup satu
        # pindaian (putaran 504): cap terakhir 9 di rentang.
        [(9, t1)],
        [(9, start - timedelta(hours=1), 0)],  # keadaan awal
        [(9, t1, 1)],  # batas
        [],
    ])
    # contributors mentah kosong tidak boleh menghilangkan ONU 9
    # yang bucket rollup-nya mengangkangi akhir rentang.
    segments = await gsvc._pon_segments(
        db, "rollup", (1, 1, []), [9, 10], start, end, contributors=[])
    assert len(db.stmts) == 4
    assert segments == {9: [(t1, end)]}
    assert "onu_graph_rollup" in _sql(db.stmts[0])
    assert "onu_graph_rollup" in _sql(db.stmts[1])
    assert "LATERAL" in _sql(db.stmts[1])


# --- E3: dashboard tanpa GROUP BY status OLT terpisah -------------------------


def test_status_olt_dashboard_dari_baris_olt():
    t_old = datetime(2026, 12, 1, tzinfo=UTC)
    t_new = t_old + timedelta(hours=2)
    rows = [
        SimpleNamespace(is_active=True, status="online",
                        last_sync_at=t_old),
        SimpleNamespace(is_active=True, status="online",
                        last_sync_at=t_new),
        SimpleNamespace(is_active=True, status="offline",
                        last_sync_at=None),
        # Nonaktif tidak ikut hitungan maupun sinkron terakhir,
        # walau sinkronnya paling baru.
        SimpleNamespace(is_active=False, status="online",
                        last_sync_at=t_new + timedelta(days=1)),
    ]
    by_status, last_poll = dashboard_service._olt_status_and_last_poll(rows)
    assert by_status == {"online": 2, "offline": 1}
    assert last_poll == t_new
    assert dashboard_service._olt_status_and_last_poll([]) == ({}, None)


# --- E4: join daftar Configured dipangkas -------------------------------------


def test_join_daftar_tanpa_preset_user_tr069():
    list_sql = _sql(onu_repo._onu_rows(list_only=True))
    for dropped in ("onu_presets", "tr069_profiles", "JOIN users"):
        assert dropped not in list_sql
    # Join yang memang dibaca OnuRow tetap ada.
    for kept in ("JOIN olts", "JOIN pon_ports", "speed_profiles",
                 "JOIN vlans", "JOIN zones", "JOIN splitters"):
        assert kept in list_sql
    assert list_sql.count("JOIN") == 7
    # Jalur detail tetap memuat ketiga join itu.
    detail_sql = _sql(onu_repo._onu_rows())
    for kept in ("onu_presets", "tr069_profiles", "JOIN users"):
        assert kept in detail_sql
    assert detail_sql.count("JOIN") == 10
    # Kolom berat entitas tetap terpangkas di daftar.
    assert "auth_password_enc" not in list_sql


# --- E5: verifikasi task 200 sejajar ------------------------------------------


def _task_client(monkeypatch, fault, pending):
    import asyncio as _asyncio

    from app.services import genieacs_service as acs

    client = acs.GenieAcsClient("http://127.0.0.1:7559")
    state = {"active": 0, "max_active": 0}

    async def fake_status(*_a, **_k):
        return 200, {"_id": "t1", "name": "setParameterValues",
                     "device": "dev1"}

    async def fake_fault(_device, _task):
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        await _asyncio.sleep(0.05)
        state["active"] -= 1
        if isinstance(fault, BaseException):
            raise fault
        return fault

    async def fake_pending(_task):
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        await _asyncio.sleep(0.05)
        state["active"] -= 1
        if isinstance(pending, BaseException):
            raise pending
        return pending

    async def fake_pending_tasks(_device):
        # Dedupe set_params putaran 387 membaca antrean lebih dulu:
        # kosong berarti lanjut kirim seperti perilaku yang diuji.
        return []

    monkeypatch.setattr(client, "pending_tasks", fake_pending_tasks)
    monkeypatch.setattr(client, "_request_status", fake_status)
    monkeypatch.setattr(client, "_task_fault", fake_fault)
    monkeypatch.setattr(client, "_task_still_pending", fake_pending)
    return client, state


@pytest.mark.asyncio
async def test_verifikasi_task_200_sejajar(monkeypatch):
    client, state = _task_client(monkeypatch, None, True)
    queued = await client.set_params(
        "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert queued is True
    # Dua GET 50 ms berjalan bersamaan: bentuk berurutan lama
    # tidak pernah melewati max_active 1. Pin elapsed < 0,09
    # dibuang (putaran 331 F): max_active sudah membuktikan
    # kesejajaran, sedangkan ambang waktu dinding gagal palsu
    # pada mesin tes yang sedang terbebani.
    assert state["max_active"] == 2


@pytest.mark.asyncio
async def test_verifikasi_task_200_prioritas_fault(monkeypatch):
    from app.services import genieacs_service as acs

    fault = {"_id": "dev1:task_t1", "code": "9007",
             "message": "Invalid parameter value"}
    pending_error = acs.AcsError("queue unreadable", transient=True)
    client, _state = _task_client(monkeypatch, fault, pending_error)
    # Fault deterministik menang atas kegagalan membaca queue,
    # sama seperti urutan lama yang tidak pernah membaca queue
    # sesudah fault ditemukan.
    with pytest.raises(acs.AcsError) as excinfo:
        await client.set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value.fault_code == "9007"
    assert excinfo.value.transient is False


@pytest.mark.asyncio
async def test_verifikasi_task_200_galat_antrean_sesaat(monkeypatch):
    from app.services import genieacs_service as acs

    pending_error = acs.AcsError("queue unreadable", transient=True)
    client, _state = _task_client(monkeypatch, None, pending_error)
    with pytest.raises(acs.AcsError) as excinfo:
        await client.set_params(
            "dev1", {"InternetGatewayDevice.X": ("v", "xsd:string")})
    assert excinfo.value is pending_error


# --- F: cabang kenaikan job metrik manual (putaran 110) -----------------------


def _enqueue_fake(monkeypatch, active, rowcount=1):
    from app.services import olt_service

    executed = {}

    class FakeDb:
        async def get(self, _model, _ident):
            return active

        async def execute(self, stmt):
            if str(stmt).lstrip().upper().startswith("SELECT"):
                # Bacaan payload/status aktif (putaran 597),
                # bukan tulisan kenaikan.
                return SimpleNamespace(first=lambda: active)
            executed["stmt"] = stmt
            return SimpleNamespace(rowcount=rowcount)

        async def commit(self):
            executed["committed"] = True

    monkeypatch.setattr(
        olt_service.job_service, "enqueue",
        AsyncMock(side_effect=ConflictError("aktif")))
    monkeypatch.setattr(olt_service, "get_olt_for_action", AsyncMock())
    monkeypatch.setattr(olt_service.job_repo, "active_id_for_olt",
                        AsyncMock(return_value=9))
    return olt_service, FakeDb(), executed


@pytest.mark.asyncio
async def test_metrik_manual_penuh_aktif_dipakai_ulang(monkeypatch):
    active = SimpleNamespace(status="running", payload={"full": True})
    olt_service, db, executed = _enqueue_fake(monkeypatch, active)
    job_id = await olt_service.enqueue_olt_job(
        db, 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert job_id == 9
    assert "stmt" not in executed  # tidak ada kenaikan yang ditulis


@pytest.mark.asyncio
async def test_metrik_manual_naik_kalah_balapan_konflik(monkeypatch):
    # Job pending mulai berjalan di antara baca dan UPDATE:
    # rowcount 0 berarti kenaikan tidak terjadi, jadi konflik
    # jujur ber-active_job_id, bukan 202 menunjuk job ringan.
    active = SimpleNamespace(status="pending", payload={"full": False})
    olt_service, db, _executed = _enqueue_fake(monkeypatch, active,
                                               rowcount=0)
    with pytest.raises(ConflictError) as excinfo:
        await olt_service.enqueue_olt_job(
            db, 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert excinfo.value.extra.get("active_job_id") == 9


@pytest.mark.asyncio
async def test_metrik_manual_payload_bukan_dict_dinaikkan(monkeypatch):
    active = SimpleNamespace(status="pending", payload="rusak")
    olt_service, db, executed = _enqueue_fake(monkeypatch, active)
    job_id = await olt_service.enqueue_olt_job(
        db, 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert job_id == 9
    assert executed["stmt"].compile().params["payload"] == {"full": True}


@pytest.mark.asyncio
async def test_metrik_manual_job_aktif_hilang_konflik(monkeypatch):
    # Job aktif selesai di antara ConflictError dan db.get:
    # active None tidak boleh meledak AttributeError.
    olt_service, db, _executed = _enqueue_fake(monkeypatch, None)
    with pytest.raises(ConflictError) as excinfo:
        await olt_service.enqueue_olt_job(
            db, 3, "sync_olt_metrics", SimpleNamespace(id=1, role="admin"))
    assert excinfo.value.extra.get("active_job_id") == 9


# --- F: SNMP GET empty response (putaran 110) ---------------------------------


def _fake_snmp_engine(monkeypatch):
    class FakeDispatcher:
        def closeDispatcher(self):
            pass

    class FakeEngine:
        def __init__(self):
            self.transportDispatcher = FakeDispatcher()

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpEngine",
                        FakeEngine)
    monkeypatch.setattr("app.drivers.transport.snmp.UdpTransportTarget",
                        lambda *_a, **_k: None)


@pytest.mark.asyncio
@pytest.mark.parametrize("var_binds", [[], None, [[]], [None]])
async def test_snmp_get_varbind_kosong_driver_error(monkeypatch, var_binds):
    from app.drivers.transport.snmp import SnmpTransport

    _fake_snmp_engine(monkeypatch)

    async def fake_get(*_a, **_k):
        return (None, 0, 0, var_binds)

    monkeypatch.setattr("app.drivers.transport.snmp.getCmd", fake_get)
    transport = SnmpTransport("10.0.0.1", "public", 161)
    # Balasan kosong adalah keadaan tidak diketahui, bukan bukti
    # instance absen (None): pemanggil tidak boleh jatuh ke walk
    # cadangan seolah daunnya memang tidak ada.
    with pytest.raises(DriverError, match="empty response"):
        await transport.get("1.3.6.1.2.1.1.1.0")


# --- F: penanda posisi rollup (putaran 109) -----------------------------------


class _RollupMarkerDb:
    def __init__(self, value):
        self._value = value
        self.stmts = []
        self.committed = False

    async def get(self, _model, _key):
        if self._value is None:
            return None
        return SimpleNamespace(value=self._value)

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        self.committed = True


@pytest.mark.asyncio
async def test_penanda_posisi_rollup_sudah_versi_1_diam():
    db = _RollupMarkerDb({"version": 1})
    assert await gsvc._ensure_rollup_position(db) is False
    assert db.stmts == [] and db.committed is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "rusak", {"version": 2}, {}])
async def test_penanda_posisi_rollup_belum_sah_bangun_ulang(value):
    db = _RollupMarkerDb(value)
    assert await gsvc._ensure_rollup_position(db) is True
    assert db.committed is True
    sqls = [_sql(stmt) for stmt in db.stmts]
    # Hanya baris traffic yang dibuang; signal tidak punya posisi.
    assert any("DELETE FROM onu_graph_rollup" in sql
               and "traffic" in str(_flat_params(stmt))
               for sql, stmt in zip(sqls, db.stmts, strict=True))
    assert any("settings" in sql for sql in sqls)


# --- F: petunjuk scrub community/pin (putaran 110) ----------------------------


class _ScrubDb:
    def __init__(self, row_batches):
        self._batches = list(row_batches)
        self.stmts = []

    async def get(self, _model, _key):
        return SimpleNamespace(value={
            "finished_before": (
                datetime.now(UTC) - timedelta(days=1)).isoformat()})

    async def execute(self, stmt):
        self.stmts.append(stmt)
        if stmt.is_select and "settings" in str(stmt):
            # Baca ulang watermark di bawah kunci baris saat
            # menyimpan (putaran 263 C5).
            row = SimpleNamespace(value={
                "finished_before": (
                    datetime.now(UTC) - timedelta(days=1)).isoformat()})
            return SimpleNamespace(
                scalar_one_or_none=lambda: row,
                scalars=lambda: [])
        rows = self._batches.pop(0) if self._batches else []
        return SimpleNamespace(scalars=lambda rows=rows: list(rows))

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_scrub_petunjuk_community_dan_pin():
    from app.services import housekeeping_service

    job = SimpleNamespace(
        result=None,
        payload={"snmp_community": "rahasia-111", "wps_pin": "12345670",
                 "name": "tetap"})
    db = _ScrubDb([[], [job], []])
    total = await housekeeping_service.scrub_sensitive_job_results(db)
    assert total == 1
    assert "rahasia-111" not in str(job.payload)
    assert "12345670" not in str(job.payload)
    assert job.payload["name"] == "tetap"
    assert job.payload["sensitive_scrubbed"] is True
    # Saringan teks loop payload membawa petunjuk baru; tanpa
    # petunjuk itu payload community/pin tidak pernah terpilih.
    payload_stmt = db.stmts[1]
    params = [str(p) for p in _flat_params(payload_stmt)]
    assert any("community" in p for p in params)
    assert any("pin" in p for p in params)


# --- regresi tiga bug 2026-12-02 ----------------------------------------------


def test_tiga_bug_20261202_tidak_regresi_111():
    # rx_power_dbm respons angka float, bukan string Decimal.
    row = OnuRow(id=1, serial_number="R111", name=None, customer_name=None,
                 customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
                 onu_index=1, onu_type=None, status="online",
                 config_state="success", admin_state=None,
                 rx_power_dbm=Decimal("-21.50"),
                 olt_rx_power_dbm=Decimal("-30.00"),
                 download_profile_name=None, upload_profile_name=None,
                 vlan_number=None, zone_name=None, splitter_name=None,
                 last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    # Status perhatian hanya nilai enum onu_status yang sah.
    from app.models.onu import OnuStatus

    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)
    # Interval date_bin berupa timedelta pada statement seri.
    stmt_sql = _sql(onu_repo._onu_rows(list_only=True))
    assert "date_bin" not in stmt_sql  # daftar tidak mengagregasi


# --- DB nyata ------------------------------------------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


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


async def _seed_dashboard(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r111_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        now = datetime.now(UTC)
        olts = []
        for i, (status, active, sync) in enumerate((
                ("online", True, now - timedelta(hours=2)),
                ("online", True, now - timedelta(hours=1)),
                ("offline", False, now))):
            olt = Olt(name=f"r111_{tag}_{i}", host="192.0.2.111",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=33000 + int(tag, 16) % 9000 + i,
                      status=status, is_active=active, last_sync_at=sync)
            db.add(olt)
            olts.append(olt)
        await db.flush()
        pon = PonPort(olt_id=olts[0].id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olts[0].id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R111{tag.upper()}01", status="online",
                  config_state="success", rx_power_dbm=-21.0)
        db.add(onu)
        await db.commit()
        return SimpleNamespace(
            admin_id=admin.id, olt_ids=[o.id for o in olts],
            pon_id=pon.id, onu_id=onu.id,
            newest_active_sync=now - timedelta(hours=1))


async def _cleanup_dashboard(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id.in_(ids.olt_ids)))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_db_dashboard_status_olt_paritas_dan_anggaran():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_dashboard(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            viewer = await db.get(User, ids.admin_id)
            legacy_status, legacy_sync = \
                await olt_repo.status_counts_and_last_sync(
                    db, dashboard_service._active_scope(viewer))
            with _QueryCounter() as counter:
                out = await dashboard_service.summary(db, viewer)
        # Turunan dari baris OLT identik dengan GROUP BY lama:
        # OLT nonaktif berstatus online tidak ikut, sinkron
        # terakhirnya yang paling baru juga tidak.
        assert out["olt_by_status"] == legacy_status
        assert out["olt_by_status"].get("online", 0) >= 2
        assert out["last_poll_at"] == legacy_sync
        assert out["last_poll_at"] >= ids.newest_active_sync
        # Enam statement data: aktivitas, hitungan per OLT, baris
        # OLT, peta akses, perhatian, pending.
        assert counter.count <= 6, counter.statements
    finally:
        await _cleanup_dashboard(ids)


async def _seed_list(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r111l_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r111l_{tag}", host="192.0.2.112", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=34000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        onu_type = OnuType(name=f"R111T{tag}")
        db.add(onu_type)
        await db.flush()
        preset = OnuPreset(owner_id=admin.id, name=f"Preset {tag}",
                           onu_type_id=onu_type.id)
        profile = Tr069Profile(name=f"ACS {tag}",
                               acs_url="http://127.0.0.1:7547")
        db.add_all([preset, profile])
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R111L{tag.upper()}01", status="online",
                  config_state="success", rx_power_dbm=-20.0,
                  preset_id=preset.id, registered_by=admin.id,
                  tr069_profile_id=profile.id, config_method="tr069")
        db.add(onu)
        await db.commit()
        return SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id, pon_id=pon.id,
            onu_id=onu.id, serial=onu.serial_number,
            preset_id=preset.id, profile_id=profile.id,
            type_id=onu_type.id)


async def _cleanup_list(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(OnuPreset).where(
            OnuPreset.id == ids.preset_id))
        await db.execute(delete(Tr069Profile).where(
            Tr069Profile.id == ids.profile_id))
        await db.execute(delete(OnuType).where(OnuType.id == ids.type_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_db_daftar_tanpa_join_detail_detail_utuh():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed_list(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            rows, total = await onu_service.search_onus(
                db, admin, q=ids.serial, sort="serial", page=1, size=50)
            assert total == 1 and rows[0].serial_number == ids.serial
            assert isinstance(rows[0].rx_power_dbm, float)
            detail = await onu_service.get_onu(db, ids.serial, admin)
        # Detail tetap membawa nama preset, pendaftar, dan profil
        # TR-069 dari ketiga join yang dibuang jalur daftar.
        assert detail.preset_name is not None
        assert detail.registered_by_name is not None
        assert detail.tr069_profile_name is not None
    finally:
        await _cleanup_list(ids)


@pytest.mark.asyncio
async def test_db_segmen_pon_kandidat_sama_dengan_armada_penuh():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin = User(username=f"r111p_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r111p_{tag}", host="192.0.2.113", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=35000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pons = []
        for port in (1, 2):
            pon = PonPort(olt_id=olt.id, slot=1, port=port)
            db.add(pon)
            pons.append(pon)
        await db.flush()
        onus = []
        # A: PON1 lalu pindah PON2 di tengah rentang. B: hanya
        # sampel sebelum rentang di PON1 (down, tetap armada).
        # C..F: derau PON2 sepanjang rentang (bukan kandidat).
        for i in range(6):
            onu = Onu(olt_id=olt.id,
                      pon_port_id=pons[0].id if i < 2 else pons[1].id,
                      onu_index=i + 1,
                      serial_number=f"R111P{tag.upper()}{i:03d}",
                      status="online", config_state="success")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        base = gsvc._floor_bucket(datetime.now(UTC)) - timedelta(hours=6)
        half = timedelta(minutes=30)
        a_id, b_id = onus[0].id, onus[1].id
        for k in range(6):
            at = base + half * k
            db.add(OnuTrafficHistory(
                onu_id=a_id, in_octets=1, out_octets=2,
                in_bps=1_000_000, out_bps=500_000, sampled_at=at,
                slot=1, port=1 if k < 3 else 2, onu_index=1))
            for noise in onus[2:]:
                db.add(OnuTrafficHistory(
                    onu_id=noise.id, in_octets=1, out_octets=2,
                    in_bps=9_000_000, out_bps=9_000_000, sampled_at=at,
                    slot=1, port=2, onu_index=noise.onu_index))
        db.add(OnuTrafficHistory(
            onu_id=b_id, in_octets=1, out_octets=2,
            in_bps=2_000_000, out_bps=1_000_000,
            sampled_at=base - timedelta(hours=1),
            slot=1, port=1, onu_index=2))
        await db.commit()
        ids = SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id,
            pon_ids=[p.id for p in pons],
            onu_ids=[o.id for o in onus], a_id=a_id, b_id=b_id,
            base=base)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            pon1 = await gsvc.pon_traffic_series(
                db, admin, ids.olt_id, 1, 1, "1d")
        by_time = {p.sampled_at: p for p in pon1.points}
        first = by_time[ids.base]
        # Bucket awal: terukur A saja, armada A+B (B down sejak
        # sebelum rentang tetap armada lewat keadaan awal).
        assert first.onu_measured == 1 and first.onu_total == 2
        assert first.download_bps == 1_000_000
        # Bucket 3: A sudah di PON2, tidak ada titik PON1 dari A;
        # derau PON2 tidak pernah menyumbang seri PON1.
        later = by_time.get(ids.base + timedelta(minutes=90))
        assert later is None or later.download_bps != 9_000_000
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(ids.onu_ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(ids.onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids)))
            await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
            await db.execute(delete(User).where(User.id == ids.admin_id))
            await db.commit()
