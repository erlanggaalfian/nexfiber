"""Putaran 305 backend (rotasi C job/worker + D integrasi perangkat).

A305-1 (sisa 304, penyelarasan force): query `force` pada
GET /api/olts/{id}/interfaces masih bool longgar sehingga
force=1/yes/on lolos koersi Pydantic sebagai True dan membuka
sesi CLI baca live, bertentangan dengan kontrak bool query
ketat A304-5 di endpoint lain. Perbaikan: StrictBoolQuery
Literal "true"/"false" di batas router + parse_bool_query,
nilai asing dijawab 422 sebelum handler berjalan. Frontend
diselaraskan lapis frontend putaran ini (?force=true).
"""

from types import SimpleNamespace

import pytest

from app.repositories import job_repo


@pytest.fixture
def client305():
    from fastapi.testclient import TestClient

    from app.core.db import get_db
    from app.core.deps import get_current_user
    from app.main import app
    from app.services import olt_service

    calls = []

    async def _fake_db():
        yield SimpleNamespace()

    user = SimpleNamespace(
        id=1, username="op305", full_name="Op 305", role="superadmin",
        is_active=True, deleted_at=None, admin_id=None)

    from app.schemas.olt import InterfacesOut

    async def _fake_list_interfaces(db, olt_id, user, force=False):
        calls.append(force)
        return InterfacesOut(items=[])

    orig = olt_service.list_interfaces
    olt_service.list_interfaces = _fake_list_interfaces
    app.dependency_overrides[get_db] = _fake_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield TestClient(app, raise_server_exceptions=False), calls
    finally:
        olt_service.list_interfaces = orig
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("bad", ["1", "0", "yes", "on", "t", "y", "no", "TRUE", ""])
async def test_a305_1_force_asing_ditolak_422(client305, bad):
    client, calls = client305
    resp = client.get(f"/api/olts/7/interfaces?force={bad}")
    assert resp.status_code == 422
    assert calls == []


# ---------------------------------------------------------------- D305-1

@pytest.mark.parametrize("line", [
    "%Errors happened on port 1",
    "%Codex 123",
    "%there is nope",
    "%Errorx: bukan kode perangkat",
])
def test_d305_1_persen_tanpa_batas_kata_bukan_penolakan(line):
    # Cabang % is_error_output memakai startswith polos:
    # "%Errors..." dan "%Codex..." terjaring sebagai
    # penolakan %Error/%Code padahal docstring fungsi itu
    # sendiri mewajibkan kata sesudah pola bukan alfanumerik.
    # Baris data berawalan % yang bukan kode galat membuat
    # perintah baca/tulis dinilai ditolak deterministik.
    from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

    assert not is_error_output(line, ZTE_ERROR_PATTERNS)


@pytest.mark.parametrize("line", [
    "%Error 20202: Invalid input",
    "%Code 62391-GPONSRV : The entry is existed.",
    "%Error: 20202",
    "%Code 30: Writing is on, please wait for a moment",
    "%There is no such vlan",
    "% there is no",
    "ZXAN# %Error 30171: VPWS hanya menerima 1 AC",
])
def test_d305_1_bentuk_galat_persen_sah_tetap_tertangkap(line):
    from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

    assert is_error_output(line, ZTE_ERROR_PATTERNS)


# ---------------------------------------------------------------- C305-2

