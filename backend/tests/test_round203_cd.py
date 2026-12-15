"""Putaran 203 backend (rotasi C job/worker + D integrasi device).

D203-1: nama PON SNMP ber-rack selain 1 terpetakan ke PON rack 1
        (jalur ifName list_pon_ports dan peta ifindex keadaan PON).
D203-2: decode index optik menerima index polos tanpa penanda
        skema (1<<28) sehingga index korup tunggal menempel ke
        PON tetangga; decode PON menjawab slot negatif di bawah
        basis alih-alih penolakan eksplisit.
D203-3: daftar profil GPON parsial diterima sebagai lengkap
        (header sah tanpa baris terparse is not terdeteksi).
C203-1: max(finished_at) progres diracuni satu cap masa depan,
        menutupi progres sungguhan bagi tenggat penundaan dan
        bukti kredensial.
C203-2: bukti sesi exists_cli_job_finished_since tanpa batas
        atas: finished_at masa depan membuktikan sesi lain aktif
        tanpa batas.
C203-3: jendela zombie timeout tanpa batas atas: updated_at masa
        depan memblokir klaim/probe tulis sampai masa depan itu
        ditambah jendela lewat.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import DriverError
from app.drivers.zte_c320 import (
    OID_IF_NAME,
    OID_ONU_RX_POWER,
    ZteC320Driver,
    _parse_gpon_tcont_profiles,
    _parse_pon_admin_states,
    _pon_ifindex_map,
    _profiles_or_honest_error,
    decode_optical_ifindex,
    decode_pon_ifindex,
    encode_pon_ifindex,
)
from app.models.job import Job
from app.repositories import job_repo
from app.worker import main as worker


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.203", cli_username="x", cli_password="<redacted>",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# --- D203-1: rack nama PON SNMP -------------------------------------------

def test_pon_ifindex_map_rack_lain_dilewati():
    rows = [
        ("1.3.6.1.2.1.31.1.1.1.1.101", "gpon_2/3/4"),
        ("1.3.6.1.2.1.31.1.1.1.1.102", "gpon-olt_9/3/4"),
        ("1.3.6.1.2.1.31.1.1.1.1.103", "gpon_1/3/4"),
    ]
    assert _pon_ifindex_map(rows) == {103: (3, 4)}


def test_pon_admin_states_rack_lain_bukan_bukti():
    # Satu-satunya baris nama ber-rack 2 mengklaim PON 2/1
    # disabled: bukan bukti keadaan admin PON rack 1 mana pun.
    name_rows = [("1.3.6.1.2.1.31.1.1.1.1.201", "gpon_2/2/1")]
    admin_rows = [("1.3.6.1.2.1.2.2.1.7.201", 2)]
    assert _parse_pon_admin_states(name_rows, admin_rows) == {}
    # Baris rack 1 yang sama tetap terbaca.
    name_rows = [("1.3.6.1.2.1.31.1.1.1.1.201", "gpon_1/2/1")]
    assert _parse_pon_admin_states(name_rows, admin_rows) == {
        (2, 1): "disabled"}


@pytest.mark.asyncio
async def test_list_pon_ports_ifname_rack_lain_dilewati(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_IF_NAME:
            return [
                (f"{OID_IF_NAME}.268501248", "gpon_1/1/1"),
                (f"{OID_IF_NAME}.268501249", "gpon_2/1/2"),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port) for p in ports] == [(1, 1)]


# --- D203-2: bit skema index SNMP ------------------------------------------

def test_decode_optical_ifindex_penanda_skema():
    assert decode_optical_ifindex(285279745) == (6, 1)
    # Index polos kecil tanpa penanda (1<<28) bukan skema
    # 1082.500: sebelumnya terdecode ke PON 6/1.
    assert decode_optical_ifindex(1537) == (0, 0)
    assert decode_optical_ifindex((1 << 28) - 1) == (0, 0)


def test_decode_pon_ifindex_di_bawah_basis():
    assert decode_pon_ifindex(encode_pon_ifindex(6, 1)) == (6, 1)
    # Di bawah basis bukan index PON skema ini.
    assert decode_pon_ifindex(encode_pon_ifindex(6, 1) - 65536 * 6
                               - 256) == (0, 0)


@pytest.mark.asyncio
async def test_fetch_optical_index_polos_dilewati(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_RX_POWER:
            return [
                (f"{OID_ONU_RX_POWER}.285279745.1.1", 5470),  # 6/1 sah
                (f"{OID_ONU_RX_POWER}.1537.3.1", 5470),       # index polos
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    assert [(s.slot, s.port, s.onu_id) for s in samples] == [(6, 1, 1)]


# --- D203-3: kelengkapan daftar profil GPON --------------------------------

_TCONT_PARTIAL = """show gpon profile tcont
Profile name :SMARTOLT-40M-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          64          40000       N/A         N/A

