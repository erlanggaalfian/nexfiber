"""Putaran 221 backend (rotasi C job/worker + D integrasi device).

C221-1: scrub permanen housekeeping menutupi payload dan kunci
        sensitif result, tetapi is not menyentuh error_message dan
        kunci teks mentah result (raw_command/raw_output/commands/
        debug_log). Jalur baca memang meredaksi keduanya untuk
        semua penampil (baris warisan bisa contains rahasia), tetapi
        salinan mentahnya bertahan 180 hari di DB dan backup,
        persis alasan scrub permanen ada. Scrub kini meredaksi
        keduanya permanen after ambang 1 jam yang sama.
D221-1: parser speed profile memilih klaim pertama diam-diam
        saat device memberi klaim ganda yang bertentangan:
        baris data kedua di bawah satu header GPON diabaikan
        (hitungan header _profiles_or_honest_error tetap cocok,
        jadi daftar berkonflik lolos sebagai utuh) dan kata kunci
        maximum/pir ganda dalam satu baris running-config memilih
        kemunculan pertama. Klaim bertentangan kini kbps None
        jujur, sejalan _dedupe_profiles.
D221-2: keanggotaan dict builder eth/wifi meledak TypeError pada
        Value tak-hashable (mode/dhcp list/dict/set dari payload
        or baris korup) alih-alih CommandValidationError:
        kegagalan deterministik itu is not masuk PERMANENT_ERRORS
        worker sehingga di-retry dan dilaporkan kesalahan
        internal, not validasi permanen.
D221-3: parse_ip_host_value memilih dhcp diam-diam saat baris
        ip-host juga contains pola static, dan pola static ganda
        yang berbeda memilih yang pertama. Baris ambigu kini
        mode unknown jujur.
D221-4: _parse_vlan_summary memilih baris "All created vlan num"
        pertama: hitungan kedua yang bertentangan is not pernah
        membatalkan daftar. Hitungan ganda berbeda kini daftar
        unreadable (kosong jujur).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text, update

from app.core.db import SessionLocal, engine
from app.drivers import onu_report, zte_c320, zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.services import housekeeping_service as hk


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# ------------------------------------------------------------------- D1

def test_kbps_after_kata_kunci_ganda_berbeda_none():
    parts = "profile tcont X type 5 maximum 10000 maximum 20000".split()
    assert zte_c320._kbps_after(parts, "maximum") is None


def test_kbps_after_kata_kunci_ganda_sama_tetap_terbaca():
    parts = "profile tcont X type 5 maximum 10000 maximum 10000".split()
    assert zte_c320._kbps_after(parts, "maximum") == 10000


def test_kbps_after_kemunculan_kedua_rusak_none():
    parts = "profile traffic Y sir 1000 pir 20000 pir rusak".split()
    assert zte_c320._kbps_after(parts, "pir") is None


def test_kbps_after_satu_kemunculan_tidak_berubah():
    parts = "profile tcont X type 5 fixed 64 assured 64 maximum 20000".split()
    assert zte_c320._kbps_after(parts, "maximum") == 20000
    assert zte_c320._kbps_after(parts, "pir") is None


_TCONT_HEAD = "Profile name :PAKET-UP\n Type FBW(kbps) ABW(kbps) MBW(kbps) X Y\n"


def test_gpon_tcont_dua_baris_mbw_berbeda_none():
    out = _TCONT_HEAD + " 5 64 64 10000 a b\n 5 64 64 20000 a b\n"
    profiles = zte_c320._parse_gpon_tcont_profiles(out)
    assert len(profiles) == 1
    assert profiles[0].name == "PAKET-UP"
    assert profiles[0].kbps is None
    # Satu profil per header: pemeriksaan kelengkapan tetap lolos.
    zte_c320._profiles_or_honest_error("show gpon profile tcont", out,
                                       profiles, gpon=True)


def test_gpon_tcont_dua_baris_mbw_sama_tetap_terbaca():
    out = _TCONT_HEAD + " 5 64 64 10000 a b\n 5 64 64 10000 a b\n"
    profiles = zte_c320._parse_gpon_tcont_profiles(out)
    assert [p.kbps for p in profiles] == [10000]


def test_gpon_traffic_dua_baris_pir_berbeda_none():
    out = ("Profile name :PAKET-DN\n"
           " 1 10000 a b\n 1 20000 a b\n")
    profiles = zte_c320._parse_gpon_traffic_profiles(out)
    assert len(profiles) == 1
    assert profiles[0].kbps is None


def test_traffic_profiles_maximum_ganda_berbeda_none():
    out = "profile tcont X type 5 maximum 10000 maximum 20000\n"
    profiles = zte_c320._parse_traffic_profiles(out)
    assert [p.kbps for p in profiles] == [None]


# ------------------------------------------------------------------- D2

@pytest.mark.parametrize("buruk", [[], {}, {"x"}, 5, None])
def test_build_eth_port_mode_tak_hashable_validasi(buruk):
    with pytest.raises(CommandValidationError):
        za.build_eth_port(1, 1, 1, eth_port=1, enabled=True, mode=buruk,
                          vlan_id=None, allowed_vlans=None, dhcp="none")


@pytest.mark.parametrize("buruk", [[], {}, {"x"}, 5, None])
def test_build_eth_port_dhcp_tak_hashable_validasi(buruk):
    with pytest.raises(CommandValidationError):
        za.build_eth_port(1, 1, 1, eth_port=1, enabled=True,
                          mode="transparent", vlan_id=None,
                          allowed_vlans=None, dhcp=buruk)


@pytest.mark.parametrize("buruk", [[], {}, {"x"}, 5, None])
def test_build_wifi_port_dhcp_tak_hashable_validasi(buruk):
    with pytest.raises(CommandValidationError):
        za.build_wifi_port(1, 1, 1, wifi_port=1, enabled=True,
                           mode="lan", vlan_id=100,
                           allowed_vlans=None, ssid=None,
                           auth_mode="wpa2", password=None, dhcp=buruk)


def test_build_eth_port_sah_tidak_berubah():
    cmds = za.build_eth_port(1, 1, 1, eth_port=1, enabled=True,
                             mode="transparent", vlan_id=None,
                             allowed_vlans=None, dhcp="none")
    assert cmds


# ------------------------------------------------------------------- D3

def test_ip_host_dhcp_dan_static_ambigu_unknown():
    out = onu_report.parse_ip_host_value(
        "dhcp-enable enable ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1")
    assert out == {"mode": "unknown"}


def test_ip_host_static_ganda_berbeda_unknown():
    out = onu_report.parse_ip_host_value(
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1 "
        "ip 10.0.0.6 mask 255.255.255.0 gateway 10.0.0.1")
    assert out == {"mode": "unknown"}


def test_ip_host_static_ganda_sama_tetap_static():
    out = onu_report.parse_ip_host_value(
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1 "
        "ip 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1")
    assert out["mode"] == "static"
    assert out["ip"] == "10.0.0.5"


def test_ip_host_dhcp_saja_tidak_berubah():
    assert onu_report.parse_ip_host_value(
        "dhcp-enable enable") == {"mode": "dhcp"}


# ------------------------------------------------------------------- D4

def test_vlan_summary_hitung_ganda_berbeda_kosong():
    out = ("All created vlan num: 3\n1,15,100\n"
           "All created vlan num: 4\n")
    assert zte_c320._parse_vlan_summary(out) == []


def test_vlan_summary_hitung_ganda_sama_tetap_terbaca():
    out = ("All created vlan num: 3\n1,15,100\n"
           "All created vlan num: 3\n")
    assert zte_c320._parse_vlan_summary(out) == [1, 15, 100]


# ------------------------------------------------------------------- C1

def test_redact_terminal_job_text_error_message():
    job = SimpleNamespace(
        error_message="device menolak: password rahasia123 salah",
        result=None)
    assert hk._redact_terminal_job_text(job) is True
    assert "rahasia123" not in job.error_message
    assert "<REDACTED>" in job.error_message


def test_redact_terminal_job_text_kunci_mentah_result():
    job = SimpleNamespace(
        error_message=None,
        result={"raw_command": "pon-onu-mng gpon-onu_1/1/1:1 "
                               "pppoe password rahasia123",
                "status": "ok"})
    assert hk._redact_terminal_job_text(job) is True
    assert "rahasia123" not in job.result["raw_command"]
    assert job.result["status"] == "ok"


def test_redact_terminal_job_text_bersih_tidak_berubah():
    job = SimpleNamespace(error_message="timeout membaca device",
                          result={"status": "ok"})
    assert hk._redact_terminal_job_text(job) is False
    assert job.error_message == "timeout membaca device"
    assert job.result == {"status": "ok"}


@pytest.mark.asyncio
async def test_scrub_meredaksi_error_message_terminal_tua():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(hours=2)
    async with SessionLocal() as db:
        user = User(username=f"r221_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r221_{tag}", host="192.0.2.32", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        job = Job(job_type="read_onu_status", olt_id=olt.id,
                  status="failed", run_after=old, finished_at=old,
                  error_message="device menolak password rahasia221",
                  result={"raw_command": "show onu password rahasia221"})
        db.add(job)
        await db.commit()
        ids = {"user": user.id, "olt": olt.id, "job": job.id}
        await db.execute(update(Job).where(Job.id == job.id)
                         .values(updated_at=old))
        await db.commit()
    try:
        async with SessionLocal() as db:
            scrubbed = await hk.scrub_sensitive_job_results(db)
        assert scrubbed >= 1
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert "rahasia221" not in (job.error_message or "")
            assert "rahasia221" not in str(job.result)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id == ids["job"]))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()