@pytest.mark.asyncio
async def test_c305_2_gerbang_save_tidak_teracuni_cap_masa_depan(monkeypatch):
    # Satu baris save sukses ber-finished_at masa depan menjadi
    # max selamanya: sukses normal berikutnya tidak menggeser
    # max itu dan save_config_due selalu menjawab jatuh tempo,
    # jadi `write` ke flash berulang tiap tick 5 menit.
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.user import User
    from app.services import olt_service
    from app.worker import schedules

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")

    async def fake_adv(_db):
        return {"auto_save_config_enabled": True,
                "auto_save_config_minutes": 60}

    monkeypatch.setattr(olt_service, "get_advanced_settings", fake_adv)
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"s_{tag}", full_name="s",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"s_{tag}", host="192.0.2.53", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=27000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        db.add_all([
            Job(job_type="save_olt_config", olt_id=olt.id,
                status="success", payload={}, priority=100,
                created_at=now + timedelta(days=1),
                finished_at=now + timedelta(days=1)),
            Job(job_type="save_olt_config", olt_id=olt.id,
                status="success", payload={}, priority=100,
                created_at=now - timedelta(minutes=1),
                finished_at=now - timedelta(minutes=1)),
        ])
        await db.commit()
        olt_id, user_id = olt.id, user.id
    try:
        targets = await schedules._enqueue_targets("save_olt_config")
        assert targets is not None
        _ids, covered = targets
        # Sukses semenit lalu menutup gerbang 60 menit; cap
        # masa depan tidak boleh membuka lagi.
        assert olt_id in covered
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()


# ---------------------------------------------------------------- C305-3

def test_c305_3_interval_sampler_satu_potret_boot():
    # Scheduler memakai interval boot sampai restart, delta
    # sampler membaca pengaturan segar: menurunkan interval
    # 60 ke 1 menyusutkan jendela _previous menjadi 240 detik
    # selagi sampel berjarak 60 menit, bps null semua.
    from app.services import onu_traffic_history_service as th

    try:
        assert th.set_boot_traffic_interval(
            {"traffic_sample_minutes": 60}) == 60
        assert th.effective_traffic_interval_minutes(
            {"traffic_sample_minutes": 1}) == 60
        assert th.max_delta_s_for(
            th.effective_traffic_interval_minutes(
                {"traffic_sample_minutes": 1})) == 60 * 240
    finally:
        th._boot_interval_minutes = None
    assert th.effective_traffic_interval_minutes(
        {"traffic_sample_minutes": 1}) == 1


# ---------------------------------------------------------------- C305-5

@pytest.mark.asyncio
async def test_c305_5_batal_menilai_bukti_dari_returning(monkeypatch):
    # Bacaan get_job melihat device_may_be_touched False,
    # tetapi percobaan yang berjalan di jendela bacaan-ke-
    # UPDATE menyentuh perangkat: baris RETURNING membawa
    # bukti terkini dan penanda divergensi wajib terpasang.
    from unittest.mock import AsyncMock, MagicMock

    from app.models.job import Job
    from app.models.user import User
    from app.services import job_service

    marks = []

    async def fake_mark(db, jobs, **kwargs):
        marks.append((jobs, kwargs))

    async def fake_fail_configuring(db, job):
        return None

    monkeypatch.setattr(job_repo, "_mark_exhausted_onu_effects", fake_mark)
    monkeypatch.setattr(job_repo, "fail_configuring_onu",
                        fake_fail_configuring)
    viewer = User(id=1, username="uji", full_name="Uji",
                  password_hash="x", role="superadmin")
    job = Job(id=21, job_type="set_attached_vlans", status="pending",
              olt_id=3, onu_id=7, created_by=1, attempts=0,
              device_may_be_touched=False, error_code=None)
    monkeypatch.setattr(job_service, "get_job",
                        AsyncMock(return_value=job))

    row = SimpleNamespace(device_may_be_touched=True, attempts=1,
                          error_code="JobTimeoutError")
    result = MagicMock(rowcount=1)
    result.first = MagicMock(return_value=row)
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()

    out = await job_service.cancel_job(db, 21, MagicMock(), viewer=viewer)
    assert out.status == "cancelled"
    assert len(marks) == 1
    assert marks[0][1]["write_action"] == "onu.write.cancelled_after_attempt"
    assert out.error_code == "JobTimeoutError"


# ---------------------------------------------------------------- C305-6

