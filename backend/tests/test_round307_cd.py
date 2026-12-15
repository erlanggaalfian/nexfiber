"""Putaran 307 lapis D: digit Unicode bukan pengukuran, timeout
raksasa menjadi DriverError, sensor payload menutup rahasia
tertanam string dan tripel parameterValues."""

import pytest

from app.core.exceptions import DriverError
from app.drivers import onu_report
from app.drivers.transport.output import (
    require_prompt_delay,
    require_timeout,
)
from app.services.job_service import scrub_payload_secrets


# D307-1: _DBM_NUMBER_RE memakai \d yang menerima digit
# desimal Unicode; float() menerimanya sebagai pengukuran
# sehingga token rusak "-٢٢.11" tersimpan sebagai Rx.
def test_d307_1_dbm_unicode_digits_not_measurement():
    assert onu_report.dbm_float("-٢٢.11", "rx") is None
    assert onu_report.dbm_float("+٣.5", "tx") is None
    assert onu_report.dbm_float("-٢٢.١١", "rx") is None
    assert onu_report._attenuation_float("١٢.5") is None
    # Bentuk sah ASCII tidak berubah.
    assert onu_report.dbm_float("-22.11", "rx") == -22.11
    assert onu_report.dbm_float("-22.106(dbm)", "rx") == -22.11
    assert onu_report.dbm_float("+3.5", "tx") == 3.5
    assert onu_report._attenuation_float("12.5") == 12.5


def test_d307_1_attenuation_token_unicode_rejected():
    # Jalur kandidat atenuasi: token berdigit Unicode tidak
    # menjadi nilai atenuasi laporan.
    reading = onu_report.parse_attenuation(
        "down Rx: -٢٢.11 Tx: 3.5\nup Rx: -20.5 Tx: 2.5")
    assert reading.rx is None
    assert reading.olt_tx == 3.5
    assert reading.olt_rx == -20.5
    assert reading.tx == 2.5


# D307-2: _snmp_first_float float() polos menerima notasi
# ilmiah, digit Unicode, dan garis bawah dari agen rusak.
def test_d307_2_snmp_first_float_strict_decimal():
    import asyncio

    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver.__new__(ZteC320Driver)

    async def run(raw):
        async def fake_bulkwalk(oid):
            return [(oid + ".1", raw)]

        driver._snmp = type("S", (), {"bulkwalk": staticmethod(fake_bulkwalk)})()
        return await driver._snmp_first_float("1.3.6.1.4.1.1")

    for bad in ("1e2", "٥٠", "1_0", "nan", "inf", True, "abc", ""):
        assert asyncio.run(run(bad)) is None, bad
    assert asyncio.run(run("42.5")) == 42.5
    assert asyncio.run(run("-3")) == -3.0
    assert asyncio.run(run(7)) == 7.0


# D307-3: int raksasa meledakkan float() sebagai
# OverflowError mentah, bukan DriverError kontrak transport.
def test_d307_3_giant_int_timeout_is_driver_error():
    with pytest.raises(DriverError):
        require_timeout(10 ** 400)
    with pytest.raises(DriverError):
        require_prompt_delay(10 ** 400)
    with pytest.raises(DriverError):
        require_timeout(-(10 ** 400))
    assert require_timeout(120) == 120.0
    assert require_prompt_delay(1) == 1.0


# D307-4: sensor payload hanya menyensor kunci rahasia;
# rahasia tertanam di string berkunci bukan rahasia dan
# tripel [path, value, type] lolos ke JobOut dan scrub
# permanen menandainya ter-scrub padahal bertahan.
def test_d307_4_payload_string_secret_redacted():
    out = scrub_payload_secrets(
        {"command": "pppoe 1 nat enable user bob password s3cretpass"})
    assert "s3cretpass" not in out["command"]
    out = scrub_payload_secrets({"note": "password=s3cretpass"})
    assert "s3cretpass" not in out["note"]
    out = scrub_payload_secrets(
        {"steps": [{"command": "snmp-server community s3cretcomm rw"}]})
    assert "s3cretcomm" not in out["steps"][0]["command"]


def test_d307_4_payload_triple_secret_censored():
    out = scrub_payload_secrets({"items": [
        ["InternetGatewayDevice.X.Password", "s3cretpass", "xsd:string"],
        ["InternetGatewayDevice.X.SSID", "Cafe", "xsd:string"],
    ]})
    assert out["items"][0][1] is None
    assert out["items"][0][0] == "InternetGatewayDevice.X.Password"
    assert out["items"][1][1] == "Cafe"


