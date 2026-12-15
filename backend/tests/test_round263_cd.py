"""Putaran 263 rotasi C+D: posisi CLI mentah tanpa validator (D263-1)."""

import asyncio

import pytest

from app.drivers.errors import CommandValidationError
from app.drivers import zte_onu_actions as za
from app.drivers.zte_c320 import ZteC320Driver


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="127.0.0.1", cli_username="u", cli_password="p",
        cli_port=22, cli_protocol="ssh", cli_enable_password=None,
        snmp_community="public", snmp_port=161, snmp_version="2c")


def test_d263_1_running_config_rejects_bad_position_before_cli():
    driver = _driver()
    opened = []
    driver._open_cli = lambda: opened.append(True)  # type: ignore[method-assign]
    for slot, port, onu_id in ((0, 1, 1), (1, 0, 1), (1, 1, 0),
                               (1, 1, 257), (True, 1, 1), (1, 1, "5")):
        with pytest.raises(CommandValidationError):
            asyncio.run(driver.fetch_onu_running_config(slot, port, onu_id))
    assert opened == []


def test_d263_1_running_config_valid_position_reaches_cli():
    driver = _driver()
    commands = []

    class FakeCli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def fake_read(_cli, command, **_kw):
        commands.append(command)
        if "detail-info" in command:
            return "Serial Number : HWTC12345678\n"
        return "interface gpon-onu_1/2/3:4\n"

    driver._open_cli = lambda: FakeCli()  # type: ignore[method-assign]
    driver._read = fake_read  # type: ignore[method-assign]
    report = asyncio.run(driver.fetch_onu_running_config(2, 3, 4))
    assert commands[0] == "show gpon onu detail-info gpon-onu_1/2/3:4"
    assert report is not None


def test_d263_1_replace_sn_rejects_bad_onu_id():
    for bad in (0, 257, True, "5", 1.5, None):
        with pytest.raises(CommandValidationError):
            za.build_replace_sn(2, 3, bad, onu_type="ALL-ONT",
                                new_sn="HWTC12345678")


def test_d263_1_replace_sn_valid_unchanged():
    commands = za.build_replace_sn(2, 3, 4, onu_type="ALL-ONT",
                                   new_sn="HWTC12345678")
    assert commands == ["interface gpon-olt_1/2/3",
                        "onu 4 type ALL-ONT sn HWTC12345678", "exit"]


# ================================================================ C263-1
# Penjaga cleanup ACS hanya memeriksa ONU asal.

def _cleanup_job(payload):
    from types import SimpleNamespace

    return SimpleNamespace(
        id=7, job_type="tr069_delete_device", onu_id=None,
        created_by=1, payload=payload)


def _cleanup_setup(monkeypatch, live_ids):
    from types import SimpleNamespace

    from app.services import tr069_service

    origin = SimpleNamespace(id=100, olt_id=9, deleted_at=object(),
                             genieacs_device_id="dev-X")
    adopter = SimpleNamespace(id=200, olt_id=9, deleted_at=None,
                              genieacs_device_id="dev-X")
    calls = {"scalar": 0}

    class _Db:
        async def get(self, _model, pk):
            return {100: origin, 200: adopter}.get(pk)

        async def scalar(self, stmt):
            # Baris cleanup load_only (putaran 594).
            params = stmt.compile().params
            pk = next((v for v in params.values()
                       if isinstance(v, int)
                       and not isinstance(v, bool)), None)
            return {100: origin, 200: adopter}.get(pk)

        async def execute(self, _stmt, *_a, **_kw):
            idx = min(calls["scalar"], len(live_ids) - 1)
            calls["scalar"] += 1
            live = live_ids[idx]
            return SimpleNamespace(scalar=lambda: live)

    deleted: list[str] = []

    class _Client:
        async def get_device(self, device_id):
            return {"_id": device_id}

        async def delete_device(self, device_id):
            deleted.append(device_id)

    async def fake_client(_db):
        return _Client()

    async def fake_record(*_a, **_kw):
        return None

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    return tr069_service, _Db(), deleted


