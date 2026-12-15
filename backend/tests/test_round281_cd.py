"""Putaran 281 C/D: bukti zombie stale-release, kejujuran catch-up
purge, label rahasia berantai dan checkcode pada redaksi teks.

C281-1: stale-release menutup klaim basi ber-handler terisi sebagai
WorkerDied (requeue pending atau failed terminal), tetapi jendela
zombie thread transport hanya mengenali error_code JobTimeoutError.
Klaim basi berarti heartbeat berhenti >=5 menit: proses worker bisa
mati (thread ikut mati), tetapi bisa juga DB tak terjangkau selagi
proses hidup — handler urutan CLI (_send_config) terus mengirim
perintah tanpa menyentuh DB di antara perintah, kunci advisory-nya
lepas bersama koneksi yang mati, dan thread-nya masih mengirim
perintah sesudah sapuan. Baris WorkerDied pending di-requeue dengan
run_after=sekarang dan tanpa bukti zombie, jadi retry-nya sendiri
dan job tulis berikutnya langsung diklaim dan membuka sesi config
kedua di tengah thread itu — tumpang tindih yang sama dengan yang
jendela JobTimeoutError ada untuk mencegah (179 C1, 230 C1).
WorkerDied kini bukti zombie yang sama: predikat klaim dan probe
tulis langsung mengenalinya, pembatalan mempertahankannya, dan
requeue basi job tulis membawa lantai jeda jendela yang sama
dengan retry timeout (run_after digeser TIMEOUT_THREAD_WINDOW;
job non-tulis tetap segera).

C281-2: catch_up_purges mencatat purge sebagai "ran" begitu fn()
kembali tanpa melempar galat, padahal purge_graph_data dan
purge_housekeeping menelan timeout badannya sendiri
(_run_bounded mengembalikan None dan fungsi kembali normal).
Purge yang dibatalkan batas waktu tercatat berjalan padahal
ringkasan activity log-nya tidak pernah tertulis; daftar "ran"
adalah bukti yang dilaporkan catch-up, jadi ia harus berarti
purge benar-benar tuntas. Kedua fungsi purge kini mengembalikan
hasil purged-nya (None khusus timeout), dan catch-up hanya
mencatat nama bila hasilnya bukan None. Jalan per jam berikutnya
tetap mengulang purge yang timeout karena bukti ringkasannya
memang belum ada.

D281-1: redaksi teks melewatkan label rahasia berantai. Bentuk
`password-auth auth-password <nilai>` (mode auth ONT Huawei
diikuti label nilainya), `password password <nilai>`, dan
`auth-password password <nilai>` meredaksi token label kedua
sebagai "nilai" dan membocorkan nilai aslinya utuh — kelas yang
sama dengan token tipe nilai putaran 272 D1, satu lapis lebih
dalam. Awalan redaksi kini ikut mengonsumsi label rahasia
majemuk (token ber-hubung/underscore yang memuat segmen kata
kunci rahasia) dan pengulangan kata kunci yang sama persis
(backreference), sebelum nilai diredaksi. Nilai yang persis
kata kunci itu sendiri di akhir baris tetap teredaksi
(backtracking pola). Bentuk registrasi ONT `checkcode` dan
`authcode` (kredensial pendaftaran ONT, pasangan password-auth
Huawei) ikut kata kunci teks dan nama kunci terstruktur;
nama kunci `session_id`/`sessionId` ikut terstruktur, cermin
pola teks session= yang sudah ada.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.signal import valid_rx_dbm
from app.drivers.errors import is_secret_key_name, redact_secrets
from app.models.job import Job
from app.models.onu import OnuStatus
from app.repositories import job_repo, onu_repo
from app.services import job_service
from app.worker import schedules

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=1, all=lambda: [])

    async def scalar(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return None

    async def commit(self):
        pass

    async def rollback(self):
        pass


# ------------------------------------------------------------------- C281-1

def test_c281_1_jendela_zombie_klaim_memuat_workerdied():
    sql = _compiled(select(Job.id).where(
        job_repo._write_busy_condition(NOW)))
    assert "JobTimeoutError" in sql
    assert "WorkerDied" in sql
    assert "'pending'" in sql and "'failed'" in sql and "'cancelled'" in sql


async def test_c281_1_probe_zombie_memuat_workerdied():
    db = _CaptureDb()
    await job_repo.timeout_zombie_write_active(db, olt_id=31, now=NOW)
    sql = _compiled(db.statements[0])
    assert "JobTimeoutError" in sql
    assert "WorkerDied" in sql


def test_c281_1_pembatalan_mempertahankan_workerdied():
    sql = _compiled(select(job_repo.cancel_preserved_error_code()))
    assert "JobTimeoutError" in sql
    assert "WorkerDied" in sql


def test_c281_1_satu_definisi_bukti_zombie():
    assert set(job_repo.ZOMBIE_EVIDENCE_ERROR_CODES) == {
        "JobTimeoutError", "WorkerDied"}
    assert job_repo.preserved_zombie_error_code("WorkerDied") == "WorkerDied"
    assert job_repo.preserved_zombie_error_code(
        "JobTimeoutError") == "JobTimeoutError"
    assert job_repo.preserved_zombie_error_code("DriverError") is None
    assert job_repo.preserved_zombie_error_code(None) is None


async def test_c281_1_requeue_basi_tulis_berlantai_jendela():
    db = _CaptureDb()
    await job_repo.release_stale_locks(db, timedelta(minutes=5))
    requeued_sql = [_compiled(s) for s in db.statements
                    if "Worker died while the job was running; rescheduled"
                    in _compiled(s)]
    assert len(requeued_sql) == 1
    sql = requeued_sql[0]
    # run_after job tulis digeser satu jendela zombie (300 detik);
    # bentuk CASE atas job_type membedakan tulis dari non-tulis.
    assert "run_after=CASE" in sql
    assert "authorize_onu" in sql
    import re as _re

    stamps = sorted({datetime.fromisoformat(m) for m in _re.findall(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+\+00:00", sql)})
    assert len(stamps) >= 2
    diffs = {(b - a).total_seconds()
             for a, b in zip(stamps, stamps[1:])}
    assert 300 in diffs


def _pending_job(error_code):
    return SimpleNamespace(
        id=281001, job_type="authorize_onu", status="pending",
        created_by=None, olt_id=1, onu_id=None,
        started_at=NOW, handler_started_at=NOW,
        error_message="worker mati", error_code=error_code,
        finished_at=None, attempts=1, max_attempts=3)


async def test_c281_1_cancel_job_mempertahankan_workerdied():
    job = _pending_job("WorkerDied")

    class _Db(_CaptureDb):
        async def scalar(self, stmt, *args, **kwargs):
            return job

    ok_job = await job_service.cancel_job(_Db(), job.id, None)
    assert ok_job.status == "cancelled"
    assert ok_job.error_code == "WorkerDied"
    assert ok_job.started_at is None
    assert ok_job.handler_started_at is None


async def test_c281_1_cancel_job_kode_lain_tetap_dibersihkan():
    job = _pending_job("DriverError")

    class _Db(_CaptureDb):
        async def scalar(self, stmt, *args, **kwargs):
            return job

    ok_job = await job_service.cancel_job(_Db(), job.id, None)
    assert ok_job.status == "cancelled"
    assert ok_job.error_code is None


async def test_c281_1_cancel_claimed_mempertahankan_workerdied():
    job = SimpleNamespace(
        id=281002, job_type="authorize_onu", status="running",
        olt_id=1, onu_id=None, started_at=NOW,
        handler_started_at=None, error_code="WorkerDied",
        error_message=None, finished_at=None, duration_ms=None,
        locked_at=NOW, locked_by="tes281", attempts=2, max_attempts=3,
        created_by=None)
    db = _CaptureDb()
    ok = await job_repo.cancel_claimed(
        db, job, "OLT deleted/deactivated", started_at=NOW)
    assert ok is True
    assert job.status == "cancelled"
    assert job.error_code == "WorkerDied"
    assert job.started_at is None


# ------------------------------------------------------------------- C281-2

class _SchedSession:
    def __init__(self, scalars=()):
        self._scalars = list(scalars)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def scalar(self, stmt, *args, **kwargs):
        return self._scalars.pop(0) if self._scalars else None


async def test_c281_2_catchup_purge_timeout_tidak_tercatat_ran(monkeypatch):
    async def fake_graph_timeout():
        return None  # badan purge dibatalkan batas waktu

    async def fake_house():
        return {"activity_logs": 0}

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(scalars=[None, None]))
    monkeypatch.setattr(schedules, "purge_graph_data", fake_graph_timeout)
    monkeypatch.setattr(schedules, "purge_housekeeping", fake_house)
    now = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # 10:00 WIB
    assert await schedules.catch_up_purges(now) == ["purge_housekeeping"]


async def test_c281_2_catchup_purge_tuntas_tercatat_ran(monkeypatch):
    async def fake_graph():
        return {}

    async def fake_house():
        return {}

    monkeypatch.setattr(schedules, "SessionLocal",
                        lambda: _SchedSession(scalars=[None, None]))
    monkeypatch.setattr(schedules, "purge_graph_data", fake_graph)
    monkeypatch.setattr(schedules, "purge_housekeeping", fake_house)
    now = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
    assert await schedules.catch_up_purges(now) == [
        "purge_graph", "purge_housekeeping"]


async def test_c281_2_purge_graph_mengembalikan_hasil_dan_none_saat_timeout(
        monkeypatch):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def commit(self):
            pass

    async def fake_purge(_db):
        return {"signal": 3}

    async def fake_log(*_args, **_kwargs):
        return None

    monkeypatch.setattr(schedules, "SessionLocal", lambda: _Session())
    monkeypatch.setattr(schedules.graph_data_service, "purge_expired",
                        fake_purge)
    monkeypatch.setattr(schedules.activity_log_repo, "log_activity",
                        fake_log)
    assert await schedules.purge_graph_data() == {"signal": 3}

    async def hang_purge(_db):
        await asyncio.sleep(60)

    monkeypatch.setattr(schedules.graph_data_service, "purge_expired",
                        hang_purge)
    monkeypatch.setattr(schedules, "PURGE_TIMEOUT_S", 0.05)
    assert await asyncio.wait_for(schedules.purge_graph_data(), 5) is None


# ------------------------------------------------------------------- D281-1

@pytest.mark.parametrize("text,value", [
    ("ont add 0 1 password-auth auth-password ValA123 omci", "ValA123"),
    ("password-auth password ValD123", "ValD123"),
    ("secret-auth auth-secret ValF123", "ValF123"),
    ("token-auth auth-token ValG123", "ValG123"),
    ("password password ValH123", "ValH123"),
    ("key key ValI123", "ValI123"),
    ("secret secret ValJ123", "ValJ123"),
    ("community community ValK123", "ValK123"),
    ("auth-password password ValL123", "ValL123"),
    ("priv-password password ValM123", "ValM123"),
    ("user-password password ValN123", "ValN123"),
    ("wifi-password password ValO123", "ValO123"),
    ("password-mode auth-password ValAD123", "ValAD123"),
    ("ont add 0 1 checkcode-auth ValB123 omci", "ValB123"),
    ("checkcode ValZ123", "ValZ123"),
    ("checkcode-auth checkcode ValR123", "ValR123"),
    ("authcode ValS123", "ValS123"),
    ("authcode-auth authcode ValT123", "ValT123"),
    ("loid-auth loid LoidUser1 checkcode ValAA123", "ValAA123"),
])
def test_d281_1_label_berantai_dan_checkcode_teredaksi(text, value):
    out = redact_secrets(text)
    assert value not in out
    assert "<REDACTED>" in out


def test_d281_1_nilai_persis_kata_kunci_di_akhir_baris_tetap_teredaksi():
    # Nilai PPPoE yang persis "password" di akhir baris adalah nilai
    # sungguhan, bukan label kedua: pola harus mundur (backtrack)
    # dan meredaksinya, bukan mengonsumsi lalu gagal cocok.
    out = redact_secrets("pppoe 1 nat enable user bob password password")
    assert out.endswith("password <REDACTED>")


def test_d281_1_bentuk_sah_tidak_ikut_tersensor():
    assert redact_secrets("credentials expired") == "credentials expired"
    assert redact_secrets("session timeout") == "session timeout"
    assert redact_secrets("key default") == "key default"
    assert redact_secrets("task faulted (code 9007)") == \
        "task faulted (code 9007)"
    assert redact_secrets("monkey bypass ping") == "monkey bypass ping"


def test_d281_1_nama_kunci_terstruktur_baru():
    assert is_secret_key_name("checkcode") is True
    assert is_secret_key_name("authcode") is True
    assert is_secret_key_name("check_code") is True
    assert is_secret_key_name("session_id") is True
    assert is_secret_key_name("sessionId") is True
    assert is_secret_key_name("session") is False
    assert is_secret_key_name("monkey") is False
    assert is_secret_key_name("ping") is False
    assert is_secret_key_name("hotspot") is False
    assert is_secret_key_name("sessions") is False


# --- Pin tiga bug 2026-12-02 ------------------------------------------------

def test_status_perhatian_nilai_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)


def test_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    assert valid_rx_dbm(Decimal("-20.50")) == Decimal("-20.50")
    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    sql = _compiled(captured["stmt"])
    assert "date_bin" in sql
    assert "INTERVAL" in sql.upper()