@pytest.mark.asyncio
async def test_c305_6_bulk_configured_prioritas_massal(monkeypatch):
    # Bulk Configured memakai prioritas satuan 100: aksi
    # satuan mendesak menunggu sisa bulk di tier muda klaim.
    # Bulk slot sudah 120 sejak putaran 257 C4.
    from unittest.mock import AsyncMock, MagicMock

    from app.models.user import User
    from app.services import job_service, onu_service

    captured = {}

    async def fake_enqueue(db, job_type, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id=99)

    target = SimpleNamespace(id=7, olt_id=3, config_state="success",
                             onu_index=1, pon_port_id=5)

    async def fake_targets(db, ordered, user):
        return {ordered[0]: target}, set()

    async def fake_olt_states(db, olt_ids):
        return {3: SimpleNamespace(is_active=True, deleted_at=None)}

    async def fake_validate(db, onu, job_type, payload, **kwargs):
        return None

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets",
                        fake_targets)
    monkeypatch.setattr(onu_service, "_olt_states", fake_olt_states)
    monkeypatch.setattr(onu_service, "_require_olt_state",
                        lambda states, olt_id: None)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate_values",
                        lambda **kwargs: None)
    monkeypatch.setattr(onu_service, "_validate_job_payload", fake_validate)
    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)

    db = MagicMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.expunge_all = MagicMock()
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    out = await onu_service.enqueue_bulk(
        db, ["ZTEGC1234567"], "reboot_onu", user, payload={})
    assert out[0]["job_id"] == 99
    assert captured.get("priority") == 120


# ---------------------------------------------------------------- C305-7

def test_c305_7_interval_trafik_string_ketat():
    from app.services import onu_traffic_history_service as th

    assert th.traffic_interval_minutes(
        {"traffic_sample_minutes": "1_0"}) == th.SAMPLE_INTERVAL_MINUTES
    assert th.traffic_interval_minutes(
        {"traffic_sample_minutes": "10"}) == 10


# ---------------------------------------------------------------- C305-1

def test_c305_1_sql_fifo_menilai_target_baris_onu():
    cond = job_repo._fifo_gate_condition()
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "authorize_onu" in sql
    assert "onus" in sql


@pytest.mark.asyncio
async def test_c305_1_authorize_tidak_menyalip_delete_vlan_tertunda():
    # delete_vlan tertunda untuk VLAN X, lalu authorize ONU
    # ber-vlan_id X berpayload kosong: cabang payload lama
    # tidak cocok, authorize terklaim lebih dulu dan
    # delete_vlan gagal permanen di recheck pemakaian.
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.models.vlan import Vlan

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"x_{tag}", full_name="x",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"x_{tag}", host="192.0.2.54", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=28000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        vlan = Vlan(olt_id=olt.id, vlan_id=777, name=f"v{tag}")
        db.add(vlan)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"X{tag}1", status="offline",
                  config_state="configuring", vlan_id=vlan.id)
        db.add(onu)
        await db.flush()
        tua = Job(job_type="delete_vlan", olt_id=olt.id, onu_id=None,
                  status="pending", payload={"vlan_db_id": vlan.id},
                  priority=100, run_after=now + timedelta(minutes=5))
        baru = Job(job_type="authorize_onu", olt_id=olt.id, onu_id=onu.id,
                   status="pending", payload={}, priority=100,
                   run_after=now - timedelta(minutes=1))
        db.add_all([tua, baru])
        await db.commit()
        olt_id, user_id = olt.id, user.id
        tua_id, baru_id, vlan_row_id = tua.id, baru.id, vlan.id
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs({tua_id, baru_id})
    try:
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-fifo305")
            assert claimed is None or claimed.id not in (tua_id, baru_id)
            await db.rollback()
        async with SessionLocal() as db:
            tua = await db.get(Job, tua_id)
            tua.status = "success"
            tua.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-fifo305")
            assert claimed is not None and claimed.id == baru_id
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_row_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- C305-4

def test_c305_4_sql_tahanan_zombie_menilai_saudara():
    from datetime import UTC, datetime

    cond = job_repo._onu_zombie_hold_condition(datetime.now(UTC))
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "serial_number" in sql
    assert "host" in sql


