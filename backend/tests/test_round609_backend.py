"""Putaran 609 backend: pemisah label rahasia garis miring/titik dua.

Sensor nama kunci terstruktur is_secret_key_name mengenal batas
kata titik, hubung, underscore, spasi, dan CamelCase, tetapi
pemisah path/label lain (/, \\, :, |) bukan batas: kunci payload
"wifi/key", "user/pwd", dan "session/id" lolos scrub_payload_secrets
jalur baca dan scrub permanen housekeeping walau bentuk teksnya
("wifi/key: <nilai>") teredaksi redact_secrets. Nama sah tanpa
batas kata (monkey, hotspot, shopping) tetap tidak tersensor.
"""

import pytest

from app.drivers.errors import is_secret_key_name, redact_secrets
from app.services.job_service import scrub_payload_secrets

VALUE = "rahasia609"


@pytest.mark.parametrize("name", [
    "wifi/key", "wifi\\key", "wifi:key", "wifi|key", "api/key",
    "wifi/pin", "wifi:pass", "wifi/key1",
    "user/pwd", "user:otp", "kata/sandi",
    "session/id", "session:id",
])
def test_secret_label_separators_recognized(name):
    assert is_secret_key_name(name) is True


@pytest.mark.parametrize("name", [
    "monkey", "hotspot", "shopping", "keynote", "session",
    "sessions", "wifi/ssid", "olt/name",
])
def test_non_secret_names_stay_visible(name):
    assert is_secret_key_name(name) is False


def test_scrub_payload_redacts_slash_separated_secret_keys():
    payload = {
        "wifi/key": VALUE,
        "user/pwd": VALUE,
        "session/id": VALUE,
        "monkey": "pisang",
        "wifi/ssid": "Rumah",
    }
    assert scrub_payload_secrets(payload) == {
        "wifi/key": None,
        "user/pwd": None,
        "session/id": None,
        "monkey": "pisang",
        "wifi/ssid": "Rumah",
    }


def test_text_form_already_redacted_stays_redacted():
    assert VALUE not in redact_secrets(f"wifi/key: {VALUE}")
