"""Putaran 652: sensor log akses untuk pemisah kunci-nilai ter-encode.

Kunci query sensitif (token/details/reason) sudah disensor pada
bentuk ``kunci=nilai`` dan ejaan kunci percent-encoded per huruf
(putaran 268), tetapi pemisah ``=`` yang ikut ter-encode
(``token%3D<nilai>``) lolos utuh ke journal: pola sensor menuntut
``=`` harfiah. Handler memang tidak menerima bentuk itu sebagai
parameter token, tetapi nilai rahasianya tetap tercatat utuh di
log akses, persis kebocoran yang sensor ini ada untuk mencegahnya
(token unduh VPN berumur panjang, catatan details/reason berisi
data pelanggan). Bentuk menyimpang lain (huruf besar/kecil %3D,
kunci ter-encode sekaligus, parameter bukan pertama) dinilai
sama; nilai parameter lain yang kebetulan memuat teks
``token%3D...`` bukan parameter sensitif dan tidak disentuh.
"""

from app.core.log_redaction import REDACTED, redact_path_with_query


def test_encoded_equals_token_redacted():
    out = redact_path_with_query("/api/stream/jobs?token%3DSECRET123")
    assert "SECRET123" not in out
    assert out == f"/api/stream/jobs?token%3D{REDACTED}"


def test_encoded_equals_lowercase_and_nonfirst_param():
    out = redact_path_with_query(
        "/api/settings/vpn-tunnels/5/mikrotik-script?x=1&token%3dSECRET123")
    assert "SECRET123" not in out
    assert out.endswith(f"token%3d{REDACTED}")


def test_encoded_equals_details_and_reason_redacted():
    for key in ("details", "reason"):
        out = redact_path_with_query(f"/api/onus/ABC?{key}%3Dcatatan-rahasia")
        assert "catatan-rahasia" not in out
        assert out == f"/api/onus/ABC?{key}%3D{REDACTED}"


def test_encoded_key_and_encoded_equals_together():
    out = redact_path_with_query("/api/stream/jobs?%74oken%3DSECRET123")
    assert "SECRET123" not in out


def test_token_suffix_param_encoded_equals_redacted():
    out = redact_path_with_query("/api/stream/jobs?access_token%3DSECRET123")
    assert "SECRET123" not in out


def test_other_param_value_mentioning_token_untouched():
    path = "/api/onus?search=token%3Dhello"
    assert redact_path_with_query(path) == path


def test_plain_equals_form_still_redacted():
    out = redact_path_with_query("/api/stream/jobs?token=SECRET123")
    assert out == f"/api/stream/jobs?token={REDACTED}"