@pytest.mark.asyncio
async def test_c305_4_kandidat_acs_saudara_tertahan_zombie():
    # Dua baris OLT seperangkat fisik: zombie tulis CLI baris
    # A, kandidat ACS baris B untuk ONU fisik yang sama
    # (serial sama, baris Onu beda) harus tertahan jendela
    # zombie; kandidat serial lain tidak tertahan.
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete, text

    from app.core.db import SessionLocal, engine
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User

    async def _db_up():
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    cli_port = 29000 + int(tag, 16) % 9000
    async with SessionLocal() as db:
        user = User(username=f"z_{tag}", full_name="z",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olts = []
        for suffix in ("a", "b"):
            olt = Olt(name=f"z{suffix}_{tag}", host="192.0.2.55",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=user.id, pon_port_count=8,
                      cli_port=cli_port)
            db.add(olt)
            await db.flush()
            olts.append(olt)
            if suffix == "a":
                # Dua baris aktif seperangkat tidak bisa hidup
                # bersamaan: indeks unik parsial (host, cli_port)
                # hanya mengecualikan baris ter-soft-delete.
                # Saudara seperangkat di produksi adalah baris
                # lama yang terhapus lalu dibuat ulang (315 F3);
                # zombie-nya milik baris lama, kandidatnya milik
                # baris pengganti.
                olt.deleted_at = now
                olt.is_active = False
                await db.flush()
        onus = []
        for olt in olts:
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"Z{tag}9", status="online",
                      config_state="success")
            db.add(onu)
            await db.flush()
            onus.append(onu)
        zombie = Job(job_type="set_onu_vlan", olt_id=olts[0].id,
                     onu_id=onus[0].id, status="failed",
                     payload={"vlan_id": 5}, priority=100,
                     error_code="JobTimeoutError",
                     finished_at=now - timedelta(seconds=30),
                     created_at=now - timedelta(minutes=2))
        kandidat = Job(job_type="tr069_set_params", olt_id=olts[1].id,
                       onu_id=onus[1].id, status="pending",
                       payload={"section": "wifi"}, priority=100,
                       run_after=now - timedelta(minutes=1))
        db.add_all([zombie, kandidat])
        await db.commit()
        olt_ids = [o.id for o in olts]
        user_id, kandidat_id = user.id, kandidat.id
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs({kandidat_id})
    try:
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-zombie305")
            assert claimed is None or claimed.id != kandidat_id
            await db.rollback()
        async with SessionLocal() as db:
            zombie = (await db.execute(
                Job.__table__.select().where(
                    Job.olt_id == olt_ids[0],
                    Job.error_code == "JobTimeoutError"))).first()
            await db.execute(
                Job.__table__.update()
                .where(Job.id == zombie.id)
                .values(finished_at=datetime.now(UTC)
                        - timedelta(seconds=400)))
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-zombie305")
            assert claimed is not None and claimed.id == kandidat_id
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            await db.execute(
                delete(PonPort).where(PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- D305-2

class _Cli305:
    def __init__(self):
        self.sent: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send_command(self, command):
        self.sent.append(command)
        return ""

    async def show(self, command, read_timeout=None):
        self.sent.append(command)
        if command.startswith("show running-config interface"):
            name = command.rsplit(" ", 1)[-1]
            return (f"interface {name}\n switchport mode trunk\n"
                    f" switchport default vlan 1\n exit\n")
        return "Writing configuration into flash....[OK]"


def _driver305(cli=None):
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)
    if cli is not None:
        driver._open_cli = lambda: cli
    return driver


@pytest.mark.asyncio
async def test_d305_2_tabrakan_kanonis_mode_berbeda_ditolak():
    # Dua ejaan port yang sama runtuh ke satu nama kanonis:
    # dict comprehension lama memilih mode terakhir diam-diam.
    from app.drivers.errors import CommandValidationError

    cli = _Cli305()
    with pytest.raises(CommandValidationError):
        await _driver305(cli).set_vlan_ports(
            100, {"gei-1/5/1": "tagged", "gei_1/5/1": "untagged"})
    assert cli.sent == []


@pytest.mark.asyncio
async def test_d305_2_ejaan_sama_mode_sama_dedupe_dan_cabut_dedupe():
    cli = _Cli305()
    result = await _driver305(cli).set_vlan_ports(
        100, {"gei-1/5/1": "tagged", "GEI_1/5/1": "tagged"},
        removed_ports=("gei-1/5/2", "gei_1/5/2"))
    assert result.success
    assert cli.sent.count("switchport vlan 100 tag") == 1
    assert cli.sent.count("no switchport vlan 100") == 1


# ---------------------------------------------------------------- D305-3

def test_d305_3_lanjutan_bergeser_satu_spasi_tipe_tidak_terbaca():
    from app.drivers.zte_c320 import _parse_onu_baseinfo

    row = "gpon-onu_1/6/1:3    ONU-type-et sn      SN:TEST00000003"
    col = row.index("ONU-type-et")
    aligned = _parse_onu_baseinfo(
        row + "\n" + " " * col + "h-4-pots-2-catv-0\n")
    assert aligned[(6, 1, 3)] == (
        "TEST00000003", "ONU-type-eth-4-pots-2-catv-0")
    shifted = _parse_onu_baseinfo(
        row + "\n" + " " * (col + 1) + "h-4-pots-2-catv-0\n")
    # Fragmen induk tidak boleh tersimpan sebagai tipe utuh;
    # serial tetap ter-resolve.
    assert shifted[(6, 1, 3)] == ("TEST00000003", None)
    plain = _parse_onu_baseinfo(row + "\n")
    assert plain[(6, 1, 3)] == ("TEST00000003", "ONU-type-et")


# ---------------------------------------------------------------- D305-4

@pytest.mark.asyncio
async def test_d305_4_verifikasi_nama_terpotong_gagal_jujur(monkeypatch):
    from app.drivers.types import DriverResult

    drv = _driver305()
    sent = DriverResult(success=True, raw_command="name X", raw_output="")
    states = {
        "terpotong": (
            "interface gpon-onu_1/6/1:3\n"
            " name NamaPelanggan\n description Rumah\n!\n"),
        "utuh": (
            "interface gpon-onu_1/6/1:3\n"
            " name NamaPelangganPanjang\n description Rumah\n!\n"),
        "kosong": "",
    }
    expected = {"name": "NamaPelangganPanjang", "description": "Rumah"}

    async def verify(state_text):
        async def fake_state(_cli, _iface):
            return state_text

        monkeypatch.setattr(drv, "_read_onu_state", fake_state)
        return await drv._verify_onu_text_fields(
            object(), "gpon-onu_1/6/1:3", (6, 1, 3), expected, sent)

    truncated = await verify(states["terpotong"])
    assert not truncated.success
    assert truncated.transient is False
    assert (await verify(states["utuh"])).success
    unreadable = await verify(states["kosong"])
    assert not unreadable.success
    assert unreadable.transient is True


@pytest.mark.asyncio
async def test_d305_4_modify_nama_terpotong_tidak_sukses(monkeypatch):
    from app.drivers.types import DriverResult, ModifyRequest

    drv = _driver305()
    cli = _Cli305()
    monkeypatch.setattr(drv, "_open_cli", lambda: cli)
    reads = [
        "interface gpon-onu_1/6/1:3\n name Lama\n!\n",
        "interface gpon-onu_1/6/1:3\n name NamaBaru\n!\n",
    ]

    async def fake_state(_cli, _iface):
        return reads.pop(0)

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands),
                            raw_output="")

    monkeypatch.setattr(drv, "_read_onu_state", fake_state)
    monkeypatch.setattr(drv, "_send_config", fake_send)
    result = await drv.modify(ModifyRequest(
        slot=6, port=1, onu_id=3, name="NamaBaruPanjang"))
    assert not result.success
    assert result.transient is False


