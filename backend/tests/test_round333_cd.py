"""Putaran 333 lapis C/D: bukti zombie shutdown sekali-percobaan,
kode zombie sapuan anggaran habis, jendela cache SSE yang maju,
dan temuan D putaran ini.
"""
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


async def _db_up_333():
    from sqlalchemy import text

    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- C333-1

@pytest.mark.asyncio
async def test_c333_1_shutdown_sekali_percobaan_cli_meninggalkan_bukti_zombie(
        monkeypatch):
    """reboot_onu handler-mulai yang ditutup shutdown wajib
    meninggalkan cap zombie + error_code WorkerDied seperti
    cabang requeue tulis biasa (320 C1); job ACS sekali-
    percobaan tidak dicap CLI."""
    from app.repositories import job_repo
    from app.worker import main as worker

    job = SimpleNamespace(status="running", started_at="tok",
                          job_type="reboot_onu", olt_id=7,
                          attempts=1, max_attempts=1,
                          handler_started_at=datetime.now(UTC))
    olt = SimpleNamespace(host="192.0.2.7", cli_port=23,
                          snmp_port=161)

    class FakeDb:
        async def get(self, model, _ident, **_kw):
            return job if model.__name__ == "Job" else olt

        async def execute(self, _stmt):
            # Cap zombie membaca tiga kolom identitas saja (586).
            return SimpleNamespace(
                first=lambda: ("192.0.2.7", 23, 161))

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(worker, "SessionLocal", fake_session)
    mark_failed = AsyncMock()
    stamp = AsyncMock()
    monkeypatch.setattr(job_repo, "mark_failed", mark_failed)
    monkeypatch.setattr(worker, "stamp_cli_write_zombie", stamp)

    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="reboot_onu")
    stamp.assert_awaited_once()
    assert mark_failed.await_args.kwargs["error_code"] == "WorkerDied"

    # ACS sekali-percobaan: tidak ada sesi CLI, tidak dicap,
    # kode galat tetap kosong.
    job.job_type = "tr069_reboot"
    stamp.reset_mock()
    mark_failed.reset_mock()
    await worker._requeue_on_shutdown(
        5, "tok", handler_started=True, job_type="tr069_reboot")
    stamp.assert_not_called()
    assert mark_failed.await_args.kwargs["error_code"] is None


# ---------------------------------------------------------------- C333-2

