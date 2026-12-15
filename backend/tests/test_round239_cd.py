"""Putaran 239 backend (rotasi C job/worker + D integrasi device).

C239-1: fase tulis sinkron (aksi langsung API run_action dan probe
        community) yang dibatalkan di tengah CLI melepas kunci
        advisory tulis selagi thread transport-nya masih bisa
        mengirim perintah, dan is not punya baris job
        JobTimeoutError yang menahan penulis berikutnya (jendela
        179 C1 only menutup jalur job). Klaim job tulis
        berikutnya dan aksi langsung lain membuka sesi config
        kedua di tengah thread zombie. Perbaikan: cap zombie per
        device di settings (db.stamp_cli_write_zombie, ditulis
        ter-shield saat pembatalan/timeout mentah fase CLI tulis
        sinkron), diValue predikat klaim _write_busy_condition
        dan probe timeout_zombie_write_active selama jendela
        thread yang sama, dua sisi seperti 203 C3.

D239-1: verify_onu_serial menjawab "absent" tanpa bukti
        kelengkapan tabel baseinfo. Akuntansi shaped lama hanya
        menghitung baris berbentuk gpon-onu_<rack>/<slot>/<port>:
        <id> on PON target: sisa potongan after baris terakhir
        ("gpon-onu_1/6" tanpa titik dua), penanda pager --More--,
        sampah after baris terakhir, dan baris PON lain yang
        is not terparse semuanya lolos sebagai tabel utuh, sehingga
        tabel yang terpotong sebelum posisi target terbaca
        "posisi kosong" dan hapus idempoten menyimpulkan selesai.
        Perbaikan: akuntansi per baris after header — pemisah,
        baris terparse, lanjutan wrap tipe, prompt; baris lain
        apa pun berarti "unverified".

D239-2: putusan verify_onu_serial di luar kontrak driver
        (ok/absent/mismatch/unverified/legacy) lolos gerbang
        tulis seolah "ok" di _require_position_serial dan jalur
        hapus replace/move. Putusan tak dikenal kini
        "unverified" jujur.
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import DriverError
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# ------------------------------------------------------------------- C239-1

def test_jendela_cap_zombie_dua_sisi():
    from app.core.db import cli_write_zombie_epoch_active

    now = 1_800_000_000.0
    assert cli_write_zombie_epoch_active(now - 10, now) is True
    # Jendela cap 300 detik mengikuti jendela thread job
    # (putaran 260 C3; sebelumnya 180).
    assert cli_write_zombie_epoch_active(now - 200, now) is True
    assert cli_write_zombie_epoch_active(now - 301, now) is False
    # Cap masa depan jauh bukan bukti thread hidup (203 C3).
    assert cli_write_zombie_epoch_active(now + 10_000, now) is False
    assert cli_write_zombie_epoch_active(now + 10, now) is True
    # Cap korup menjawab not active, bukan meledak.
    for corrupt in (None, "kemarin", True, {}, []):
        assert cli_write_zombie_epoch_active(corrupt, now) is False


class _StampSession:
    def __init__(self, value):
        self.value = value
        self.params = []

    async def scalar(self, stmt, *args, **kwargs):
        self.params.append(args[0] if args else kwargs)
        return self.value


async def test_cap_zombie_terbaca_dari_settings():
    from app.core.db import _cli_write_zombie_key, cli_write_zombie_active

    now = time.time()
    session = _StampSession({"zombie_epoch": now - 5})
    assert await cli_write_zombie_active(session, "192.0.2.1:23/161") is True
    # Kunci settings rumus hash dkey yang sama dengan penulis cap.
    assert session.params[-1] == {
        "k": _cli_write_zombie_key("192.0.2.1:23/161")}
    assert await cli_write_zombie_active(
        _StampSession({"zombie_epoch": now - 9999}), "x") is False
    assert await cli_write_zombie_active(_StampSession(None), "x") is False
    assert await cli_write_zombie_active(
        _StampSession({"zombie_epoch": "rusak"}), "x") is False


async def test_cap_zombie_bertahan_pembatalan_pemanggil(monkeypatch):
    """Penulisan cap berjalan di latar ter-shield: request yang
    dibatalkan selagi cap ditulis is not ikut membunuhnya."""
    from app.core import db as core_db

    gate = asyncio.Event()
    recorded = {}

    class _Conn:
        async def execute(self, stmt, params):
            await gate.wait()
            recorded.update(params)

    class _Begin:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *_args):
            return False

    class _Engine:
        def begin(self):
            return _Begin()

    monkeypatch.setattr(core_db, "engine", _Engine())
    task = asyncio.ensure_future(
        core_db.stamp_cli_write_zombie("192.0.2.1:23/161"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    for _ in range(100):
        if recorded:
            break
        await asyncio.sleep(0.01)
    assert recorded.get("k") == core_db._cli_write_zombie_key(
        "192.0.2.1:23/161")


def test_klaim_memuat_cap_zombie_sinkron():
    now = datetime(2026, 12, 9, 17, 0, tzinfo=UTC)
    sql = _compiled(select(Job.id).where(
        job_repo._write_busy_condition(now)))
    assert "cli_write_zombie:" in sql
    assert "sha256" in sql
    assert "zombie_epoch" in sql
    # Jendela dua sisi dari epoch cap.
    assert ">" in sql and "<" in sql


class _ProbeDb:
    """scalar pertama = probe baris job, berikutnya = settings."""

    def __init__(self, stamp_value):
        self.stamp_value = stamp_value
        self.calls = 0

    async def scalar(self, stmt, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return None
        return self.stamp_value


async def test_probe_zombie_melihat_cap_sinkron():
    now = datetime.now(UTC)
    db = _ProbeDb({"zombie_epoch": now.timestamp() - 5})
    assert await job_repo.timeout_zombie_write_active(
        db, olt_id=31, host="192.0.2.1", cli_port=23, snmp_port=161,
        now=now) is True
    db = _ProbeDb({"zombie_epoch": now.timestamp() - 9999})
    assert await job_repo.timeout_zombie_write_active(
        db, olt_id=31, host="192.0.2.1", cli_port=23, snmp_port=161,
        now=now) is False


async def test_cap_zombie_menahan_klaim_tulis_db():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    from app.core.db import _cli_write_zombie_key, device_key
    from app.models.setting import Setting

    tag = uuid.uuid4().hex[:8]
    host = f"198.51.100.{int(tag[:2], 16) % 200 + 1}"
    async with SessionLocal() as db:
        user = User(username=f"r239_{tag}", full_name="Tes R239",
                    password_hash="x", role="superadmin", is_active=True)
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r239_{tag}", host=host, cli_port=23,
                  snmp_port=161, vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", pon_port_count=16,
                  owner_id=user.id, is_active=True)
        db.add(olt)
        await db.flush()
        job = Job(job_type="authorize_onu", status="pending",
                  olt_id=olt.id, created_by=user.id, priority=100,
                  run_after=datetime.now(UTC) - timedelta(seconds=1))
        db.add(job)
        dkey = device_key(host, olt.id, 23, 161)
        db.add(Setting(key=_cli_write_zombie_key(dkey),
                       value={"zombie_epoch": time.time() - 5}))
        await db.flush()
        olt_id, job_id, user_id = olt.id, job.id, user.id
        await db.commit()
    # Isolasi klaim (putaran 240 F): klaim global sesudah cap
    # kedaluwarsa bisa memilih job pending sisa tes lain.
    from conftest import park_foreign_pending_jobs, unpark_pending_jobs

    parked = await park_foreign_pending_jobs([job_id])
    try:
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "tes239")
            claimed_id = claimed.id if claimed is not None else None
            await db.rollback()
            assert claimed_id != job_id
        # Cap kedaluwarsa: klaim berjalan lagi.
        async with SessionLocal() as db:
            setting = await db.get(Setting, _cli_write_zombie_key(dkey))
            setting.value = {"zombie_epoch": time.time() - 9999}
            await db.commit()
        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "tes239")
            claimed_id = claimed.id if claimed is not None else None
            await db.rollback()
            assert claimed_id == job_id
    finally:
        await unpark_pending_jobs(parked)
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == olt_id))
            await db.execute(delete(Setting).where(
                Setting.key == _cli_write_zombie_key(dkey)))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


# ------------------------------------------------------------------- D239-1

_HEADER = (
    "OnuIndex            Type        Mode    AuthInfo                State\n"
    "-------------------------------------------------------------------------------\n"
)
_ROW1 = "gpon-onu_1/6/1:1    ALL-ONT     sn      SN:ZTEGC1234567       ready\n"
_ROW2 = "gpon-onu_1/6/1:2    HG8145V5    sn      SN:HWTC12345678       ready\n"


def _verify_driver(baseinfo):
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)

    class _Cli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def show(self, _command, read_timeout=60):
            return baseinfo

        send_command = show

    driver._open_cli = lambda: _Cli()
    return driver


async def test_verify_tabel_utuh_absent_sah():
    driver = _verify_driver(_HEADER + _ROW1 + _ROW2 + "OLT_239#\n")
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == "absent"
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "ok"
    assert await driver.verify_onu_serial(6, 1, 1, "HWTC12345678") == "mismatch"


@pytest.mark.parametrize("tail", [
    "gpon-onu_1/6\n",            # potongan sebelum titik dua
    "gpon-onu_1/6/1:\n",         # potongan sesudah titik dua
    "--More--\n",                # pager device
    "sampah after tabel\n",    # baris tak terhitung
    _HEADER,                     # header kedua: keluaran bergeser
])
async def test_verify_sisa_tak_terhitung_bukan_absent(tail):
    driver = _verify_driver(_HEADER + _ROW1 + _ROW2 + tail)
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == \
        "unverified"
    # Posisi yang terbaca pun not verified di tabel tak utuh.
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == \
        "unverified"


async def test_verify_baris_pon_lain_tak_terparse_bukan_absent():
    # Baris PON lain terpotong sebelum SN: akuntansi shaped lama
    # mengabaikannya (hanya PON target dihitung) lalu menjawab
    # absent; keluaran bergeser/terpotong bukan bukti kosong.
    driver = _verify_driver(
        _HEADER + _ROW1 + "gpon-onu_1/6/2:3    HG8145V5    sn\n")
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == \
        "unverified"


async def test_verify_tanpa_pemisah_bukan_absent():
    driver = _verify_driver(
        "OnuIndex            Type        Mode    AuthInfo                State\n"
        + _ROW1)
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == \
        "unverified"


async def test_verify_wrap_tipe_terhitung():
    # Lanjutan wrap kolom Type (transkrip WNG) tetap terhitung:
    # tabel utuh berwrap tidak boleh jatuh ke unverified.
    type_col = _ROW1.index("ALL-ONT")
    wrapped = (
        "gpon-onu_1/6/1:1    ONU-type-et    sn      SN:ZTEGC1234567       ready\n"
        + " " * type_col + "h-4-pots-2-\n"
        + " " * type_col + "catv-0\n")
    driver = _verify_driver(_HEADER + wrapped + "OLT_239#\n")
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == "ok"
    assert await driver.verify_onu_serial(6, 1, 9, "ZTEGC1234567") == "absent"


# ------------------------------------------------------------------- D239-2

class _GateDriver:
    def __init__(self, verdict):
        self.verdict = verdict
        self.deleted = False

    async def verify_onu_serial(self, slot, port, onu_id, expected):
        return self.verdict

    async def delete(self, slot, port, onu_id):
        self.deleted = True
        return SimpleNamespace(success=True)


async def test_gerbang_putusan_tak_dikenal_ditahan():
    onu = SimpleNamespace(serial_number="ZTEGC1234567", onu_index=1)
    pon = SimpleNamespace(slot=6, port=1)
    for verdict in ("aneh", "", None, "OK", "absent "):
        with pytest.raises(DriverError):
            await onu_service._require_position_serial(
                _GateDriver(verdict), pon, onu)
    for verdict in ("ok", "legacy"):
        assert await onu_service._require_position_serial(
            _GateDriver(verdict), pon, onu) == verdict


async def test_hapus_putusan_tak_dikenal_ditahan():
    class _Db:
        async def rollback(self):
            pass

        async def get(self, *_args, **_kwargs):
            return None

        async def commit(self):
            pass

    onu = SimpleNamespace(id=239, serial_number="ZTEGC1234567")
    driver = _GateDriver("aneh")
    with pytest.raises(DriverError):
        await onu_service._delete_for_reauthorize(_Db(), onu, driver, 6, 1, 1)
    assert driver.deleted is False


# ------------------------------------------------- penjaga bug 2026-12-02

def test_penjaga_bug_20261202():
    from app.core.serial import serial_verdict
    from app.schemas.onu import OnuRow

    # rx_power_dbm angka, bukan string Decimal.
    fields = OnuRow.model_fields
    assert "rx_power_dbm" in fields
    annotation = str(fields["rx_power_dbm"].annotation)
    assert "float" in annotation
    # serial_verdict tetap kontrak lama.
    assert serial_verdict("ZTEGC1234567", "ZTEGC1234567") == "ok"