def test_d307_4_payload_plain_strings_preserved():
    payload = {
        "fields": {"ssid": "Rumah Budi", "wan_mode": "pppoe",
                   "pppoe_password": "s3cretpass"},
        "paths": ["InternetGatewayDevice.LANDevice.1."
                  "WLANConfiguration.1.SSID"],
        "items": [{"path": "InternetGatewayDevice.X.SSID",
                   "value": "Cafe"}],
    }
    out = scrub_payload_secrets(payload)
    assert out["fields"]["ssid"] == "Rumah Budi"
    assert out["fields"]["wan_mode"] == "pppoe"
    assert out["fields"]["pppoe_password"] is None
    assert out["paths"] == payload["paths"]
    assert out["items"][0]["value"] == "Cafe"


# ---------------------------------------------------------------- C307-1

def test_c307_1_sql_tahanan_zombie_menilai_cap_sinkron():
    from datetime import UTC, datetime

    from app.repositories import job_repo

    cond = job_repo._onu_zombie_hold_condition(datetime.now(UTC))
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    # Cap zombie tulis sinkron dinilai lewat kunci settings
    # cli_write_zombie (putaran 307 C1): tahanan lama hanya
    # menilai baris Job ber-error_code zombie.
    assert "cli_write_zombie" in sql
    assert "settings" in sql


async def _db_up_307():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_c307_1_kandidat_acs_tertahan_cap_zombie_sinkron():
    # Cap zombie tulis sinkron aktif: kandidat ACS pengubah
    # perangkat tidak terklaim; cap menua keluar jendela:
    # kandidat terklaim.
    import time
    import uuid
    from datetime import UTC, datetime, timedelta

    from conftest import park_foreign_pending_jobs, purge_test_graph, unpark_pending_jobs

    from app.core.db import SessionLocal, _cli_write_zombie_key, device_key, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.setting import Setting
    from app.models.user import User
    from app.repositories import job_repo

    if not await _db_up_307():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    cli_port = 30000 + int(tag, 16) % 9000
    ids = {}
    cap_key = None
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"w307_{tag}", full_name="w",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"w307_{tag}", host="192.0.2.57",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=8,
                      cli_port=cli_port)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"W{tag}1", status="online",
                      config_state="success")
            db.add(onu)
            await db.flush()
            kandidat = Job(job_type="tr069_set_params", olt_id=olt.id,
                           onu_id=onu.id, status="pending",
                           payload={"section": "wifi"}, priority=100,
                           run_after=now - timedelta(minutes=1))
            db.add(kandidat)
            cap_key = _cli_write_zombie_key(device_key(
                "192.0.2.57", olt.id, cli_port, olt.snmp_port))
            db.add(Setting(key=cap_key,
                           value={"zombie_epoch": time.time()}))
            await db.commit()
            ids = {"user": user.id, "olt": olt.id}
            kandidat_id = kandidat.id
        parked = await park_foreign_pending_jobs({kandidat_id})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-307c1")
            assert claimed is None or claimed.id != kandidat_id
            await db.rollback()
        async with SessionLocal() as db:
            row = await db.get(Setting, cap_key)
            row.value = {"zombie_epoch": time.time() - 400}
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-307c1")
            assert claimed is not None and claimed.id == kandidat_id
            await db.rollback()
    finally:
        if cap_key is not None:
            async with SessionLocal() as db:
                row = await db.get(Setting, cap_key)
                if row is not None:
                    await db.delete(row)
                    await db.commit()
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- C307-2