@pytest.mark.asyncio
async def test_c263_1_cleanup_dilewati_bila_onu_lain_memakai_device(monkeypatch):
    tr069_service, db, deleted = _cleanup_setup(monkeypatch, [200])
    out = await tr069_service.run_acs_action(
        db, _cleanup_job({"cleanup_device_id": "dev-X",
                          "cleanup_onu_id": 100}))
    assert "in use again" in out["message"]
    assert deleted == []


@pytest.mark.asyncio
async def test_c263_1_cleanup_diperiksa_ulang_sebelum_delete(monkeypatch):
    # Penjaga pertama kosong, adopsi terjadi sebelum DELETE.
    tr069_service, db, deleted = _cleanup_setup(monkeypatch, [None, 200])
    out = await tr069_service.run_acs_action(
        db, _cleanup_job({"cleanup_device_id": "dev-X",
                          "cleanup_onu_id": 100}))
    assert "in use again" in out["message"]
    assert deleted == []


@pytest.mark.asyncio
async def test_c263_1_cleanup_tetap_jalan_tanpa_onu_hidup(monkeypatch):
    tr069_service, db, deleted = _cleanup_setup(monkeypatch, [None])
    out = await tr069_service.run_acs_action(
        db, _cleanup_job({"cleanup_device_id": "dev-X",
                          "cleanup_onu_id": 100}))
    assert "deleted" in out["message"]
    assert deleted == ["dev-X"]


# ================================================================ C263-2
# Badan job scheduler tanpa batas eksekusi.

@pytest.mark.asyncio
async def test_c263_2_run_bounded_membatalkan_yang_menggantung():
    from app.worker import schedules

    async def hang():
        await asyncio.sleep(60)

    out = await asyncio.wait_for(
        schedules._run_bounded(hang(), 0.05, "uji"), timeout=5)
    assert out is None

    async def quick():
        return 42

    assert await schedules._run_bounded(quick(), 5, "uji") == 42


