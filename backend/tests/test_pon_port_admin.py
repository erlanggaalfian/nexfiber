"""Admin port PON: parser stanza/show dan status SNMP ifAdminStatus.

Fixture stanza dan show interface meniru keluaran nyata WNG C320
port 1/2/10 dan TGR C300 port 1/5/1 (uji live 2026-12-09:
shutdown lalu no shutdown, port tanpa ONU, keadaan akhir dipulihkan).
"""
from app.drivers.zte_c320 import (
    _parse_pon_admin_states,
    parse_pon_admin_stanza,
    parse_pon_oper_state,
)

STANZA_AKTIF = """show running-config interface gpon-olt_1/2/10
Building configuration...
interface gpon-olt_1/2/10
  no shutdown
  linktrap disable
!
end
OLT_32O_WNG#"""

STANZA_NONAKTIF = """show running-config interface gpon-olt_1/2/10
Building configuration...
interface gpon-olt_1/2/10
  shutdown
  linktrap disable
!
end
OLT_32O_WNG#"""

SHOW_AKTIF = """gpon-olt_1/2/10 is activate,line protocol is down.
  The port is activate."""

SHOW_NONAKTIF = """gpon-olt_1/2/10 is deactivate,line protocol is down.
  The port is deactivate."""


def test_parse_pon_admin_stanza_aktif():
    assert parse_pon_admin_stanza(STANZA_AKTIF) is True


def test_parse_pon_admin_stanza_nonaktif():
    assert parse_pon_admin_stanza(STANZA_NONAKTIF) is False


def test_parse_pon_admin_stanza_tanpa_baris_shutdown_tidak_diketahui():
    assert parse_pon_admin_stanza("interface gpon-olt_1/2/10\n  linktrap disable\n") is None
    assert parse_pon_admin_stanza("") is None


def test_parse_pon_admin_stanza_bertentangan_tidak_diketahui():
    rusak = "interface gpon-olt_1/2/10\n  shutdown\n  no shutdown\n"
    assert parse_pon_admin_stanza(rusak) is None


def test_parse_pon_oper_state():
    assert parse_pon_oper_state(SHOW_AKTIF) == "down"
    assert parse_pon_oper_state(SHOW_NONAKTIF) == "down"
    assert parse_pon_oper_state("gpon-olt_1/2/1 is activate,line protocol is up.") == "up"
    assert parse_pon_oper_state("keluaran aneh") is None


IFNAME = [
    ("1.3.6.1.2.1.31.1.1.1.1.285278721", "gpon_1/2/1"),
    ("1.3.6.1.2.1.31.1.1.1.1.285278722", "gpon_1/2/2"),
    ("1.3.6.1.2.1.31.1.1.1.1.285278723", "gpon_1/2/3"),
]

ADMIN = [
    ("1.3.6.1.2.1.2.2.1.7.285278721", "1"),
    ("1.3.6.1.2.1.2.2.1.7.285278722", "down(2)"),
    ("1.3.6.1.2.1.2.2.1.7.285278723", "testing(3)"),
]


def test_parse_pon_admin_states():
    # testing(3) ditandai None (303 D6): keadaan admin tidak
    # diketahui jujur dan refresh menulis NULL, bukan keadaan
    # lama yang bertahan sebagai fakta basi.
    assert _parse_pon_admin_states(IFNAME, ADMIN) == {
        (2, 1): "enabled", (2, 2): "disabled", (2, 3): None}


def test_parse_pon_admin_states_walk_kosong():
    assert _parse_pon_admin_states([], []) == {}
    assert _parse_pon_admin_states(IFNAME, []) == {}


from app.drivers.zte_c320 import ZteC320Driver


class _FakeCli:
    def __init__(self, outputs):
        self.outputs = outputs
        self.sent = []

    async def send_command(self, command):
        self.sent.append(command)
        default = "Writing configuration into flash....[OK]" if command == "write" else ""
        return self.outputs.get(command, default)


class _Ctx:
    def __init__(self, cli):
        self.cli = cli

    async def __aenter__(self):
        return self.cli

    async def __aexit__(self, *_exc):
        return False


def _driver(cli):
    driver = ZteC320Driver(host="192.0.2.1", cli_username="u", cli_password="p",
                           cli_protocol="ssh", cli_port=22, snmp_community="c",
                           snmp_port=161)
    driver._open_cli = lambda: _Ctx(cli)  # type: ignore[method-assign]
    return driver


async def test_set_pon_admin_nonaktif_terbukti_dari_bacaan_ulang():
    cli = _FakeCli({
        "show running-config interface gpon-olt_1/2/10": STANZA_NONAKTIF,
        "show interface gpon-olt_1/2/10": SHOW_NONAKTIF,
    })
    result = await _driver(cli).set_pon_admin(2, 10, False)
    assert result.success is True
    assert "shutdown" in cli.sent
    assert "no shutdown" not in cli.sent
    assert cli.sent.index("write") < cli.sent.index(
        "show running-config interface gpon-olt_1/2/10")
    assert "oper down" in result.message


async def test_set_pon_admin_aktif_terbukti_dari_bacaan_ulang():
    cli = _FakeCli({
        "show running-config interface gpon-olt_1/2/10": STANZA_AKTIF,
        "show interface gpon-olt_1/2/10": SHOW_AKTIF,
    })
    result = await _driver(cli).set_pon_admin(2, 10, True)
    assert result.success is True
    assert "no shutdown" in cli.sent


