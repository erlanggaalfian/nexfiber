"""Putaran 372 C/D: host URL ACS di builder TR-069.

D372-1: build_tr069 hanya menilai hostname URL ACS terisi.
Validator simpan profil dan penilaian ulang worker tr069_push
(putaran 184/293/350) menolak host rusak, multicast, loopback,
dan link-local, tetapi jalur templat authorize/resync/replace
mengirim acs_url baris profil warisan langsung ke driver tanpa
penilaian ulang itu. Builder adalah titik terakhir semua
pemanggil: URL berhost mustahil terkirim ke ONU, job sukses,
dan ONU tidak pernah inform ke ACS.
"""
import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError

_CVE = CommandValidationError


@pytest.mark.parametrize("url", [
    "http://999.999.999.999:7547",
    "http://224.0.0.5:7547",
    "http://0.0.0.0:7547",
    "http://127.0.0.1:7547",
    "http://127.1:7547",
    "http://169.254.1.1:7547",
    "http://localhost:7547",
    "http://-bad-:7547",
    "http://a..b:7547",
    "http://[::1]:7547",
    "http://[::ffff:127.0.0.1]:7547",
    "http://[fe80::1]:7547",
    "http://[ff02::1]:7547",
])
def test_d372_1_build_tr069_tolak_host_acs_mustahil(url):
    with pytest.raises(_CVE):
        za.build_tr069(1, 2, 3, acs_url=url, mgmt_vlan=100)


@pytest.mark.parametrize("url", [
    "http://10.198.198.1:7547",
    "http://acs.example:7547",
    "https://acs.example.id:7547/cwmp",
    "http://[2001:db8::1]:7547",
])
def test_d372_1_build_tr069_host_sah_tetap_lolos(url):
    cmds = za.build_tr069(1, 2, 3, acs_url=url, mgmt_vlan=100)
    assert any(url in c for c in cmds)
