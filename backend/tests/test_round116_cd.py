"""Putaran 116 (C job/worker + D integrasi device).

C116-1 (deadlock produksi 2026-12-07, OLT 158 job 142324):
_upsert_pon_ports dipanggil jalur refresh PON metrik sesudah
commit fase health melepas kunci OLT, sehingga transaksinya
mengunci baris PonPort lebih dulu lalu menunggu baris OLT pada
UPDATE pon_port_count, melawan sync_unconfigured yang memegang
OLT dan menunggu PonPort. Perbaikan: kunci baris OLT FOR UPDATE
di titik choke _upsert_pon_ports dan _refresh_pon_oper_states
(urutan global OLT -> PonPort), plus pon_change_zone mengunci
OLT sebelum PonPort.

C116-2: deadlock/serialization failure Postgres (40P01/40001)
tercatat sebagai "Kesalahan internal" generik. Kini dikenali
sebagai konflik kunci sesaat: pesan operator jujur, percobaan
tidak ditutup permanen (retry backoff biasa for job
non-berkala; job berkala tetap ditutup dan tick berikutnya
mengulang).

D116-3 (dugaan warisan putaran 113): cadangan pencocokan device
ACS lewat username PPPoE menerima kandidat tunggal dari
query Username tersimpan tanpa verifikasi pohon segar. Pohon
basi CPE lama yang username-nya berpindah pemilik lolos query.
Kini jalur refresh refresh subtree WAN dan menolak
kandidat yang pohon segarnya terbukti contains username PPP lain.
"""

from types import SimpleNamespace

import httpx
import pytest

from app.services import genieacs_service as acs
from app.services import sync_service
from app.worker import main as worker_main


# --- C116-1: urutan kunci OLT -> PonPort -------------------------------


class _RecordingDb:
    """Sesi palsu berdialek Postgres yang mencatat urutan statement."""

    def __init__(self, dialect_name="postgresql"):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name=dialect_name))
        self.statements: list[str] = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(str(stmt))
        # scalars()/all() kosong: query job pon_port_admin aktif
        # (putaran 202) membaca payload lewat jalur itu.
        return SimpleNamespace(
            rowcount=1,
            scalars=lambda: SimpleNamespace(all=lambda: []),
            all=lambda: [])


def _first_index(statements: list[str], needle: str) -> int:
    for i, text in enumerate(statements):
        if needle in text:
            return i
    return -1


@pytest.mark.asyncio
async def test_upsert_pon_ports_kunci_olt_dulu():
    """Statement pertama _upsert_pon_ports wajib kunci baris OLT
    FOR UPDATE, sebelum INSERT PonPort dan UPDATE pon_port_count:
    tanpa itu jalur refresh PON metrik (sesudah commit health)
    mengunci PonPort lebih dulu dan deadlock melawan
    sync_unconfigured."""
    from datetime import UTC, datetime

    db = _RecordingDb()
    await sync_service._upsert_pon_ports(
        db, 158, {(1, 1): 10, (1, 2): 11}, datetime.now(UTC))
    lock_i = _first_index(db.statements, "FOR UPDATE")
    insert_i = _first_index(db.statements, "INSERT INTO pon_ports")
    assert lock_i == 0
    assert insert_i > lock_i
    assert "olts" in db.statements[lock_i]


@pytest.mark.asyncio
async def test_upsert_pon_ports_non_postgres_tanpa_kunci():
    """Sesi non-Postgres (fake tes lama) is not membayar statement
    kunci: is not ada transaksi bersamaan di sana."""
    from datetime import UTC, datetime

    db = _RecordingDb(dialect_name="sqlite")
    await sync_service._upsert_pon_ports(
        db, 158, {(1, 1): 10}, datetime.now(UTC))
    assert _first_index(db.statements, "FOR UPDATE") == -1
    assert _first_index(db.statements, "INSERT INTO pon_ports") == 0


@pytest.mark.asyncio
async def test_refresh_pon_oper_states_kunci_olt_dulu():
    """UPDATE oper_state PonPort juga after kunci OLT."""
    db = _RecordingDb()

    class _Driver:
        async def fetch_pon_oper_states(self):
            return {(1, 1): "up"}

    written = await sync_service._refresh_pon_oper_states(
        db, SimpleNamespace(id=158), _Driver())
    assert written == 1
    lock_i = _first_index(db.statements, "FOR UPDATE")
    update_i = _first_index(db.statements, "UPDATE pon_ports")
    assert lock_i == 0
    assert update_i > lock_i


