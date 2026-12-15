"""Putaran 173 C/D.

C1: gerbang peran diagnostik view=running (running-config utuh
berkredensial pelanggan) ditegakkan di enqueue
(onu_service.MANAGER_ONLY_VIEWS), tetapi daftar recheck peran
worker MANAGER_JOB_TYPES cannot hold read_onu_running_config.
Admin yang diturunkan menjadi User selagi jobnya antre tetap
lolos cakupan OLT lewat Admin induknya, dan job itu dieksekusi
dengan wewenang basi — persis yang recheck putaran 107 ada untuk
mencegah. Daftar worker kini mencerminkan pemetaan
MANAGER_ONLY_VIEWS -> DIAGNOSTIC_JOBS.

D1: parse_ip_host_value menerima token IP rusak (999.999.999.999,
token terpotong) sebagai mode static ber-IP None, sama seperti
sentinel 0.0.0.0 "belum installed". Kandidat management/WAN
static ber-IP None membuat sinkron inventaris mengosongkan
ip_address/wan_ip_address tersimpan seolah device memang
tidak punya IP, padahal barisnya sekadar unreadable. Token
IP is not sah kini menjawab mode unknown (parse_management_ip
mengembalikan None = is not disentuh); sentinel tetap static
ber-IP None seperti keputusan DECISIONS.

D2: keluaran perintah config yang terpotong cap transport
(8 juta characters) is not diperiksa _send_config: %Error atau
prompt konfirmasi after titik potong is not terlihat, urutan
lanjut dan write [OK] sesudahnya melaporkan sukses palsu.
Jalur baca sudah menolak marker yang sama (_read); jalur tulis
kini gagal transient (hasil perintah is not diketahui, urutan
idempoten diulang percobaan berikutnya).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.drivers import onu_report
from app.drivers.transport.output import TRUNCATION_MARKER
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.worker import main as worker_main


# --- C1: recheck peran worker mencerminkan gerbang diagnostik running ---


def test_manager_job_types_mencerminkan_view_diagnostik_manager():
    from app.services.onu_service import DIAGNOSTIC_JOBS, MANAGER_ONLY_VIEWS

    for view in MANAGER_ONLY_VIEWS:
        assert DIAGNOSTIC_JOBS[view] in worker_main.MANAGER_JOB_TYPES
    # View diagnostik lain sah untuk User: tidak ikut tergerbang.
    for view, job_type in DIAGNOSTIC_JOBS.items():
        if view not in MANAGER_ONLY_VIEWS:
            assert job_type not in worker_main.MANAGER_JOB_TYPES


async def _run_diagnostic_job(monkeypatch, creator_role: str) -> dict:
    now = datetime.now(UTC)
    token = now
    job = SimpleNamespace(
        id=21, job_type="read_onu_running_config", status="running",
        started_at=token, created_at=now, first_claimed_at=now,
        created_by=7, onu_id=5, olt_id=8)
    olt = SimpleNamespace(
        id=8, deleted_at=None, is_active=True, host="192.0.2.8",
        cli_port=23, snmp_port=161)
    creator = SimpleNamespace(
        id=7, role=creator_role, deleted_at=None, is_active=True)
    onu = SimpleNamespace(id=5, olt_id=8)
    captured: dict = {}

    class _RunDb:
        async def get(self, model, _id, populate_existing=False):
            if model is Job:
                return job
            if model is Olt:
                return olt
            if model is User:
                return creator
            return onu

        async def scalar(self, _stmt):
            return 8

        async def execute(self, stmt, *_a, **_kw):
            # Recheck wewenang pembuat worker lima kolom
            # (putaran 590): jawab baris pembuat fixture.
            if "users.role" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (creator.id, creator.role,
                                   getattr(creator, "admin_id", None),
                                   creator.deleted_at,
                                   creator.is_active,
                                   getattr(creator,
                                           "must_change_password",
                                           False)),
                    rowcount=1)
            # Recheck pasangan (onu_id, olt_id) worker satu kolom
            # (putaran 589): jawab baris olt_id ONU fixture.
            if "onus.olt_id" in str(stmt):
                return SimpleNamespace(
                    first=lambda: (onu.olt_id,), rowcount=1)
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class _SessionCtx:
        async def __aenter__(self):
            return _RunDb()

        async def __aexit__(self, *_exc):
            return False

    async def fake_lock(_db, _olt_id, timeout_ms=None):
        return olt, True

    async def fake_hb(_job_id, stop, _token):
        await stop.wait()

    async def fake_execute(*_a, **_kw):
        captured["executed"] = True

    async def fake_cancel(_db, _job, reason, started_at=None):
        captured["cancelled"] = reason
        return True

    monkeypatch.setattr(worker_main, "SessionLocal", lambda: _SessionCtx())
    monkeypatch.setattr(worker_main.olt_repo, "try_lock_olt", fake_lock)
    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_hb)
    monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
    monkeypatch.setattr(worker_main.job_repo, "cancel_claimed", fake_cancel)
    monkeypatch.setattr(worker_main, "scope_olt_ids", lambda _u: None)
    await worker_main.run_job(21, 8, token)
    return captured


@pytest.mark.asyncio
async def test_diagnostik_running_pembuat_turun_peran_dibatalkan(monkeypatch):
    captured = await _run_diagnostic_job(monkeypatch, "user")
    assert "executed" not in captured
    assert "no longer authorized" in captured["cancelled"]


@pytest.mark.asyncio
async def test_diagnostik_running_manager_tetap_jalan(monkeypatch):
    captured = await _run_diagnostic_job(monkeypatch, "admin")
    assert captured.get("executed") is True
    assert "cancelled" not in captured


# --- D1: token IP rusak bukan static ber-IP kosong ---------------------


def test_ip_host_token_ip_rusak_tidak_dikenal():
    assert onu_report.parse_ip_host_value(
        "ip 999.999.999.999 mask 255.255.255.0 gateway 10.0.0.1"
    ) == {"mode": "unknown"}
    assert onu_report.parse_ip_host_value(
        "ip-address 999.999.999.999/24") == {"mode": "unknown"}
    assert onu_report.parse_ip_host_value(
        "ip 10.0.0 mask 255.255.255.0 gateway 10.0.0.1"
    ) == {"mode": "unknown"}


def test_ip_host_sentinel_tetap_static_tanpa_ip():
    parsed = onu_report.parse_ip_host_value(
        "ip 0.0.0.0 mask 255.255.255.0 gateway 10.0.0.1")
    assert parsed["mode"] == "static"
    assert parsed["ip"] is None
    parsed = onu_report.parse_ip_host_value(
        "ip 255.255.255.255 mask 255.255.255.0 gateway 10.0.0.1")
    assert parsed["mode"] == "static"
    assert parsed["ip"] is None


def test_management_ip_token_rusak_tidak_mengosongkan():
    body = (
        "gemport 2 flow 2\n"
        "flow 2 pri 2 vlan 100\n"
        "ip-host 2 ip 999.999.999.999 mask 255.255.255.0 "
        "gateway 10.0.0.1\n"
    )
    # None = parse ambigu: sinkron mempertahankan kolom lama,
    # bukan kandidat static ber-IP None yang mengosongkannya.
    assert onu_report.parse_management_ip(body) is None


def test_management_ip_sah_tetap_terbaca():
    body = (
        "gemport 2 flow 2\n"
        "flow 2 pri 2 vlan 100\n"
        "ip-host 2 ip 10.0.0.72 mask 255.255.255.0 gateway 10.0.0.1\n"
    )
    assert onu_report.parse_management_ip(body) == [(100, "static", "10.0.0.72", "255.255.255.0", "10.0.0.1", None)]


# --- D2: keluaran config terpotong bukan sukses -------------------------


class _FakeCli:
    """CLI palsu jalur prompt: keluaran per perintah dari peta."""

    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs
        self.sent: list[str] = []

    async def send_command_prompt(self, command: str) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "OLT(config)#")

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        return self.outputs.get(command, "OLT#")


def _driver():
    from app.drivers.zte_c320 import ZteC320Driver

    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161)


@pytest.mark.asyncio
async def test_send_config_keluaran_terpotong_gagal_transient():
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "tcont 1 profile P": f"keluaran raksasa\n{TRUNCATION_MARKER}",
    })
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P", "gemport 1 tcont 1"], persist=True)
    assert result.success is False
    assert result.transient is True
    # Perintah sesudah yang terpotong tidak dikirim: hasil
    # perintah pertama tidak diketahui.
    assert "gemport 1 tcont 1" not in cli.sent
    assert "write" not in cli.sent


@pytest.mark.asyncio
async def test_send_config_exit_terpotong_gagal_transient():
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "tcont 1 profile P": "OLT(config)#",
        "exit": f"sisa keluaran\n{TRUNCATION_MARKER}",
    })
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is False
    assert result.transient is True
    assert "write" not in cli.sent


@pytest.mark.asyncio
async def test_send_config_normal_tetap_sukses():
    cli = _FakeCli({
        "configure terminal": "OLT(config)#",
        "tcont 1 profile P": "OLT(config)#",
        "exit": "OLT#",
        "write": "Writing configuration into flash....[OK]\nOLT#",
    })

    async def fake_show(command, read_timeout=60, expect_string=None):
        cli.sent.append(command)
        return cli.outputs[command]

    cli.show = fake_show
    result = await _driver()._send_config(
        cli, ["tcont 1 profile P"], persist=True)
    assert result.success is True
    assert cli.sent[-1] == "write"
