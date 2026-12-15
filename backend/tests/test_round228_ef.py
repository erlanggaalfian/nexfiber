"""Putaran 228 (rotasi E kinerja + F tes).

E228-1: probe sampel sebelumnya sampler traffic (_previous) menjadi
probe lateral per ONU di Postgres. Bentuk DISTINCT ON lama atas
ANY(armada satu OLT) is not berhenti on baris pertama per ONU:
Postgres memindai seluruh sampel jendela [since, until) lalu
mengurutkan + meng-Unique, jadi biaya siklus sampler tumbuh
mengikuti jumlah sampel jendela (jendela = 4x interval sampler,
sampai 4 jam on interval 60-minute time limit). Terukur produksi
2026-12-09 on TGR (2.092 ONU, indeks
ix_onu_traffic_onu_sampled_v2): jendela 20-minute time limit DISTINCT ON
183 ms (5.784 baris dipindai, Sort) melawan probe lateral
23-44 ms; jendela 4 jam DISTINCT ON 190 ms (83.791 baris, sort
tumpah ke disk 749 halaman temp) melawan lateral 24 ms. Probe
lateral membaca tepat satu entri indeks mundur per ONU, jadi
biayanya sebanding jumlah ONU. Hasil baris sama persis: sampel
ber-sampled_at terbesar dalam [since, until) per ONU, hanya
kolom delta. Sesi non-Postgres mempertahankan DISTINCT ON.

F228-1: penanda shutdown stream SSE (job_service
._shutdown_requested) masuk reset cache modul terpusat
conftest. Sebelumnya event itu only dibersihkan manual oleh
lima berkas tes (round4/6/101/104/107) dan finally tes
shutdown round2; tes yang menyetelnya tanpa membersihkan
membuat stream_job_events tes berikutnya berakhir on tick
pertama. Pola yang sama dengan F225-1.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.security import hash_password
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.services import job_service
from app.services import onu_traffic_history_service as hsvc
from conftest import reset_module_caches


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class _CaptureDb:
    """Fake berdialek Postgres: merekam statement _previous."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list = []

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return []


# ------------------------------------------------- E228-1: bentuk probe lateral

@pytest.mark.asyncio
async def test_e228_previous_postgres_probe_lateral_per_onu():
    db = _CaptureDb()
    since = datetime(2026, 12, 9, tzinfo=UTC)
    until = since + timedelta(minutes=20)
    out = await hsvc._previous(db, [11, 12, 13], since=since, until=until)
    assert out == {}
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # Probe lateral berhenti pada baris pertama indeks per ONU;
    # DISTINCT ON lama memindai + mengurutkan seluruh jendela.
    assert "lateral" in sql
    assert "distinct on" not in sql
    assert "limit" in sql
    # Satu bind array untuk daftar ONU (unnest), bukan IN per id.
    assert "unnest" in sql
    assert "in (" not in sql
    # Jendela [since, until) utuh di dalam probe.
    assert "sampled_at >=" in sql
    assert "sampled_at <" in sql
    # Hanya kolom delta (invariant putaran 129): entitas penuh
    # menarik kolom lain per ONU tiap siklus sampler.
    assert "in_octets" in sql and "out_octets" in sql
    assert "in_bps" not in sql and "created_at" not in sql


@pytest.mark.asyncio
async def test_e228_previous_tanpa_until_tetap_lateral():
    db = _CaptureDb()
    since = datetime(2026, 12, 9, tzinfo=UTC)
    await hsvc._previous(db, [11], since=since)
    sql = _sql(db.statements[0])
    assert "lateral" in sql
    assert "sampled_at >=" in sql
    # until=None: tidak ada batas atas (bentuk lama pemanggil lama).
    assert "sampled_at <" not in sql


@pytest.mark.asyncio
async def test_e228_previous_id_kosong_tanpa_statement():
    db = _CaptureDb()
    since = datetime(2026, 12, 9, tzinfo=UTC)
    assert await hsvc._previous(db, [], since=since) == {}
    assert db.statements == []