async def test_set_pon_admin_bacaan_ulang_tidak_cocok_gagal_jujur():
    # Device menerima perintah tetapi stanza stays active:
    # sukses tidak boleh dikarang.
    cli = _FakeCli({
        "show running-config interface gpon-olt_1/2/10": STANZA_AKTIF,
        "show interface gpon-olt_1/2/10": SHOW_AKTIF,
    })
    result = await _driver(cli).set_pon_admin(2, 10, False)
    assert result.success is False
    assert "not proven" in result.message


async def test_set_pon_admin_enabled_bukan_boolean_ditolak():
    import pytest

    from app.drivers.errors import CommandValidationError

    with pytest.raises(CommandValidationError):
        await _driver(_FakeCli({})).set_pon_admin(2, 10, "false")  # type: ignore[arg-type]


# --- Layanan: enqueue dan handler job pon_port_admin (DB) ---

import uuid

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.drivers.types import DriverResult
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.user import User
from app.services import olt_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _fixture(db):
    tag = uuid.uuid4().hex[:8]
    owner = User(username=f"t_{tag}_o", full_name="o", password_hash="x",
                 role="admin")
    db.add(owner)
    await db.flush()
    olt = Olt(name=f"t_{tag}_olt", host="192.0.2.1", vendor="zte",
              model="C320", cli_username="x", cli_password_enc=b"x",
              snmp_community_enc=b"x", owner_id=owner.id,
              pon_port_count=16, cli_port=21000 + int(tag, 16) % 9000)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=2, port=10, oper_state="up",
                  admin_state="enabled")
    db.add(pon)
    await db.commit()
    return owner, olt, pon


async def _cleanup(owner_id, olt_id):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt_id))
        await db.execute(delete(Job).where(Job.olt_id == olt_id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == owner_id))
        await db.commit()


class _FakeDriver:
    def __init__(self, success=True):
        self.success = success
        self.calls = []

    async def set_pon_admin(self, slot, port, enabled):
        self.calls.append((slot, port, enabled))
        if not self.success:
            return DriverResult(success=False, raw_command="shutdown",
                                raw_output="%Error 20206",
                                message="perintah ditolak")
        oper = "down" if not enabled else "up"
        return DriverResult(
            success=True, raw_command="shutdown",
            raw_output=f"gpon-olt_1/{slot}/{port} is "
                       f"{'activate' if enabled else 'deactivate'},"
                       f"line protocol is {oper}.",
            message=f"oper {oper}")


async def test_enqueue_pon_admin_membuat_job_dan_log():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with SessionLocal() as db:
        owner, olt, pon = await _fixture(db)
        owner_id, olt_id, pon_id = owner.id, olt.id, pon.id
        job_id = await olt_service.set_pon_admin(db, olt_id, 2, 10, False, owner, confirm=True)
    try:
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job is not None and job.job_type == "pon_port_admin"
            assert job.payload == {"pon_port_id": pon_id, "enabled": False}
            logs = (await db.execute(
                select(ActivityLog.action).where(
                    ActivityLog.olt_id == olt_id))).scalars().all()
            assert "olt.pon_admin" in logs
    finally:
        await _cleanup(owner_id, olt_id)


async def test_enqueue_pon_admin_enabled_bukan_boolean_ditolak():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with SessionLocal() as db:
        owner, olt, pon = await _fixture(db)
        owner_id, olt_id = owner.id, olt.id
        with pytest.raises(ValidationAppError):
            await olt_service.set_pon_admin(db, olt_id, 2, 10, "false", owner)  # type: ignore[arg-type]
        await db.rollback()
    await _cleanup(owner_id, olt_id)


async def test_push_pon_admin_sukses_menulis_keadaan_terbukti():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with SessionLocal() as db:
        owner, olt, pon = await _fixture(db)
        owner_id, olt_id, pon_id = owner.id, olt.id, pon.id
        job_id = await olt_service.set_pon_admin(db, olt_id, 2, 10, False, owner, confirm=True)
        job = await db.get(Job, job_id)
        driver = _FakeDriver()
        out = await olt_service.push_pon_admin(db, job, driver)
        await db.commit()
        assert driver.calls == [(2, 10, False)]
        assert out["enabled"] is False and out["oper_state"] == "down"
    try:
        async with SessionLocal() as db:
            pon = await db.get(PonPort, pon_id)
            assert pon.admin_state == "disabled"
            assert pon.oper_state == "down"
    finally:
        await _cleanup(owner_id, olt_id)


async def test_push_pon_admin_gagal_tidak_mengubah_baris():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with SessionLocal() as db:
        owner, olt, pon = await _fixture(db)
        owner_id, olt_id, pon_id = owner.id, olt.id, pon.id
        job_id = await olt_service.set_pon_admin(db, olt_id, 2, 10, False, owner, confirm=True)
        job = await db.get(Job, job_id)
        with pytest.raises(Exception):
            await olt_service.push_pon_admin(db, job, _FakeDriver(success=False))
        await db.rollback()
    try:
        async with SessionLocal() as db:
            pon = await db.get(PonPort, pon_id)
            assert pon.admin_state == "enabled"
            assert pon.oper_state == "up"
    finally:
        await _cleanup(owner_id, olt_id)
