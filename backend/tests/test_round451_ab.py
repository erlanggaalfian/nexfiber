"""Putaran 451 backend A/B: body JSON bersarang sangat dalam.

UnexpectedBodyMiddleware menilai kekosongan body lewat
json.loads dan hanya menangkap ValueError. Body bersarang
melampaui batas rekursi parser (mis. [[[...]]] ribuan tingkat,
masih jauh di bawah plafon 2 MB) melempar RecursionError yang
tidak tertangkap, sehingga rute tanpa body menjawab 500
seolah server rusak, bukan 422 "body tidak diterima" yang
sama dengan body asing lain. Middleware saudaranya
DuplicateJsonKeyMiddleware sudah menangkap RecursionError
dengan alasan yang sama; gerbang ini tertinggal.
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)
JSON = {"content-type": "application/json"}

# Jauh melampaui batas rekursi parser JSON, jauh di bawah
# plafon body 2 MB.
NESTED_LIST = b"[" * 20000 + b"]" * 20000
NESTED_DICT = b'{"a":' * 20000 + b"1" + b"}" * 20000


def test_a451_get_body_bersarang_dalam_422_bukan_500():
    for body in (NESTED_LIST, NESTED_DICT):
        r = client.request("GET", "/healthz", content=body,
                           headers=JSON)
        assert r.status_code == 422
        assert r.json() == {
            "detail": "Request body is not accepted by this endpoint"}


def test_a451_get_body_bersarang_rute_publik_422():
    r = client.request("GET", "/api/auth/setup",
                       content=NESTED_LIST, headers=JSON)
    assert r.status_code == 422
    assert r.json() == {
        "detail": "Request body is not accepted by this endpoint"}


def test_a451_post_tanpa_body_bersarang_dalam_422():
    r = client.request("POST", "/api/auth/logout",
                       content=NESTED_LIST, headers=JSON)
    assert r.status_code == 422
    assert r.json() == {
        "detail": "Request body is not accepted by this endpoint"}


def test_a451_rute_auth_urutan_auth_tetap():
    # Rute auth tanpa body: tanpa header 401 tetap menang,
    # dengan header body asing dijawab 422 sebelum token
    # dinilai (urutan gerbang yang sama seperti putaran 338).
    r = client.request("GET", "/api/system/status",
                       content=NESTED_LIST, headers=JSON)
    assert r.status_code == 401
    r = client.request(
        "GET", "/api/system/status", content=NESTED_LIST,
        headers={**JSON, "Authorization": "Bearer <redacted>"})
    assert r.status_code == 422
    assert r.json() == {
        "detail": "Request body is not accepted by this endpoint"}