# ------------------------------------------------- E228-1: perilaku di DB nyata

async def _seed(tag: str, onu_count: int = 3):
    async with SessionLocal() as db:
        admin = User(username=f"r228_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r228_{tag}", host="192.0.2.64", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=31000 + int(tag, 16) % 15000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu_ids = []
        for i in range(1, onu_count + 1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                      serial_number=f"R228{tag}{i}",
                      customer_name=f"Pelanggan {i}",
                      status="online", config_state="success",
                      rx_power_dbm=-21.0)
            db.add(onu)
            await db.flush()
            onu_ids.append(onu.id)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               onu_ids=onu_ids)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(ids.onu_ids)))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt_id))
        await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_e228_previous_lateral_sampel_terbaru_dalam_jendela():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            for onu_id in ids.onu_ids:
                db.add_all([
                    OnuTrafficHistory(
                        onu_id=onu_id, sampled_at=now - timedelta(minutes=30),
                        in_octets=100, out_octets=50, in_bps=800,
                        out_bps=400, serial_number="X", slot=1, port=1,
                        onu_index=1),
                    OnuTrafficHistory(
                        onu_id=onu_id, sampled_at=now - timedelta(minutes=9),
                        in_octets=300, out_octets=150, in_bps=1600,
                        out_bps=800, serial_number="X", slot=1, port=1,
                        onu_index=1),
                    OnuTrafficHistory(
                        onu_id=onu_id, sampled_at=now - timedelta(minutes=4),
                        in_octets=500, out_octets=250, in_bps=1600,
                        out_bps=800, serial_number="X", slot=1, port=1,
                        onu_index=1),
                    # Cap masa depan: tidak boleh memenangkan
                    # pemilihan (until=now, putaran 204).
                    OnuTrafficHistory(
                        onu_id=onu_id, sampled_at=now + timedelta(minutes=30),
                        in_octets=999, out_octets=999, in_bps=1,
                        out_bps=1, serial_number="X", slot=1, port=1,
                        onu_index=1),
                ])
            await db.commit()
        async with SessionLocal() as db:
            prev = await hsvc._previous(
                db, ids.onu_ids, since=now - timedelta(minutes=15),
                until=now)
        assert set(prev) == set(ids.onu_ids)
        assert all(row.in_octets == 500 for row in prev.values())
        assert all(row.out_octets == 250 for row in prev.values())
        assert all(row.serial_number == "X" for row in prev.values())
        # Jendela lebih sempit: hanya sampel -4 menit yang masuk;
        # jendela sesudahnya kosong.
        async with SessionLocal() as db:
            prev = await hsvc._previous(
                db, ids.onu_ids, since=now - timedelta(minutes=1),
                until=now)
        assert prev == {}
        # Tanpa until cap masa depan menang (bentuk lama).
        async with SessionLocal() as db:
            prev = await hsvc._previous(
                db, ids.onu_ids, since=now - timedelta(minutes=15))
        assert all(row.in_octets == 999 for row in prev.values())
    finally:
        await _cleanup(ids)


# ------------------------------------------------- F228-1: reset penanda shutdown

def test_f228_reset_membersihkan_penanda_shutdown():
    job_service.request_shutdown()
    assert job_service._shutdown_requested.is_set()
    reset_module_caches()
    assert not job_service._shutdown_requested.is_set()


@pytest.mark.asyncio
async def test_f228_stream_hidup_sesudah_reset(monkeypatch):
    async def no_changes(since, scope):
        return []

    monkeypatch.setattr(job_service, "_changed_keys", no_changes)
    # Penanda tertinggal dari "tes sebelumnya": tanpa reset
    # terpusat stream langsung berakhir pada tick pertama.
    job_service.request_shutdown()
    reset_module_caches()
    stream = job_service.stream_job_events(scope=None)
    first = await stream.__anext__()
    assert first.startswith(":")  # ping tick pertama
    job_service.request_shutdown()
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()
    job_service._shutdown_requested.clear()