@pytest.mark.asyncio
async def test_c263_2_purge_housekeeping_berbatas(monkeypatch):
    from app.worker import schedules

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def hang_purge(_db):
        await asyncio.sleep(60)

    monkeypatch.setattr(schedules, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(schedules.housekeeping_service, "purge_all",
                        hang_purge)
    monkeypatch.setattr(schedules, "PURGE_TIMEOUT_S", 0.05)
    await asyncio.wait_for(schedules.purge_housekeeping(), timeout=5)


@pytest.mark.asyncio
async def test_c263_2_catch_up_backup_olt_macet_tidak_menghentikan_lain(
        monkeypatch):
    from datetime import UTC, datetime

    from app.worker import schedules

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

        def __iter__(self):
            return iter(self._rows)

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def execute(self, stmt, *_a, **_kw):
            text = str(stmt)
            if "backup_olt_config" in text or "jobs" in text:
                return _Result([])
            return _Result([1, 2])

    async def fake_enqueue_one(_job_type, olt_id):
        if olt_id == 1:
            await asyncio.sleep(60)
        return True

    monkeypatch.setattr(schedules, "SessionLocal", lambda: _Db())
    monkeypatch.setattr(schedules, "_enqueue_one", fake_enqueue_one)
    monkeypatch.setattr(schedules, "ENQUEUE_OLT_TIMEOUT_S", 0.05)
    now = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # 10:00 WIB
    out = await asyncio.wait_for(
        schedules.enqueue_missed_daily_backup(now), timeout=5)
    assert out == [2]


@pytest.mark.asyncio
async def test_c263_2_lock_table_partisi_ber_lock_timeout():
    from datetime import date

    from app.worker import schedules

    executed: list[str] = []

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def scalar(self, stmt, *_a, **_kw):
            executed.append(str(stmt))
            return None

        async def execute(self, stmt, *_a, **_kw):
            executed.append(str(stmt))

        async def commit(self):
            return None

    import app.worker.schedules as sched_mod

    original = sched_mod.SessionLocal
    sched_mod.SessionLocal = lambda: _Db()
    try:
        await schedules._create_partition_attempt(
            date(2027, 1, 1), date(2027, 2, 1),
            "activity_logs_2027_01", "CREATE TABLE x", "p=1")
    finally:
        sched_mod.SessionLocal = original
    lock_idx = next(i for i, s in enumerate(executed)
                    if "LOCK TABLE activity_logs IN" in s)
    assert any("lock_timeout" in s for s in executed[:lock_idx])


# ================================================================ C263-3
# Serah-terima kepemimpinan melepas kunci sebelum tugas batal mengurai.

@pytest.mark.asyncio
async def test_c263_3_drain_menunggu_tugas_batal_mengurai():
    from types import SimpleNamespace

    from app.worker import main as worker

    cleaned = []

    async def job_body():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            cleaned.append(True)
            raise

    task = asyncio.create_task(job_body())
    await asyncio.sleep(0)

    class _Scheduler:
        def __init__(self):
            self._executors = {"default": SimpleNamespace(
                _pending_futures={task})}

        def shutdown(self, wait=False):
            task.cancel()

    await asyncio.wait_for(
        worker._shutdown_scheduler_drained(_Scheduler()), timeout=5)
    assert cleaned == [True]
    assert task.done()


# ================================================================ C263-4
# Escape kelaparan menyala ulang tiap klaim sesudah penolakan sesi.

def _escape_setup(monkeypatch, last_success, last_attempt):
    from types import SimpleNamespace

    from app.worker import main as worker

    captured = {}

    async def fake_write_id(_db, _olt_id, _types, _job_id, **_kw):
        return 77

    async def fake_progress(_db, _olt_id, _job_id, _types, **_kw):
        return last_success

    async def fake_attempt(*_a, **_kw):
        return last_attempt

    async def fake_requeue(_db, _job, delay, _reason, started_at=None):
        captured["delay"] = delay
        return True

    async def fake_fail(*_a, **_kw):
        captured["failed"] = True

    async def fake_not_expired(*_a, **_kw):
        return False

    monkeypatch.setattr(worker, "_defer_expired", fake_not_expired)
    monkeypatch.setattr(worker.job_repo, "active_write_job_id",
                        fake_write_id)
    monkeypatch.setattr(worker, "_last_progress_at", fake_progress)
    monkeypatch.setattr(worker, "_last_attempt_at", fake_attempt)
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized",
                        fake_requeue)
    monkeypatch.setattr(worker, "_fail", fake_fail)
    job = SimpleNamespace(id=5, job_type="sync_onu_status", olt_id=1,
                          payload={})
    return worker, captured, job


