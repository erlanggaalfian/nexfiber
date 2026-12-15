"""Putaran 72 (E kinerja + F tes).

E-72-1: jendela watermark scrub housekeeping. Tanpa batas bawah,
kedua loop scrub mengevaluasi saringan JSONB atas seluruh job
terminal lebih tua dari cutoff on setiap jalan per jam, dan
payload polos (sengaja is not ditandai, semantik putaran 56)
dievaluasi ulang sampai retensi 180 hari. Watermark membatasi
pemindaian ke finished_at di (watermark - 7 hari, cutoff] tanpa
mengubah semantik penandaan/hitungan putaran 56.

E-72-2: enqueue_many_onu for reboot massal PON/slot: loop
enqueue() per ONU mengulang kunci OLT + probe pasangan +
savepoint INSERT sekitar 9 statement per ONU; jalur massal
mempertahankan semantiknya dalam statement konstan.

E-72-3: pencarian device TR-069 satu query $or per fase (bukan
6-19 GET berurutan), raw terverifikasi dipakai ulang pemanggil,
panel is not memicu refresh device basi, dan panel menyimpan id
terverifikasi supaya buka berikutnya mengambil jalur cepat.

E-72-4: heartbeat job is not menaikkan updated_at, jadi job
running is not terkirim ulang ke semua klien SSE tiap-minute time limit.

E-72-5: baca-balik update_pon_port mengagregat satu PON (bukan
semua PON OLT), daftar OLT dan Detail OLT only contains kolom
yang dibaca, sync_status membaca dua kolom identitas.

Tes DB mengikuti pola _db_up: skip jujur bila Postgres tidak
terjangkau.
"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.setting import Setting
from app.models.user import User
from app.repositories import job_repo, olt_repo
from app.schemas.olt import OltOut
from app.services import genieacs_service as acs
from app.services import housekeeping_service as hk
from app.services import job_service, tr069_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ------------------------------------------------- unit: watermark murni

def test_scrub_lower_bound_tanpa_watermark_pindai_penuh():
    assert hk._scrub_lower_bound(None) is None


def test_scrub_lower_bound_tumpang_tindih_tujuh_hari():
    watermark = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert hk._scrub_lower_bound(watermark) == watermark - timedelta(days=7)
    assert hk.SCRUB_WINDOW_OVERLAP == timedelta(days=7)


def test_parse_scrub_watermark_bentuk_sah():
    parsed = hk._parse_scrub_watermark(
        {"finished_before": "2026-12-05T12:00:00+00:00"})
    assert parsed == datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("value", [
    None,
    "not dict",
    {},
    {"finished_before": 12345},
    {"finished_before": "bukan-tanggal"},
    {"finished_before": "2026-12-05T12:00:00"},  # tanpa zone: tidak dipercaya
])
def test_parse_scrub_watermark_rusak_jatuh_ke_pindai_penuh(value):
    assert hk._parse_scrub_watermark(value) is None


# ------------------------------------------------- DB: jendela scrub

async def _seed(db, tag: str) -> tuple[User, Olt]:
    user = User(username=f"r72_{tag}", full_name=tag, password_hash="x",
                role="admin")
    db.add(user)
    await db.flush()
    olt = Olt(name=f"r72_{tag}", host="192.0.2.72", vendor="zte",
              model="C320", cli_username="x", cli_password_enc=b"x",
              snmp_community_enc=b"x", owner_id=user.id,
              pon_port_count=16,
              cli_port=20000 + int(tag, 16) % 40000)
    db.add(olt)
    await db.flush()
    return user, olt


async def _clear_watermark(db) -> None:
    await db.execute(delete(Setting).where(
        Setting.key == hk.SCRUB_WATERMARK_KEY))
    await db.commit()


@pytest.mark.asyncio
async def test_scrub_jendela_watermark_dan_semantik_putaran56():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    recent = now - timedelta(hours=2)
    ancient = now - timedelta(days=30)
    async with SessionLocal() as db:
        await _clear_watermark(db)
        user, olt = await _seed(db, tag)
        secret_recent = Job(
            job_type="authorize_onu", olt_id=olt.id, status="success",
            run_after=recent, finished_at=recent,
            payload={"fields": {"pppoe_password": "rahasia123"},
                     "vlan_id": 100})
        plain_recent = Job(
            job_type="sync_onu_status", olt_id=olt.id, status="success",
            run_after=recent, finished_at=recent, payload={"vlan_id": 100})
        secret_ancient = Job(
            job_type="authorize_onu", olt_id=olt.id, status="success",
            run_after=ancient, finished_at=ancient,
            payload={"fields": {"pppoe_password": "kuno456"}})
        result_recent = Job(
            job_type="read_onu_running_config", olt_id=olt.id,
            status="success", run_after=recent, finished_at=recent,
            payload={}, result={"running_config": "rahasia", "view": "running"})
        db.add_all([secret_recent, plain_recent, secret_ancient,
                    result_recent])
        await db.commit()
        ids = {"user": user.id, "olt": olt.id,
               "jobs": [secret_recent.id, plain_recent.id,
                        secret_ancient.id, result_recent.id]}
    try:
        # Jalan pertama tanpa watermark: pindai penuh, semua ter-scrub.
        async with SessionLocal() as db:
            scrubbed = await hk.scrub_sensitive_job_results(db)
        assert scrubbed >= 3
        async with SessionLocal() as db:
            secret_recent = await db.get(Job, ids["jobs"][0])
            plain_recent = await db.get(Job, ids["jobs"][1])
            secret_ancient = await db.get(Job, ids["jobs"][2])
            result_recent = await db.get(Job, ids["jobs"][3])
            assert secret_recent.payload["fields"]["pppoe_password"] is None
            assert secret_recent.payload["sensitive_scrubbed"] is True
            # Semantik putaran 56 dipertahankan: payload polos tidak
            # ditandai dan tidak diubah.
            assert "sensitive_scrubbed" not in plain_recent.payload
            assert plain_recent.payload == {"vlan_id": 100}
            assert secret_ancient.payload["fields"]["pppoe_password"] is None
            assert "running_config" not in (result_recent.result or {})
            assert result_recent.result.get("view") == "running"
            watermark = await hk._load_scrub_watermark(db)
            assert watermark is not None
            assert abs((watermark - (now - timedelta(hours=1)))
                       .total_seconds()) < 120

        # Job rahasia baru ber-finished_at jauh di belakang jendela
        # (hanya mungkin dari sisipan uji/migrasi: finished_at
        # produksi selalu ~sekarang): jalan berjendela melewatkannya,
        # membuktikan pemindaian benar-benar terbatas jendela.
        async with SessionLocal() as db:
            late_ancient = Job(
                job_type="authorize_onu", olt_id=ids["olt"],
                status="success", run_after=ancient, finished_at=ancient,
                payload={"fields": {"pppoe_password": "terlambat789"}})
            db.add(late_ancient)
            await db.commit()
            ids["jobs"].append(late_ancient.id)
        async with SessionLocal() as db:
            await hk.scrub_sensitive_job_results(db)
        async with SessionLocal() as db:
            late_ancient = await db.get(Job, ids["jobs"][4])
            assert late_ancient.payload["fields"]["pppoe_password"] \
                == "terlambat789"

        # Watermark dihapus (jalan pertama / baris hilang): pindai
        # penuh menyusul dan membersihkannya.
        async with SessionLocal() as db:
            await _clear_watermark(db)
            await hk.scrub_sensitive_job_results(db)
        async with SessionLocal() as db:
            late_ancient = await db.get(Job, ids["jobs"][4])
            assert late_ancient.payload["fields"]["pppoe_password"] is None
            assert late_ancient.payload["sensitive_scrubbed"] is True
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids["jobs"])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await _clear_watermark(db)
            await db.commit()


@pytest.mark.asyncio
async def test_scrub_watermark_rusak_jatuh_ke_pindai_penuh():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    ancient = datetime.now(UTC) - timedelta(days=30)
    async with SessionLocal() as db:
        await _clear_watermark(db)
        db.add(Setting(key=hk.SCRUB_WATERMARK_KEY,
                       value={"finished_before": "rusak"}))
        user, olt = await _seed(db, tag)
        secret_ancient = Job(
            job_type="authorize_onu", olt_id=olt.id, status="success",
            run_after=ancient, finished_at=ancient,
            payload={"fields": {"pppoe_password": "kuno456"}})
        db.add(secret_ancient)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "jobs": [secret_ancient.id]}
    try:
        async with SessionLocal() as db:
            await hk.scrub_sensitive_job_results(db)
        async with SessionLocal() as db:
            secret_ancient = await db.get(Job, ids["jobs"][0])
            assert secret_ancient.payload["fields"]["pppoe_password"] is None
            # Watermark rusak diganti watermark sah sesudah jalan tuntas.
            assert await hk._load_scrub_watermark(db) is not None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids["jobs"])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await _clear_watermark(db)
            await db.commit()


# ------------------------------------------------- E-72-2: enqueue massal

async def _seed_olt_pon_onus(db, tag: str, count: int = 3):
    user, olt = await _seed(db, tag)
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    onus = []
    for i in range(count):
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                  serial_number=f"R72{tag.upper()}{i}",
                  config_state="success", status="online")
        db.add(onu)
        onus.append(onu)
    await db.flush()
    return user, olt, pon, onus


@pytest.mark.asyncio
async def test_enqueue_many_onu_satu_insert_dan_lewati_aktif():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt, pon, onus = await _seed_olt_pon_onus(db, tag)
        # ONU kedua sudah punya job reboot aktif: harus dilewati.
        active = Job(job_type="reboot_onu", olt_id=olt.id,
                     onu_id=onus[1].id, status="pending",
                     run_after=datetime.now(UTC), max_attempts=1)
        db.add(active)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "pon": pon.id,
               "onus": [o.id for o in onus], "jobs": [active.id]}
    try:
        inserts: list[str] = []

        def _count_insert(conn, cursor, statement, parameters, context,
                          executemany):
            if statement.lstrip().upper().startswith("INSERT INTO JOBS"):
                inserts.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute",
                     _count_insert)
        try:
            async with SessionLocal() as db:
                job_ids = await job_service.enqueue_many_onu(
                    db, "reboot_onu", olt_id=ids["olt"],
                    onu_ids=[ids["onus"][0], ids["onus"][1],
                             ids["onus"][2], ids["onus"][0]],
                    created_by=ids["user"])
                await db.commit()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute",
                         _count_insert)
        # Satu INSERT untuk seluruh batch, bukan satu per ONU.
        assert len(inserts) == 1
        assert len(job_ids) == 2
        ids["jobs"] += job_ids
        async with SessionLocal() as db:
            jobs = (await db.execute(select(Job).where(
                Job.id.in_(job_ids)).order_by(Job.id))).scalars().all()
            assert [j.onu_id for j in jobs] == [ids["onus"][0], ids["onus"][2]]
            # Reboot dipaksa satu percobaan seperti enqueue satuan.
            assert all(j.max_attempts == 1 for j in jobs)
            assert all(j.status == "pending" for j in jobs)
            assert all(j.created_by == ids["user"] for j in jobs)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids["jobs"])))
            await db.execute(delete(Onu).where(Onu.id.in_(ids["onus"])))
            await db.execute(delete(PonPort).where(PonPort.id == ids["pon"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


@pytest.mark.asyncio
async def test_enqueue_many_onu_pasangan_menyimpang_gagal_total():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt, pon, onus = await _seed_olt_pon_onus(db, tag, count=1)
        other = Olt(name=f"r72_{tag}_b", host="192.0.2.73", vendor="zte",
                    model="C320", cli_username="x", cli_password_enc=b"x",
                    snmp_community_enc=b"x", owner_id=user.id,
                    pon_port_count=16,
                    cli_port=20001 + int(tag, 16) % 40000)
        db.add(other)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "other": other.id,
               "pon": pon.id, "onus": [onus[0].id]}
    try:
        async with SessionLocal() as db:
            with pytest.raises(ValidationAppError):
                await job_service.enqueue_many_onu(
                    db, "reboot_onu", olt_id=ids["other"],
                    onu_ids=ids["onus"], created_by=ids["user"])
            await db.rollback()
            with pytest.raises(ValidationAppError):
                await job_service.enqueue_many_onu(
                    db, "reboot_onu", olt_id=ids["olt"],
                    onu_ids=[999999999], created_by=ids["user"])
            await db.rollback()
            # Tidak ada job yang terantre dari kedua kegagalan.
            assert await db.scalar(select(Job.id).where(
                Job.onu_id == ids["onus"][0])) is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids["onus"])))
            await db.execute(delete(PonPort).where(PonPort.id == ids["pon"]))
            await db.execute(delete(Olt).where(
                Olt.id.in_([ids["olt"], ids["other"]])))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


@pytest.mark.asyncio
async def test_enqueue_many_onu_olt_nonaktif_konflik():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt, pon, onus = await _seed_olt_pon_onus(db, tag, count=1)
        olt.is_active = False
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "pon": pon.id,
               "onus": [onus[0].id]}
    try:
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await job_service.enqueue_many_onu(
                    db, "reboot_onu", olt_id=ids["olt"],
                    onu_ids=ids["onus"], created_by=ids["user"])
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids["onus"])))
            await db.execute(delete(PonPort).where(PonPort.id == ids["pon"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------- E-72-4: heartbeat SSE

@pytest.mark.asyncio
async def test_refresh_lock_tidak_menaikkan_updated_at():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    started = datetime.now(UTC) - timedelta(minutes=5)
    async with SessionLocal() as db:
        user, olt = await _seed(db, tag)
        job = Job(job_type="sync_onu_status", olt_id=olt.id,
                  status="running", run_after=started,
                  started_at=started, locked_at=started,
                  locked_by="r72")
        db.add(job)
        await db.commit()
        await db.refresh(job)
        ids = {"user": user.id, "olt": olt.id, "jobs": [job.id]}
        before_updated = job.updated_at
    try:
        async with SessionLocal() as db:
            await job_repo.refresh_lock(db, ids["jobs"][0],
                                        started_at=started)
            await db.commit()
        async with SessionLocal() as db:
            job = await db.get(Job, ids["jobs"][0])
            assert job.locked_at > started
            # Kunci stream SSE (id, updated_at) tidak berubah:
            # heartbeat tidak mengirim ulang job ini ke klien.
            assert job.updated_at == before_updated
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids["jobs"])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------- E-72-5: baca ringan OLT

@pytest.mark.asyncio
async def test_pon_port_row_paritas_list_pon_ports():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt, pon, onus = await _seed_olt_pon_onus(db, tag, count=3)
        onus[0].rx_power_dbm = -20.0
        onus[1].rx_power_dbm = -22.0
        onus[1].status = "los"
        onus[2].rx_power_dbm = None
        empty_pon = PonPort(olt_id=olt.id, slot=1, port=2)
        db.add(empty_pon)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id,
               "pons": [pon.id, empty_pon.id],
               "onus": [o.id for o in onus]}
    try:
        async with SessionLocal() as db:
            listed = await olt_repo.list_pon_ports(db, ids["olt"])
            single = await olt_repo.pon_port_row(db, ids["olt"], 1, 1)
            empty = await olt_repo.pon_port_row(db, ids["olt"], 1, 2)
            missing = await olt_repo.pon_port_row(db, ids["olt"], 9, 9)
        assert single is not None and empty is not None
        assert missing is None
        by_id = {row[0].id: row for row in listed}
        for row in (single, empty):
            listed_row = by_id[row[0].id]
            assert row[1:] == listed_row[1:]
        assert single[1] == 3 and single[2] == 2
        assert single[3] == pytest.approx(-21.0)
        assert empty[1] == 0 and empty[3] is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids["onus"])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids["pons"])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


@pytest.mark.asyncio
async def test_list_active_hanya_kolom_olt_out():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt = await _seed(db, tag)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id}
    try:
        async with SessionLocal() as db:
            rows = (await olt_repo.list_active_with_total(
                db, None, limit=5000, offset=0))[0]
            mine = [o for o in rows if o.id == ids["olt"]]
            assert len(mine) == 1
            out = OltOut.model_validate(mine[0])
            assert out.name == f"r72_{tag}"
            # Kolom berat tidak ikut termuat: mengaksesnya tanpa
            # refresh akan memicu lazy-load; unloaded membuktikan
            # load_only bekerja (kredensial tidak ditarik daftar).
            from sqlalchemy import inspect as sa_inspect

            unloaded = sa_inspect(mine[0]).unloaded
            assert "cli_password_enc" in unloaded
            assert "cards" in unloaded
            assert "settings" in unloaded
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


@pytest.mark.asyncio
async def test_get_active_identity_scope_dan_404():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt = await _seed(db, tag)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id}
    try:
        async with SessionLocal() as db:
            identity = await olt_repo.get_active_identity(
                db, ids["olt"], None)
            assert identity is not None and identity[0] == ids["olt"]
            assert identity[1] is not None
            # Di luar scope: None (404 di service), sama seperti get_olt.
            assert await olt_repo.get_active_identity(
                db, ids["olt"], []) is None
            assert await olt_repo.get_active_identity(
                db, 999999999, None) is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------- E-72-3: pencarian TR-069

def _acs_client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_find_device_serial_satu_query_gabungan():
    """Fase serial: satu query $or for kedua akar + kandidat,
    not get_device(serial) + query per kandidat per akar."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "SerialNumber" in url:
            return httpx.Response(200, json=[{"_id": "00259E-HG8145V5-48575443AB12"}])
        if "00259E" in url:
            return httpx.Response(200, json=[{
                "_id": "00259E-HG8145V5-48575443AB12",
                "InternetGatewayDevice": {
                    "DeviceInfo": {"SerialNumber": {"_value": "48575443AB12"}},
                },
            }])
        return httpx.Response(200, json=[])

    client = _acs_client(handler)
    found = await client.find_device_id("HWTCAB12")
    assert found == "00259E-HG8145V5-48575443AB12"
    # Raw terverifikasi termemo: pemanggil tidak get_device ulang.
    raw = client.verified_raw(found)
    assert raw is not None and raw["_id"] == found
    serial_queries = [u for u in calls if "SerialNumber" in u]
    assert len(serial_queries) == 1
    # Query gabungan memuat kedua bentuk serial dan kedua akar.
    assert "48575443AB12" in serial_queries[0]
    assert "HWTCAB12" in serial_queries[0]
    # Total: 1 query serial + 1 verifikasi pohon.
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_find_device_tidak_ketemu_lima_query():
    """Kasus is not ketemu: serial 1 + suffix 1 + IP 1 + PPPoE 1,
    tanpa cabang refresh basi bila dimatikan jalur panel."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json=[])

    found = await _acs_client(handler).find_device_id(
        "ZTEGC18DB646", "10.0.0.5", pppoe_username="pelanggan1",
        allow_stale_refresh=False)
    assert found is None
    assert len(calls) == 4
    assert not any("tasks" in u for u in calls)


@pytest.mark.asyncio
async def test_find_device_pppoe_satu_query_gabungan():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if request.method == "POST" and "/tasks" in url:
            # Refresh tereksekusi (200) supaya bukti PPPoE segar
            # terbukti (putaran 266 D6).
            return httpx.Response(200, json={
                "_id": "t1", "name": "refreshObject",
                "device": "D476EA-F660-ZTENQCPG2G19054"})
        if "/faults" in url or "/tasks" in url:
            return httpx.Response(200, json=[])
        if "Username" in url:
            return httpx.Response(200, json=[{"_id": "D476EA-F660-ZTENQCPG2G19054"}])
        if "D476EA-F660-ZTENQCPG2G19054" in url:
            return httpx.Response(200, json=[{
                "_id": "D476EA-F660-ZTENQCPG2G19054",
                "InternetGatewayDevice": {"WANDevice": {"1": {
                    "WANConnectionDevice": {"1": {
                        "WANPPPConnection": {"1": {
                            "Username": {"_value": "pelanggan1"}}}}}}}}}])
        return httpx.Response(200, json=[])

    client = _acs_client(handler)
    found = await client.find_device_id(
        "ZTEGC18DB646", pppoe_username="pelanggan1")
    assert found == "D476EA-F660-ZTENQCPG2G19054"
    # Pohon segar cocok sesudah refresh: dimemo sebagai bukti.
    assert client.verified_raw(found) is not None
    username_queries = [u for u in calls if "Username" in u]
    assert len(username_queries) == 1


@pytest.mark.asyncio
async def test_onu_detail_menyimpan_id_terverifikasi(monkeypatch):
    """Panel menyimpan genieacs_device_id hasil resolusi supaya
    buka berikutnya mengambil jalur id tersimpan (satu GET)."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user, olt, pon, onus = await _seed_olt_pon_onus(db, tag, count=1)
        onus[0].config_method = "tr069"
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "pon": pon.id,
               "onus": [onus[0].id]}
        serial = onus[0].serial_number

    device = {
        "_id": "00259E-HG8145V5-TESTDEV1",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": serial}},
        },
    }
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "SerialNumber" in str(request.url):
            return httpx.Response(200, json=[{"_id": device["_id"]}])
        if "00259E" in str(request.url):
            return httpx.Response(200, json=[device])
        return httpx.Response(200, json=[])

    client = _acs_client(handler)

    async def _fake_client(db):
        return client

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    try:
        async with SessionLocal() as db:
            user = await db.get(User, ids["user"])
            out = await tr069_service.onu_detail(db, ids["onus"][0], user)
            assert out["device"] is not None
            assert out["acs_error"] is None
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids["onus"][0])
            assert onu.genieacs_device_id == device["_id"]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids["onus"])))
            await db.execute(delete(PonPort).where(PonPort.id == ids["pon"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()