# ---------------------------------------------------------------- D305-5

@pytest.mark.asyncio
async def test_d305_5_digit_unicode_bukan_pengukuran():
    from app.drivers import onu_report
    from app.drivers.zte_c320 import _parse_processor, _pct

    drv = _driver305()

    async def walk_unicode(_oid):
        return [("1.3.6.1.4.1.3902.1.1", "٤٥")]

    drv._snmp = SimpleNamespace(bulkwalk=walk_unicode)
    assert await drv._snmp_temperature_c() is None

    async def walk_ascii(_oid):
        return [("1.3.6.1.4.1.3902.1.1", "45")]

    drv._snmp = SimpleNamespace(bulkwalk=walk_ascii)
    assert await drv._snmp_temperature_c() == 45.0

    assert _pct("٥٠%") is None
    assert _parse_processor("1 1 6 ٥٠% 10% 10% 1024 20%\n") == {}
    assert _parse_processor("1 1 6 50% 10% 10% 1024 20%\n") == {
        6: (50.0, 20.0)}
    assert onu_report._speed_cell("١٠٠") == "--"
    assert onu_report._speed_cell("100") == "100"


# ---------------------------------------------------------------- D305-6

def test_d305_6_ringkasan_vlan_rusak_tidak_mengaku_lengkap():
    from app.drivers.zte_c320 import _parse_vlan_summary

    assert _parse_vlan_summary("1,2-3-4,5") == []
    assert _parse_vlan_summary("1,2,3\n4,5x,6") == []
    assert _parse_vlan_summary(
        "All created vlan num: ٣\n1,2,3") == []
    assert _parse_vlan_summary(
        "All created vlan num: 3\n1,2,3") == [1, 2, 3]
    assert _parse_vlan_summary("1,3-5") == [1, 3, 4, 5]


