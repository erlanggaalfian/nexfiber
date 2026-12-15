"""Putaran 122 rotasi C (job/worker) + D (integrasi device).

- C122-1 penolakan LOGIN CLI after credentials were recently proven diterima
  baru-baru ini ditunda tanpa penalti, not digagalkan dengan
  pesan "periksa kredensial": terukur produksi OLT 1159
  2026-12-06, sync_unconfigured gagal SessionRefusedError
  "CLI login rejected by the device; check the OLT CLI credentials" pukul
  17:51:04 padahal sukses 17:49:55 dan 17:51:58 dan is not ada
  sesi CLI Nexfiber aktif (batas sesi device terpakai sesi di
  luar Nexfiber). Bukti kredensial = sukses job
  SESSION_PROGRESS_TYPES se-device dalam
  SESSION_CREDENTIAL_PROOF_WINDOW; penundaan tetap dibatasi
  _defer_expired sehingga kredensial yang benar-benar berotasi
  tetap gagal jujur after progres berhenti. Bukti kredensial
  only membantah penolakan login: koneksi ditolak/timeout tanpa
  sesi lain tetap kegagalan sungguhan (device is not menjawab),
  not ditunda seolah sesi sibuk.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    SessionRefusedError,
    is_auth_refusal,
    wrap_connect_error,
)
from app.drivers.errors import redact_secrets
from app.worker import main as worker


class _ScalarDb:
    """Sesi palsu: scalar mengembalikan Value yang disiapkan."""

    def __init__(self, value):
        self.value = value

    async def scalar(self, _stmt):
        return self.value


class _FailingDb:
    async def scalar(self, _stmt):
        raise RuntimeError("DB simulasi putus")


@pytest.mark.asyncio
async def test_kredensial_terbukti_sukses_baru_baru_ini():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=1))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is True


@pytest.mark.asyncio
async def test_kredensial_terbukti_di_tepi_jendela():
    now = datetime.now(UTC)
    db = _ScalarDb(now - worker.SESSION_CREDENTIAL_PROOF_WINDOW
                   + timedelta(seconds=1))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is True


@pytest.mark.asyncio
async def test_kredensial_tidak_terbukti_sukses_basi():
    """Sukses terakhir di luar jendela not bukti: kredensial bisa
    sudah berotasi sesudahnya, penolakan tetap kegagalan sungguhan."""
    now = datetime.now(UTC)
    db = _ScalarDb(now - worker.SESSION_CREDENTIAL_PROOF_WINDOW
                   - timedelta(seconds=1))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is False


@pytest.mark.asyncio
async def test_kredensial_tidak_terbukti_tanpa_sukses():
    assert await worker._credentials_recently_proven(
        _ScalarDb(None), 1159, 4242) is False


@pytest.mark.asyncio
async def test_kredensial_tidak_terbukti_tanpa_olt():
    now = datetime.now(UTC)
    assert await worker._credentials_recently_proven(
        _ScalarDb(now), None, 4242) is False


@pytest.mark.asyncio
async def test_kredensial_probe_gagal_bukan_bukti():
    """Probe DB yang gagal is not boleh mengubah kegagalan sungguhan
    menjadi penundaan: jawab was not proven (pola
    _other_cli_activity)."""
    assert await worker._credentials_recently_proven(
        _FailingDb(), 1159, 4242) is False


@pytest.mark.asyncio
async def test_kredensial_cap_naif_dibaca_utc():
    now = datetime.now(UTC).replace(tzinfo=None)
    db = _ScalarDb(now - timedelta(minutes=2))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is True


def test_jendela_bukti_kredensial_satu_basis_tenggat_penundaan():
    """Jendela bukti satu basis dengan tenggat penundaan: bukti
    berlaku selama tenggat 30-minute time limit dari progres terakhir belum
    lewat. Jendela 15-minute time limit lama membuat penolakan login pada
   -minute time limit 16-30 jatuh ke kegagalan sungguhan walau tenggatnya
    belum lewat dan device sehat (pemindai putaran 122)."""
    assert worker.SESSION_CREDENTIAL_PROOF_WINDOW == worker.DEFER_MAX_AGE
    assert "sync_unconfigured" in worker.SESSION_PROGRESS_TYPES


@pytest.mark.asyncio
async def test_bukti_kredensial_progres_20_menit_masih_berlaku():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=20))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is True


@pytest.mark.asyncio
async def test_bukti_kredensial_progres_31_menit_kedaluwarsa():
    now = datetime.now(UTC)
    db = _ScalarDb(now - timedelta(minutes=31))
    assert await worker._credentials_recently_proven(db, 1159, 4242) is False


@pytest.mark.asyncio
async def test_progres_hanya_sukses_yang_membuka_sesi_cli():
    """Saringan _last_progress_at: sukses test_connection wajib
    cli_ok=true (sukses SNMP saja not bukti sesi CLI) dan
    sukses delete_onu wajib raw_command terisi (hapus tanpa
    perintah device is not membuka sesi)."""
    captured = {}

    class _Db:
        async def scalar(self, stmt):
            captured["sql"] = str(stmt.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["dialect"]).dialect(),
                compile_kwargs={"literal_binds": True}))
            return None

    await worker._last_progress_at(
        _Db(), 31, 77, worker.SESSION_PROGRESS_TYPES)
    sql = captured["sql"]
    assert "cli_ok" in sql and "'true'" in sql
    assert "raw_command" in sql


@pytest.mark.asyncio
async def test_defer_jangkar_klaim_pertama_bukan_pembuatan():
    """Job ekor queue massal: created 3 jam lalu, klaim pertama
    sekarang, tanpa progres: belum kedaluwarsa. Job yang sudah
    menunda 2 jam sejak klaim pertama: kedaluwarsa absolut."""
    now = datetime.now(UTC)
    job = SimpleNamespace(
        created_at=now - timedelta(hours=3), first_claimed_at=now,
        olt_id=31, id=77)
    assert await worker._defer_expired(
        _ScalarDb(None), job, worker.WRITE_CLI_JOBS) is False
    job.first_claimed_at = now - timedelta(hours=2, minutes=1)
    assert await worker._defer_expired(
        _ScalarDb(None), job, worker.WRITE_CLI_JOBS) is True


@pytest.mark.asyncio
async def test_defer_tanpa_klaim_pertama_jatuh_ke_pembuatan():
    """Baris lama tanpa first_claimed_at memakai created_at
    seperti sebelumnya."""
    now = datetime.now(UTC)
    job = SimpleNamespace(
        created_at=now - timedelta(hours=3), first_claimed_at=None,
        olt_id=31, id=77)
    assert await worker._defer_expired(
        _ScalarDb(None), job, worker.WRITE_CLI_JOBS) is True


@pytest.mark.asyncio
async def test_sesi_baru_berakhir_dihitung_aktivitas_lain(monkeypatch):
    """Job CLI lain yang selesai sejak klaim peValue mulai adalah
    bukti sesi aktif di jendela eksekusi penilai, walau saat
    penilaian is not ada lagi sesi yang berjalan."""
    from app.repositories import job_repo

    captured = {}

    class _Db:
        async def scalar(self, stmt):
            captured["sql"] = str(stmt.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["dialect"]).dialect(),
                compile_kwargs={"literal_binds": True}))
            return 999

    since = datetime.now(UTC)
    assert await job_repo.exists_cli_job_finished_since(
        _Db(), 31, 77, since) is True
    assert "finished_at >=" in captured["sql"]
    assert await job_repo.exists_cli_job_finished_since(
        _Db(), 31, 77, None) is False


def test_reap_shutdown_menutup_penyelesaian_terburuk():
    """Reap after cancel menutup requeue ter-shield 5 seconds
    plus penghentian heartbeat 5+2 seconds di finally run_job."""
    assert worker.SHUTDOWN_REAP_S >= 12.0


@pytest.mark.asyncio
async def test_heartbeat_gagal_tercatat_dengan_sebab(monkeypatch, caplog):
    """Kegagalan heartbeat tercatat beserta traceback-nya supaya
    operator bisa membedakan DB putus dari pool habis."""
    import asyncio
    import logging

    @asynccontextmanager
    async def broken_session():
        raise RuntimeError("pool simulasi habis")
        yield

    monkeypatch.setattr(worker, "SessionLocal", broken_session)
    monkeypatch.setattr(worker, "JOB_HEARTBEAT_INTERVAL_S", 0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(worker._heartbeat_loop(77, stop, None))
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    records = [r for r in caplog.records if "heartbeat job 77" in r.message]
    assert records and records[0].exc_info is not None


# --- Penanda penolakan login (auth_refused) -------------------------------


class NetmikoAuthenticationException(Exception):
    pass


def test_wrap_connect_menandai_penolakan_login():
    wrapped = wrap_connect_error(NetmikoAuthenticationException("login failed"))
    assert isinstance(wrapped, SessionRefusedError)
    assert wrapped.auth_refused is True
    assert is_auth_refusal(wrapped) is True


def test_wrap_connect_koneksi_ditolak_bukan_penolakan_login():
    """Koneksi ditolak/timeout adalah device is not menjawab,
    not penolakan login: bukti kredensial is not membantahnya."""
    for exc in (ConnectionRefusedError("refused"), TimeoutError("t"),
                ConnectionResetError("reset")):
        wrapped = wrap_connect_error(exc)
        assert isinstance(wrapped, SessionRefusedError)
        assert wrapped.auth_refused is False
        assert is_auth_refusal(wrapped) is False


def test_is_auth_refusal_nama_mentah():
    assert is_auth_refusal(NetmikoAuthenticationException("x")) is True
    assert is_auth_refusal(SessionRefusedError("x")) is False
    assert is_auth_refusal(
        SessionRefusedError("x", auth_refused=True)) is True
    assert is_auth_refusal(ConnectionResetError("x")) is False


# --- Wiring run_job: tiga cabang penolakan ---------------------------------


class _FakeDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt
        self.commits = 0
        self.rollbacks = 0

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        # first(): bacaan tiga kolom identitas cap zombie (586).
        return SimpleNamespace(
            rowcount=0,
            first=lambda: (getattr(self._olt, "host", None),
                           getattr(self._olt, "cli_port", None),
                           getattr(self._olt, "snmp_port", None)))


def _job():
    return SimpleNamespace(
        id=77, job_type="read_onu_running_config", status="running",
        attempts=1, max_attempts=3, olt_id=31,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None, result=None,
        created_by=None, onu_id=None, created_at=None,
    )


def _wire(monkeypatch, job, handler, *, cred_proven):
    db = _FakeDb(job, SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host="192.0.2.1", cli_port=22, snmp_port=161))

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_lock(_olt_id):
        yield True

    async def fake_proven(*_a, **_kw):
        return cred_proven

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_lock)
    monkeypatch.setattr(worker, "_credentials_recently_proven", fake_proven)
    worker._cli_sessions.clear()
    return db


@pytest.mark.asyncio
async def test_login_ditolak_kredensial_terbukti_ditunda(monkeypatch):
    """Kasus OLT 1159: login is rejected sesaat, credentials were recently proven
    diterima semenit lalu, tanpa sesi Nexfiber lain: tunda tanpa
    penalti dengan sebab yang jujur, not gagal "periksa
    kredensial"."""
    job = _job()

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError(
            "CLI login rejected by the device; check the OLT CLI credentials",
            auth_refused=True)

    _wire(monkeypatch, job, handler, cred_proven=True)
    await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0  # penundaan: percobaan tidak terbakar
    assert job.error_code is None
    assert "credentials were recently proven" in job.error_message


