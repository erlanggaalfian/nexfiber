"""Putaran 135 (E kinerja + F tes): ujung stats ter-scope berbatas.

Ujung histori ter-scope putaran 63 memakai empat probe LIMIT 1
per ONU: benar dan berbatas, tetapi tiap probe adalah seek
indeks tersebar sehingga muat Graph Data pertama sesudah
restart/deploy membayar ribuan halaman indeks acak (terukur
produksi 2026-12-07: 1.051 ms cakupan penuh saat buffer
dingin). Kini ujung dicari dulu dari entri pertama indeks
(sampled_at, onu_id) dibatasi cap per arah; ujung yang
not found di dalam batas dijawab probe per ONU lama
for ujung itu saja. Tes ini memaku bentuk kedua tahap,
penggabungan hasil parsial, kejujuran cakupan tanpa sampel,
dan kesetaraan Value dengan min/max langsung di DB nyata
termasuk jalur cadangan yang dipaksa lewat batas 0.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as svc


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


T_LO = datetime(2026, 11, 1, tzinfo=UTC)
T_HI = datetime(2026, 12, 4, tzinfo=UTC)
S_LO = datetime(2026, 10, 2, tzinfo=UTC)
S_HI = datetime(2026, 12, 3, tzinfo=UTC)


class _EdgesDb:
    """DB palsu ujung: baris tahap 1 dan tahap 2 bisa diatur
    terpisah; pernyataan dibedakan dari kehadiran min/max
    agregat probe (tahap 2) melawan subquery berbatas (tahap 1).
    """

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, capped_row, fallback_row=None):
        self.capped_row = capped_row
        self.fallback_row = fallback_row
        self.records: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.records.append(sql)
        row = self.fallback_row if "min(" in sql or "max(" in sql \
            else self.capped_row
        return SimpleNamespace(one=lambda: row)


async def test_edges_tahap1_satu_pernyataan_berbatas():
    db = _EdgesDb((T_LO, T_HI, S_LO, S_HI))
    out = await svc._stats_edges_all(db, (101, 202))
    assert out == {"traffic": (T_LO, T_HI), "signal": (S_LO, S_HI)}
    # Semua ujung ditemukan di dalam batas: tahap 2 tidak dibayar.
    assert len(db.records) == 1
    sql = db.records[0]
    # Empat subquery berbatas cap per arah (putaran 138: tertua
    # 4.096, terbaru 8.192), empat probe LIMIT 1, saringan
    # cakupan lewat subquery onus, tanpa agregat min/max atas
    # kolom histori pada tahap ini.
    assert sql.count(f"LIMIT {svc._STATS_EDGE_SCAN_CAP_OLDEST}") == 2
    assert sql.count(f"LIMIT {svc._STATS_EDGE_SCAN_CAP_NEWEST}") == 2
    assert sql.count("LIMIT 1") == 4
    assert "onus.olt_id IN" in sql
    assert "min(" not in sql and "max(" not in sql
    assert "onu_traffic_history" in sql and "onu_signal_history" in sql


async def test_edges_tahap2_hanya_ujung_hilang():
    # Traffic tertua dan signal terbaru hilang dari batas:
    # tahap 2 hanya membawa dua agregat itu (min traffic,
    # max signal), bukan empat probe penuh.
    db = _EdgesDb((None, T_HI, S_LO, None),
                  fallback_row=(T_LO, S_HI))
    out = await svc._stats_edges_all(db, (101,))
    assert out == {"traffic": (T_LO, T_HI), "signal": (S_LO, S_HI)}
    assert len(db.records) == 2
    fallback_sql = db.records[1]
    assert fallback_sql.count("min(") == 1
    assert fallback_sql.count("max(") == 1
    assert "onu_traffic_history" in fallback_sql
    assert "onu_signal_history" in fallback_sql
    assert "FROM onus" in fallback_sql


async def test_edges_tanpa_sampel_tetap_none_jujur():
    db = _EdgesDb((None, None, None, None),
                  fallback_row=(None, None, None, None))
    out = await svc._stats_edges_all(db, (101,))
    assert out == {"traffic": (None, None), "signal": (None, None)}
    # Tahap 2 tetap dijalankan: None tahap 1 bisa berarti di
    # luar batas, bukan berarti tanpa sampel.
    assert len(db.records) == 2


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_edges_db_nyata_sama_dengan_minmax_dan_cadangan(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids: dict = {}
    try:
        async with SessionLocal() as db:
            admin = User(username=f"adm135{tag}", full_name="Admin",
                         password_hash="x", role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"OLT135-{tag}", host="192.0.2.1", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, is_active=True)
            other_olt = Olt(name=f"OLT135B-{tag}", host="192.0.2.2",
                            vendor="zte", model="C320", cli_username="x",
                            cli_password_enc=b"x", snmp_community_enc=b"x",
                            owner_id=admin.id, pon_port_count=16,
                            is_active=True)
            db.add_all([olt, other_olt])
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            pon_b = PonPort(olt_id=other_olt.id, slot=1, port=1)
            db.add_all([pon, pon_b])
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"SN135{tag}".upper(), status="online")
            onu_b = Onu(olt_id=other_olt.id, pon_port_id=pon_b.id,
                        onu_index=1, serial_number=f"SN135B{tag}".upper(),
                        status="online")
            db.add_all([onu, onu_b])
            await db.flush()
            ids = {"admin": admin.id, "olt": olt.id,
                   "other_olt": other_olt.id, "pon": pon.id,
                   "pon_b": pon_b.id, "onu": onu.id, "onu_b": onu_b.id}
            now = datetime.now(UTC).replace(microsecond=0)
            ids["now"] = now
            # Sampel cakupan di tengah; sampel luar cakupan lebih
            # tua dan lebih baru supaya ujung global tidak boleh
            # bocor ke hasil ter-scope.
            db.add_all([
                OnuTrafficHistory(onu_id=onu.id, in_octets=1000,
                                  out_octets=2000, in_bps=100, out_bps=200,
                                  sampled_at=now - timedelta(hours=5)),
                OnuTrafficHistory(onu_id=onu.id, in_octets=3000,
                                  out_octets=4000, in_bps=300, out_bps=400,
                                  sampled_at=now - timedelta(hours=1)),
                OnuTrafficHistory(onu_id=onu_b.id, in_octets=1000,
                                  out_octets=2000, in_bps=100, out_bps=200,
                                  sampled_at=now - timedelta(hours=9)),
                OnuTrafficHistory(onu_id=onu_b.id, in_octets=3000,
                                  out_octets=4000, in_bps=300, out_bps=400,
                                  sampled_at=now - timedelta(minutes=5)),
                OnuSignalHistory(onu_id=onu.id, rx_power_dbm=-20.0,
                                 status="online",
                                 sampled_at=now - timedelta(hours=3)),
                OnuSignalHistory(onu_id=onu_b.id, rx_power_dbm=-21.0,
                                 status="online",
                                 sampled_at=now - timedelta(hours=8)),
            ])
            await db.commit()
        now = ids["now"]
        expected = {
            "traffic": (now - timedelta(hours=5), now - timedelta(hours=1)),
            "signal": (now - timedelta(hours=3), now - timedelta(hours=3)),
        }
        async with SessionLocal() as db:
            # Acuan independen: min/max langsung atas cakupan.
            for kind, model in svc.MODELS.items():
                lo, hi = (await db.execute(
                    select(func.min(model.sampled_at),
                           func.max(model.sampled_at))
                    .where(model.onu_id == ids["onu"]))).one()
                assert (lo, hi) == expected[kind]
            out = await svc._stats_edges_all(db, (ids["olt"],))
            assert out == expected
            # Batas 0 memaksa seluruh ujung lewat tahap 2:
            # hasilnya wajib identik.
            monkeypatch.setattr(svc, "_STATS_EDGE_SCAN_CAP_OLDEST", 0)
            monkeypatch.setattr(svc, "_STATS_EDGE_SCAN_CAP_NEWEST", 0)
            out_fallback = await svc._stats_edges_all(db, (ids["olt"],))
            assert out_fallback == expected
    finally:
        if ids:
            async with SessionLocal() as db:
                await db.execute(delete(OnuTrafficHistory).where(
                    OnuTrafficHistory.onu_id.in_([ids["onu"], ids["onu_b"]])))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_([ids["onu"], ids["onu_b"]])))
                await db.execute(delete(Onu).where(
                    Onu.id.in_([ids["onu"], ids["onu_b"]])))
                await db.execute(delete(PonPort).where(
                    PonPort.id.in_([ids["pon"], ids["pon_b"]])))
                await db.execute(delete(Olt).where(
                    Olt.id.in_([ids["olt"], ids["other_olt"]])))
                await db.execute(delete(User).where(User.id == ids["admin"]))
                await db.commit()