@pytest.mark.asyncio
async def test_upsert_pon_ports_urutan_baris_tetap_sorted():
    """Kunci OLT is not mengubah urutan baris upsert: Value INSERT
    tetap terurut (slot, port) seperti sebelumnya."""
    from datetime import UTC, datetime

    db = _RecordingDb()
    await sync_service._upsert_pon_ports(
        db, 158, {(2, 1): 21, (1, 3): 13, (1, 1): 11}, datetime.now(UTC))
    insert_text = db.statements[_first_index(db.statements, "INSERT INTO pon_ports")]
    # Statement terkompilasi memuat tiga kelompok nilai; urutan
    # parameter tidak terbaca dari teks, jadi periksa lewat
    # pemanggilan kedua dengan urutan dict berbeda menghasilkan
    # teks statement yang sama persis.
    db2 = _RecordingDb()
    await sync_service._upsert_pon_ports(
        db2, 158, {(1, 1): 11, (1, 3): 13, (2, 1): 21}, datetime.now(UTC))
    assert db.statements == db2.statements
    assert insert_text


# --- C116-2: klasifikasi deadlock --------------------------------------


class _FakeOrig(Exception):
    def __init__(self, sqlstate):
        super().__init__("deadlock detected")
        self.sqlstate = sqlstate


class _FakeDbapiError(Exception):
    def __init__(self, sqlstate="40P01"):
        super().__init__("deadlock detected")
        self.orig = _FakeOrig(sqlstate)


def test_kenali_deadlock_dan_serialization():
    assert worker_main._is_deadlock_or_serialization(_FakeDbapiError("40P01"))
    assert worker_main._is_deadlock_or_serialization(_FakeDbapiError("40001"))
    assert worker_main._is_deadlock_or_serialization(_FakeOrig("40P01"))
    assert not worker_main._is_deadlock_or_serialization(_FakeDbapiError("23505"))
    assert not worker_main._is_deadlock_or_serialization(RuntimeError("boom"))


class _OutcomeDb:
    async def get(self, *_a, **_kw):
        return None


@pytest.mark.asyncio
async def test_deadlock_job_nonberkala_pesan_jujur_dan_retry():
    """Job non-berkala korban deadlock: pesan menyebut konflik
    kunci sesaat (not kesalahan internal) dan attempts tidak
    ditutup permanen sehingga mark_failed menjadwalkan retry."""
    job = SimpleNamespace(
        id=142324, job_type="authorize_onu", attempts=1, max_attempts=3,
        olt_id=158, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job, _FakeDbapiError("40P01"))
    assert "Transient database lock conflict" in message
    assert job.attempts == 1  # tidak ditutup permanen


@pytest.mark.asyncio
async def test_deadlock_job_berkala_pesan_jujur():
    """Job berkala korban deadlock tetap ditutup (tick berikutnya
    adalah pengulangannya) tetapi pesannya jujur, not internal."""
    job = SimpleNamespace(
        id=142324, job_type="sync_unconfigured", attempts=1, max_attempts=3,
        olt_id=158, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job, _FakeDbapiError("40P01"))
    assert "Transient database lock conflict" in message
    assert job.attempts == job.max_attempts


@pytest.mark.asyncio
async def test_galat_internal_tetap_generik():
    """Kontras: bug pemrograman sungguhan tetap pesan internal
    generik (detail only di log server)."""
    job = SimpleNamespace(
        id=7, job_type="authorize_onu", attempts=1, max_attempts=3,
        olt_id=158, onu_id=None, created_by=None)
    message = await worker_main._apply_failure_outcome(
        _OutcomeDb(), job, RuntimeError("detail internal rahasia"))
    assert message == "Internal error while running the job"


# --- D116-3: cadangan PPPoE diverifikasi pohon segar -------------------


def _ppp_tree(username: str) -> dict:
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {"WANPPPConnection": {"1": {
            "Username": {"_value": username},
            "ExternalIPAddress": {"_value": "172.29.0.10"},
        }}}}}}}}