# ---------------------------------------------------------------- D305-7

@pytest.mark.asyncio
async def test_d305_7_katalog_profil_nama_tidak_sah_terhitung():
    from app.drivers.zte_c320 import (
        OID_TCONT_PROFILE_MAX_KBPS,
        OID_TCONT_PROFILE_NAME,
    )

    drv = _driver305()
    name_rows = [(f"{OID_TCONT_PROFILE_NAME}.1", "PAKET-10M"),
                 (f"{OID_TCONT_PROFILE_NAME}.2", "PAKET 20M")]
    kbps_rows = [(f"{OID_TCONT_PROFILE_MAX_KBPS}.1", 10000),
                 (f"{OID_TCONT_PROFILE_MAX_KBPS}.2", 20000)]

    async def fake_walk(oid):
        return name_rows if oid == OID_TCONT_PROFILE_NAME else kbps_rows

    drv._snmp = SimpleNamespace(bulkwalk=fake_walk)
    names, profiles, invalid_rows = await drv._snmp_profile_catalog(
        OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload")
    assert names == {"1": "PAKET-10M"}
    assert [p.name for p in profiles] == ["PAKET-10M"]
    assert invalid_rows == 1


@pytest.mark.asyncio
async def test_d305_7_penanda_katalog_parsial_di_hasil_sinkron():
    from datetime import UTC, datetime

    from app.drivers.types import OltProvisioning
    from app.services.onboarding_sync import _provisioning_from_snmp

    class _Result:
        def __iter__(self):
            return iter([])

        def scalars(self):
            return []

        def all(self):
            return []

    class _Db:
        async def execute(self, _stmt):
            return _Result()

    provisioning = OltProvisioning(
        profiles=[], onus=[],
        profile_catalog_invalid_rows={"upload": 2, "download": 0})
    stats = await _provisioning_from_snmp(
        _Db(), SimpleNamespace(id=1), provisioning, [],
        datetime.now(UTC))
    assert stats["profile_catalog_invalid_rows_upload"] == 2
    assert stats["profile_catalog_invalid_rows_download"] == 0
    assert stats["profile_catalog_incomplete"] is True


async def test_a305_1_force_true_false_diteruskan(client305):
    client, calls = client305
    resp = client.get("/api/olts/7/interfaces?force=true")
    assert resp.status_code == 200
    resp = client.get("/api/olts/7/interfaces?force=false")
    assert resp.status_code == 200
    resp = client.get("/api/olts/7/interfaces")
    assert resp.status_code == 200
    assert calls == [True, False, False]
