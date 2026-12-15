"""Tes putaran 317 (rotasi C job/worker + D integrasi perangkat).

D317-1: bukti `write` tersimpan adalah frasa selesai utuh perangkat
"Writing configuration into flash....[OK]", bukan substring "[OK]"
di mana pun. WRITE_DONE_RE menghentikan pembacaan pada [OK] pertama
yang terlihat, jadi [OK] telanjang dari baris lain sebelumnya
melaporkan konfigurasi tersimpan padahal tanda selesai write tidak
pernah terbaca.
"""

import pytest

from app.drivers import zte_c320 as drv


def _bare_driver():
    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.9"
    driver._cli_port = 23
    driver.MAX_SLOT = drv.ZteC320Driver.MAX_SLOT
    return driver


class _WriteCli:
    def __init__(self, write_out: str):
        self.write_out = write_out
        self.sent: list[str] = []

    async def show(self, command, read_timeout=60, expect_string=None):
        self.sent.append(command)
        return self.write_out

    async def send_command(self, command):
        self.sent.append(command)
        return ""


@pytest.mark.asyncio
async def test_d317_1_ok_telanjang_bukan_bukti_tersimpan():
    """[OK] tanpa frasa selesai flash bukan bukti simpan."""
    driver = _bare_driver()
    cli = _WriteCli("write\nCollecting configuration into memory...\n"
                    "[OK]\nZXAN#")
    _out, fail = await driver._run_write(cli)
    assert fail == "tidak_selesai"


@pytest.mark.asyncio
async def test_d317_1_ok_baris_lain_bukan_bukti_tersimpan():
    """[OK] pada baris status lain (bukan baris flash) ditolak."""
    driver = _bare_driver()
    cli = _WriteCli("write\nBackuping old configuration into flash...[OK]\n"
                    "Collecting configuration into memory...\nZXAN#")
    _out, fail = await driver._run_write(cli)
    assert fail == "tidak_selesai"


@pytest.mark.asyncio
async def test_d317_1_frasa_utuh_tetap_sukses():
    """Frasa produksi utuh tetap sukses, termasuk varian titik dan
    huruf kecil [ok] (putaran 293)."""
    driver = _bare_driver()
    for out in (
        "write\nWriting configuration into flash....[OK]\nZXAN#",
        "write\nWriting configuration into flash........[OK]\nZXAN#",
        "write\nWriting configuration into flash....[ok]\nZXAN#",
    ):
        _out, fail = await driver._run_write(_WriteCli(out))
        assert fail is None, out

# ---------------------------------------------------------------- D317-1b

def test_d317_1_penanda_selesai_write_menuntut_prompt():
    """Pembacaan write berhenti pada prompt kembali, bukan pada
    token [OK] pertama: prompt sisa di buffer tidak menggeser
    perintah berikutnya pada sesi yang sama."""
    import re

    from app.drivers.errors import WRITE_DONE_RE

    assert not re.search(WRITE_DONE_RE, "Writing...[OK]")
    assert not re.search(WRITE_DONE_RE, "[OK]")
    assert re.search(
        WRITE_DONE_RE,
        "Writing configuration into flash....[OK]\nZXAN#")
    assert re.search(WRITE_DONE_RE, "write\nAre you sure? (y/n)")


# ---------------------------------------------------------------- C317-1

def test_c317_1_securityname_terpilih_scrub_dan_sensor():
    """Bentuk securityname Huawei terpilih saringan scrub permanen
    dan kunci terstrukturnya dikenali sensor rahasia."""
    from app.drivers.errors import is_secret_key_name
    from app.services import housekeeping_service
    from app.services.job_service import _scrub_value

    text = "snmp-agent target-host params securityname cipher RAHASIA"
    assert any(hint in text
               for hint in housekeeping_service.SECRET_HINTS)
    payload_text = '{"securityname": "RAHASIA"}'
    assert any(hint in payload_text
               for hint in housekeeping_service.SECRET_HINTS)
    assert is_secret_key_name("securityname")
    assert is_secret_key_name("security-name")
    assert is_secret_key_name("security_name")
    assert _scrub_value({"securityname": "RAHASIA"}) == {
        "securityname": None}


# ---------------------------------------------------------------- C317-2

@pytest.mark.asyncio
async def test_c317_2_timeout_badan_langkah_diteruskan():
    """TimeoutError dari badan langkah bukan tenggat _run_bounded:
    diteruskan ke penjagaan loop, bukan ditelan sebagai None."""
    import asyncio

    from app.worker.main import _run_bounded

    async def db_timeout():
        raise TimeoutError("db timeout")

    with pytest.raises(TimeoutError):
        await _run_bounded(db_timeout(), 30.0, "klaim job")

    async def hang():
        await asyncio.sleep(10)

    assert await _run_bounded(hang(), 0.05, "klaim job") is None


# ---------------------------------------------------------------- D317-2