@pytest.mark.asyncio
async def test_c263_4_escape_ditahan_percobaan_segar(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    worker, captured, job = _escape_setup(
        monkeypatch, now - timedelta(minutes=31),
        now - timedelta(minutes=1))
    deferred = await worker._defer_periodic_behind_write(
        object(), job, 1, 5, now,
        created_at=now - timedelta(minutes=40),
        first_claimed_at=now - timedelta(minutes=40), host="192.0.2.1")
    assert deferred is True
    assert captured["delay"] >= timedelta(seconds=30)


@pytest.mark.asyncio
async def test_c263_4_escape_jalan_tanpa_percobaan_segar(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    for attempt in (None, now - timedelta(minutes=31)):
        worker, captured, job = _escape_setup(
            monkeypatch, now - timedelta(minutes=31), attempt)
        deferred = await worker._defer_periodic_behind_write(
            object(), job, 1, 5, now,
            created_at=now - timedelta(minutes=40),
            first_claimed_at=now - timedelta(minutes=40),
            host="192.0.2.1")
        assert deferred is False
        assert "delay" not in captured


@pytest.mark.asyncio
async def test_c263_4_penanda_penolakan_sesi_terbaca_probe():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.worker import main as worker

    job = SimpleNamespace(id=5, job_type="sync_onu_status", olt_id=1,
                          payload={})
    worker._mark_session_refused(job)
    marked = worker._session_refused_at(job)
    assert marked is not None
    assert datetime.now(UTC) - marked < timedelta(seconds=5)

    class _Db:
        async def scalar(self, _stmt, *_a, **_kw):
            return None

    attempt = await worker._last_attempt_at(
        _Db(), job, 1, 5, "sync_onu_status", host="192.0.2.1")
    assert attempt == marked

    job.payload = {worker.SESSION_REFUSED_AT_KEY: "bukan-tanggal"}
    assert worker._session_refused_at(job) is None
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    job.payload = {worker.SESSION_REFUSED_AT_KEY: future}
    attempt = await worker._last_attempt_at(
        _Db(), job, 1, 5, "sync_onu_status", host="192.0.2.1")
    assert attempt is None


# ================================================================ C263-5
# Watermark scrub tidak monoton di bawah dua jalan bersamaan.

@pytest.mark.asyncio
async def test_c263_5_watermark_tidak_mundur_oleh_jalan_lama():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.services import housekeeping_service as hk

    now = datetime.now(UTC)
    newer = now - timedelta(hours=1)
    older_cutoff = now - timedelta(hours=2)
    stored: dict = {}

    class _Db:
        async def execute(self, stmt, *_a, **_kw):
            if stmt.is_select:
                row = SimpleNamespace(
                    value={"finished_before": newer.isoformat()})
                return SimpleNamespace(
                    scalar_one_or_none=lambda: row)
            params = stmt.compile().params
            stored.update(params)
            return SimpleNamespace()

        async def commit(self):
            return None

    await hk._store_scrub_watermark(_Db(), older_cutoff, None)
    values = [v for v in stored.values() if isinstance(v, dict)]
    assert values and values[0]["finished_before"] == newer.isoformat()


# ================================================================ C263-6
# Lantai retry batas keras untuk job non-CLI.

def test_c263_6_lantai_timeout_hanya_job_cli():
    from app.core.exceptions import JobTimeoutError
    from app.worker import main as worker

    exc = JobTimeoutError("batas keras")
    assert exc.disconnect_incomplete is True
    assert worker._retry_floor(exc, "sync_onu_status") is None
    assert worker._retry_floor(exc, "sample_onu_traffic") is None
    assert worker._retry_floor(exc, "tr069_refresh") is None
    assert worker._retry_floor(exc, "authorize_onu") == \
        worker.JOB_TIMEOUT_RETRY_FLOOR
    assert worker._retry_floor(exc) == worker.JOB_TIMEOUT_RETRY_FLOOR


def test_c263_6_kode_timeout_job_non_cli_bersih():
    from app.core.exceptions import JobTimeoutError
    from app.worker import main as worker

    exc = JobTimeoutError("batas keras")
    assert worker._error_code_for(exc, "sync_onu_status") == \
        "JobTimeoutCleanError"
    assert worker._error_code_for(exc, "tr069_delete_device") == \
        "JobTimeoutCleanError"
    assert worker._error_code_for(exc, "authorize_onu") == \
        "JobTimeoutError"
    assert worker._error_code_for(exc) == "JobTimeoutError"


# ================================================================ D263-2
# set_onu_vlan: keadaan tidak terbaca + old==new = sukses palsu.

from app.drivers.types import DriverResult
from app.drivers.zte_c320 import ZteC320Driver


class _SeqCli263:
    """CLI palsu berurutan: jawaban per perintah adalah queue."""

    def __init__(self, answers):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.sent = []

    async def show(self, command, read_timeout=60):
        self.sent.append(command)
        queue = self.answers.get(command, [])
        return queue.pop(0) if queue else ""

    async def send_command(self, command, **_kw):
        return await self.show(command)


class _CliCtx263:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _vlan_iface(vlan):
    return (
        "interface gpon-onu_1/2/3:46\n"
        "  name Pelanggan\n"
        "  tcont 1 profile 50M\n"
        "  gemport 1 tcont 1\n"
        f"  service-port 1 vport 1 user-vlan {vlan} vlan {vlan}\n"
        "!\n"
    )


def _vlan_mng(vlan):
    return (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        f"  flow 1 pri 0 vlan {vlan}\n"
        f"  vlan-filter iphost 1 pri 0 vlan {vlan}\n"
        "  gemport 1 flow 1\n"
        "!\n"
    )


async def _set_vlan_result(monkeypatch, *, old_vlan, new_vlan, verify_vlan):
    # Bacaan awal kosong -> keadaan tidak terbaca -> jalur penuh.
    # _send_config dipalsukan sukses; bacaan verifikasi menentukan
    # hasil akhir.
    cli = _SeqCli263({
        "show running-config interface gpon-onu_1/2/3:46":
            ["", _vlan_iface(verify_vlan)],
        "show onu running config gpon-onu_1/2/3:46":
            ["", _vlan_mng(verify_vlan)],
    })
    drv = ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx263(cli))
    captured = {}

    async def fake_send(_cli, commands, **kw):
        captured["commands"] = commands
        captured["tolerated"] = kw.get("tolerated_ok", frozenset())
        captured["absent"] = kw.get("absent_ok", frozenset())
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands), raw_output="")

    monkeypatch.setattr(drv, "_send_config", fake_send)
    result = await drv.set_onu_vlan(2, 3, 46, old_vlan, new_vlan)
    return result, captured


