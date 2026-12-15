"""Putaran 443 C/D: versi SNMP asing tidak diam-diam turun ke 2c.

SnmpTransport sebelumnya menilai versi dengan
``"1" if str(version) == "1" else "2c"``: nilai asing apa pun
(baris warisan/rollback deploy ber-versi "3", "v2c", " 1")
diam-diam menjadi SNMPv2c, sehingga community dikirim plaintext
lewat protokol yang tidak pernah dikonfigurasi operator dan walk
GETBULK menghantam agen yang mungkin hanya v1. Pasangan cacat
cli_protocol asing putaran 320 D4 yang dijawab jujur sebelum sesi
dibuka. Versi sah hanya "1" dan "2c" persis; selain itu
DriverError di titik konstruksi, sebelum paket apa pun terkirim,
tanpa menggemakan nilai versi/community ke pesan.
"""

import pytest

from app.core.exceptions import DriverError
from app.drivers.transport.snmp import SnmpTransport


@pytest.mark.parametrize("version", ["1", "2c"])
def test_supported_snmp_versions_accepted(version):
    transport = SnmpTransport("10.0.0.1", "public", 161, version=version)
    assert transport._version == version


def test_none_version_is_column_default():
    # Baris transien belum ter-flush: default kolom "2c" belum
    # terpasang, None bukan versi terkonfigurasi asing.
    transport = SnmpTransport("10.0.0.1", "public", 161, version=None)
    assert transport._version == "2c"


@pytest.mark.parametrize(
    "version",
    ["3", "v2c", "2C", " 1", "1 ", "", 2, True, ["2c"]],
)
def test_unknown_snmp_version_rejected_not_downgraded(version):
    with pytest.raises(DriverError) as excinfo:
        SnmpTransport("10.0.0.1", "s3cr3t-community", 161, version=version)
    assert "s3cr3t-community" not in str(excinfo.value)
