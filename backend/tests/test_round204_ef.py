"""Putaran 204 backend (rotasi E kinerja + F tes).

E204-1: histori per ONU (traffic mentah/berbucket dan signal
        mentah/berbucket) is not berbatas atas, sedangkan jalur
        rollup dan seri Graph Data berbatas [start, end) lewat
        _range_filter. Sampel ber-cap masa depan (jam miring)
        tampil sebagai titik after akhir rentang only pada
        jalur mentah, jadi titik yang sama muncul/hilang
        tergantung gerbang rollup, dan agregasi membaca sampel
        di luar rentang yang diminta. Kini keempat jalur mentah
        berbatas sampled_at < end/until yang sama.
E204-2: _previous sampler memilih sampel terbaru per ONU tanpa
        batas atas: satu sampel ber-cap masa depan memenangkan
        DISTINCT ON atas sampel sah terakhir, seconds menjadi
        negatif, dan bps None on tiap siklus sampai waktu
        nyata melewati cap itu. Kini until=now siklus sampler
        membuang cap masa depan dari pemilihan.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.services import onu_service
from app.services import onu_traffic_history_service as hsvc

SINCE = datetime(2026, 12, 8, tzinfo=UTC)
END = datetime(2026, 12, 9, tzinfo=UTC)


class _CaptureDb:
    """Sesi palsu penangkap statement terakhir (pola putaran 129)."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.stmt = None

    async def execute(self, stmt, *args, **kwargs):
        self.stmt = stmt
        return list(self.rows)


def _params(stmt) -> list:
    return list(stmt.compile(dialect=postgresql.dialect()).params.values())


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


# --- E204-1: batas atas histori traffic per ONU ----------------------------

@pytest.mark.asyncio
async def test_points_raw_bucketed_berbatas_end():
    db = _CaptureDb()
    await hsvc._points_raw_bucketed(db, [7], SINCE, timedelta(minutes=30),
                                    end=END)
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql
    assert END in _params(db.stmt)
    # date_bin tetap timedelta (bug 2026-12-02 tidak regresi).
    assert any(isinstance(v, timedelta) for v in _params(db.stmt))


@pytest.mark.asyncio
async def test_points_raw_bucketed_tanpa_end_bentuk_lama():
    db = _CaptureDb()
    await hsvc._points_raw_bucketed(db, [7], SINCE, timedelta(minutes=30))
    assert "sampled_at <" not in _sql(db.stmt)


@pytest.mark.asyncio
async def test_points_by_onu_mentah_berbatas_end():
    db = _CaptureDb()
    out = await hsvc._points_by_onu(db, [7], "24h")
    assert out == {}
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql


@pytest.mark.asyncio
async def test_points_by_onu_cadangan_mentah_berbatas_end(monkeypatch):
    async def _rollup_none(*args, **kwargs):
        return None

    monkeypatch.setattr(hsvc, "_points_via_rollup", _rollup_none)
    db = _CaptureDb()
    await hsvc._points_by_onu(db, [7], "7d")
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql


# --- E204-1: batas atas histori signal per ONU ----------------------------

@pytest.mark.asyncio
async def test_signal_history_berbatas_until():
    db = _CaptureDb()
    await onu_repo.signal_history(db, 7, SINCE, until=END)
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql
    assert END in _params(db.stmt)


@pytest.mark.asyncio
async def test_signal_history_bucketed_berbatas_until():
    db = _CaptureDb()
    await onu_repo.signal_history_bucketed(db, 7, SINCE,
                                           timedelta(hours=1), until=END)
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql
    assert END in _params(db.stmt)
    assert any(isinstance(v, timedelta) for v in _params(db.stmt))


@pytest.mark.asyncio
async def test_signal_history_service_meneruskan_until(monkeypatch):
    captured = {}

    async def _fake_id(db, serial, scope):
        return 7

    async def _fake_bucketed(db, onu_id, since, bucket, until=None):
        captured.update(since=since, until=until)
        return []

    monkeypatch.setattr(onu_repo, "get_onu_id_by_serial", _fake_id)
    monkeypatch.setattr(onu_repo, "signal_history_bucketed", _fake_bucketed)

    class _User:
        id = 1
        role = "superadmin"
        admin_id = None

    out = await onu_service.signal_history(None, "ZTEG12345678", "7d",
                                           _User())
    assert out == []
    assert captured["until"] is not None
    assert captured["until"] - captured["since"] == timedelta(days=7)


# --- E204-2: _previous membuang cap masa depan ----------------------------

@pytest.mark.asyncio
async def test_previous_berbatas_until():
    db = _CaptureDb()
    await hsvc._previous(db, [7], since=SINCE, until=END)
    sql = _sql(db.stmt)
    assert "sampled_at >=" in sql and "sampled_at <" in sql
    assert END in _params(db.stmt)


@pytest.mark.asyncio
async def test_previous_tanpa_until_bentuk_lama():
    db = _CaptureDb()
    await hsvc._previous(db, [7], since=SINCE)
    assert "sampled_at <" not in _sql(db.stmt)


@pytest.mark.asyncio
async def test_previous_memilih_sampel_sah_bukan_masa_depan():
    """DB nyata: cap masa depan is not memenangkan DISTINCT ON."""
    from app.core.db import SessionLocal, engine
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu, OnuTrafficHistory
    from app.models.user import User

    if engine.dialect.name != "postgresql":
        pytest.skip("butuh Postgres")
    tag = "204ef"
    try:
        async with SessionLocal() as _probe:
            await _probe.execute(select(1))
    except Exception:
        pytest.skip("Postgres is not terjangkau di lingkungan ini")
    async with SessionLocal() as db:
        admin = User(username=f"r{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r{tag}", host="10.204.0.9", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=20204)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R{tag}1", status="online")
        db.add(onu)
        await db.flush()
        now = datetime.now(UTC)
        db.add(OnuTrafficHistory(
            onu_id=onu.id, in_octets=1000, out_octets=500,
            sampled_at=now - timedelta(minutes=5)))
        db.add(OnuTrafficHistory(
            onu_id=onu.id, in_octets=9999, out_octets=9999,
            sampled_at=now + timedelta(hours=2)))
        await db.commit()
        onu_id = onu.id
        ids = (admin.id, olt.id, pon.id, onu_id)
    try:
        async with SessionLocal() as db:
            prev = await hsvc._previous(
                db, [onu_id], since=now - timedelta(minutes=15), until=now)
        assert prev[onu_id].in_octets == 1000
        async with SessionLocal() as db:
            points = await hsvc._points_by_onu(db, [onu_id], "24h")
        assert [p.sampled_at for p in points[onu_id]] == [
            now - timedelta(minutes=5)]
    finally:
        from sqlalchemy import delete

        async with SessionLocal() as db:
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id == ids[3]))
            await db.execute(delete(Onu).where(Onu.id == ids[3]))
            await db.execute(delete(PonPort).where(PonPort.id == ids[2]))
            await db.execute(delete(Olt).where(Olt.id == ids[1]))
            await db.execute(delete(User).where(User.id == ids[0]))
            await db.commit()
