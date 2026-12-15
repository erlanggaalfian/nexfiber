"""Putaran 123 area E (kinerja) dan F (tes).

E123-1/E123-2: dua indeks onus yang is not pernah dipilih planner
dibuang (migrasi e2130a000027): ix_onus_olt_rx_active (parsial
NOT NULL cannot be memberi urutan NULLS LAST + window count
sortir olt_rx; idx_scan produksi 0) dan ix_onus_service_vlan_ids_gin
(kedua penjaga @> selalu berpredikat olt_id/ip_address terindeks
dan ber-LIMIT 1; idx_scan 0, GIN termahal dipelihara on UPDATE
non-HOT onus).

E123-3: daftar id sebesar armada satu OLT on jalur sinkron dan
sampler menjadi ANY(array) satu bind parameter lewat
core.db.id_in (definisi tunggal, graph_data_service._onu_id_in
mendelegasikannya): bentuk IN ribuan parameter di-parse ulang
tiap siklus dan is not pernah mengenai cache statement yang sama.

F123: cakupan batas paginasi pencarian ONU (halaman melewati
akhir hasil mengembalikan total yang benar lewat hitungan
cadangan, not 0) dan seri graph cakupan kosong (celah jujur:
tanpa titik, not galat dan not titik karangan).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine, id_in, is_postgres_session
from app.core.security import hash_password
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.repositories import onu_repo
from app.services import graph_data_service, sync_service
from app.services.onu_traffic_history_service import _previous


class _PgDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


class _FakeDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- E123-3: bentuk id_in ----------------------------------------------------

def test_id_in_any_satu_bind_di_postgres():
    cond = id_in(_PgDb(), Onu.id, [3, 1, 2], "uji_ids")
    sql = str(select(Onu.id).where(cond).compile(
        dialect=postgresql.dialect()))
    assert "ANY" in sql
    assert "IN (" not in sql
    # Satu bind parameter array untuk berapa pun id-nya.
    assert sql.count("%(") == 1


def test_id_in_tetap_in_di_sesi_non_postgres():
    cond = id_in(_FakeDb(), Onu.id, [1, 2])
    sql = str(select(Onu.id).where(cond).compile())
    assert "IN (" in sql
    assert "ANY" not in sql


def test_id_in_daftar_kosong_tidak_mencocokkan_baris():
    # Di Postgres daftar kosong tetap ANY(array kosong): tidak
    # ada baris yang cocok, dan predikat lain di WHERE yang sama
    # tidak dibuang penyederhanaan false() (anti-join cakupan
    # rollup mengandalkan EXISTS-nya tetap ada di statement).
    from sqlalchemy import exists

    cond = id_in(_PgDb(), Onu.id, [])
    sql = str(select(Onu.id).where(
        cond, exists(select(1))).compile(dialect=postgresql.dialect()))
    assert "ANY" in sql
    assert "EXISTS" in sql
    # Sesi fake: IN kosong tetap bentuk yang sah dikompilasi.
    cond = id_in(_FakeDb(), Onu.id, [])
    sql = str(select(Onu.id).where(cond).compile())
    assert sql  # tidak meledak; semantik nol baris sama


def test_id_in_subquery_diteruskan_sebagai_in():
    sub = select(Onu.id).where(Onu.olt_id == 7)
    cond = id_in(_PgDb(), Onu.id, sub)
    sql = str(select(Onu.id).where(cond).compile(
        dialect=postgresql.dialect()))
    assert "IN (SELECT" in sql


def test_id_in_set_dan_tuple_diterima():
    for ids in ({1, 2}, (1, 2)):
        cond = id_in(_PgDb(), Onu.id, ids, "uji_set")
        sql = str(select(Onu.id).where(cond).compile(
            dialect=postgresql.dialect()))
        assert "ANY" in sql


def test_is_postgres_session_mengenali_fake_dan_tanpa_bind():
    assert is_postgres_session(_PgDb()) is True
    assert is_postgres_session(_FakeDb()) is False
    assert is_postgres_session(SimpleNamespace()) is False
    assert is_postgres_session(None) is False


def test_graph_onu_id_in_mendelegasikan_bentuk_yang_sama():
    cond = graph_data_service._onu_id_in(_PgDb(), Onu.id, [5, 6], "g_ids")
    sql = str(select(Onu.id).where(cond).compile(
        dialect=postgresql.dialect()))
    assert "ANY" in sql and "IN (" not in sql


# --- E123-1/2: indeks mati hilang dari model dan migrasi satu head ----------

def test_indeks_mati_tidak_dinyatakan_model():
    idx = {i.name for i in Onu.__table__.indexes}
    assert "ix_onus_olt_rx_active" not in idx
    assert "ix_onus_service_vlan_ids_gin" not in idx
    # Putaran 124 membuang dua berikutnya: konsumennya (sortir
    # customer, filter state=not_configured) tidak pernah dikirim
    # frontend, idx_scan produksi 0 sejak dibangun ulang.
    assert "ix_onus_customer_name_active" not in idx
    assert "ix_onus_olt_config_state_active" not in idx
    # Indeks yang terbukti dipakai jalur nyata tetap ada.
    assert "ix_onus_rx_active" in idx


def test_migrasi_027_satu_head_dan_membuang_kedua_indeks():
    import pathlib
    import re

    versions = pathlib.Path("alembic/versions")
    body = (versions / "e2130a000027_drop_dead_onu_indexes.py").read_text()
    assert 'revision: str = "e2130a000027"' in body
    assert 'down_revision: Union[str, None] = "e2130a000026"' in body
    assert 'op.drop_index("ix_onus_olt_rx_active"' in body
    assert 'op.drop_index("ix_onus_service_vlan_ids_gin"' in body
    # Rantai tertulis: 027 adalah satu-satunya revisi yang tidak
    # menjadi down_revision migrasi lain di jalur e2130a0000xx
    # (pola regex tes rantai putaran 81; satu head sesungguhnya
    # diverifikasi alembic heads saat upgrade conftest).
    revisions, downs = set(), set()
    for path in versions.glob("e2130a0000*.py"):
        text_ = path.read_text()
        rev = re.search(r'^revision(?:: str)? = "([^"]+)"', text_, re.M)
        down = re.search(
            r'^down_revision(?:: Union\[str, None\])? = "([^"]+)"',
            text_, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    # e2130a000004 memakai down_revision tuple (merge) sehingga
    # ikut tampak sebagai head regex; yang wajib di sini: 028
    # adalah head (putaran 124) dan 026/027 sudah menjadi
    # down_revision rantai sesudahnya.
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler
    assert "e2130a000028" in downs
    assert "e2130a000026" in downs


# --- Seed DB bersama ----------------------------------------------------------

async def _seed(tag: str, onu_count: int = 3):
    async with SessionLocal() as db:
        admin = User(username=f"r123_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r123_{tag}", host="192.0.2.63", vendor="zte",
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
        old_seen = datetime.now(UTC) - timedelta(hours=2)
        for i in range(1, onu_count + 1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                      serial_number=f"R123{tag}{i}",
                      customer_name=f"Pelanggan {i}",
                      status="online", config_state="success",
                      rx_power_dbm=-21.0, last_seen_at=old_seen)
            db.add(onu)
            await db.flush()
            onu_ids.append(onu.id)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               onu_ids=onu_ids,
                               serials=[f"R123{tag}{i}"
                                        for i in range(1, onu_count + 1)])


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


class _CaptureDb:
    """Fake session berdialek Postgres yang merekam statement:
    membuktikan UPDATE cap still_online memakai ANY(array), bukan
    IN ribuan parameter (di kode lama tes ini gagal karena
    statement-nya IN)."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, rows):
        self.rows = rows
        self.statements: list = []
        self.added: list = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        text_ = str(stmt)
        if "JOIN onus" in text_:
            return iter(self.rows)
        if "FROM pon_ports" in text_:
            return iter([(1, 1, 9)])
        return SimpleNamespace(rowcount=1)

    def add(self, obj):
        self.added.append(obj)


