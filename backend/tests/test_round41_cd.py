"""Putaran 41 area C/D: redaksi payload rekursif + validator CLI bertipe.

Temuan 1 (kredensial bocor): scrub_payload_secrets lama hanya
menyensor kunci tingkat atas/fields/items dengan kata kunci terbatas.
Item generik TR-069 berpath WEPKey (kunci WiFi WEP sah) tidak memuat
kata kunci lama sehingga nilainya lolos ke JobOut non-manager dan
bertahan di DB; rahasia bersarang di dict/list juga lolos. Selain
itu redact_job hanya menyensor payload dua tipe job dan hanya
raw_command pada result, bukan daftar commands turunan raw_command.

Temuan 2 (validasi deterministik meledak sebagai galat internal):
validator builder CLI (validate_ip, validate_ssid, dst.) mengasumsikan
str/int sehingga payload JSON bertipe salah meledak AttributeError/
TypeError. Galat itu bukan CommandValidationError, jadi worker
me-retry kegagalan deterministik dan melaporkannya "kesalahan
internal". eth_uni(True) bahkan menjawab eth_0/1 karangan.
"""

from datetime import UTC, datetime

import pytest

from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.models.job import Job
from app.models.user import User
from app.services.job_service import redact_job, scrub_payload_secrets

_WEP_PATH = ("InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
             ".WEPKey.1.WEPKey")


def test_scrub_item_generik_wepkey():
    payload = {"section": "generic", "items": [
        {"path": _WEP_PATH, "value": "KunciWep123", "type": "xsd:string"},
        {"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID",
         "value": "RumahKu", "type": "xsd:string"},
    ]}
    out = scrub_payload_secrets(payload)
    assert out["items"][0]["value"] is None
    assert out["items"][1]["value"] == "RumahKu"
    assert payload["items"][0]["value"] == "KunciWep123"  # asli utuh


def test_scrub_rekursif_dict_dan_list_bersarang():
    payload = {"section": "generic",
               "nested": {"creds": [{"pppoe_password": "rahasia",
                                     "username": "budi"}]},
               "fields": {"ssid": "RumahKu"}}
    out = scrub_payload_secrets(payload)
    assert out["nested"]["creds"][0]["pppoe_password"] is None
    assert out["nested"]["creds"][0]["username"] == "budi"
    assert out["fields"]["ssid"] == "RumahKu"
    assert payload["nested"]["creds"][0]["pppoe_password"] == "rahasia"


def _job(**over) -> Job:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    base = dict(id=41, job_type="onu_mode", status="success", priority=100,
                payload={}, result={}, olt_id=8, onu_id=3, created_by=1,
                attempts=1, max_attempts=3, created_at=now, updated_at=now,
                run_after=now, started_at=None, finished_at=None,
                duration_ms=None, error_message=None, error_code=None)
    return Job(**{**base, **over})


def _user() -> User:
    return User(id=9, username="u", full_name="U", password_hash="x",
                role="user")


def test_redact_job_commands_list_teredaksi_semua_pembaca():
    job = _job(result={"commands": [
        "pon-onu-mng gpon-onu_1/4/1:11",
        "pppoe 1 nat enable user budi password Rahasia123"]})
    for viewer in (_user(), User(id=1, username="a", full_name="A",
                                 password_hash="x", role="admin")):
        out = redact_job(job, viewer)
        assert "Rahasia123" not in " ".join(out.result["commands"])
        assert out.result["commands"][0].startswith("pon-onu-mng")


def test_redact_job_payload_tipe_lain_ikut_tersensor():
    job = _job(job_type="authorize_onu",
               payload={"nested": {"password": "rahasia", "vlan": 100}})
    out = redact_job(job, _user())
    assert out.payload["nested"]["password"] is None
    assert out.payload["nested"]["vlan"] == 100


@pytest.mark.parametrize("fn,value", [
    (za.validate_ip, None), (za.validate_ip, 123), (za.validate_ip, ["1.2.3.4"]),
    (za.validate_ssid, None), (za.validate_ssid, 42),
    (za.validate_wpa_key, None), (za.validate_wpa_key, ["kunci123"]),
    (za.validate_profile_name, None), (za.validate_profile_name, 7),
    (za.validate_uni, None), (za.validate_uni, 3),
])
def test_validator_non_string_command_validation_error(fn, value):
    with pytest.raises(CommandValidationError):
        fn(value)


def test_validate_cli_text_non_string():
    with pytest.raises(CommandValidationError):
        za.validate_cli_text(None, "Nama ONU")


def test_eth_wifi_uni_bool_dan_non_int_ditolak():
    for fn in (za.eth_uni, za.wifi_uni):
        for value in (True, "1", 1.5, None):
            with pytest.raises(CommandValidationError):
                fn(value)
    assert za.eth_uni(1) == "eth_0/1"
    assert za.wifi_uni(2) == "wifi_0/2"


def test_validate_vlans_bukan_list_ditolak():
    with pytest.raises(CommandValidationError):
        za.validate_vlans("100")
    with pytest.raises(CommandValidationError):
        za.validate_vlans({"vlan": 100})
    assert za.validate_vlans([200, 100, 100]) == [100, 200]


def test_build_replace_sn_non_string():
    with pytest.raises(CommandValidationError):
        za.build_replace_sn(4, 1, 11, onu_type="ALL-ONT", new_sn=None)


def test_build_tr069_token_non_string():
    with pytest.raises(CommandValidationError):
        za.build_tr069(4, 1, 11, acs_url=123)
