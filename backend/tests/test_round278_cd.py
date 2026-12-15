"""Putaran 278 C/D: catch-up partisi per jam, redaksi rekursif result
di jalur baca dan scrub permanen, terminator END log status VPN.

C278-1: catch-up partisi activity_logs hanya berjalan sekali sesudah
boot (job date boot+15 detik). Cron tanggal 25 membuat partisi bulan
berikutnya; bila cron itu gagal sesaat selagi worker hidup (DB putus
melewati tenggang misfire 1 jam, deadlock sesudah anggaran retry
habis), partisi bulan berikutnya tidak pernah dibuat sampai restart
berikutnya dan baris bulan itu menumpuk di partisi DEFAULT. Catch-up
backup (266 C3) dan purge (275 C1) sudah per jam dengan alasan yang
sama; partisi tertinggal. Jalan per jam dibuat murah: partisi yang
sudah ada tidak lagi menjalankan ALTER TABLE SET parameter autovacuum
(ACCESS EXCLUSIVE sesaat) pada tiap jalan — CREATE dan ALTER berjalan
dalam satu transaksi yang sama, jadi partisi yang ada pasti sudah
berparameter; yang tersisa per jalan hanya probe to_regclass dan
bacaan bulan DEFAULT.

D278-1: putaran 275 D2 meredaksi result job rekursif di titik tulis
mark_success, tetapi dua lapis lain masih tingkat-atas saja. Jalur
baca redact_job hanya menutup kunci yang dikenal (raw_command,
raw_output, commands, debug_log.command/output, empat kunci teks),
jadi rahasia bersarang pada baris warisan sebelum 275
(result.steps[].command berpassword PPPoE, result.nested.password,
result.password tingkat atas) tetap keluar ke semua pembaca JobOut.
Scrub permanen housekeeping (_redact_terminal_job_text) juga hanya
kunci tingkat atas, dan saringan SQL loop-nya mensyaratkan has_key
tingkat atas, sehingga baris berrahasia bersarang saja tidak pernah
diproses dan salinan mentahnya bertahan 180 hari di DB/backup.
Ketiga lapis kini memakai satu definisi rekursif yang sama
(job_repo._redact_result_value); output/running_config job sensitif
manager tetap utuh (keputusan pemilik, digerbang peran sesudahnya).

D278-2: bacaan log status OpenVPN menerima terminator END di mana
pun (`any(line == "END")`). Format status-version 2 mengakhiri
berkas dengan END; baris isi sesudah END berarti bacaan tercampur
dua generasi tulis (berkas ditimpa/append di tengah baca), bukan
daftar klien yang sah. Bacaan seperti itu kini diperlakukan tidak
utuh (OSError, pola bacaan terpotong putaran 209 D3): keadaan tunnel
terakhir dipertahankan, bukan diparse sebagian.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.signal import valid_rx_dbm
from app.models.onu import OnuStatus
from app.repositories import job_repo, onu_repo
from app.services import housekeeping_service, job_service, vpn_service
from app.worker import schedules

NOW = datetime(2026, 12, 10, 17, 0, tzinfo=UTC)
SECRET_CMD = "pppoe 1 nat enable user pelanggan password rahasia123"


def _job(result, job_type="onu_mode", error_message=None):
    return SimpleNamespace(
        id=7, job_type=job_type, status="success", priority=100,
        payload={}, result=result, olt_id=1, onu_id=2, created_by=3,
        attempts=1, max_attempts=3, created_at=NOW, started_at=NOW,
        finished_at=NOW, duration_ms=5, error_message=error_message,
        error_code=None)


# ================================================================ C278-1

@pytest.mark.asyncio
async def test_c278_1_catchup_partisi_terdaftar_per_jam():
    scheduler = schedules.start_scheduler({})
    try:
        jobs = [j for j in scheduler.get_jobs()
                if j.func is schedules.ensure_activity_log_partitions]
        triggers = sorted(type(j.trigger).__name__ for j in jobs)
        assert triggers == ["DateTrigger", "IntervalTrigger"]
        interval = next(j for j in jobs
                        if type(j.trigger).__name__ == "IntervalTrigger")
        assert interval.trigger.interval == timedelta(hours=1)
        assert interval.max_instances == 1
    finally:
        scheduler.shutdown(wait=False)


class _PartitionSession:
    """Sesi palsu _create_partition_attempt: scalar to_regclass
    menjawab `exists`, execute mencatat teks pernyataan."""

    def __init__(self, exists):
        self.exists = exists
        self.statements: list[str] = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def scalar(self, stmt, *_a, **_kw):
        text = str(stmt)
        if "to_regclass" in text:
            return self.exists
        if "EXISTS" in text:
            return False
        return None

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(str(stmt))
        return SimpleNamespace(rowcount=0)

    async def commit(self):
        self.committed = True


@pytest.mark.asyncio
async def test_c278_1_partisi_ada_tanpa_alter(monkeypatch):
    session = _PartitionSession(exists="activity_logs_2026_12")
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    await schedules._create_partition_attempt(
        date(2026, 12, 1), date(2027, 1, 1), "activity_logs_2026_12",
        "CREATE TABLE IF NOT EXISTS activity_logs_2026_12 "
        "PARTITION OF activity_logs FOR VALUES FROM ('2026-12-01') "
        "TO ('2027-01-01')", "autovacuum_vacuum_threshold = 500")
    # Partisi sudah ada: tidak ada DDL sama sekali pada jalan per jam
    # (ALTER SET lama mengambil kunci ACCESS EXCLUSIVE tiap jalan).
    assert session.statements == []


@pytest.mark.asyncio
async def test_c278_1_partisi_belum_ada_tetap_dibuat(monkeypatch):
    session = _PartitionSession(exists=None)
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    await schedules._create_partition_attempt(
        date(2026, 12, 1), date(2027, 1, 1), "activity_logs_2026_12",
        "CREATE TABLE IF NOT EXISTS activity_logs_2026_12 "
        "PARTITION OF activity_logs FOR VALUES FROM ('2026-12-01') "
        "TO ('2027-01-01')", "autovacuum_vacuum_threshold = 500")
    joined = "\n".join(session.statements)
    assert "CREATE TABLE IF NOT EXISTS activity_logs_2026_12" in joined
    assert "ALTER TABLE activity_logs_2026_12 SET" in joined
    assert session.committed


# ================================================================ D278-1

def _nested_result():
    return {
        "steps": [{"command": SECRET_CMD, "ok": True}],
        "nested": {"password": "rahasia456", "label": "tetap"},
        "password": "rahasia789",
        "raw_command": SECRET_CMD,
        "count": 3,
    }


@pytest.mark.parametrize("viewer", [None, SimpleNamespace(role="user"),
                                    SimpleNamespace(role="superadmin")])
def test_d278_1_redact_job_bersarang_semua_pembaca(viewer):
    out = job_service.redact_job(_job(_nested_result()), viewer)
    dumped = out.model_dump_json()
    assert "rahasia123" not in dumped
    assert "rahasia456" not in dumped
    assert "rahasia789" not in dumped
    assert out.result["nested"]["password"] is None
    assert out.result["password"] is None
    assert out.result["nested"]["label"] == "tetap"
    assert out.result["count"] == 3
    assert out.result["steps"][0]["ok"] is True


def test_d278_1_redact_job_output_sensitif_manager_tetap_utuh():
    config = "interface gpon-onu_1/4/1:11\n pppoe 1 password rahasia123\n"
    job = _job({"output": config, "raw_command": SECRET_CMD},
               job_type="read_onu_running_config")
    manager = job_service.redact_job(
        job, SimpleNamespace(role="superadmin"))
    # Config utuh keputusan pemilik untuk manager; raw_command tetap
    # tersensor untuk semua pembaca.
    assert manager.result["output"] == config
    assert "rahasia123" not in manager.result["raw_command"]
    plain = job_service.redact_job(job, SimpleNamespace(role="user"))
    assert plain.result["output"] is None


def test_d278_1_scrub_permanen_bersarang():
    job = _job(_nested_result(), error_message="gagal: " + SECRET_CMD)
    changed = housekeeping_service._redact_terminal_job_text(job)
    assert changed
    import json

    dumped = json.dumps(job.result)
    assert "rahasia123" not in dumped
    assert "rahasia456" not in dumped
    assert "rahasia789" not in dumped
    assert job.result["nested"]["password"] is None
    assert job.result["nested"]["label"] == "tetap"
    assert "rahasia123" not in job.error_message


def test_d278_1_scrub_permanen_bersih_tidak_berubah():
    job = _job({"count": 3, "steps": [{"command": "vlan 100"}]})
    assert not housekeeping_service._redact_terminal_job_text(job)
    assert job.result == {"count": 3, "steps": [{"command": "vlan 100"}]}


# ================================================================ D278-2

_STATUS_OK = (
    "TITLE,OpenVPN 2.6\n"
    "CLIENT_LIST,tunnel-a,203.0.113.9:51234,10.8.0.2,,1000,2000,"
    "Thu Dec 10 17:00:00 2026\n"
    "END\n"
)


def _read_status(monkeypatch, tmp_path, text):
    log_file = tmp_path / "status.log"
    log_file.write_text(text)
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log_file)
    vpn_service._status_log_cache.clear()
    return vpn_service._read_live_status_sync()


def test_d278_2_end_di_akhir_terbaca(monkeypatch, tmp_path):
    live = _read_status(monkeypatch, tmp_path, _STATUS_OK)
    assert live["tunnel-a"]["tunnel_ip"] == "10.8.0.2"


def test_d278_2_isi_sesudah_end_ditolak(monkeypatch, tmp_path):
    torn = _STATUS_OK + (
        "CLIENT_LIST,tunnel-b,203.0.113.10:51235,10.8.0.3,,3000,4000,"
        "Thu Dec 10 17:00:01 2026\n")
    with pytest.raises(OSError):
        _read_status(monkeypatch, tmp_path, torn)


def test_d278_2_tanpa_end_ditolak(monkeypatch, tmp_path):
    with pytest.raises(OSError):
        _read_status(monkeypatch, tmp_path,
                     _STATUS_OK.replace("END\n", ""))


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
    from sqlalchemy.dialects import postgresql

    sql = str(captured["stmt"].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "date_bin" in sql
    assert "INTERVAL" in sql.upper()
