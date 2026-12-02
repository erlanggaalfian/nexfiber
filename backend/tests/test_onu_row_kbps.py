"""_row membawa laju profil (kbps) supaya kartu Profil Kecepatan Detail ONU
menampilkan Mbps di samping nama profil, sama seperti modal dan tab Preset."""
from types import SimpleNamespace

from app.services.onu_service import _row


def test_row_carries_profile_kbps():
    onu = SimpleNamespace(description=None, ip_address=None, wan_ip_address=None)
    data = _row(onu, "WNG", 2, 5, "HFA_Lite-DOWN", "HFA_Lite-UP",
                download_profile_kbps=25600, upload_profile_kbps=12800)
    assert data["download_profile_kbps"] == 25600
    assert data["upload_profile_kbps"] == 12800


def test_row_kbps_defaults_none_for_legacy_callers():
    onu = SimpleNamespace(description=None, ip_address=None, wan_ip_address=None)
    data = _row(onu, "WNG", 2, 5, None)
    assert data["download_profile_kbps"] is None
    assert data["upload_profile_kbps"] is None