@pytest.mark.asyncio
async def test_d317_2_referensi_profil_octetstring_tidak_diresolusi():
    """Referensi profil OctetString berteks digit id katalog bukan
    Integer32 MIB: profil tidak terbaca, bukan nama katalog."""
    from pysnmp.hlapi.asyncio import OctetString

    from app.drivers.zte_c320 import (
        OID_ONU_GEMPORT_DOWN_PROFILE_REF,
        OID_ONU_SERIAL,
        OID_ONU_TCONT_PROFILE_REF,
        OID_TCONT_PROFILE_MAX_KBPS,
        OID_TCONT_PROFILE_NAME,
        OID_TRAFFIC_PROFILE_NAME,
        OID_TRAFFIC_PROFILE_PIR_KBPS,
        ZteC320Driver,
        encode_pon_ifindex,
    )

    pon = encode_pon_ifindex(2, 1)
    rows = {
        OID_TCONT_PROFILE_NAME: [(f"{OID_TCONT_PROFILE_NAME}.11", "UP11")],
        OID_TCONT_PROFILE_MAX_KBPS: [
            (f"{OID_TCONT_PROFILE_MAX_KBPS}.11", 10240)],
        OID_TRAFFIC_PROFILE_NAME: [
            (f"{OID_TRAFFIC_PROFILE_NAME}.12", "DN12")],
        OID_TRAFFIC_PROFILE_PIR_KBPS: [
            (f"{OID_TRAFFIC_PROFILE_PIR_KBPS}.12", 20480)],
        OID_ONU_TCONT_PROFILE_REF: [
            (f"{OID_ONU_TCONT_PROFILE_REF}.{pon}.3.1",
             OctetString("11"))],
        OID_ONU_GEMPORT_DOWN_PROFILE_REF: [
            (f"{OID_ONU_GEMPORT_DOWN_PROFILE_REF}.{pon}.3.1", 12)],
        OID_ONU_SERIAL: [(f"{OID_ONU_SERIAL}.{pon}.3", "ZTEG00000003")],
    }

    class FakeSnmp:
        async def bulkwalk(self, base_oid):
            return rows.get(base_oid, [])

    driver = ZteC320Driver(host="192.0.2.1", cli_username="u",
                           cli_password="p", cli_protocol="telnet",
                           cli_port=23, snmp_community="c", snmp_port=161)
    driver._snmp = FakeSnmp()
    result = await driver.fetch_provisioning()
    assert len(result.onus) == 1
    onu = result.onus[0]
    assert onu.upload_profile is None
    assert onu.upload_unresolved is True
    assert onu.download_profile == "DN12"


# ---------------------------------------------------------------- D317-3

def test_d317_3_mbw_rusak_tidak_diganti_abw():
    """Token MBW hadir tetapi tidak terbaca membuat kbps profil
    tidak terbaca; MBW 0 tetap jatuh ke ABW."""
    from app.drivers.zte_c320 import _parse_gpon_tcont_profiles

    rusak = """show gpon profile tcont
Profile name :PAKET-RUSAK-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          64          99999999999 N/A         N/A
"""
    assert [(p.name, p.kbps)
            for p in _parse_gpon_tcont_profiles(rusak)] == [
                ("PAKET-RUSAK-UP", None)]

    nol = """show gpon profile tcont
Profile name :PAKET-NOL-UP
 Type           FBW(kbps)   ABW(kbps)   MBW(kbps)   PRIORITY   WEIGHT
 5              64          2048        0           N/A         N/A
"""
    assert [(p.name, p.kbps)
            for p in _parse_gpon_tcont_profiles(nol)] == [
                ("PAKET-NOL-UP", 2048)]


# ---------------------------------------------------------------- D317-4

@pytest.mark.asyncio
async def test_d317_4_suhu_octetstring_bukan_pengukuran():
    """Suhu OctetString berteks digit bukan Integer32 MIB: tidak
    terbaca. Integer32 sah tetap terbaca."""
    from pysnmp.hlapi.asyncio import Integer32, OctetString

    from app.drivers.zte_c320 import OID_OLT_TEMPERATURE, ZteC320Driver

    driver = ZteC320Driver(host="192.0.2.1", cli_username="u",
                           cli_password="p", cli_protocol="telnet",
                           cli_port=23, snmp_community="c", snmp_port=161)
    answers = {OID_OLT_TEMPERATURE: [
        (f"{OID_OLT_TEMPERATURE}.0", OctetString("46"))]}

    async def fake_bulkwalk(base_oid):
        return answers.get(base_oid, [])

    driver._snmp.bulkwalk = fake_bulkwalk
    assert await driver._snmp_temperature_c() is None
    answers[OID_OLT_TEMPERATURE] = [
        (f"{OID_OLT_TEMPERATURE}.0", Integer32(46))]
    assert await driver._snmp_temperature_c() == 46.0


# ---------------------------------------------------------------- D317-5

def test_d317_5_port_eth_rusak_bukan_port_terparse():
    """Token eth di luar bentuk eth_0/1..24 tidak tampil sebagai
    port LAN terparse dan tidak membuat baris N/A VLAN."""
    from app.drivers.onu_report import lan_block, vlan_block

    eth = ("eth_0/1 100 unlock 1632 0\n"
           "eth_abc 100 unlock 1632 0\n"
           "eth_0/999 100 unlock 1632 0\n")
    lan = lan_block(eth)
    assert "eth_0/1" in lan
    assert "eth_abc" not in lan
    assert "eth_0/999" not in lan

    vlan = vlan_block("", eth)
    assert "eth_0/1" in vlan
    assert "eth_abc" not in vlan
    assert "eth_0/999" not in vlan