@pytest.mark.asyncio
@pytest.mark.parametrize("job_type", ["authorize_onu", "tr069_set_params"])
async def test_c307_2_recheck_zombie_sesudah_klaim(monkeypatch, job_type):
    # Cap zombie lahir sesudah klaim: handler tidak jalan,
    # job kembali pending tanpa attempts terhitung.
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.repositories import job_repo
    from app.worker import main as worker_main

    job = SimpleNamespace(
        id=307, job_type=job_type, status="running",
        attempts=1, max_attempts=3, olt_id=31,
        started_at=__import__("datetime").datetime.now(
            __import__("datetime").UTC),
        finished_at=None, duration_ms=None, error_message=None,
        error_code=None, locked_at=None, locked_by=None,
        run_after=None, result=None, created_by=None, onu_id=77,
        created_at=None, first_claimed_at=None,
        handler_started_at=None, payload={},
        device_may_be_touched=False,
    )
    olt = SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host="192.0.2.1", cli_port=22, snmp_port=161)
    onu = SimpleNamespace(id=77, olt_id=31, deleted_at=None)

    class _Db:
        async def get(self, model, _id, populate_existing=False, **_kw):
            name = getattr(model, "__name__", "")
            return {"Job": job, "Olt": olt, "Onu": onu}.get(name)

        async def scalar(self, *_a, **_kw):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def flush(self):
            return None

        async def execute(self, stmt, *_a, **_kw):
            if "onus.olt_id" in str(stmt):
                # Recheck pasangan (onu_id, olt_id) worker satu
                # kolom (putaran 589): jawab baris olt_id fixture.
                return SimpleNamespace(
                    first=lambda: (onu.olt_id,), rowcount=1)
            if getattr(stmt, "is_update", False):
                if job.status != "running":
                    return SimpleNamespace(rowcount=0)
                for column, value in stmt._values.items():
                    setattr(job, column.key,
                            getattr(value, "value", value))
                return SimpleNamespace(rowcount=1)
            return SimpleNamespace(rowcount=0)

    db = _Db()

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def ok_lock(*_a, **_kw):
        yield True

    handler_calls = []

    async def fake_execute(*_a, **_kw):
        handler_calls.append(True)

    async def zombie_active(*_a, **_kw):
        return True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker_main, "onu_write_lock", ok_lock)
    monkeypatch.setattr(worker_main, "olt_cli_lock", ok_lock)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(
        job_repo, "timeout_zombie_write_active", zombie_active)
    worker_main._cli_sessions.clear()

    await worker_main.run_job(job.id, job.olt_id)
    assert handler_calls == []
    assert job.status == "pending"
    assert job.attempts == 0
    assert job.error_code is None


# ---------------------------------------------------------------- C307-3

def test_c307_3_sql_fifo_menilai_target_manajemen_dan_wan():
    from app.repositories import job_repo

    cond = job_repo._fifo_gate_condition()
    sql = str(cond.compile(compile_kwargs={"literal_binds": True}))
    assert "management" in sql
    assert "voipmng" in sql
    assert "wan_vlan" in sql
    assert "create_vlan" in sql


@pytest.mark.asyncio
async def test_c307_3_authorize_tidak_menyalip_create_vlan_manajemen():
    import uuid
    from datetime import UTC, datetime, timedelta

    from conftest import park_foreign_pending_jobs, purge_test_graph, unpark_pending_jobs

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.models.vlan import Vlan
    from app.repositories import job_repo

    if not await _db_up_307():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    parked = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"f307_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f307_{tag}", host="192.0.2.58",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=8,
                      cli_port=31000 + int(tag, 16) % 9000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            mgmt = Vlan(olt_id=olt.id, vlan_id=100, name=f"m{tag}",
                        type="management")
            wan = Vlan(olt_id=olt.id, vlan_id=888, name=f"w{tag}")
            db.add_all([mgmt, wan])
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"F{tag}1", status="offline",
                      config_state="configuring", vlan_id=wan.id)
            db.add(onu)
            await db.flush()
            tua = Job(job_type="create_vlan", olt_id=olt.id,
                      onu_id=None, status="pending",
                      payload={"vlan_db_id": mgmt.id}, priority=100,
                      run_after=now + timedelta(minutes=5))
            baru = Job(job_type="authorize_onu", olt_id=olt.id,
                       onu_id=onu.id, status="pending", payload={},
                       priority=100,
                       run_after=now - timedelta(minutes=1))
            mode = Job(job_type="onu_mode", olt_id=olt.id,
                       onu_id=onu.id, status="pending",
                       payload={"onu_mode": "routing",
                                "wan_mode": "pppoe", "wan_vlan": 888},
                       priority=100,
                       run_after=now - timedelta(minutes=1))
            db.add_all([tua, baru, mode])
            await db.commit()
            ids = {"user": user.id, "olt": olt.id}
            tua_id, baru_id, mode_id = tua.id, baru.id, mode.id
        parked = await park_foreign_pending_jobs(
            {tua_id, baru_id, mode_id})
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-307c3")
            assert claimed is None or claimed.id not in (baru_id, mode_id)
            await db.rollback()
        async with SessionLocal() as db:
            tua = await db.get(Job, tua_id)
            tua.status = "success"
            tua.finished_at = datetime.now(UTC)
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "uji-307c3")
            assert claimed is not None and claimed.id == baru_id
            await db.rollback()
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await unpark_pending_jobs(parked)
        await engine.dispose()