@pytest.mark.asyncio
async def test_d263_2_vlan_sama_tidak_terbaca_flow_lain_gagal(monkeypatch):
    # DB dan permintaan sama-sama 100, tetapi flow perangkat
    # sebenarnya 200: blok pon-onu-mng wajib tetap dikirim dan
    # verifikasi akhir menggagalkan hasil, bukan sukses palsu.
    result, captured = await _set_vlan_result(
        monkeypatch, old_vlan=100, new_vlan=100, verify_vlan=200)
    assert "pon-onu-mng gpon-onu_1/2/3:46" in captured["commands"]
    assert "flow 1 pri 0 vlan 100" in captured["commands"]
    assert "flow 1 pri 0 vlan 100" in captured["tolerated"]
    assert not result.success
    assert "verification" in result.message


@pytest.mark.asyncio
async def test_d263_2_vlan_sama_terverifikasi_sukses(monkeypatch):
    result, captured = await _set_vlan_result(
        monkeypatch, old_vlan=100, new_vlan=100, verify_vlan=100)
    assert result.success
    # Tanpa hapus-tulis-ulang flow yang sama (churn): tidak ada
    # perintah no flow pada old == new.
    assert not any(c.startswith("no flow 1") for c in captured["commands"])


@pytest.mark.asyncio
async def test_d263_2_vlan_beda_sudah_di_tujuan_sukses(monkeypatch):
    # DB basi (old 100) tetapi perangkat sudah di 200: penghapusan
    # 100 absent-toleran, penambahan 200 duplikat-toleran, dan
    # verifikasi membuktikan tujuan terpasang.
    result, captured = await _set_vlan_result(
        monkeypatch, old_vlan=100, new_vlan=200, verify_vlan=200)
    assert "no flow 1 pri 0 vlan 100" in captured["absent"]
    assert "flow 1 pri 0 vlan 200" in captured["tolerated"]
    assert result.success


# ================================================================ D263-3
# Verifikasi SSID ber-spasi: kegagalan baca bukan gagal permanen.

def _ssid_commands():
    return ["pon-onu-mng gpon-onu_1/2/3:46",
            "ssid ctrl wifi_0/1 name Rumah Kita",
            "ssid auth wpa wifi_0/1 wpa2 encrypt aes key rahasia123",
            "exit"]


def _ssid_driver(monkeypatch, verify):
    drv = ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx263(object()))

    async def fake_send(_cli, commands, **_kw):
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands), raw_output="")

    async def fake_state(_cli, _iface):
        if isinstance(verify, Exception):
            raise verify
        return verify

    monkeypatch.setattr(drv, "_send_config", fake_send)
    monkeypatch.setattr(drv, "_read_onu_state", fake_state)
    return drv


@pytest.mark.asyncio
async def test_d263_3_baca_ulang_gagal_transient(monkeypatch):
    from app.drivers.errors import DriverError

    drv = _ssid_driver(monkeypatch, DriverError("sesi putus"))
    result = await drv.run_onu_commands(_ssid_commands())
    assert not result.success
    assert result.transient is True