@pytest.mark.asyncio
async def test_koneksi_ditolak_kredensial_terbukti_tetap_gagal(monkeypatch):
    """Koneksi is rejected (device is not menjawab) is not dibantah
    bukti kredensial: tetap kegagalan sungguhan dengan retry,
    percobaan terbakar dan kode galat tercatat."""
    job = _job()

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError("CLI connection to the OLT was refused by the device")

    _wire(monkeypatch, job, handler, cred_proven=True)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "SessionRefusedError"
    assert job.attempts == 1


@pytest.mark.asyncio
async def test_login_ditolak_tanpa_bukti_tetap_gagal(monkeypatch):
    """Login is rejected tanpa bukti kredensial baru diterima (mis.
    kredensial memang berotasi): kegagalan sungguhan seperti
    sebelumnya, pesan kredensial kini jujur."""
    job = _job()

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError(
            "CLI login rejected by the device; check the OLT CLI credentials",
            auth_refused=True)

    _wire(monkeypatch, job, handler, cred_proven=False)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "SessionRefusedError"
    assert job.attempts == 1


# --- D122-1 redaksi kredensial tertanam di URL ------------------------------


def test_redaksi_sandi_url_tertanam():
    """URL berkredensial cannot hold kata kunci rahasia, jadi pola
    kata kunci lama membiarkan sandinya lolos ke raw_command,
    raw_output, dan log aktivitas. Sandi diganti, pengguna dan
    sisa URL dipertahankan."""
    out = redact_secrets(
        "tr069-mgmt 1 acs http://acsuser:s3cret@192.0.2.10:7547/cwmp")
    assert "s3cret" not in out
    assert out == "tr069-mgmt 1 acs http://acsuser:<REDACTED>@192.0.2.10:7547/cwmp"