# ---------------------------------------------------------------- C307-4

@pytest.mark.asyncio
async def test_c307_4_cooling_cleanup_cap_masa_depan_tidak_menahan():
    import uuid
    from datetime import UTC, datetime, timedelta

    from conftest import purge_test_graph
    from sqlalchemy import select

    from app.core.db import SessionLocal, engine
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services.housekeeping_service import sweep_orphan_acs_cleanups

    if not await _db_up_307():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    device_id = f"dev307-{tag}"
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"h307_{tag}", full_name="h",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"h307_{tag}", host="192.0.2.59",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=8,
                      cli_port=32000 + int(tag, 16) % 9000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"H{tag}1", status="offline",
                      config_state="success")
            db.add(onu)
            await db.flush()
            onu.deleted_at = now
            onu.genieacs_device_id = device_id
            failed = Job(
                job_type="tr069_delete_device", olt_id=olt.id,
                onu_id=None, status="failed",
                payload={"cleanup_device_id": device_id,
                         "cleanup_onu_id": onu.id},
                run_after=now, created_by=user.id,
                finished_at=now + timedelta(days=30))
            db.add(failed)
            await db.commit()
            ids = {"user": user.id, "olt": olt.id}
            failed_id = failed.id
        async with SessionLocal() as db:
            queued = await sweep_orphan_acs_cleanups(db, now=now)
            assert queued >= 1
            fresh = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.status == "pending",
                    Job.payload["cleanup_device_id"].astext
                    == device_id))).scalars().all()
            assert len(fresh) == 1
        # Kegagalan yang baru saja tercatat tetap mendinginkan:
        # sapuan berikutnya tidak mengantre duplikat selagi
        # cleanup segar pending (aktif) — dan sesudah cleanup
        # segar gagal baru saja, jeda menahan antre ulang.
        async with SessionLocal() as db:
            fresh_job = (await db.execute(
                select(Job).where(
                    Job.job_type == "tr069_delete_device",
                    Job.status == "pending",
                    Job.payload["cleanup_device_id"].astext
                    == device_id))).scalars().first()
            fresh_job.status = "failed"
            fresh_job.finished_at = now - timedelta(minutes=5)
            await db.commit()
        async with SessionLocal() as db:
            queued = await sweep_orphan_acs_cleanups(db, now=now)
            assert queued == 0
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])
        await engine.dispose()


# D307-5 (auditor D D307-4): _leave_config hanya menyimpan
# keluaran exit TERAKHIR. Galat telat perintah terakhir yang
# mendarat di exit pertama (prompt masih (config) hilang dari
# penilaian dan jejak audit -> sukses palsu; dan cabang exit
# tidak mengenal toleransi 63845 cabang per-perintah ->
# gagal permanen palsu pada ONT tanpa UNI itu.
class _QueueCli:
    """CLI palsu jalur prompt: keluaran per perintah antrean."""

    def __init__(self, outputs: dict[str, list[str]]):
        self.outputs = {k: list(v) for k, v in outputs.items()}
        self.sent: list[str] = []

    async def send_command_prompt(self, command: str) -> str:
        self.sent.append(command)
        queue = self.outputs.get(command)
        if queue:
            return queue.pop(0)
        return "OLT(config)#"

    async def send_command(self, command: str) -> str:
        return await self.send_command_prompt(command)


def _driver307():
    from app.drivers.zte_c320 import ZteC320Driver

    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)


@pytest.mark.asyncio
async def test_d307_5_late_error_in_first_exit_not_false_success():
    cli = _QueueCli({
        "configure terminal": ["OLT(config)#"],
        "dhcp-ip ethuni 1": ["OLT(config-pon-onu-mng)#"],
        "exit": [
            "%Error 20202: Invalid input detected\nOLT(config)#",
            "OLT#",
        ],
    })
    result = await _driver307()._send_config(
        cli, ["dhcp-ip ethuni 1"], persist=True)
    assert result.success is False
    assert "write" not in cli.sent
    # Jejak audit memuat keluaran exit antara, bukan hanya
    # exit terakhir yang bersih.
    assert "%Error 20202" in result.raw_output


