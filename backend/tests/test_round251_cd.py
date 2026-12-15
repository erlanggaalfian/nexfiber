"""Putaran 251 rotasi C/D: dua celah kejujuran integrasi perangkat.

D251-1: _read_snmp_config mengizinkan pembuatan community baru atas
bukti kosong yang tidak lengkap. `show snmp config` yang menjawab
layak tanpa baris community mengisi fallback_text, lalu
running-config penuh yang terpotong tanpa community terbaca hanya
mengisi last_error yang dibuang di akhir karena fallback_text tidak
None. Komentar putaran 131 D3 melarang persis ini: konfigurasi
terpotong bukan bukti community tidak ada. Bukti kosong yang lengkap
hanya keluaran include yang layak (menyaring seluruh running-config
di device) atau running-config utuh berterminator end.

D251-2: parse_status_log OpenVPN last-wins diam-diam pada CN
duplikat. Dua baris CLIENT_LIST CN sama bernilai berbeda (sesi
tumpang tindih saat reconnect/duplicate-cn) membuat tunnel_ip dan
route dipasang ke sesi terakhir tanpa bukti sesi mana yang memegang
CN. Pola parser repo lain: klaim identik satu nilai sah, klaim
bertentangan tidak ter-resolve per field, kehadiran CN tetap bukti
klien tersambung.
"""

import pytest

from app.core.exceptions import DriverError
from app.drivers.zte_c320 import ZteC320Driver
from app.services.vpn_service import parse_status_log


def _zc_driver():
    driver = ZteC320Driver.__new__(ZteC320Driver)
    driver.MAX_SLOT = 64
    return driver


class _Cli:
    """CLI palsu _read_snmp_config: _read dipetakan per perintah."""

    def __init__(self, outputs):
        self.outputs = outputs

    async def show(self, command, read_timeout=60, expect_string=None):
        for key, value in self.outputs.items():
            if key in command:
                return value
        return ""


# --- D251-1: bukti kosong community harus lengkap ---------------------------

@pytest.mark.asyncio
async def test_snmp_config_layak_tanpa_community_config_terpotong_gagal():
    """show snmp config layak (ringkasan agent tanpa baris community),
    include tidak dikenal firmware, running-config terpotong tanpa
    terminator: ketiadaan community TIDAK terbukti, ensure tidak
    boleh membuat community baru di atas bukti tidak utuh ini."""
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "SNMP agent: enable\nPort: 161\n",
        "include snmp-server community": "%Error 20203: Incomplete command\n",
        "show running-config": "hostname OLT\nsnmp-server view 1.3\n",
    })
    with pytest.raises(DriverError, match="end terminator"):
        await driver._read_snmp_config(cli)  # noqa: SLF001 - test seam


@pytest.mark.asyncio
async def test_snmp_include_layak_kosong_bukti_kosong_lengkap():
    """Include yang layak menyaring seluruh running-config di device:
    keluaran kosongnya bukti lengkap tidak ada community, jadi
    running-config terpotong sesudahnya tidak membatalkan bukti itu."""
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "SNMP agent: enable\nPort: 161\n",
        "include snmp-server community": "",
        "show running-config": "hostname OLT\nsnmp-server view 1.3\n",
    })
    _config, read_community, write_community = \
        await driver._read_snmp_config(cli)  # noqa: SLF001 - test seam
    assert read_community is None and write_community is None


@pytest.mark.asyncio
async def test_snmp_config_utuh_tanpa_community_tetap_kosong_sah():
    driver = _zc_driver()
    cli = _Cli({
        "show snmp config": "SNMP agent: enable\nPort: 161\n",
        "include snmp-server community": "%Error 20203: Incomplete command\n",
        "show running-config": "hostname OLT\nend\n",
    })
    _config, read_community, write_community = \
        await driver._read_snmp_config(cli)  # noqa: SLF001 - test seam
    assert read_community is None and write_community is None


# --- D251-2: CN duplikat status log tidak last-wins -------------------------

def test_status_log_cn_duplikat_berkonflik_tidak_ter_resolve():
    text = (
        "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,1000,2000\n"
        "CLIENT_LIST,mikrotik-1,203.0.113.9:1194,10.198.198.7,,3000,4000\n"
        "END\n"
    )
    clients = parse_status_log(text)
    # Klien terbukti tersambung (CN hadir), tetapi field yang
    # bertentangan tidak dipilihkan salah satu sesi diam-diam.
    assert "mikrotik-1" in clients
    info = clients["mikrotik-1"]
    assert info["client_ip"] is None
    assert info["tunnel_ip"] is None
    assert info["bytes_in"] is None
    assert info["bytes_out"] is None


def test_status_log_cn_duplikat_identik_satu_nilai():
    line = "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,1000,2000\n"
    clients = parse_status_log(line + line + "END\n")
    assert clients["mikrotik-1"] == {
        "client_ip": "203.0.113.5",
        "tunnel_ip": "10.198.198.2",
        "bytes_in": 1000,
        "bytes_out": 2000,
    }


def test_status_log_routing_duplikat_berkonflik_tidak_ter_resolve():
    text = (
        "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,,,1000,2000\n"
        "ROUTING_TABLE,10.198.198.2,mikrotik-1\n"
        "ROUTING_TABLE,10.198.198.9,mikrotik-1\n"
        "END\n"
    )
    clients = parse_status_log(text)
    assert clients["mikrotik-1"]["tunnel_ip"] is None
    assert clients["mikrotik-1"]["client_ip"] == "203.0.113.5"


def test_status_log_cn_lain_tidak_terpengaruh_konflik():
    text = (
        "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,1000,2000\n"
        "CLIENT_LIST,mikrotik-1,203.0.113.9:1194,10.198.198.7,,3000,4000\n"
        "CLIENT_LIST,mikrotik-2,203.0.113.6:1194,10.198.198.3,,5000,6000\n"
        "END\n"
    )
    clients = parse_status_log(text)
    assert clients["mikrotik-2"]["tunnel_ip"] == "10.198.198.3"
    assert clients["mikrotik-2"]["bytes_in"] == 5000
