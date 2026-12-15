"""Putaran 176 C/D.

C1: cancel_claimed membatalkan job yang baru diklaim on tahap
recheck pra-eksekusi (OLT nonaktif, pembuat kehilangan cakupan,
penurunan peran manager) — handler belum pernah berjalan dan
sesi CLI belum pernah dibuka. Tetapi barisnya mempertahankan
started_at token klaim, dan exists_cli_job_finished_since
menghitung cancelled ber-started_at sebagai bukti "sesi CLI lain
aktif di jendela klaim". Bukti semu itu membuat penolakan sesi
yang sebenarnya kegagalan sungguhan (kredensial berotasi, CLI
device mati) ditunda tanpa penalti seolah sesi lain aktif,
kelas yang sama dengan bukti semu putaran 167/170. Klaim yang
berakhir sebelum eksekusi kini mengosongkan started_at seperti
requeue, sehingga only cancelled yang handlernya benar-benar
berjalan (cancel_running_for_olt, stale-release) yang menjadi
bukti sesi.

D1: IP host yang dilaporkan device (pohon ACS TR-069 lewat
_as_wan_ip, laporan ip-host dan baris ip-host CLI lewat
_valid_host_ip/_static_ip) only diperiksa "IP sah" dan bukan
sentinel 0.0.0.0/255.255.255.255. Alamat IPv6, multicast,
reserved, dan loopback lolos lalu tersimpan ke
ip_address/wan_ip_address dan tampil sebagai tautan
http://<ip> yang mustahil (IPv6 tanpa kurung siku menunjuk
host lain, multicast/reserved is not pernah menjawab sebagai
host, loopback menunjuk mesin operator sendiri). Satu definisi
core.ipv4.parse_host_ipv4 kini meValue ketiganya: only IPv4
unicast yang sah sebagai IP host device; token static
bukan-unicast adalah baris unreadable (unknown, pola
putaran 173) dan sentinel tetap static ber-IP None.

D2: _ip_value status log OpenVPN menerima alamat unspecified,
multicast, dan reserved sebagai client_ip/tunnel_ip. tunnel_ip
semacam itu diteruskan sebagai argumen next-hop route ke
helper sudo (ip route replace ... via 224.0.0.1 selalu gagal)
dan tunnel tampil connected ber-IP mustahil tiap siklus,
padahal docstring fungsi itu sendiri menyatakan IP sampah
tidak boleh diteruskan sebagai argumen route (putaran 110).
Alamat bukan-unicast kini None; IPv6 unicast tetap sah untuk
client_ip (Real Address IPv6).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.drivers import onu_report
from app.repositories import job_repo
from app.services import tr069_service, vpn_service


# --- D1: IP host device wajib IPv4 unicast ---------------------------


@pytest.mark.parametrize("value", [
    "::1", "2001:db8::1", "fe80::1", "ff02::1",
    "224.0.0.5", "239.255.0.1", "240.0.0.1", "127.0.0.1",
    "0.0.0.0", "255.255.255.255",
])
def test_as_wan_ip_menolak_bukan_ipv4_unicast(value):
    assert tr069_service._as_wan_ip(value) is None


@pytest.mark.parametrize("value,expected", [
    ("172.29.1.9", "172.29.1.9"),
    ("8.8.8.8", "8.8.8.8"),
    ("192.168.100.20", "192.168.100.20"),
    ("169.254.1.1", "169.254.1.1"),
    (" 10.0.0.5 ", "10.0.0.5"),
])
def test_as_wan_ip_unicast_tetap_sah(value, expected):
    assert tr069_service._as_wan_ip(value) == expected


@pytest.mark.parametrize("token", [
    "224.0.0.5", "240.0.0.1", "127.0.0.1", "::1", "2001:db8::5",
])
def test_ip_host_static_bukan_unicast_tidak_terbaca(token):
    parsed = onu_report.parse_ip_host_value(
        f"ip {token} mask 255.255.255.0 gateway 10.0.0.1")
    assert parsed["mode"] == "unknown"


def test_ip_host_static_sentinel_dan_sah_tetap():
    sentinel = onu_report.parse_ip_host_value(
        "ip 0.0.0.0 mask 255.255.255.0 gateway 10.0.0.1")
    assert sentinel["mode"] == "static" and sentinel["ip"] is None
    sah = onu_report.parse_ip_host_value(
        "ip 10.0.0.72 mask 255.255.255.0 gateway 10.0.0.1")
    assert sah["mode"] == "static" and sah["ip"] == "10.0.0.72"


def test_management_ip_multicast_tidak_mengosongkan():
    body = (
        "gemport 2 flow 2\n"
        "flow 2 pri 2 vlan 100\n"
        "ip-host 2 ip 224.0.0.5 mask 255.255.255.0 gateway 10.0.0.1\n"
    )
    # Baris tidak terbaca: sinkron mempertahankan IP tersimpan.
    assert onu_report.parse_management_ip(body) is None


def test_laporan_ip_host_multicast_bukan_ip_simpan():
    running = "vlan-filter iphost 1 priority 0 vlan 100\n"
    report = "Host ID: 1\nCurrent IP address: 224.0.0.5\n"
    assert onu_report.parse_current_ip(report, running, {100}) is None
    report_sah = "Host ID: 1\nCurrent IP address: 192.168.100.20\n"
    assert onu_report.parse_current_ip(
        report_sah, running, {100}) == "192.168.100.20"


# --- D2: IP status log VPN bukan-unicast bukan argumen route ------------


@pytest.mark.parametrize("token", [
    "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255",
    "::", "ff02::1",
])
def test_ip_value_vpn_menolak_bukan_unicast(token):
    assert vpn_service._ip_value(token) is None


@pytest.mark.parametrize("token,expected", [
    ("10.198.198.2", "10.198.198.2"),
    ("203.0.113.9", "203.0.113.9"),
    ("2001:db8::1", "2001:db8::1"),
    ("[2001:db8::1]", "2001:db8::1"),
])
def test_ip_value_vpn_unicast_tetap_sah(token, expected):
    assert vpn_service._ip_value(token) == expected


def test_parse_status_log_tunnel_ip_multicast_jadi_none():
    text = (
        "CLIENT_LIST,mikrotik-1,203.0.113.9:1194,224.0.0.1,100,200\n"
        "ROUTING_TABLE,224.0.0.1,mikrotik-1\n"
    )
    clients = vpn_service.parse_status_log(text)
    assert clients["mikrotik-1"]["client_ip"] == "203.0.113.9"
    assert clients["mikrotik-1"]["tunnel_ip"] is None


# --- C1: cancelled pra-eksekusi bukan bukti sesi CLI --------------------


class _CaptureDb:
    """Sesi palsu cancel_claimed: catat statement, rowcount 1."""

    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return SimpleNamespace(rowcount=1)

    async def rollback(self):
        return None

    async def commit(self):
        return None

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_cancel_claimed_mengosongkan_started_at():
    token = datetime.now(UTC)
    db = _CaptureDb()
    job = SimpleNamespace(
        id=5, job_type="sync_onu_status", onu_id=None,
        started_at=token, status="running")
    assert await job_repo.cancel_claimed(
        db, job, "batal pra-eksekusi", started_at=token) is True
    # Handler tidak pernah berjalan: token klaim tidak boleh
    # tertinggal sebagai bukti sesi pada baris terminal.
    assert job.started_at is None
    assert job.status == "cancelled"
    assert job.duration_ms is not None and job.duration_ms >= 0


@pytest.mark.asyncio
async def test_cancel_claimed_token_basi_tidak_menyentuh():
    token = datetime.now(UTC)
    db = _CaptureDb()
    db.execute = lambda stmt: _zero_rowcount(db, stmt)
    job = SimpleNamespace(
        id=5, job_type="sync_onu_status", onu_id=None,
        started_at=token, status="running")
    assert await job_repo.cancel_claimed(
        db, job, "zombie",
        started_at=datetime(2020, 1, 1, tzinfo=UTC)) is False
    assert job.started_at == token


async def _zero_rowcount(db, stmt):
    db.stmts.append(stmt)
    return SimpleNamespace(rowcount=0)


@pytest.mark.asyncio
async def test_bukti_sesi_cancelled_wajib_started_at():
    # Predikat cancelled pada probe bukti sesi tetap menuntut
    # started_at terisi: sesudah C1 hanya cancelled yang
    # handlernya berjalan (cancel_running_for_olt) yang
    # memenuhinya, cancelled pra-eksekusi tidak lagi.
    db = SimpleNamespace(
        statements=[],
        scalar=lambda stmt: _record(db, stmt))
    assert await job_repo.exists_cli_job_finished_since(
        db, 31, 77, datetime.now(UTC)) is False
    sql = str(db.statements[0].compile(
        compile_kwargs={"literal_binds": True})).lower()
    assert "cancelled" in sql
    assert "started_at is not null" in sql


async def _record(db, stmt):
    db.statements.append(stmt)
    return None
