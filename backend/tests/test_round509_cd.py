"""Putaran 509 C/D: rahasia pada kunci dict lolos redaksi job.

Redaksi detail fault TR-069 sudah meredaksi kunci dict sejak
putaran 265 (kunci dari pohon rusak bisa membawa teks rahasia),
tetapi dua sensor job tidak: _scrub_value (payload jalur baca
JobOut, scrub permanen housekeeping, dan before/after activity
log) dan _redact_result_value (result jalur tulis mark_success,
jalur baca, dan scrub housekeeping) hanya menilai nama kunci
untuk menyensor NILAINYA, lalu memakai kunci itu apa adanya.
Kunci berbentuk teks perintah perangkat, misalnya
"pppoe password=<nilai>" atau "snmp-server community <nilai>"
dari dict berindeks baris perangkat/handler atau baris JSONB
warisan, karena itu tersimpan di DB dan keluar ke semua
pembaca JobOut walau nilainya sudah menjadi None, dan scrub
permanen menandainya sudah ter-scrub padahal rahasianya
bertahan di kuncinya.
"""

from app.repositories.job_repo import _redact_result_value
from app.services.job_service import scrub_payload_secrets

SECRET = "zz509markerzz"


def test_kunci_payload_berahasia_teredaksi():
    out = scrub_payload_secrets({f"pppoe password={SECRET}": "x"})
    assert SECRET not in str(out)


def test_kunci_payload_bersarang_teredaksi():
    out = scrub_payload_secrets(
        {"steps": [{f"snmp-server community {SECRET}": 1}]})
    assert SECRET not in str(out)


def test_kunci_result_berahasia_teredaksi():
    out = _redact_result_value(
        {f"wifi key {SECRET}": "x"}, "sync_onu_status")
    assert SECRET not in str(out)


def test_kunci_result_bersarang_teredaksi():
    out = _redact_result_value(
        {"detail": {f"pppoe password={SECRET}": 1}}, "sync_onu_status")
    assert SECRET not in str(out)


def test_kunci_sah_tetap_utuh():
    payload = {"monkey": 1, "keynote": 2, "status": "online",
               "onu_count": 3, 123: "angka"}
    expected = {"monkey": 1, "keynote": 2, "status": "online",
                "onu_count": 3, "123": "angka"}
    assert scrub_payload_secrets(payload) == expected
    assert _redact_result_value(payload, "sync_onu_status") == expected
    # Nama kunci berawalan kata rahasia tanpa nilai tertanam
    # tidak berubah ejaannya (nilainya memang disensor sensor
    # nama kunci yang sudah ada).
    assert list(scrub_payload_secrets(
        {"password_changed_at": "2026-12-14"})) == ["password_changed_at"]


def test_kunci_output_job_sensitif_tetap():
    out = _redact_result_value(
        {"output": "baris config"}, "read_onu_running_config")
    assert out == {"output": "baris config"}