def test_redaksi_url_tanpa_sandi_tidak_tersentuh():
    for text in ("acs http://192.0.2.10:7547/cwmp",
                 "acs https://acsuser@192.0.2.10/cwmp",
                 "show gpon onu state"):
        assert redact_secrets(text) == text


# --- C122-2 invarian sekali-percobaan di titik pakai ------------------------


@pytest.mark.asyncio
async def test_shutdown_reboot_max_attempts_bukan_satu_tetap_ditutup(monkeypatch):
    """Job reboot yang handlernya sudah mulai ditutup gagal walau
    barisnya ber-max_attempts > 1 (warisan/suntingan manual):
    mark_failed tanpa penegakan ini akan me-retry-nya dan reboot
    berjalan dua kali."""
    job = _job()
    job.job_type = "reboot_onu"
    job.attempts = 1
    job.max_attempts = 3
    db = _FakeDb(job, SimpleNamespace(id=31))

    @asynccontextmanager
    async def fake_session():
        yield db

    monkeypatch.setattr(worker, "SessionLocal", fake_session)
    await worker._requeue_on_shutdown(
        job.id, job.started_at, handler_started=True,
        job_type="reboot_onu")
    assert job.status == "failed"
    assert job.attempts == 3


@pytest.mark.asyncio
async def test_stale_release_kelas_sekali_percobaan_selalu_habis():
    """UPDATE exhausted stale-release contains kelas
    sekali-percobaan tanpa bergantung max_attempts baris, dan
    UPDATE requeue mengecualikannya: worker mati di tengah
    reboot is not pernah mengantrekan reboot kedua."""
    from app.repositories import job_repo

    statements = []

    class _Result:
        rowcount = 0

        def all(self):
            return []

    class _Db:
        async def execute(self, stmt):
            statements.append(str(stmt.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["dialect"]).dialect(),
                compile_kwargs={"literal_binds": True})))
            return _Result()

        async def commit(self):
            pass

    await job_repo.release_stale_locks(_Db(), timedelta(minutes=5))
    exhausted_sql = next(s for s in statements if "RETURNING" in s)
    # Putaran 179 C3 menambah cabang klaim yatim pra-handler
    # (handler_started_at IS NULL) sebelum cabang requeue
    # biasa; cabang requeue worker-mati adalah yang memuat
    # WorkerDied tanpa RETURNING.
    requeued_sql = next(
        s for s in statements
        if "UPDATE jobs" in s and "RETURNING" not in s
        and "WorkerDied" in s)
    assert "IN ('reboot_onu'" in exhausted_sql
    assert "NOT IN ('reboot_onu'" in requeued_sql


