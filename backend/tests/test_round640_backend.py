"""Putaran 640: token sertifikat VPN tidak bocor ke log akses
pada segmen path percent-encoded.

Sensor log akses (putaran 253/300/570) menilai segmen mentah
persis "vpn-cert", tetapi uvicorn mencatat raw_path sedangkan
routing Starlette menilai path ter-decode: bentuk
"/api/vpn%2Dcert/<file>/<token>", "/api/%76pn-cert/...", dan
"/api/vpn-cert%2F<file>%2F<token>" mencapai handler unduh
sertifikat yang sama (200) namun token unduh VPN berumur
panjang tercatat utuh di journal hanya karena encoding URL.
Kelas yang sama dengan kunci query ter-encode putaran 268.
"""

from app.core.log_redaction import redact_path_with_query

TOK = "b" * 64


def test_vpn_cert_token_redacted_percent_encoded_segment():
    cases = [
        f"/api/vpn%2Dcert/mikrotik-1.key/{TOK}",
        f"/api/%76pn-cert/mikrotik-1.key/{TOK}",
        f"/api/vpn%2dcert/mikrotik-1.crt/{TOK}",
        f"/api/VPN%2DCERT/mikrotik-1.key/{TOK}",
        f"/api/vpn-cert%2Fmikrotik-1.key%2F{TOK}",
        f"/api/vpn-cert%2fmikrotik-1.key/{TOK}",
        f"/api/vpn%2Dcert/{TOK}",
        f"/api/vpn%2Dcert/mikrotik-1.key/{TOK}?x=1",
    ]
    for path in cases:
        out = redact_path_with_query(path)
        assert TOK not in out, (path, out)


def test_vpn_cert_encoded_filename_kept_token_redacted():
    # Nama berkas ter-encode titiknya tetap nama berkas
    # sertifikat: dipertahankan (bentuk ter-decode), tokennya
    # tetap disensor, bukan seluruh sisa segmen dibuang.
    assert redact_path_with_query(
        f"/api/vpn-cert/mikrotik-1%2Ekey/{TOK}"
    ) == "/api/vpn-cert/mikrotik-1.key/[REDACTED]"


def test_non_vpn_cert_encoded_path_untouched():
    # Encoding pada path lain bukan urusan sensor ini: bentuk
    # mentahnya dipertahankan persis untuk keterbacaan log.
    assert redact_path_with_query(
        "/api/olts/1/interfaces%2Fdetail"
    ) == "/api/olts/1/interfaces%2Fdetail"
    # Segmen yang sesudah decode bukan vpn-cert tidak disentuh,
    # termasuk yang hanya berawalan mirip.
    assert redact_path_with_query(
        "/api/vpn%2Dcertificates/list"
    ) == "/api/vpn%2Dcertificates/list"