async def test_still_online_update_memakai_any_di_postgres():
    from app.drivers.types import OnuStatusSample

    onu = SimpleNamespace(
        id=41, onu_index=1, status="online", serial_number="R123CAP1",
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None)
    db = _CaptureDb([(1, 1, onu)])
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None,
                          last_error=None)

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=1, port=1, onu_id=1,
                                     status="online",
                                     serial_number="R123CAP1")]

    out = await sync_service.sync_onu_status(db, olt, _Driver())
    assert out["unchanged_online"] == 1
    updates = [str(s.compile(dialect=postgresql.dialect()))
               for s in db.statements
               if str(s).lstrip().upper().startswith("UPDATE ONUS")]
    assert updates, "UPDATE cap still_online not found"
    assert any("ANY" in u and "IN (" not in u for u in updates)


# --- E123-3 perilaku: cap still_online dan _previous di Postgres nyata -------

class _OnlineDriver:
    def __init__(self, serials):
        self.serials = serials

    async def fetch_onu_status(self):
        from app.drivers.types import OnuStatusSample

        return [OnuStatusSample(slot=1, port=1, onu_id=i + 1,
                                 status="online", serial_number=s)
                for i, s in enumerate(self.serials)]

    async def fetch_pon_oper_states(self):
        return {}