@pytest.mark.asyncio
async def test_d263_3_ssid_terpotong_permanen(monkeypatch):
    verify = _vlan_iface(100) + (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        "  ssid ctrl wifi_0/1 name Rumah\n"
        "!\n")
    drv = _ssid_driver(monkeypatch, verify)
    result = await drv.run_onu_commands(_ssid_commands())
    assert not result.success
    assert result.transient is False


@pytest.mark.asyncio
async def test_d263_3_ssid_utuh_sukses(monkeypatch):
    verify = _vlan_iface(100) + (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        "  ssid ctrl wifi_0/1 name Rumah Kita\n"
        "!\n")
    drv = _ssid_driver(monkeypatch, verify)
    result = await drv.run_onu_commands(_ssid_commands())
    assert result.success


# ================================================================ D263-4
# Baris ip-host telanjang tidak boleh terbaca inactive.

def test_d263_4_iphost_telanjang_tidak_terbaca():
    from app.drivers.onu_report import parse_management_ip

    running = (
        "gemport 2 flow 2\n"
        "flow 2 pri 0 vlan 100\n"
        "ip-host 2\n"
    )
    assert parse_management_ip(running) is None


def test_d263_4_iphost_telanjang_menimpa_baris_sah():
    from app.drivers.onu_report import parse_management_ip

    running = (
        "gemport 2 flow 2\n"
        "flow 2 pri 0 vlan 100\n"
        "ip-host 2\n"
        "ip-host 2 dhcp-enable enable\n"
    )
    assert parse_management_ip(running) is None


def test_d263_4_tanpa_iphost_inactive_sah():
    from app.drivers.onu_report import parse_management_ip

    running = "gemport 2 flow 2\nflow 2 pri 0 vlan 100\n"
    assert parse_management_ip(running) == [(100, "inactive", None, None, None, None)]
    running_dhcp = running + "ip-host 2 dhcp-enable enable\n"
    assert parse_management_ip(running_dhcp) == [(100, "dhcp", None, None, None, None)]


# ================================================================ D263-5
# Aturan ACL FiberHome termuat sebagian bukan instance kosong.

def test_d263_5_aturan_sebagian_bukan_kosong():
    from app.services import genieacs_service as acs

    partial = {"Enable": {"_value": 1}, "Direction": {"_value": 1}}
    assert acs._fh_rule_empty(partial) is False
    with pytest.raises(acs.AcsError):
        acs._fh_snapshot_from_device({"Rule": {"1": partial}})


def test_d263_5_instance_benar_kosong_tetap_kosong():
    from app.services import genieacs_service as acs

    assert acs._fh_rule_empty({}) is True
    blank = {"Protocol": {"_value": ""}, "StartIp": {"_value": ""},
             "EndIp": {"_value": ""}}
    assert acs._fh_rule_empty(blank) is True
    assert acs._fh_snapshot_from_device({"Rule": {"1": blank}}) == []


def test_d263_5_aturan_utuh_masuk_snapshot():
    from app.services import genieacs_service as acs

    rule = {"Enable": {"_value": 1}, "StartIp": {"_value": ""},
            "EndIp": {"_value": ""}, "Protocol": {"_value": "ALL"},
            "Interface": {"_value": "WAN"}, "Direction": {"_value": 1},
            "WanPort": {"_value": 0}}
    snapshot = acs._fh_snapshot_from_device({"Rule": {"1": rule}})
    assert [idx for idx, _old in snapshot] == ["1"]
    assert snapshot[0][1]["protocol"] == "ALL"


# ================================================================ D263-6
# Probe port 1 gagal sesaat tidak membuang kartu uplink.

from pathlib import Path

_FIXTURES263 = Path(__file__).parent / "fixtures" / "cli"
_CARDS263 = (
    "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
    "1    1     6    GTGO    GTGOG    8     V1.0.0  V2.1.0          INSERVICE\n"
    "1    1     19   HUVQ    HUVQ     2     V1.0.0  V2.1.0          INSERVICE\n"
)
_INVALID263 = "%Error 20202: Invalid input detected at '^' marker."
_BUSY263 = "%Error 99999: System busy, try again later"


