"""Putaran 570 C/D: token sertifikat VPN tidak bocor ke log akses
pada bentuk path menyimpang.

Sensor log akses (putaran 253/300) hanya mengenali awalan persis
"/api/vpn-cert/". Bentuk menyimpang yang menjawab 404 routing
tetap tercatat utuh di log akses uvicorn, jadi token unduh VPN
yang berumur panjang bocor ke journal hanya karena huruf besar,
garis miring ganda, segmen titik, atau awalan ekstra pada URL
yang sama. Kelas yang sama dengan bentuk menyimpang putaran 300
(garis miring akhir, segmen ekstra, tanpa nama berkas).
"""

from app.core.log_redaction import redact_path_with_query

TOK = "b" * 64


def test_vpn_cert_token_redacted_deviant_prefix_shapes():
    cases = [
        f"/API/VPN-CERT/mikrotik-1.key/{TOK}",
        f"/Api/Vpn-Cert/mikrotik-1.crt/{TOK}",
        f"//api/vpn-cert/mikrotik-1.key/{TOK}",
        f"/api//vpn-cert/mikrotik-1.key/{TOK}",
        f"/api/./vpn-cert/mikrotik-1.key/{TOK}",
        f"/api/x/../vpn-cert/mikrotik-1.key/{TOK}",
        f"/x/api/vpn-cert/mikrotik-1.key/{TOK}",
        f"/API/VPN-CERT/{TOK}",
        f"//api/vpn-cert/{TOK}/extra",
    ]
    for path in cases:
        out = redact_path_with_query(path)
        assert TOK not in out, (path, out)


def test_vpn_cert_canonical_shape_unchanged():
    assert redact_path_with_query(
        f"/api/vpn-cert/mikrotik-1.crt/{TOK}"
    ) == "/api/vpn-cert/mikrotik-1.crt/[REDACTED]"
    # Path tanpa segmen vpn-cert tidak disentuh sensor ini.
    assert redact_path_with_query(
        "/api/olts/1/interfaces"
    ) == "/api/olts/1/interfaces"
