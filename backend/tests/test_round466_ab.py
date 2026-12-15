"""Putaran 466 A/B: uptime OLT respons dibingkai domain penulisnya.

Satu-satunya penulis uptime_seconds adalah sysUpTime SNMP
TimeTicks uint32 dibagi 100 (driver _snmp_uptime_seconds), jadi
domain sejatinya 0..42.949.672 detik. Kolomnya BigInteger tanpa
check constraint dan OltDetail sebelumnya int polos: nilai
negatif atau ratusan tahun dari baris warisan/suntingan manual
tampil sebagai uptime nyata di Detail OLT, padahal persen dan
suhu tetangganya sudah menjadi tanpa bacaan di luar domain
penulisnya (putaran 374/388).
"""

from app.schemas.olt import OltDetail

MAX_UPTIME_SECONDS = 4_294_967_295 // 100


def _detail(uptime_seconds):
    return OltDetail(
        id=1, name="WNG", host="10.0.0.1", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="admin", snmp_port=161, pon_port_count=16,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, last_error=None, is_active=True, owner_id=1,
        owner_name="Admin", onu_count=0, onu_online=0,
        onu_by_status={}, cpu_pct=20, ram_pct=30,
        temperature_c=40.0, uptime_seconds=uptime_seconds,
        software_version=None, cards=[], pon_ports=[], uplink_ports=[])


def test_uptime_mustahil_menjadi_tanpa_bacaan():
    assert _detail(-1).uptime_seconds is None
    assert _detail(MAX_UPTIME_SECONDS + 1).uptime_seconds is None
    # Batas gerbang tulis lama mencampur ticks dan detik:
    # 4.294.967.295 detik adalah 136 tahun, bukan uptime sah.
    assert _detail(4_294_967_295).uptime_seconds is None
    assert _detail(True).uptime_seconds is None
    assert _detail(3600.5).uptime_seconds is None


def test_uptime_sah_tidak_berubah():
    assert _detail(0).uptime_seconds == 0
    assert _detail(3600).uptime_seconds == 3600
    assert _detail(MAX_UPTIME_SECONDS).uptime_seconds == MAX_UPTIME_SECONDS
    assert _detail(None).uptime_seconds is None