def _mng_pppoe(body_lines: str):
    from app.drivers.zte_c320 import parse_onu_running_state

    out = (
        "interface gpon-onu_1/2/3:46\n"
        " tcont 1 profile PROFIL\n"
        " gemport 1 tcont 1\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        + body_lines
        + "\n!\n"
    )
    _iface, mng = parse_onu_running_state(out)
    return mng


def test_pppoe_mng_sandi_menggantung_tidak_mengarang():
    """Baris pppoe berakhir on kata password, baris berikutnya
    baris stanza sah: parser mng lama menangkap "flow" sebagai
    password. Keadaan must be unreadable, not karangan."""
    mng = _mng_pppoe(
        "  pppoe 1 nat enable user bob password\n"
        "  flow 1 switchport-bind enable")
    assert mng is None


def test_pppoe_mng_sandi_menggantung_di_ujung_body():
    mng = _mng_pppoe("  pppoe 1 nat enable user bob password")
    assert mng is None


def test_pppoe_mng_utuh_terbaca():
    mng = _mng_pppoe("  pppoe 1 nat enable user bob@isp password s3cret")
    assert mng is not None
    assert mng["pppoe"] == {1: {"nat": True, "user": "bob@isp",
                                 "password": "s3cret"}}


def test_pppoe_mng_tanpa_sandi_terbaca():
    mng = _mng_pppoe("  pppoe 1 nat enable user bob")
    assert mng is not None
    assert mng["pppoe"] == {1: {"nat": True, "user": "bob",
                                 "password": ""}}


