"""Putaran 518 C/D: badan blok PEM kunci privat lolos redaksi teks.

Konfigurasi perangkat yang terbaca job baca/backup (running-config
dengan kunci SSH/SSL, ekspor XML/JSON, gema fault ACS) bisa memuat
blok PEM ``-----BEGIN ... PRIVATE KEY-----`` beserta badan base64-nya.
Pola kata kunci redact_secrets tidak menangkapnya: sesudah kata
"KEY" ada "-----", bukan pemisah nilai yang sah, dan baris base64
berikutnya tidak memuat kata kunci apa pun. Badan kunci itu lalu
tersimpan utuh di raw_command/raw_output, log aktivitas, result
job, dan keluar ke JobOut. Blok static key OpenVPN bentuknya sama.
Sertifikat dan kunci publik bukan rahasia dan wajib tetap utuh.
"""

from app.drivers.errors import redact_secrets
from app.services.job_service import scrub_payload_secrets

BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC dummybodyline"
BODY2 = "secondbase64line+with/symbols=="


def _pem(label: str) -> str:
    return (f"-----BEGIN {label}-----\n{BODY}\n{BODY2}\n"
            f"-----END {label}-----")


def test_blok_pem_private_key_teredaksi():
    text = f"crypto pki\n{_pem('RSA PRIVATE KEY')}\nexit"
    out = redact_secrets(text)
    assert BODY not in out
    assert BODY2 not in out
    assert "-----BEGIN RSA PRIVATE KEY-----" in out
    assert "-----END RSA PRIVATE KEY-----" in out
    assert "crypto pki" in out
    assert out.endswith("exit")


def test_varian_label_private_key_teredaksi():
    for label in ("PRIVATE KEY", "EC PRIVATE KEY",
                  "OPENSSH PRIVATE KEY", "ENCRYPTED PRIVATE KEY",
                  "PGP PRIVATE KEY BLOCK",
                  "SSH2 ENCRYPTED PRIVATE KEY"):
        out = redact_secrets(_pem(label))
        assert BODY not in out, label
        assert BODY2 not in out, label


def test_blok_static_key_openvpn_teredaksi():
    out = redact_secrets(_pem("OpenVPN Static key V1"))
    assert BODY not in out
    assert BODY2 not in out


def test_blok_pem_terpotong_tanpa_end_teredaksi():
    # Keluaran terpotong cap transport di tengah blok: sisa teks
    # sesudah penanda BEGIN adalah materi kunci, bukan bukti aman.
    text = f"-----BEGIN PRIVATE KEY-----\n{BODY}\n{BODY2}"
    out = redact_secrets(text)
    assert BODY not in out
    assert BODY2 not in out


def test_blok_pem_di_payload_job_teredaksi():
    payload = {"config": _pem("PRIVATE KEY"), "note": "biasa"}
    out = scrub_payload_secrets(payload)
    assert BODY not in out["config"]
    assert BODY2 not in out["config"]
    assert out["note"] == "biasa"


def test_sertifikat_dan_kunci_publik_tetap_utuh():
    for label in ("CERTIFICATE", "PUBLIC KEY", "RSA PUBLIC KEY",
                  "CERTIFICATE REQUEST"):
        text = _pem(label)
        assert redact_secrets(text) == text, label
