"""Tes putaran 8 (2026-12-04 04:20 WIB): area C job/worker, D integrasi
device, sisa A/B.

Temuan yang dikunci:
- K1 job authorize terminal menutup config_state configuring menjadi failed.
- K3 _fail is not menandai OLT unreachable for penolakan baca/sampler.
- K6 replace tanpa onu_index melewati delete; reboot tanpa index ditolak.
- K8 kunci setting rusak is not menghentikan rantai onboarding lain.
- K9 scrub hasil job sensitif after 24 jam.
- K10 clamp konkurensi worker 8.
- D1 serial baseinfo sampah menjadi is not ter-resolve.
- D2 keluaran %Error perintah baca adalah DriverError.
- D3 scan unconfigured parsial ber-%Error gagal jujur.
- D4 stanza terpotong could not be read; baris terakhir tanpa newline terbaca.
- D9 blok apply authorize menghapus service-port dulu.
- D10 restore-factory 501 sebelum job created.
- D13 IP statis sentinel is not tersimpan.
- D14 atenuasi up/down is not mengarang Tx ONU dari Tx OLT.
- D16 ifOperStatus unknown not down.
- D18 echo %error not penolakan; tanda tanya is rejected validator teks.
- D20 indeks SNMP duplikat berbeda dilewati.
- D21 backup terenkripsi terdekripsi sebelum parse uplink.
- R7 CommandValidationError permanen dengan pesan aman.
- R5 reboot satu percobaan.
- Enqueue menolak job_type tanpa handler; semua JobType punya handler.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    CommandRejectedError,
    DriverError,
    NotSupportedError,
    ValidationAppError,
)
from app.drivers.errors import (
    CommandValidationError,
    has_confirmation_prompt,
    is_error_output,
    ZTE_ERROR_PATTERNS,
)
from app.drivers.onu_report import parse_management_ip
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import (
    _parse_attenuation,
    _parse_onu_baseinfo,
    _parse_onu_metadata,
    _parse_pon_oper_states,
    _raise_on_cli_error,
    build_authorize_apply_commands,
)
from app.drivers.zte_onu_actions import validate_cli_text
from app.models.job import JobType
from app.repositories import job_repo
from app.services import job_service, olt_onboarding, onu_service
from app.worker import handlers, main as worker


# --- K1: authorize terminal menutup configuring -----------------------------

class _FakeDb:
    def __init__(self, scalar_result=None):
        self.executed = []
        self.committed = False
        self._scalar = scalar_result

    async def scalar(self, _stmt, *_a, **_kw):
        return self._scalar

    async def execute(self, stmt, *_a, **_kw):
        self.executed.append(stmt)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


def _job(job_type="authorize_onu", onu_id=7):
    return SimpleNamespace(
        id=1, job_type=job_type, onu_id=onu_id, olt_id=3,
        status="running", attempts=3, max_attempts=3,
        started_at=datetime.now(UTC), error_code="x", error_message="y")


def test_k1_fail_configuring_onu_updates_failed():
    db = _FakeDb(scalar_result=None)
    asyncio.run(job_repo.fail_configuring_onu(db, _job()))
    assert len(db.executed) == 1


def test_k1_fail_configuring_skips_when_other_authorize_active():
    db = _FakeDb(scalar_result=99)
    asyncio.run(job_repo.fail_configuring_onu(db, _job()))
    assert db.executed == []


def test_k1_fail_configuring_ignores_other_job_types():
    db = _FakeDb(scalar_result=None)
    asyncio.run(job_repo.fail_configuring_onu(db, _job(job_type="reboot_onu")))
    assert db.executed == []


# --- K3/R7: klasifikasi _fail ----------------------------------------------

def test_k3_driver_error_from_sampler_is_not_connectivity_proof():
    job = _job(job_type="sample_onu_traffic")
    connectivity = (
        isinstance(DriverError("x"), worker.CONNECTION_ERRORS)
        or (isinstance(DriverError("x"), DriverError)
            and job.job_type in worker.STATUS_OWNER_JOBS))
    assert connectivity is False
    assert "sample_onu_traffic" in worker.NO_STATUS_MARK_JOBS


def test_k3_driver_error_from_status_owner_is_connectivity_proof():
    job = _job(job_type="sync_onu_status")
    assert job.job_type in worker.STATUS_OWNER_JOBS
    assert job.job_type not in worker.NO_STATUS_MARK_JOBS


def test_r7_command_validation_error_is_permanent():
    assert CommandValidationError in worker.PERMANENT_ERRORS


def test_r5_reboot_max_attempts_one():
    assert "reboot_onu" in worker.WRITE_CLI_JOBS
    # Putaran 72: validasi enqueue bersama di _validate_enqueue
    # (dipakai enqueue dan enqueue_many_onu); satu percobaan reboot
    # diperiksa perilakunya, bukan konstanta kode enqueue lama.
    assert job_service._validate_enqueue("reboot_onu", 1, 100, 3) == 1
    assert job_service._validate_enqueue("tr069_reboot", 1, 100, 3) == 1
    assert job_service._validate_enqueue("sync_onu_status", 1, 100, 3) == 3


# --- K6: posisi kosong -------------------------------------------------------

def test_k6_load_positioned_rejects_empty_index():
    onu = SimpleNamespace(id=7, onu_index=None, deleted_at=None, pon_port_id=1,
                          serial_number="ZTEGC0D9104F")
    pon = SimpleNamespace(id=1, slot=1, port=1)

    class Db(_FakeDb):
        async def get(self, model, _ident, **_kw):
            return onu if model.__name__ == "Onu" else pon

    with pytest.raises(ValidationAppError):
        asyncio.run(onu_service._load_positioned(Db(), _job(job_type="reboot_onu")))


# --- K8: kunci setting rusak -------------------------------------------------

def test_k8_bad_setting_key_does_not_stop_chains(monkeypatch):
    advanced = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def execute(self, _stmt, *_a, **_kw):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(
                all=lambda: ["olt_sync:abc", "olt_sync:5"]))

        async def commit(self):
            pass

        async def rollback(self):
            pass

    async def fake_advance(_db, olt_id):
        advanced.append(olt_id)

    monkeypatch.setattr(olt_onboarding, "SessionLocal", FakeSession)
    monkeypatch.setattr(olt_onboarding, "advance_chain", fake_advance)
    asyncio.run(olt_onboarding.advance_active_chains())
    assert advanced == [5]


# --- K9/K10 ------------------------------------------------------------------

def test_k10_concurrency_clamped_to_8(monkeypatch):
    monkeypatch.setenv("NEXFIBER_WORKER_CONCURRENCY", "99")
    assert worker._concurrency() == 8
    monkeypatch.setenv("NEXFIBER_WORKER_CONCURRENCY", "3")
    assert worker._concurrency() == 3


def test_k9_scrub_constants():
    from app.services import housekeeping_service

    # Putaran 12 (R9-3): 24 jam -> 1 jam; UI hanya butuh hitungan menit.
    assert housekeeping_service.SENSITIVE_SCRUB_AFTER_HOURS == 1
    assert "running_config" in housekeeping_service.SENSITIVE_RESULT_KEYS


# --- D1: serial sampah --------------------------------------------------------

def test_d1_garbage_serial_unresolved():
    out = (
        "gpon-onu_1/2/1:1  ALL-ONT  ready  SN:READY\n"
        "gpon-onu_1/2/1:2  ALL-ONT  ready  SN:ZTEG12\n"
        "gpon-onu_1/2/1:3  ALL-ONT  ready  SN:ZTEGC0D9104F\n"
        "gpon-onu_1/2/1:4  ALL-ONT  ready  SN:---\n"
    )
    rows = _parse_onu_baseinfo(out)
    assert rows[(2, 1, 1)][0] is None
    assert rows[(2, 1, 2)][0] is None
    assert rows[(2, 1, 3)][0] == "ZTEGC0D9104F"
    assert rows[(2, 1, 4)][0] is None


def test_d1_duplicate_position_different_serial_unresolved():
    out = (
        "gpon-onu_1/2/1:1  ALL-ONT  ready  SN:ZTEGC0D9104F\n"
        "gpon-onu_1/2/1:1  ALL-ONT  ready  SN:HWTC12345678\n"
    )
    rows = _parse_onu_baseinfo(out)
    assert rows[(2, 1, 1)][0] is None


# --- D2/D3/D18: %Error ---------------------------------------------------------

def test_d2_cli_error_raises():
    with pytest.raises(DriverError):
        _raise_on_cli_error("show gpon onu state",
                            "1/2/1:1 enable working\n%Error 20202: failed")
    _raise_on_cli_error("show gpon onu state", "1/2/1:1 enable working")


def test_d18_echo_percent_error_not_rejection():
    echo = "name Pelanggan %error test\nZXA10-C320#"
    assert is_error_output(echo, ZTE_ERROR_PATTERNS) is False
    assert is_error_output("%Error 20206: Unrecognized command",
                           ZTE_ERROR_PATTERNS) is True
    assert has_confirmation_prompt("description (y/n) test\nprompt#") is False
    assert has_confirmation_prompt("Are you sure? (y/n)") is True


def test_d18_question_mark_rejected():
    with pytest.raises(CommandValidationError):
        validate_cli_text("Budi?", "ONU Name")
    assert validate_cli_text("Budi Santoso", "ONU Name") == "Budi Santoso"


# --- D4: stanza ----------------------------------------------------------------

def test_d4_stanza_last_line_without_newline_read():
    out = ("interface gpon-onu_1/2/1:1\n"
           "  name Pelanggan Satu\n"
           "  description zone_WNG_odb_WNG-01B0102")
    rows = _parse_onu_metadata(out + "\n!\nend\nOLT#")
    assert rows[(2, 1, 1)] == ("Pelanggan Satu", "zone_WNG_odb_WNG-01B0102")


def test_d4_truncated_stanza_unread():
    out = ("interface gpon-onu_1/2/1:1\n"
           "  name Pelanggan Satu\n"
           "  description zone_WNG_odb_WNG-01B0102")
    rows = _parse_onu_metadata(out)
    assert (2, 1, 1) not in rows


# --- D9/D10 ---------------------------------------------------------------------

def test_d9_apply_block_removes_service_port_first():
    from app.drivers.types import AuthorizeRequest

    req = AuthorizeRequest(slot=1, port=1, onu_id=1, onu_type="ALL-ONT",
                           serial_number="ZTEGC0D9104F", auth_type="sn",
                           vlan_id=100)
    commands = build_authorize_apply_commands(req)
    assert commands.index("no service-port 1") < next(
        i for i, c in enumerate(commands) if c.startswith("service-port 1"))


def test_d10_restore_factory_501_before_job(monkeypatch):
    class Db(_FakeDb):
        pass

    async def _fake_resolve(db, serials, user):
        # Serial dalam cakupan: 501 restore-factory dijawab sesudah
        # cakupan lolos (R10-3), tetap sebelum job dibuat (D10).
        # Seam resolusi ramping putaran 54 menggantikan _get_row.
        from app.repositories.onu_repo import EnqueueTarget

        target = EnqueueTarget(
            id=5, olt_id=31, pon_port_id=1, onu_index=1,
            config_state="success", vlan_id=None,
            serial_number="ZTEGC0D9104F")
        return {"ZTEGC0D9104F": target}, set()

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", _fake_resolve)
    # Putaran 294: konfirmasi server dinilai sebelum 501;
    # dengan confirm=true, 501 D10 tetap menjawab sebelum job.
    with pytest.raises(NotSupportedError):
        asyncio.run(onu_service.enqueue_onu_job(
            Db(), "ZTEGC0D9104F", "restore_factory",
            SimpleNamespace(id=1, role="superadmin"), {"confirm": True}))


# --- D13/D14/D16 -----------------------------------------------------------------

def test_d13_static_sentinel_not_stored():
    running = ("pon-onu-mng gpon-onu_1/2/1:1\n"
               "  flow 1 pri 0 vlan 100\n"
               "  gemport 1 flow 1\n"
               "  ip-host 1 dhcp-enable disable ip-address 0.0.0.0\n")
    rows = parse_management_ip(running)
    assert rows == [(100, "static", None, None, None, None)]


def test_d14_attenuation_up_down():
    out = ("up Rx:-23.10(dbm) Tx:2.10(dbm) 25.20(dB)\n"
           "down Tx:3.00(dbm) Rx:-22.50(dbm) 25.50(dB)\n")
    rx, tx, olt_rx = _parse_attenuation(out, None, None, None)
    assert rx == -22.5
    assert tx == 2.1
    assert olt_rx == -23.1


def test_d16_oper_unknown_not_down():
    name_rows = [("1.3.6.1.2.1.31.1.1.1.1.268435456", "gpon_1/2/1")]
    for value, expected in (("1", "up"), ("2", "down"), ("7", "down")):
        oper = [("1.3.6.1.2.1.2.2.1.8.268435456", value)]
        assert _parse_pon_oper_states(name_rows, oper) == {(2, 1): expected}
    for value in ("3", "4", "5", "6", "garbage"):
        oper = [("1.3.6.1.2.1.2.2.1.8.268435456", value)]
        # Bukan down dan bukan keadaan karangan: penanda None
        # (303 D6) membuat refresh menulis NULL.
        assert _parse_pon_oper_states(name_rows, oper) == {(2, 1): None}


# --- D20/D21 -----------------------------------------------------------------------

def test_d20_status_duplicate_differing_skipped():
    from app.drivers.zte_c320 import ZteC320Driver

    class FakeSnmp:
        async def bulkwalk(self, _oid):
            # ifindex PON 1/2/1: encode lalu dua baris posisi sama beda nilai
            from app.drivers.zte_c320 import encode_pon_ifindex

            idx = encode_pon_ifindex(2, 1)
            base = "1.3.6.1.4.1.3902.1012.3.28.2.1.4"
            return [(f"{base}.{idx}.1", 3), (f"{base}.{idx}.1", 1),
                    (f"{base}.{idx}.2", 3), (f"{base}.{idx}.2", 3)]

    driver = ZteC320Driver.__new__(ZteC320Driver)
    driver._snmp = FakeSnmp()
    samples = asyncio.run(driver.fetch_onu_status())
    # Putaran 164 D1: posisi ambigu tidak lagi dibuang (sinkron
    # status membacanya sebagai absent lalu menandainya offline);
    # posisi itu dilaporkan berstatus unknown, posisi duplikat
    # bernilai sama tetap satu sampel online.
    assert [(s.slot, s.port, s.onu_id, s.status) for s in samples] == [
        (2, 1, 1, "unknown"), (2, 1, 2, "online")]


def test_d21_encrypted_backup_decrypts():
    from app.core.security import encrypt_secret
    from app.services.sync_service import decrypt_backup_config

    plain = "interface gei_1/3/1\n  description Uplink\n"
    stored = "enc:" + encrypt_secret(plain).decode()
    assert decrypt_backup_config(stored) == plain
    assert decrypt_backup_config(plain) == plain


# --- Enqueue registry ---------------------------------------------------------------

def test_enqueue_every_job_type_has_handler():
    assert set(JobType.enums) <= set(handlers.HANDLERS)


def test_enqueue_unknown_handler_rejected():
    db = _FakeDb()
    with pytest.raises(ValidationAppError):
        asyncio.run(job_service.enqueue(db, "bukan_tipe_job"))