def _acs_val(v):
    return {"_value": v}


def _acs_conn(name, enable, **extra):
    node = {"Name": _acs_val(name), "Enable": _acs_val(enable),
            "ConnectionStatus": _acs_val("Connected")}
    node.update({k: _acs_val(v) for k, v in extra.items()})
    return node


def _acs_device(ppp=None, ip=None):
    wcd = {}
    if ppp:
        wcd["1"] = {"WANPPPConnection": {str(i + 1): n for i, n in enumerate(ppp)}}
    if ip:
        wcd[str(len(wcd) + 1)] = {
            "WANIPConnection": {str(i + 1): n for i, n in enumerate(ip)}}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": wcd}}}}


class _AcsFakeDb:
    async def commit(self):
        pass


class _AcsFakeOnu:
    id = 7
    olt_id = 3
    config_method = "tr069"
    onu_mode = None
    wan_mode = None
    wan_vlan = None
    wan_ip_address = None
    pppoe_username = None
    pppoe_password_enc = None


class _AcsWanClient:
    def __init__(self, device, queued=False):
        self.device = device
        self.queued = queued
        self.calls = []

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params, timeout=None):
        self.calls.append(params)
        return self.queued


@pytest.mark.asyncio
async def test_webpage_tr069_menonaktifkan_wan_internet():
    """Mode webpage wajib menonaktifkan koneksi internet ACS di
    device dan mengosongkan kredensial PPPoE DB; cabang lama
    menjawab terkirim tanpa panggilan ACS apa pun."""
    from app.services import tr069_service as tr069

    device = _acs_device(
        ppp=[_acs_conn("INTERNET", True, ConnectionType="IP_Routed",
                       Username="lama")],
        ip=[_acs_conn("INTERNET", True, ConnectionType="IP_Routed")])
    client = _AcsWanClient(device)
    onu = _AcsFakeOnu()
    onu.pppoe_username = "lama"
    onu.pppoe_password_enc = "enc"
    res = await tr069._run_wan_mode(_AcsFakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "webpage"})
    assert not res["failed"] and not res["queued"]
    disabled = {p for c in client.calls for p, v in c.items()
                if p.endswith(".Enable") and v[0] is False}
    assert any("WANPPPConnection.1.Enable" in p for p in disabled)
    assert any("WANIPConnection.1.Enable" in p for p in disabled)
    assert onu.wan_mode == "webpage"
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None