@pytest.mark.asyncio
async def test_c333_2_sapuan_anggaran_habis_mempertahankan_kode_zombie():
    """Baris pending anggaran habis ber-WorkerDied yang disapu
    pra-klaim tetap membawa kode bukti zombie-nya; baris tanpa
    bukti zombie tetap AttemptsExhausted."""
    import uuid

    from conftest import purge_test_graph

    from app.core.db import SessionLocal
    from app.core.security import encrypt_secret
    from app.models.job import Job
    from app.models.olt import Olt
    from app.models.user import User
    from app.repositories import job_repo

    if not await _db_up_333():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    ids = {}
    try:
        async with SessionLocal() as db:
            user = User(username=f"f333_{tag}", full_name="f",
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            olt = Olt(name=f"f333_{tag}", host="192.0.2.63",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=encrypt_secret("x"),
                      snmp_community_enc=encrypt_secret("x"),
                      owner_id=user.id, pon_port_count=8,
                      cli_port=33000 + int(tag, 16) % 9000)
            db.add(olt)
            await db.flush()
            zombie = Job(job_type="set_state", olt_id=olt.id,
                         status="pending", attempts=3, max_attempts=3,
                         run_after=now - timedelta(minutes=1),
                         error_code="WorkerDied",
                         zombie_until=now + timedelta(minutes=10),
                         payload={})
            plain = Job(job_type="set_state", olt_id=olt.id,
                        status="pending", attempts=3, max_attempts=3,
                        run_after=now - timedelta(minutes=1),
                        error_code="DriverError", payload={})
            db.add_all([zombie, plain])
            await db.flush()
            ids = {"user": user.id, "olt": olt.id,
                   "zombie": zombie.id, "plain": plain.id}
            await db.commit()
        async with SessionLocal() as db:
            await job_repo._fail_exhausted_pending(db)
            await db.commit()
        async with SessionLocal() as db:
            z = await db.get(Job, ids["zombie"])
            p = await db.get(Job, ids["plain"])
            assert z.status == "failed"
            assert z.error_code == "WorkerDied"
            assert p.status == "failed"
            assert p.error_code == "AttemptsExhausted"
    finally:
        if ids:
            await purge_test_graph(olt_ids=[ids["olt"]],
                                   user_ids=[ids["user"]])


# ---------------------------------------------------------------- C333-3

@pytest.mark.asyncio
async def test_c333_3_jendela_cache_sse_maju_mengikuti_since(monkeypatch):
    """Sesudah cache kedaluwarsa pindai memakai since pemanggil,
    bukan jendela pindaian pertama scope itu; since lebih awal
    tetap memindai jendelanya sendiri."""
    import asyncio

    from app.services import job_service

    scans = []

    async def fake_scan(since, scope):
        scans.append(since)
        return [(1, since + timedelta(minutes=1))]

    monkeypatch.setattr(job_service, "_changed_keys_scan", fake_scan)
    job_service._changed_cache.clear()
    base = datetime(2026, 12, 12, tzinfo=UTC)
    # Entri kedaluwarsa berjendela lama.
    job_service._changed_cache["all"] = (
        asyncio.get_running_loop().time() - 10, base, [])
    keys = await job_service._changed_keys(
        base + timedelta(minutes=1), None)
    assert scans == [base + timedelta(minutes=1)]
    assert keys == [(1, base + timedelta(minutes=2))]

    # Pemanggil ber-since lebih awal dari jendela tersimpan
    # memindai jendelanya sendiri (tidak dilayani cache sempit).
    job_service._changed_cache["all"] = (
        asyncio.get_running_loop().time(),
        base + timedelta(minutes=5), [])
    await job_service._changed_keys(base, None)
    assert scans[-1] == base
    job_service._changed_cache.clear()


# ---------------------------------------------------------------- D333-1

def test_d333_1_token_angka_rusak_bukan_pengukuran():
    from app.drivers import zte_c320
    from app.drivers.onu_report import parse_attenuation

    out = ("up Rx : -20.11 Tx: 2.11 20.00(dB)\n"
           "down Tx : 3.11 Rx: -22,11 25,00(dB)\n")
    reading = parse_attenuation(out)
    assert reading.rx is None
    assert reading.att_down is None
    assert reading.parsed is False
    # Akhiran huruf bukan satuan juga rusak.
    out2 = ("up Rx : -20.11abc Tx: 2.11 20.00(dB)\n"
            "down Tx : 3.11 Rx: -22.11 25.00(dB)\n")
    assert parse_attenuation(out2).olt_rx is None
    # Bentuk sah tetap terbaca.
    ok = ("up Rx : -20.11(dbm) Tx: 2.11 20.00(dB)\n"
          "down Tx : 3.11 Rx: -22.11dBm 25.00(dB)\n")
    reading = parse_attenuation(ok)
    assert reading.rx == -22.11
    assert reading.att_down == 25.00
    assert reading.parsed is True
    # _first_token: satuan di luar himpunan nyata bukan nilai.
    assert zte_c320._dbm("45abc") is None
    assert zte_c320._meters("1.83mkm") is None
    assert zte_c320._dbm("-22.11dBm") == -22.11
    assert zte_c320._meters("1832m") == 1832
    assert zte_c320._meters("1.83 km") == 1830


# ---------------------------------------------------------------- D333-2

def test_d333_2_stanza_uplink_tidak_menyerap_stanza_berikutnya():
    from app.drivers.zte_c320 import parse_uplink_config

    text = ("interface gei_1/3/1\n"
            " switchport mode trunk\n"
            " switchport vlan 100 tag\n"
            "interface vlan100\n"
            " description MGMT\n"
            " mtu 9000\n"
            " switchport vlan 200 tag\n")
    entry = parse_uplink_config(text)["gei_1/3/1"]
    assert entry["mode"] == "trunk"
    assert entry["tagged_vlans"] == "100"
    assert entry["description"] is None
    assert entry["mtu"] is None
    # Stanza uplink berurutan dan berakhir exit tetap terbaca.
    text2 = ("interface gei_1/3/1\n"
             " switchport mode trunk\n"
             " exit\n"
             "interface gei_1/3/2\n"
             " description UPLINK2\n"
             " switchport vlan 300 tag\n")
    parsed = parse_uplink_config(text2)
    assert parsed["gei_1/3/1"]["mode"] == "trunk"
    assert parsed["gei_1/3/2"]["description"] == "UPLINK2"
    assert parsed["gei_1/3/2"]["tagged_vlans"] == "300"


# ---------------------------------------------------------------- D333-4

def test_d333_4_redaksi_bentuk_berlabel_dan_url_pengguna_kosong():
    from app.drivers.errors import redact_secrets

    for text in ("otp_code: 123456", "otp-code: 123456",
                 "otpCode: 123456", "otp code 123456",
                 "user_pwd hunter2", "session_id abc123",
                 "session id abc123", "sessionid=abc123",
                 "redis://:hunter2@host:6379"):
        assert "123456" not in redact_secrets(text), text
        assert "hunter2" not in redact_secrets(text), text
        assert "abc123" not in redact_secrets(text), text
    # Penjaga: frasa biasa dan URL tanpa sandi tidak berubah.
    assert redact_secrets("session timeout") == "session timeout"
    assert redact_secrets("otp expired") == "otp expired"
    assert redact_secrets("http://host:7547/") == "http://host:7547/"
    assert redact_secrets("http://user@host/") == "http://user@host/"