def _discover_driver(monkeypatch, answers):
    drv = ZteC320Driver(host="192.0.2.8", cli_username="u",
                        cli_password="p", cli_protocol="ssh", cli_port=22,
                        snmp_community="c", snmp_port=161)
    status = (_FIXTURES263 / "zte_show_interface_port_status.txt").read_text()

    class FakeCli:
        async def send_command(self, command):
            if command == "show card":
                return _CARDS263
            for suffix, answer in answers.items():
                if command.endswith(suffix):
                    return status if answer == "STATUS" else answer
            return _INVALID263

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def fake_bulkwalk(_oid):
        return []

    monkeypatch.setattr(drv._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(drv, "_open_cli", lambda: FakeCli())
    return drv


@pytest.mark.asyncio
async def test_d263_6_port1_sibuk_port2_hidup_penemuan_gagal_jujur(monkeypatch):
    from app.drivers import zte_c320 as zc
    from app.drivers.errors import DriverError

    drv = _discover_driver(monkeypatch, {
        "xgei_1/19/1": _INVALID263,
        "gei_1/19/1": _BUSY263,
        "xgei_1/19/2": "STATUS",
    })
    zc._UPLINK_NAMES_CACHE.clear()
    try:
        with pytest.raises(DriverError):
            await drv._discover_uplinks()
    finally:
        zc._UPLINK_NAMES_CACHE.clear()


@pytest.mark.asyncio
async def test_d263_6_port1_sibuk_port2_tidak_ada_kartu_dilewati(monkeypatch):
    from app.drivers import zte_c320 as zc

    drv = _discover_driver(monkeypatch, {
        "xgei_1/19/1": _INVALID263,
        "gei_1/19/1": _BUSY263,
        "xgei_1/19/2": _INVALID263,
        "gei_1/19/2": _INVALID263,
    })
    zc._UPLINK_NAMES_CACHE.clear()
    try:
        names, _groups, found = await drv._discover_uplinks()
    finally:
        zc._UPLINK_NAMES_CACHE.clear()
    assert names == []
    assert found == {}


@pytest.mark.asyncio
async def test_d263_6_kartu_pon_dan_uplink_normal(monkeypatch):
    from app.drivers import zte_c320 as zc

    drv = _discover_driver(monkeypatch, {
        "xgei_1/19/1": "STATUS",
        "xgei_1/19/2": "STATUS",
    })
    zc._UPLINK_NAMES_CACHE.clear()
    try:
        names, _groups, found = await drv._discover_uplinks()
    finally:
        zc._UPLINK_NAMES_CACHE.clear()
    assert names == ["xgei_1/19/1", "xgei_1/19/2"]
    assert set(found) == {"xgei_1/19/1", "xgei_1/19/2"}


# ================================================================ D263-7
# test_connection: keluaran CLI kosong bukan "CLI responded".

@pytest.mark.asyncio
async def test_d263_7_cli_kosong_bukan_terbukti(monkeypatch):
    drv = ZteC320Driver(host="192.0.2.8", cli_username="u",
                        cli_password="p", cli_protocol="ssh", cli_port=22,
                        snmp_community="c", snmp_port=161)

    class FakeCli:
        async def send_command(self, _command):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def fake_bulkwalk(_oid):
        return [("1.3.6.1.2.1.1.3.0", "12345")]

    monkeypatch.setattr(drv._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(drv, "_open_cli", lambda: FakeCli())
    check = await drv.test_connection()
    assert check.cli_ok is False
    assert check.cli_message == "CLI returned no output"
    assert check.snmp_ok is True


@pytest.mark.asyncio
async def test_d263_7_cli_berisi_terbukti(monkeypatch):
    drv = ZteC320Driver(host="192.0.2.8", cli_username="u",
                        cli_password="p", cli_protocol="ssh", cli_port=22,
                        snmp_community="c", snmp_port=161)

    class FakeCli:
        async def send_command(self, _command):
            return "Software version: V2.1.0\n"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def fake_bulkwalk(_oid):
        return [("1.3.6.1.2.1.1.3.0", "12345")]

    monkeypatch.setattr(drv._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(drv, "_open_cli", lambda: FakeCli())
    check = await drv.test_connection()
    assert check.cli_ok is True


# ================================================================ D263-8
# Token IP rusak bersufiks huruf tidak terpotong jadi klaim sah.

def test_d263_8_sufiks_huruf_bukan_ip_sah():
    from app.drivers.onu_report import _host_ip_claims, _valid_host_ip

    claims = _host_ip_claims("Host ID: 1\nCurrent IP address: 10.0.0.5abc\n")
    assert claims[1]["ip"] == "10.0.0.5abc"
    assert _valid_host_ip(claims[1]["ip"]) is None


def test_d263_8_token_sah_dan_bertitik_tetap():
    from app.drivers.onu_report import _host_ip_claims

    claims = _host_ip_claims(
        "Host ID: 1\nCurrent IP address: 10.0.0.5\n"
        "Host ID: 2\nCurrent IP address: 10.0.0.5.6\n")
    assert claims[1]["ip"] == "10.0.0.5"
    assert claims[2]["ip"] == "10.0.0.5.6"


# ================================================================ D263-9
# Mode switchport di luar himpunan sah = tidak terbaca.

def test_d263_9_mode_sampah_tidak_terbaca():
    from app.drivers.zte_c320 import parse_uplink_config

    for bad in ("banana", "trunk extra", "acc"):
        text = (f"interface gei_1/2/1\n switchport mode {bad}\n"
                " switchport vlan 100 tag\n!\n")
        entry = parse_uplink_config(text, max_slot=32)["gei_1/2/1"]
        assert entry["mode"] is None, bad


def test_d263_9_mode_sah_terbaca():
    from app.drivers.zte_c320 import parse_uplink_config

    for good in ("access", "trunk", "hybrid"):
        text = f"interface gei_1/2/1\n switchport mode {good}\n!\n"
        entry = parse_uplink_config(text, max_slot=32)["gei_1/2/1"]
        assert entry["mode"] == good
    # Mode agregat smartgroup produksi tetap terbaca; token
    # sampah pada baris yang sama tidak.
    text = "interface smartgroup1\n smartgroup mode 802.3ad\n!\n"
    entry = parse_uplink_config(text, max_slot=32)["smartgroup1"]
    assert entry["lacp_mode"] == "802.3ad"
    text = "interface smartgroup1\n smartgroup mode banana\n!\n"
    entry = parse_uplink_config(text, max_slot=32)["smartgroup1"]
    assert entry["lacp_mode"] is None


# ================================================================ D263-10
# wifi-port tanpa SSID ditolak validator.

def test_d263_10_wifi_tanpa_ssid_ditolak():
    for bad in (None, "", "   "):
        with pytest.raises(CommandValidationError):
            za.build_wifi_port(
                1, 4, 11, wifi_port=1, enabled=True, mode="access",
                vlan_id=100, allowed_vlans=None, ssid=bad,
                auth_mode="wpa2", password="rahasia123", dhcp="none")


def test_d263_10_wifi_dengan_ssid_utuh():
    cmds = za.build_wifi_port(
        1, 4, 11, wifi_port=1, enabled=True, mode="access",
        vlan_id=100, allowed_vlans=None, ssid="Rumah Kita",
        auth_mode="wpa2", password="rahasia123", dhcp="none")
    assert "ssid ctrl wifi_0/1 name Rumah Kita" in cmds


# ================================================================ D263-11
# Subpohon PreSharedKey rusak tidak meledakkan ringkasan.

def test_d263_11_psk_rusak_password_none():
    from app.services import genieacs_service as acs

    assert acs._wlan_password({"PreSharedKey": "x"}) is None
    assert acs._wlan_password({"PreSharedKey": ["x"]}) is None
    assert acs._wlan_password({"PreSharedKey": {"1": "x"}}) is None


def test_d263_11_psk_normal_terbaca():
    from app.services import genieacs_service as acs

    node = {"PreSharedKey": {"1": {"KeyPassphrase": {"_value": "rahasia123"}}}}
    assert acs._wlan_password(node) == "rahasia123"
