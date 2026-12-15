"""Putaran 541 A/B: teks identitas OLT warisan kanonis di respons.

Jalur tulis OLT men-strip name/model/location (clean_name dan
gerbang location service) dan menolak karakter kontrol, tetapi
skema respons meneruskan nilai tersimpan apa adanya. Baris
warisan/suntingan manual ber-spasi tepi tampil tidak kanonis,
location spasi-saja tampil sebagai isi, dan location berkontrol
ditolak 422 saat form edit menyimpannya kembali sehingga
perubahan lain ikut tertahan (pola connection_note putaran 499
dan location splitter putaran 508, belum diterapkan ke OLT).
Teks opsional di luar domain tulis menjadi None; nama/model
wajib di-strip bila sah dan tampil apa adanya bila di luar
domain (tidak dikarang, baris tidak hilang, pola _name_out
putaran 532).
"""

from app.schemas.olt import OltDetail, OltOut, OltQuickSearchOut, OltRow
from app.schemas.olt_settings import OltSettingsOut


def _olt_out(**over):
    data = dict(
        id=1, name="WNG", host="10.0.0.1", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="admin", snmp_port=161, pon_port_count=16,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, last_error=None, is_active=True, owner_id=1,
    )
    data.update(over)
    return data


def test_olt_out_teks_warisan_kanonis():
    out = OltOut(**_olt_out(
        name="  WNG  ", model="  C320  ",
        location="  Gedung A  ", firmware_version="  V2.1  "))
    assert out.name == "WNG"
    assert out.model == "C320"
    assert out.location == "Gedung A"
    assert out.firmware_version == "V2.1"


def test_olt_out_teks_opsional_di_luar_domain_jadi_none():
    assert OltOut(**_olt_out(location="   ")).location is None
    assert OltOut(**_olt_out(location="Gedung\nA")).location is None
    assert OltOut(**_olt_out(firmware_version="")).firmware_version is None
    assert OltOut(
        **_olt_out(firmware_version="x" * 51)).firmware_version is None


def test_olt_out_nama_wajib_di_luar_domain_tampil_apa_adanya():
    # Nama wajib tidak boleh menjadi None/dikarang: baris tetap
    # tampil dengan nilai tersimpannya.
    assert OltOut(**_olt_out(name="   ")).name == "   "
    assert OltOut(**_olt_out(name="WN\nG")).name == "WN\nG"
    assert OltOut(**_olt_out(model="x" * 51)).model == "x" * 51


def test_quick_search_dan_row_nama_kanonis():
    quick = OltQuickSearchOut(
        id=1, name="  WNG  ", host="10.0.0.1", model="  C320  ",
        status="online")
    assert quick.name == "WNG"
    assert quick.model == "C320"
    row = OltRow(**_olt_out(), owner_name="  Admin Satu  ",
                 onu_count=0, onu_online=0)
    assert row.owner_name == "Admin Satu"


def test_olt_detail_teks_perangkat_kanonis():
    detail = OltDetail(
        **_olt_out(), owner_name="Admin", onu_count=0,
        onu_by_status={}, cpu_pct=None, ram_pct=None,
        temperature_c=None, software_version="  V2.1  ",
        sys_name="  WNG-OLT  ", sys_location="   ",
        cards=[], pon_ports=[], uplink_ports=[])
    assert detail.software_version == "V2.1"
    assert detail.sys_name == "WNG-OLT"
    assert detail.sys_location is None


def test_olt_settings_out_teks_kanonis():
    out = OltSettingsOut(
        olt_id=1, name="  WNG  ", host="10.0.0.1", vendor="zte",
        model="  C320  ", cli_protocol="ssh", cli_port=22,
        cli_username_masked="********", has_cli_password=True,
        has_cli_enable_password=False, snmp_version="2c",
        snmp_port=161, has_snmp_community=True,
        has_snmp_community_rw=False, max_onu_per_port=128,
        software_version="  V2.1  ", hardware_version="   ",
        connection_note=None, signal_warn_dbm=-30.0,
        signal_critical_dbm=-32.0, reject_below_dbm=None,
        ntp_servers=[], iptv_enabled=True, max_igmp_channels=None,
        snmp_traps_enabled=True)
    assert out.name == "WNG"
    assert out.model == "C320"
    assert out.software_version == "V2.1"
    assert out.hardware_version is None