async def test_still_online_stamp_maju_lewat_any():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt_id)
            out = await sync_service.sync_onu_status(
                db, olt, _OnlineDriver(ids.serials))
            await db.commit()
        assert out["changed"] == 0
        assert out["unchanged_online"] == 3
        async with SessionLocal() as db:
            seen = (await db.execute(
                select(Onu.last_seen_at).where(
                    Onu.id.in_(ids.onu_ids)))).scalars().all()
        # Cap dua jam lalu melewati SEEN_STAMP_MAX_AGE: UPDATE
        # massal ANY menggeser ketiganya ke sekitar sekarang.
        assert all(s is not None
                   and s > datetime.now(UTC) - timedelta(minutes=5)
                   for s in seen)
    finally:
        await _cleanup(ids)


async def test_previous_mengambil_sampel_terbaru_per_onu():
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
                        onu_id=onu_id, sampled_at=now - timedelta(minutes=9),
                        in_octets=100, out_octets=50, in_bps=800,
                        out_bps=400, serial_number="X", slot=1, port=1,
                        onu_index=1),
                    OnuTrafficHistory(
                        onu_id=onu_id, sampled_at=now - timedelta(minutes=4),
                        in_octets=300, out_octets=150, in_bps=1600,
                        out_bps=800, serial_number="X", slot=1, port=1,
                        onu_index=1),
                ])
            await db.commit()
        async with SessionLocal() as db:
            prev = await _previous(
                db, ids.onu_ids, since=now - timedelta(minutes=15))
        assert set(prev) == set(ids.onu_ids)
        assert all(row.in_octets == 300 for row in prev.values())
        # Di luar jendela since tidak ada sampel sebelumnya.
        async with SessionLocal() as db:
            prev = await _previous(
                db, ids.onu_ids, since=now - timedelta(minutes=1))
        assert prev == {}
    finally:
        await _cleanup(ids)


# --- F123: batas paginasi dan celah data jujur --------------------------------

async def test_search_halaman_melewati_akhir_total_tetap_benar():
    """Halaman kosong di offset > 0 is not membawa baris window
    count: total wajib jatuh ke hitungan cadangan, not 0 yang
    membuat UI menyatakan hasil kosong padahal datanya ada."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag, onu_count=3)
    try:
        async with SessionLocal() as db:
            rows, total = await onu_repo.search(
                db, None, q=f"R123{tag}", olt_id=None, pon_port_id=None,
                state=None, download_speed_profile_id=None,
                upload_speed_profile_id=None, sort="serial", page=5, size=2)
        assert rows == []
        assert total == 3
        async with SessionLocal() as db:
            rows, total = await onu_repo.search(
                db, None, q=f"R123{tag}", olt_id=None, pon_port_id=None,
                state=None, download_speed_profile_id=None,
                upload_speed_profile_id=None, sort="serial", page=2, size=2)
        assert len(rows) == 1
        assert total == 3
        # Rx respons adalah angka, bukan string Decimal (bug
        # 2026-12-02): baris repo membawa nilai numerik apa adanya.
        rx = rows[0][0].rx_power_dbm
        assert float(rx) == -21.0
    finally:
        await _cleanup(ids)


async def test_series_cakupan_kosong_celah_jujur_tanpa_titik():
    """Admin tanpa OLT dalam cakupan: seri menjawab tanpa titik
    (celah jujur), not galat dan not titik karangan, dan
    stats menjawab nol baris tanpa ujung sampel."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin = User(username=f"r123e_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="admin")
        db.add(admin)
        await db.commit()
        admin_id = admin.id
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, admin_id)
            series = await graph_data_service.series(
                db, admin, "traffic", "1d")
            assert series.points == []
            stats = await graph_data_service.stats(db, admin)
            assert all(s.rows == 0 and s.oldest_at is None
                       and s.newest_at is None for s in stats)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == admin_id))
            await db.commit()