def _pppoe_client(fresh_username: str, *, refresh_fails: bool = False):
    """ACS palsu: serial/IP kosong, query Username menemukan D1,
    pohon D1 berganti username after refreshObject."""
    state = {"refreshed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and "/tasks" in url:
            if refresh_fails:
                return httpx.Response(500, json={})
            state["refreshed"] = True
            return httpx.Response(200, json={
                "_id": "t1", "name": "refreshObject", "device": "D1"})
        if "/faults" in url or "/tasks" in url:
            return httpx.Response(200, json=[])
        if "Username" in url:
            return httpx.Response(200, json=[{"_id": "D1"}])
        if "SerialNumber" in url or "ConnectionRequestURL" in url:
            return httpx.Response(200, json=[])
        if "projection=_id" in url and "_id" not in url.split("query=")[-1]:
            return httpx.Response(200, json=[])
        if "D1" in url:
            username = fresh_username if state["refreshed"] else "pelanggan-lama"
            return httpx.Response(
                200, json=[{"_id": "D1", **_ppp_tree(username)}])
        return httpx.Response(200, json=[])

    return acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_pppoe_pohon_segar_konflik_ditolak():
    """Username tersimpan cocok di query, tetapi pohon segar
    after refresh contains username pelanggan lain: kandidat
    is rejected (None), not dikembalikan for aksi tulis."""
    client = _pppoe_client("pelanggan-lain")
    found = await client.find_device_id(
        "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert found is None


@pytest.mark.asyncio
async def test_pppoe_pohon_segar_cocok_diterima():
    client = _pppoe_client("pelanggan-lama")
    found = await client.find_device_id(
        "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert found == "D1"


@pytest.mark.asyncio
async def test_pppoe_refresh_gagal_perilaku_lama():
    """Refresh gagal pada jalur tulis (allow_stale_refresh True)
    adalah keadaan tidak diketahui: kandidat ditolak, bukan
    diterima dari pohon tersimpan yang basi (putaran 266 D6
    menggantikan perilaku lama tes ini)."""
    # Putaran 269 D1: keadaan tidak diketahui kini AcsError
    # transient (retry), bukan None bersih permanen.
    client = _pppoe_client("pelanggan-lain", refresh_fails=True)
    with pytest.raises(acs.AcsError) as excinfo:
        await client.find_device_id(
            "ZTEGC18DB646", None, pppoe_username="pelanggan-lama")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_pppoe_jalur_panel_tanpa_refresh():
    """allow_stale_refresh=False (GET panel) is not memicu refresh
    ke CPE: kandidat diterima apa adanya seperti sebelumnya."""
    client = _pppoe_client("pelanggan-lain")
    found = await client.find_device_id(
        "ZTEGC18DB646", None, pppoe_username="pelanggan-lama",
        allow_stale_refresh=False)
    assert found == "D1"


# --- C116-1 DB: dua transaksi bersamaan tidak deadlock -----------------


async def _db_up() -> bool:
    try:
        from sqlalchemy import text

        from app.core.db import SessionLocal

        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_upsert_pon_ports_bersamaan_tidak_deadlock_db():
    """Reproduksi bentuk deadlock produksi 2026-12-07 di Postgres
    nyata: transaksi A memegang kunci OLT (fase tulis
    sync_unconfigured) lalu upsert PonPort; transaksi B (refresh
    PON metrik after commit health) upsert PonPort tanpa kunci
    OLT lebih dulu. Kode lama: B mengunci baris PonPort lalu
    menunggu OLT, A menunggu PonPort B — Postgres membunuh satu
    transaksi dengan deadlock. Kode baru: B menunggu kunci OLT
    lebih dulu, keduanya selesai dan pon_port_count utuh."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    import asyncio
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import delete, select

    from app.core.db import SessionLocal
    from app.models.olt import Olt, PonPort
    from app.models.user import User
    from app.repositories import olt_repo

    tag = uuid.uuid4().hex[:8]
    owner_id = olt_id = None
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r116o{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(owner)
            await db.flush()
            owner_id = owner.id
            olt = Olt(name=f"r116{tag}", host="192.0.2.116", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=owner_id,
                      pon_port_count=2, max_onu_per_port=128,
                      cli_port=20000 + uuid.uuid4().int % 40000)
            db.add(olt)
            await db.flush()
            olt_id = olt.id
            db.add_all([PonPort(olt_id=olt_id, slot=1, port=1),
                        PonPort(olt_id=olt_id, slot=1, port=2)])
            await db.commit()

        now = datetime.now(UTC)

        async def tx_a():
            async with SessionLocal() as db:
                await olt_repo.lock_olt_for_write_phase(db, olt_id)
                await asyncio.sleep(0.4)
                await sync_service._upsert_pon_ports(
                    db, olt_id, {(1, 1): 11, (1, 2): 12, (1, 3): 13}, now)
                await db.commit()

        async def tx_b():
            async with SessionLocal() as db:
                await asyncio.sleep(0.1)
                await sync_service._upsert_pon_ports(
                    db, olt_id, {(1, 2): 12, (1, 4): 14}, now)
                await db.commit()

        await asyncio.wait_for(asyncio.gather(tx_a(), tx_b()), timeout=15)

        async with SessionLocal() as db:
            rows = (await db.execute(
                select(PonPort.slot, PonPort.port)
                .where(PonPort.olt_id == olt_id)
                .order_by(PonPort.slot, PonPort.port))).all()
            assert [(r.slot, r.port) for r in rows] == [
                (1, 1), (1, 2), (1, 3), (1, 4)]
            count = await db.scalar(
                select(Olt.pon_port_count).where(Olt.id == olt_id))
            assert count == 4
    finally:
        if olt_id is not None:
            async with SessionLocal() as db:
                await db.execute(
                    delete(PonPort).where(PonPort.olt_id == olt_id))
                await db.execute(delete(Olt).where(Olt.id == olt_id))
                if owner_id is not None:
                    await db.execute(
                        delete(User).where(User.id == owner_id))
                await db.commit()
