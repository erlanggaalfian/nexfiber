"""Putaran 177 (rotasi E kinerja + F tes).

E177-1: penjarangan histori optik. Siklus optik produksi berjalan
jauh lebih rapat dari rancangan 15-minute time limit (job optik mandiri
sesudah ONU kembali online + fase optik metrik; terukur
2026-12-08: 1,52 jt baris histori optik per hari for 2.377
ONU, 64,5 persen duplikat persis baris sebelumnya, payload
signal 24 jam satu ONU 1.281 titik/213 KB). Baris ONU tetap
diperbarui tiap siklus, tetapi baris histori only ditulis bila
baris optik terakhir sudah berumur >= 15-minute time limit. Bacaan pertama
sesudah authorize is not terjarang: baris histori itulah penanda
peringatan ambang tolak, melewatkannya membuat peringatan
berulang tiap siklus.

F177: kontrak penjarangan di atas (siklus rapat tanpa baris
baru tetapi baris ONU segar, siklus after celah menulis lagi,
bacaan pertama di bawah ambang tolak menulis + memperingatkan
sekali) sebelumnya is not tertutup tes mana pun.
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text, update

from app.core.db import SessionLocal, engine
from app.drivers.types import OpticalSample
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.services import sync_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class _OpticalDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_optical(self, slot, port):
        return self.samples


async def _fixture(tag: str, *, settings=None, registered_at=None):
    async with SessionLocal() as db:
        user = User(username=f"t177_{tag}", full_name="t177",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"t177_{tag}", host="192.0.2.51", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8,
                  cli_port=25000 + int(tag, 16) % 9000,
                  settings=settings or {})
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T177{tag}1", status="online",
                  config_state="success", registered_at=registered_at)
        db.add(onu)
        await db.commit()
        return olt.id, user.id, onu.id


async def _cleanup(olt_id: int, user_id: int) -> None:
    async with SessionLocal() as db:
        onu_ids = (await db.execute(
            select(Onu.id).where(Onu.olt_id == olt_id))).scalars().all()
        if onu_ids:
            # Peringatan ambang tolak menulis activity_log ber-FK
            # ke ONU ini; hapus lognya sebelum baris ONU.
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


async def _run_optical(olt_id: int, rx: float) -> dict:
    samples = [OpticalSample(slot=1, port=1, onu_id=1, rx_power_dbm=rx,
                             tx_power_dbm=2.0, olt_rx_power_dbm=-23.0)]
    async with SessionLocal() as db:
        olt = await db.get(Olt, olt_id)
        out = await sync_service.sync_onu_optical(
            db, olt, _OpticalDriver(samples))
        await db.commit()
        return out


async def _history_count(onu_id: int) -> int:
    async with SessionLocal() as db:
        return await db.scalar(
            select(func.count()).select_from(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == onu_id,
                OnuSignalHistory.source == "optical"))


async def test_siklus_rapat_tidak_menambah_histori_tetapi_baris_onu_segar():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, onu_id = await _fixture(tag)
    try:
        await _run_optical(olt_id, -21.0)
        assert await _history_count(onu_id) == 1
        # Siklus kedua sesaat sesudahnya: baris ONU mengikuti
        # bacaan terbaru, histori tidak bertambah.
        await _run_optical(olt_id, -22.5)
        assert await _history_count(onu_id) == 1
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            assert float(onu.rx_power_dbm) == -22.5
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


async def test_siklus_sesudah_celah_menulis_histori_lagi():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, onu_id = await _fixture(tag)
    try:
        await _run_optical(olt_id, -21.0)
        assert await _history_count(onu_id) == 1
        # Baris terakhir dituakan melewati celah minimum: siklus
        # berikutnya menulis baris histori baru.
        async with SessionLocal() as db:
            await db.execute(update(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == onu_id).values(
                sampled_at=datetime.now(UTC)
                - sync_service.OPTICAL_HISTORY_MIN_GAP
                - timedelta(minutes=1)))
            await db.commit()
        await _run_optical(olt_id, -21.4)
        assert await _history_count(onu_id) == 2
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


async def test_ekor_cakupan_rollup_hi_di_luar_rentang_jatuh_ke_anti_join(
        monkeypatch):
    """E177-2: probe rollup global dengan hi after akhir
    rentang (rentang historis on basis data yang rollupnya
    sudah lebih baru, mis. tes round117) sebelumnya membuat
    jendela ekor [hi, end) kosong dan jalur cepat mengaku
    is not ada ONU tak tercakup, padahal recompute parsial bisa
    meninggalkan ONU tak tercakup di tengah rentang. Jalur
    cepat wajib menjawab None supaya anti-join penuh menilai.
    """
    from app.services import graph_data_service as graph_svc

    start = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
    end = start + timedelta(hours=1)

    async def fake_probe(db, kind):
        return start - timedelta(days=1), end + timedelta(days=1), start

    monkeypatch.setattr(graph_svc, "_rollup_probe", fake_probe)
    assert await graph_svc._uncovered_onu_ids_tail(
        object(), "signal", start, end, (1, 2)) is None


async def test_bacaan_pertama_di_bawah_ambang_tolak_tidak_terjarang():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, onu_id = await _fixture(
        tag, settings={"reject_below_dbm": -25.0},
        registered_at=datetime.now(UTC) - timedelta(minutes=2))
    try:
        # Baris optik dari sebelum registered_at (mis. sisa
        # registrasi lama pada baris yang sama) berada di dalam
        # jendela penjarangan, tetapi bukan bacaan pertama
        # sesudah authorize ini.
        async with SessionLocal() as db:
            db.add(OnuSignalHistory(
                onu_id=onu_id, status="online",
                sampled_at=datetime.now(UTC) - timedelta(minutes=3),
                rx_power_dbm=-20.0, tx_power_dbm=2.0,
                olt_rx_power_dbm=-22.0, source="optical"))
            await db.commit()
        out = await _run_optical(olt_id, -28.0)
        # Bacaan pertama di bawah ambang: histori ditulis walau
        # baris lama masih di dalam jendela, peringatan terbit.
        assert await _history_count(onu_id) == 2
        assert out["reject_below_warnings"] != []
        # Siklus rapat berikutnya: penanda bacaan pertama sudah
        # ada, peringatan tidak berulang dan histori terjarang.
        out = await _run_optical(olt_id, -28.1)
        assert out["reject_below_warnings"] == []
        assert await _history_count(onu_id) == 2
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()