@pytest.mark.asyncio
async def test_d307_5_uni_absent_in_exit_output_tolerated():
    cli = _QueueCli({
        "configure terminal": ["OLT(config)#"],
        "dhcp-ip ethuni 3": ["OLT(config-pon-onu-mng)#"],
        "exit": [
            "%Code 63845-GPONRM : UNI does not exist\nOLT#",
        ],
    })
    result = await _driver307()._send_config(
        cli, ["dhcp-ip ethuni 3"], persist=False,
        unsupported_ok=frozenset({"dhcp-ip ethuni 3"}))
    assert result.success is True


# D307-6 (auditor D D307-5): pola strict flow/gemport/
# vlan-filter memakai \d sehingga baris berdigit Unicode
# cocok pola strict sekaligus shaped: tidak pernah
# berkonflik, terbaca "flow 1 tidak ada", sinkron
# mengosongkan wan_vlan karangan.
def test_d307_6_unicode_flow_line_unreadable_not_absent():
    assert onu_report.flow1_unreadable(
        " flow ١ pri 1 vlan 200") is True
    assert onu_report.flow1_unreadable(
        " flow 1 pri ١ vlan 200") is True
    flows, conflicted = onu_report._flow_vlan_map(
        " flow ١ pri 1 vlan 200")
    assert flows == {}
    assert conflicted == {1}
    # Bentuk sehat ASCII tidak berubah.
    assert onu_report.flow1_unreadable(
        " flow 1 pri 1 vlan 200") is False
    flows, conflicted = onu_report._flow_vlan_map(
        " flow 1 pri 1 vlan 200")
    assert flows == {1: 200}
    assert conflicted == set()


def test_d307_6_unicode_gemport_and_vlanfilter_conflicted():
    keys = onu_report._shaped_unresolved_keys(
        " gemport ١ flow 1",
        onu_report._GEM_FLOW_SHAPED_RE, onu_report._GEM_FLOW_RE)
    assert keys == {1}
    vmap, vconf = onu_report._vlanfilter_vlan_map(
        " vlan-filter iphost 1 pri 1 vlan ٢٠٠")
    assert vmap == {}
    assert vconf == {1}


def test_d307_6_wan_vlan_position_unreadable():
    from app.drivers.zte_c320 import _wan_vlan_unreadable_positions

    output = ("pon-onu-mng gpon-onu_1/2/3:4\n"
              "  flow ١ pri 1 vlan 200\n"
              "  gemport 1 flow 1\n"
              "!\n")
    assert _wan_vlan_unreadable_positions(output) == {(2, 3, 4)}


def test_d307_6_unicode_iface_line_unresolved():
    from app.drivers.zte_c320 import _IFACE_SHAPED_PAIRS

    shaped, strict = _IFACE_SHAPED_PAIRS[0]
    assert onu_report.has_shaped_unresolved_line(
        " tcont ١ profile P1", shaped, strict) is True
    assert onu_report.has_shaped_unresolved_line(
        " tcont 1 profile P1", shaped, strict) is False


# D307-7 (auditor D D307-6): bentuk menempel %Error20202: /
# %Code63953- lolos deteksi penolakan karena batas kata
# 305 D1 menolak digit tepat sesudah error/code.
def test_d307_7_glued_error_code_detected():
    from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

    assert is_error_output(
        "%Error20202: Something odd happened",
        ZTE_ERROR_PATTERNS) is True
    assert is_error_output(
        "%Code63953-GPONRM : Flow does not exist.",
        ZTE_ERROR_PATTERNS) is True
    assert is_error_output(
        "Error20202: Something odd happened",
        ZTE_ERROR_PATTERNS) is True
    # Bentuk bukan-penolakan 305 D1 tetap lolos.
    assert is_error_output(
        "%Errors happened during sync", ZTE_ERROR_PATTERNS) is False
    assert is_error_output(
        "%Codex reference table", ZTE_ERROR_PATTERNS) is False
    assert is_error_output(
        "Error20202x is a label", ZTE_ERROR_PATTERNS) is False
    # Bentuk ber-spasi lama tidak berubah.
    assert is_error_output(
        "%Error 20202: Invalid input detected",
        ZTE_ERROR_PATTERNS) is True
