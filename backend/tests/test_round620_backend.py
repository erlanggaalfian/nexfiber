"""Putaran 620 backend: nama field asing bersurogat tunggal tidak
boleh menjatuhkan badan galat 422.

Kunci JSON "\\ud800" lolos parser JSON Python sebagai surogat
tunggal. Nama itu digemakan apa adanya oleh short_names (field
asing body dict bebas) dan format_validation_errors (lokasi
extra_forbidden), lalu JSONResponse Starlette (ensure_ascii=False
+ encode UTF-8) meledak UnicodeEncodeError: klien menerima 500
untuk masukan yang seharusnya 422. db_safe_text sudah menjadi
definisi pembersih surogat/NUL di modul yang sama; kedua
pembentuk pesan galat ini wajib memakainya.
"""

from starlette.responses import JSONResponse

from app.core.exceptions import format_validation_errors, short_names

SURROGATE_KEY = "\ud800x"


def _assert_json_safe(text: str) -> None:
    # Persis jalur handler galat: JSONResponse meng-encode UTF-8.
    body = JSONResponse(status_code=422, content={"detail": text}).body
    assert SURROGATE_KEY.encode("utf-8", "surrogatepass") not in body


def test_short_names_surogat_tunggal_aman_json():
    text = short_names([SURROGATE_KEY])
    _assert_json_safe(text)
    assert "\ufffd" in text


def test_format_validation_errors_lokasi_surogat_aman_json():
    text = format_validation_errors([{
        "loc": ("body", SURROGATE_KEY),
        "msg": "Extra inputs are not permitted",
        "type": "extra_forbidden",
    }])
    _assert_json_safe(text)
    assert text.endswith(": unknown field")


def test_format_validation_errors_pesan_kustom_surogat_aman_json():
    text = format_validation_errors([{
        "loc": ("body", "name"),
        "msg": f"Value error, nama {SURROGATE_KEY} tidak sah",
        "type": "value_error",
    }])
    _assert_json_safe(text)


def test_nama_bersih_tidak_berubah():
    assert short_names(["alpha", "beta"]) == "alpha, beta"
    text = format_validation_errors([{
        "loc": ("body", "name"), "msg": "Field required",
        "type": "missing",
    }])
    assert text == "name: is required"
