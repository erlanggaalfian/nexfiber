"""Putaran 668 backend: token/enum TR-069 melipat ASCII saja.

str.upper() memetakan ı (U+0131, i tanpa titik) menjadi I,
sehingga token layanan WAN pohon ACS "ınternet" terbaca
INTERNET dan koneksi yang bukan bukti internet diklasifikasi
internet, padahal klasifikasi itu yang menentukan koneksi mana
boleh disentuh jalur tulis WAN. Bentuk yang sama: "voıp" dan
"ıptv" terbaca VOIP/IPTV (non_internet), dan protokol ACL
FiberHome "ıcmp" lolos validasi enqueue maupun worker sebagai
ICMP lalu terkirim ke CPE. Token/enum perangkat selalu ASCII;
karakter lain adalah bukti rusak dan harus menjawab
unknown/ditolak, bukan dikarang jadi token sah (pola 654-667).
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ValidationAppError
from app.services import genieacs_service as acs
from app.services import tr069_service


def test_service_list_dotless_i_bukan_internet():
    # Service list terisi yang bukan INTERNET/OTHER memang
    # non_internet menurut semantik lama; yang tidak boleh
    # adalah terbaca internet dari lipatan ı -> I.
    assert acs.wan_classification(
        None, "ınternet", None, mgmt_vlan=100,
        internet_vlan=15) == "non_internet"
    assert acs.wan_classification(
        None, ["ınternet"], None, mgmt_vlan=100,
        internet_vlan=15) == "non_internet"


def test_nama_wan_dotless_i_bukan_internet():
    assert acs.wan_classification(
        "2_ınternet_R_VID_15", None, None, mgmt_vlan=100,
        internet_vlan=15) == "unknown"


@pytest.mark.parametrize("name", ["1_voıp_R_VID_100", "1_ıptv_R_VID_100"])
def test_nama_wan_dotless_i_bukan_non_internet(name):
    # Penanda nama VOIP/IPTV tidak boleh dikarang dari ı -> I;
    # tanpa bukti sah lain jawabannya unknown.
    assert acs.wan_classification(
        name, None, None, mgmt_vlan=100,
        internet_vlan=15) == "unknown"


def test_token_ascii_huruf_kecil_tetap_dikenali():
    # Kontrol positif: lipatan ASCII a-z tetap jalan.
    assert acs.wan_classification(
        None, "internet", None, mgmt_vlan=100,
        internet_vlan=15) == "internet"
    assert acs.wan_classification(
        "2_internet_R_VID_15", None, None, mgmt_vlan=100,
        internet_vlan=15) == "internet"
    assert acs.wan_classification(
        None, "voip", None, mgmt_vlan=100,
        internet_vlan=15) == "non_internet"


def test_protokol_acl_dotless_i_ditolak_enqueue():
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params({
            "section": "security_fh",
            "fields": {"action": "add", "enable": True,
                       "protocol": "ıcmp", "interface": "WAN"}})


@pytest.mark.asyncio
async def test_protokol_acl_dotless_i_ditolak_worker():
    client = SimpleNamespace(set_params=AsyncMock(return_value=False))
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(client, "dev1", {
            "action": "update", "index": 1, "enable": True,
            "protocol": "ıcmp", "interface": "WAN",
            "start_ip": "", "end_ip": ""})
    client.set_params.assert_not_called()


def test_protokol_acl_ascii_huruf_kecil_tetap_diterima():
    # Kontrol positif enqueue: icmp huruf kecil ASCII sah.
    tr069_service._validate_set_params({
        "section": "security_fh",
        "fields": {"action": "add", "enable": True,
                   "protocol": "icmp", "interface": "wan"}})
