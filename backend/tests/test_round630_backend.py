"""Putaran 630: identitas target transport SNMP dinilai di konstruktor.

pysnmp membungkus port di luar rentang (70000 menjadi 4464),
mengubah host None menjadi 127.0.0.1, dan menafsirkan host
berawalan nol sebagai oktal (010.0.0.1 menjadi 8.0.0.1):
community terkirim ke agen/port lain dari yang terkonfigurasi
dan jawaban agen itu bisa terbaca sebagai data OLT ini.
Konstruktor sudah menjadi gerbang terakhir community dan versi
(putaran 323/443); host dan port dinilai di titik yang sama,
sebelum paket apa pun terkirim.
"""

import pytest

from app.core.exceptions import DriverError
from app.drivers.transport.snmp import SnmpTransport


@pytest.mark.parametrize("port", [0, -1, 65536, 70000, True, "161", 161.0])
def test_snmp_port_out_of_range_rejected(port):
    with pytest.raises(DriverError):
        SnmpTransport("10.0.0.1", "public", port)


@pytest.mark.parametrize("host", [
    None, "", " ", "0.0.0.0", "224.0.0.1", "255.255.255.255",
    "240.0.0.1", "999.1.1.1", "010.0.0.1", "localhost", 123,
])
def test_snmp_host_not_unicast_ipv4_rejected(host):
    with pytest.raises(DriverError):
        SnmpTransport(host, "public", 161)


@pytest.mark.parametrize("community", [
    "pub\x00lic", "pub\nlic", "pub\ud800lic", "x" * 256,
])
def test_snmp_community_outside_write_domain_rejected(community):
    # Domain tulis clean_community: maks 255, tanpa kontrol;
    # surogat tunggal tidak bisa dikodekan UTF-8 ke paket SNMP.
    with pytest.raises(DriverError):
        SnmpTransport("10.0.0.1", community, 161)


def test_snmp_valid_target_unchanged():
    transport = SnmpTransport("10.0.0.1", "public", 161)
    assert transport.host == "10.0.0.1"
    assert transport.port == 161
    # Loopback tetap sah untuk lab, sama seperti host OLT.
    assert SnmpTransport("127.0.0.1", "public", 161).host == "127.0.0.1"
    # Port None baris transien dinilai default kolom 161,
    # pola versi None.
    assert SnmpTransport("10.0.0.1", "public", None).port == 161
