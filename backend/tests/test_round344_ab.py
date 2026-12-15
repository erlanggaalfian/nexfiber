"""Putaran 344 backend A/B: kunci JSON duplikat pada body.

A344-1: body JSON berkunci duplikat diterima diam-diam dan nilai
terakhir menang (json.loads bawaan Starlette/FastAPI), kelas ambigu
yang sama dengan parameter query duplikat putaran 335. Permintaan
{"username": "a", "username": "b", ...} mencapai handler login
seolah hanya nilai terakhir yang dikirim; pembaca lain (log,
proksi, operator yang meninjau payload) bisa membaca nilai pertama.
Bentuk alias escape unicode ("\\u0075sername") adalah kunci yang
sama sesudah decode dan ikut lolos. Kini 422 Duplicate JSON key,
termasuk kunci bersarang dan di dalam item daftar, dengan urutan
auth lama: rute ber-auth tanpa header Authorization tetap 401.
"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)
JSON = {"content-type": "application/json"}


def test_a344_kunci_duplikat_login_422():
    r = client.post(
        "/api/auth/login",
        content=b'{"username": "a", "username": "b", "password": "x"}',
        headers=JSON)
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: username"}


def test_a344_kunci_duplikat_alias_escape_unicode_422():
    r = client.post(
        "/api/auth/login",
        content=b'{"username": "a", "\\u0075sername": "b",'
                b' "password": "x"}',
        headers=JSON)
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: username"}


def test_a344_kunci_duplikat_bersarang_422():
    r = client.post(
        "/api/auth/login",
        content=b'{"username": {"a": 1, "a": 2}, "password": "x"}',
        headers=JSON)
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: a"}


def test_a344_kunci_duplikat_item_daftar_422():
    r = client.post(
        "/api/auth/login",
        content=b'{"username": [{"a": 1, "a": 2}], "password": "x"}',
        headers=JSON)
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: a"}


def test_a344_duplikat_tanpa_content_type_json_422():
    # FastAPI tetap mem-parse body JSON tanpa content-type json,
    # jadi gerbang menilai body apa adanya, bukan labelnya.
    r = client.post(
        "/api/auth/login",
        content=b'{"username": "a", "username": "b", "password": "x"}',
        headers={"content-type": "text/plain"})
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: username"}


def test_a344_rute_auth_tanpa_header_tetap_401():
    r = client.post("/api/users",
                    content=b'{"username": "a", "username": "b"}',
                    headers=JSON)
    assert r.status_code == 401


def test_a344_rute_auth_berheader_duplikat_422():
    # Header ada: gerbang menilai sebelum token, sama seperti
    # gerbang query tak dikenal/duplikat.
    r = client.post("/api/users",
                    content=b'{"username": "a", "username": "b"}',
                    headers={**JSON, "authorization": "Bearer x"})
    assert r.status_code == 422
    assert r.json() == {"detail": "Duplicate JSON key: username"}


def test_a344_body_normal_tetap_diteruskan():
    # Body sah tanpa duplikat diteruskan utuh ke validasi skema:
    # galatnya galat skema, bukan gerbang.
    r = client.post("/api/auth/login",
                    content=b'{"username": 123, "password": "x"}',
                    headers=JSON)
    assert r.status_code == 422
    assert "Duplicate JSON key" not in r.text


def test_a344_json_rusak_tetap_422_skema():
    r = client.post("/api/auth/login", content=b'{"username": ',
                    headers=JSON)
    assert r.status_code == 422
    assert "Duplicate JSON key" not in r.text


def test_a344_path_hantu_tetap_404():
    r = client.post("/api/tidak-ada",
                    content=b'{"a": 1, "a": 2}', headers=JSON)
    assert r.status_code == 404