@pytest.mark.asyncio
async def test_webpage_tr069_terantre_tidak_menulis_db():
    from app.services import tr069_service as tr069

    device = _acs_device(
        ppp=[_acs_conn("INTERNET", True, ConnectionType="IP_Routed")])
    client = _AcsWanClient(device, queued=True)
    onu = _AcsFakeOnu()
    onu.pppoe_username = "lama"
    res = await tr069._run_wan_mode(_AcsFakeDb(), onu, client, "dev1", {
        "onu_mode": "routing", "wan_mode": "webpage"})
    assert res["queued"]
    assert onu.wan_mode is None
    assert onu.pppoe_username == "lama"


@pytest.mark.asyncio
async def test_pemulihan_snapshot_acl_terantre_gagal_sesaat(monkeypatch):
    """Task pemulihan snapshot ACL yang terantre (202) adalah
    gagal sesaat supaya job di-retry, not pemulihan tuntas."""
    from app.services import genieacs_service as acs

    async def fake_send(_client, _device_id, _idx, _fields,
                        include_defaults=False):
        return {"sent": [], "queued": ["acl_rule"], "failed": [],
                "failed_transient": []}

    monkeypatch.setattr(acs, "_send_fh_rule", fake_send)
    res = await acs._fh_restore_snapshot(
        object(), "dev1", [("1", {"enable": True})])
    assert res["failed_transient"] == ["acl_rule"]


def test_redaksi_community_encrypt_dan_host():
    from app.drivers.errors import redact_secrets

    assert redact_secrets(
        "snmp-server community encrypt $1$abc123 ro") == \
        "snmp-server community <REDACTED> ro"
    assert redact_secrets(
        "snmp-server host 10.0.0.1 public") == \
        "snmp-server host 10.0.0.1 <REDACTED>"
    assert redact_secrets(
        "snmp-server host 10.0.0.1 version 2c trapcomm") == \
        "snmp-server host 10.0.0.1 version 2c <REDACTED>"
    assert redact_secrets(
        "snmp-server community default ro") == \
        "snmp-server community <REDACTED> ro"
    assert redact_secrets("key default") == "key default"


def test_redaksi_kunci_majemuk_underscore():
    from app.drivers.errors import redact_secrets

    assert redact_secrets('{"pppoe_password": "abc123"}') == \
        '{"pppoe_password <REDACTED>}'
    assert redact_secrets("wifi_key: x") == "wifi_key <REDACTED>"
    assert redact_secrets("WEPKey x") == "WEPKey <REDACTED>"


def test_oper_state_nilai_rusak_tidak_mengarang():
    from app.drivers.zte_c320 import _parse_pon_oper_states

    descr = [("1.3.6.1.2.1.2.2.1.2.5", "gpon-olt_1/2/3"),
             ("1.3.6.1.2.1.2.2.1.2.6", "gpon-olt_1/2/4"),
             ("1.3.6.1.2.1.2.2.1.2.7", "gpon-olt_1/2/5"),
             ("1.3.6.1.2.1.2.2.1.2.8", "gpon-olt_1/2/6"),
             ("1.3.6.1.2.1.2.2.1.2.9", "gpon-olt_1/2/7")]
    oper = [("1.3.6.1.2.1.2.2.1.8.5", "-1"),
            ("1.3.6.1.2.1.2.2.1.8.6", "x2y"),
            ("1.3.6.1.2.1.2.2.1.8.7", "1.0"),
            ("1.3.6.1.2.1.2.2.1.8.8", "up(1)"),
            ("1.3.6.1.2.1.2.2.1.8.9", 2)]
    out = _parse_pon_oper_states(descr, oper)
    # Nilai rusak ditandai None (303 D6): tidak mengarang
    # keadaan, dan refresh menulis NULL alih-alih membiarkan
    # keadaan lama bertahan.
    assert out == {(2, 3): None, (2, 4): None, (2, 5): None,
                   (2, 6): "up", (2, 7): "down"}


