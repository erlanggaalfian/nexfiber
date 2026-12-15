"""Pembersih nama speed profile (`app.core.profile_name`): token SmartOLT dibuang, sisa
nama is not dirusak. Satu-satunya tempat varian nama device nyata dikunci.
"""

from app.core.profile_name import clean_profile_name, strip_device_suffix
from app.drivers.types import TrafficProfile
from app.models.speed_profile import SpeedProfile
from app.services import speed_profile_service


def test_clean_profile_name_strips_smartolt_token():
    assert clean_profile_name("SMARTOLT-5Mbps") == "5Mbps"
    assert clean_profile_name("5Mbps_SmartOLT") == "5Mbps"
    assert clean_profile_name("SmartOLT 10M") == "10M"
    assert clean_profile_name("smartolt_20Mbps") == "20Mbps"
    assert clean_profile_name("SMARTOLT-HFA_Lite") == "HFA_Lite"
    assert clean_profile_name("SMARTOLT-VOIPMNG-10M") == "VOIPMNG-10M"


def test_clean_profile_name_keeps_everything_else():
    # Token hanya dibuang sebagai kata utuh: `KhanzaNet` dan nama yang memuat huruf
    # bersambung tidak boleh tersentuh.
    for name in ("KhanzaNet", "PAKET20", "SmartOLTX", "XSmartOLT", "Smart OLT 10M"):
        assert clean_profile_name(name) == name


def test_clean_profile_name_never_returns_empty():
    assert clean_profile_name("SMARTOLT") == "SMARTOLT"
    assert clean_profile_name("-smartolt_") == "-smartolt_"
    assert clean_profile_name("") == ""
    assert clean_profile_name(None) is None


def test_merge_profiles_cleans_name_and_matches_existing_clean_row():
    """Device `SMARTOLT-5Mbps_DN` + baris DB `5Mbps` = sudah ada, jangan duplikat."""
    device = [
        TrafficProfile("SMARTOLT-5Mbps_DN", "download", 5000),
        TrafficProfile("SMARTOLT-10M_UP", "upload", 10000),
    ]
    existing = [SpeedProfile(name="5Mbps", direction="download", speed_kbps=5000)]
    # Putaran 115: merge mengembalikan nama device utuh (dengan
    # suffix arah) untuk device_profile_id apa adanya.
    assert speed_profile_service.merge_profiles(existing, device) == [
        ("SMARTOLT-10M_UP", "upload", 10000),
    ]


def test_strip_device_suffix_removes_doubled_suffix():
    # Profil device warisan bug push lama: suffix arah dobel adalah
    # profil yang sama dengan baris dasarnya.
    assert strip_device_suffix("SMARTOLT-HFA_Lite-DOWN_DN", "download") == \
        "SMARTOLT-HFA_Lite"
    assert strip_device_suffix("SMARTOLT-HFA_Lite-UP_UP", "upload") == \
        "SMARTOLT-HFA_Lite"
    assert strip_device_suffix("HFA_Lite-DOWN", "download") == "HFA_Lite"
    assert strip_device_suffix("HFA_Lite", "download") == "HFA_Lite"


def test_merge_profiles_skips_doubled_suffix_device_duplicates():
    """Sinkron sesudah duplikat dibersihkan tidak menghidupkannya lagi."""
    device = [
        TrafficProfile("SMARTOLT-HFA_Lite-DOWN_DN", "download", 25600),
        TrafficProfile("SMARTOLT-HFA_Lite-UP_UP", "upload", 25600),
        TrafficProfile("SMARTOLT-HFA_1-DOWN", "download", 46080),
    ]
    existing = [
        SpeedProfile(name="HFA_Lite", direction="download", speed_kbps=25600),
        SpeedProfile(name="HFA_Lite", direction="upload", speed_kbps=25600),
    ]
    assert speed_profile_service.merge_profiles(existing, device) == [
        ("SMARTOLT-HFA_1-DOWN", "download", 46080),
    ]


async def test_config_options_cleans_speed_profile_names(monkeypatch):
    """Dropdown modal Detail ONU is not boleh menampilkan awalan SMARTOLT-.

    config_options dulu mengembalikan nama mentah baris DB, sedangkan kartu
    Speed Profile dan halaman Speed Profile menampilkan nama bersih untuk
    profil yang sama.
    """
    from types import SimpleNamespace

    from app.services import onu_action_service

    profile = SpeedProfile(id=7, name="SMARTOLT-HFA_Lite-DOWN", direction="download",
                           speed_kbps=25600)
    onu = SimpleNamespace(olt_id=158, splitter_id=None, pon_port_id=11)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, None

    async def fake_vlans(db, olt_id, scope, **_kw):
        return []

    async def fake_profiles(db, olt_id, scope, **_kw):
        # Putaran 159: config_options membaca proyeksi kolom
        # (id, name, direction, speed_kbps, device_profile_id).
        return [(profile.id, profile.name, profile.direction,
                 profile.speed_kbps, profile.device_profile_id)]

    class FakeResult:
        def __iter__(self):
            return iter([])

        def scalars(self):
            return self

        def all(self):
            return []

    class FakeDb:
        async def execute(self, stmt):
            return FakeResult()

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlan_options", fake_vlans)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_speed_profile_options", fake_profiles)
    monkeypatch.setattr(onu_action_service, "scope_olt_ids", lambda user: None)
    monkeypatch.setattr(onu_action_service, "owner_scope_id", lambda user: None)

    out = await onu_action_service.config_options(FakeDb(), 702, SimpleNamespace())
    assert out["speed_profiles"] == [
        {"id": 7, "name": "HFA_Lite-DOWN", "direction": "download",
         "speed_kbps": 25600, "pushed": False}
    ]
