"""Putaran 506 C/D: rahasia dalam set/tuple lolos redaksi job.

Sanitasi JSON result (_json_safe_value) secara eksplisit
mendukung tuple/set/frozenset, jadi result handler boleh
memuatnya. Tetapi _redact_result_value hanya merekursi
list/tuple: set/frozenset jatuh ke _json_safe_value yang
mengubahnya menjadi list string utuh tanpa redact_secrets,
sehingga "password=<nilai>" dalam set tersimpan di DB dan
keluar ke JobOut. Pasangannya di jalur baca, _scrub_value,
hanya merekursi list: tuple dan set sama-sama jatuh ke
sanitasi yang sama dan bocor dengan cara yang sama, padahal
bentuk list-nya teredaksi.
"""

from app.repositories.job_repo import _redact_result_value
from app.services.job_service import scrub_payload_secrets

SECRET = "zz506markerzz"
TEXT = f"pppoe password={SECRET}"


def test_result_set_dan_frozenset_teredaksi():
    for container in ({TEXT}, frozenset({TEXT})):
        out = _redact_result_value({"steps": container}, "sync_onu_status")
        assert SECRET not in str(out)
        assert out["steps"] == ["pppoe password <REDACTED>"]


def test_result_set_bersarang_dalam_list_teredaksi():
    out = _redact_result_value(
        {"steps": [{"commands": {TEXT}}]}, "sync_onu_status")
    assert SECRET not in str(out)


def test_scrub_tuple_dan_set_teredaksi():
    for container in ((TEXT,), {TEXT}, frozenset({TEXT})):
        out = scrub_payload_secrets({"steps": container})
        assert SECRET not in str(out)
        assert out["steps"] == ["pppoe password <REDACTED>"]


def test_scrub_tripel_tuple_berpath_rahasia_disensor():
    out = scrub_payload_secrets(
        {"items": [("InternetGatewayDevice.WAN.Password", SECRET,
                    "xsd:string")]})
    assert SECRET not in str(out)


def test_nilai_sah_dalam_set_tetap():
    out = _redact_result_value({"tags": {"online"}}, "sync_onu_status")
    assert out == {"tags": ["online"]}
    assert scrub_payload_secrets({"tags": ("online",)}) == {
        "tags": ["online"]}