def test_path_tr069_raksasa_pesan_terbatas():
    from app.core.exceptions import AppError
    from app.services import genieacs_service as acs

    giant = "InternetGatewayDevice." + "A" * 100_000 + ".Enable"
    with pytest.raises(AppError) as exc:
        acs._require_igd_path(giant)
    assert len(str(exc.value)) < 300


@pytest.mark.asyncio
async def test_verify_serial_baris_terpotong_bukan_absent():
    """Baris posisi target terpotong sebelum SN: is not terparse,
    tetapi baris device itu ada: verdict unverified, bukan
    absent yang mengizinkan hapus idempoten."""
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="telnet", cli_port=23, snmp_community="c",
        snmp_port=161)
    baseinfo = (
        "OnuIndex            Type        Mode    AuthInfo                State\n"
        "-------------------------------------------------------------------------------\n"
        "gpon-onu_1/6/1:1    ALL-ONT     sn      SN:ZTEGC1234567       ready\n"
        "gpon-onu_1/6/1:2    HG8145V5    sn\n"
    )

    class _Cli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def show(self, _command, read_timeout=60):
            return baseinfo

        send_command = show

    driver._open_cli = lambda: _Cli()
    assert await driver.verify_onu_serial(6, 1, 2, "HWTC12345678") == \
        "unverified"
    assert await driver.verify_onu_serial(6, 1, 1, "ZTEGC1234567") == \
        "unverified"


def test_migrasi_first_claimed_at_berantai():
    from pathlib import Path

    versions = Path(__file__).resolve().parent.parent / "alembic" / "versions"
    body = (versions / "e2130a000026_jobs_first_claimed_at.py").read_text()
    assert 'revision: str = "e2130a000026"' in body
    assert 'down_revision: Union[str, None] = "e2130a000025"' in body
    assert '"first_claimed_at"' in body


def test_redaksi_nama_parameter_tr069_menempel():
    """Nama parameter TR-069 menempelkan kata kunci rahasia tanpa
    batas kata: teks bebas berisi nama beserta nilainya wajib
    teredaksi, not only payload struktural."""
    from app.drivers.errors import redact_secrets

    assert redact_secrets(
        "ConnectionRequestPassword: s3cret") == \
        "ConnectionRequestPassword <REDACTED>"
    assert redact_secrets(
        '"WPAKeyPassphrase": "s3cret"') == \
        '"WPAKeyPassphrase <REDACTED>'
    assert redact_secrets(
        "InternetGatewayDevice.ManagementServer."
        "ConnectionRequestPassword s3cret") == \
        "InternetGatewayDevice.ManagementServer." \
        "ConnectionRequestPassword <REDACTED>"


def test_redaksi_kata_sah_menempel_tidak_tersensor():
    from app.drivers.errors import redact_secrets

    assert redact_secrets("bypass mode enable") == "bypass mode enable"
    assert redact_secrets("monkey see") == "monkey see"


def test_redaksi_bentuk_lama_tetap_tertangkap():
    """Regresi: pola URL is not menggeser redaksi kata kunci yang
    sudah ada (PPPoE, community, kunci WiFi, JSON)."""
    assert redact_secrets("pppoe 1 nat enable user bob password s3cret") == \
        "pppoe 1 nat enable user bob password <REDACTED>"
    assert redact_secrets("snmp-server community public view 1.3 ro") == \
        "snmp-server community <REDACTED> view 1.3 ro"
    assert redact_secrets("ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key s3cret") == \
        "ssid auth wpa wifi_0/1 wpa2-psk encrypt aes key <REDACTED>"
    assert redact_secrets('{"password": "s3cret"}') == \
        '{"password <REDACTED>}'
