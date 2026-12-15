"""Putaran 631: klasifikasi FiberHome dari pohon ACS rusak.

Manufacturer/ModelName adalah parameter teks TR-069. Daun rusak
bertipe angka/bool atau teks spasi saja sebelumnya diubah str()
menjadi manufacturer "terbaca bukan Huawei", sehingga model HG6
milik Huawei diklasifikasi FiberHome: panel menampilkan kartu
Security FiberHome dan pembuka akses WAN bawaan mengirim edit
ACL FiberHome ke device yang bukan FiberHome. Klasifikasi hanya
boleh memakai teks yang benar-benar terbaca.
"""

import pytest

from app.services import genieacs_service as acs


def _device(manufacturer, model="HG6245D") -> dict:
    return {"InternetGatewayDevice": {"DeviceInfo": {
        "Manufacturer": {"_value": manufacturer},
        "ModelName": {"_value": model}}}}


@pytest.mark.parametrize("manufacturer", [12345, True, 1.5, "   ", None])
def test_non_text_manufacturer_is_not_fiberhome_evidence(manufacturer):
    assert acs.device_summary(_device(manufacturer))["fh_acl"] is None
    assert acs.fh_acl_of(_device(manufacturer)) is None


def test_huawei_hg6_stays_not_fiberhome():
    assert acs.device_summary(_device("Huawei"))["fh_acl"] is None


def test_readable_non_huawei_manufacturer_still_fiberhome():
    fh = acs.device_summary(_device("FiberHome"))["fh_acl"]
    assert fh == {"enable": None, "mode": None,
                  "remote_access": None, "rules": []}


def test_model_with_edge_spaces_still_classified():
    fh = acs.device_summary(
        _device("ZTE", model=" HG6045F3 "))["fh_acl"]
    assert fh is not None