Profile name :SMARTOLT-20M-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT   EXTRA
 5              64          64          20000       N/A         N/A      X
"""

_TCONT_COMPLETE = """show gpon profile tcont
Profile name :SMARTOLT-40M-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          64          40000       N/A         N/A

Profile name :SMARTOLT-20M-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          64          20000       N/A         N/A
"""


def test_profil_gpon_parsial_gagal_jujur():
    profiles = _parse_gpon_tcont_profiles(_TCONT_PARTIAL)
    assert [p.name for p in profiles] == ["SMARTOLT-40M-UP"]
    with pytest.raises(DriverError):
        _profiles_or_honest_error(
            "show gpon profile tcont", _TCONT_PARTIAL, profiles,
            gpon=True)


def test_profil_gpon_lengkap_lolos():
    profiles = _parse_gpon_tcont_profiles(_TCONT_COMPLETE)
    assert _profiles_or_honest_error(
        "show gpon profile tcont", _TCONT_COMPLETE, profiles,
        gpon=True) == profiles


def test_profil_gpon_header_nama_rusak_tidak_dihitung():
    # Header bernama tidak sah memang dilewati parser jujur dan
    # tidak membuat daftar sah lainnya tampak parsial.
    out = _TCONT_COMPLETE + (
        "\nProfile name :nama/rusak\n"
        " Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT\n"
        " 5              64          64          10000       N/A         N/A\n")
    profiles = _parse_gpon_tcont_profiles(out)
    assert _profiles_or_honest_error(
        "show gpon profile tcont", out, profiles, gpon=True) == profiles


# --- C203-1: progres tidak diracuni cap masa depan --------------------------

class _CaptureDb:
    """DB palsu penangkap statement scalar (pola putaran 179)."""

    def __init__(self):
        self.stmt = None

    async def scalar(self, stmt):
        self.stmt = stmt
        return None


@pytest.mark.asyncio
async def test_last_progress_at_menyaring_cap_masa_depan():
    db = _CaptureDb()
    await worker._last_progress_at(db, 31, 999, ("authorize_onu",))
    sql = _compiled(db.stmt)
    # finished_at dibatasi tidak sesudah sekarang di query,
    # bukan hanya dinilai sesudah max() memilih cap masa depan.
    assert "finished_at <=" in sql


# --- C203-2: bukti sesi berbatas atas ---------------------------------------

@pytest.mark.asyncio
async def test_bukti_sesi_finished_at_berbatas_atas():
    db = _CaptureDb()
    now = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    since = now - timedelta(hours=1)
    await job_repo.exists_cli_job_finished_since(
        db, 31, 999, since, now=now)
    sql = _compiled(db.stmt)
    assert "finished_at >=" in sql
    assert "finished_at <=" in sql
    assert "2026-12-09 01:00:00" in sql


# --- C203-3: jendela zombie berbatas atas -----------------------------------

def test_jendela_zombie_klaim_berbatas_dua_sisi():
    now = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    sql = _compiled(select(Job.id).where(
        job_repo._write_busy_condition(now)))
    # Jangkar cabang pending/failed kini coalesce CASE
    # finished_at/updated_at (putaran 260 C4); batas dua
    # sisinya tetap now -/+ 300 detik.
    assert "coalesce(CASE WHEN" in sql
    assert ") > '2026-12-09 00:55:00" in sql  # now - 300 detik (257 C1)
    assert ") < '2026-12-09 01:05:00" in sql  # now + 300 detik


@pytest.mark.asyncio
async def test_jendela_zombie_probe_berbatas_dua_sisi():
    db = _CaptureDb()
    now = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    await job_repo.timeout_zombie_write_active(db, olt_id=31, now=now)
    sql = _compiled(db.stmt)
    # Jangkar coalesce CASE finished_at/updated_at (260 C4),
    # batas dua sisi tetap now -/+ 300 detik.
    assert "coalesce(CASE WHEN" in sql
    assert ") > '2026-12-09 00:55:00" in sql
    assert ") < '2026-12-09 01:05:00" in sql
