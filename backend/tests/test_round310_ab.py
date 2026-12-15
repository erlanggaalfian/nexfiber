"""Putaran 310 backend rotasi A (API) + B (lapisan data).

A310-1: koersi string pada field int/float BODY masih longgar.
Putaran 308 menutup bentuk asing pada query/path (DigitInt),
tetapi StrictInt/IdInt body menerima string JSON "1_0" menjadi
10, "1.0" menjadi 1, "+5"/" 5" menjadi 5: POST authorize
dengan olt_id "1_0" memprovisioning ke OLT 10, bukan baris
yang ditulis klien, tanpa galat. StrictFloat sama: latitude
"1_0" menjadi 10.0. String angka yang tetap diterima adalah
bentuk kanonis polos (digit ASCII, tanda minus opsional;
desimal kanonis untuk float), sama seperti kontrak DigitInt
dan strict_int payload worker (putaran 269).

B310-1: titik seri signal Graph Data tidak menilai domain Rx.
Cabang traffic menilai ulang plausibilitas sesudah agregasi
(_safe_bps, putaran 271), tetapi cabang signal hanya
round(float(...)): rata-rata dari jumlah rollup warisan yang
memuat artefak Rx >= 0 (atau di bawah -40) tampil sebagai
titik +5 dBm yang mustahil, padahal jalur mentah menyaring
artefak itu sebelum agregasi (_value_exprs). Titik signal
kini lewat valid_rx_dbm yang sama: artefak menjadi celah
jujur (None), nilai sah tidak berubah.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError


# ---------------------------------------------------------------- A310-1
@pytest.mark.parametrize("raw", ["1_0", "1.0", "+5", " 5", "5 ", "5e1",
                                 "５", "٥", "0x10", "5\n"])
def test_a310_1_id_int_body_menolak_string_asing(raw):
    from app.schemas.base import IdInt
    from pydantic import TypeAdapter

    with pytest.raises(ValidationError):
        TypeAdapter(IdInt).validate_python(raw)


@pytest.mark.parametrize("raw,expected", [("5", 5), ("007", 7), (5, 5)])
def test_a310_1_id_int_body_menerima_bentuk_kanonis(raw, expected):
    from app.schemas.base import IdInt
    from pydantic import TypeAdapter

    assert TypeAdapter(IdInt).validate_python(raw) == expected


def test_a310_1_authorize_olt_id_string_asing_422():
    from app.schemas.onu import AuthorizeBody

    base = {"serial_number": "FHTTC0000001", "onu_type": "HG8145V5",
            "customer_name": "Pelanggan Uji", "vlan_id": 100}
    with pytest.raises(ValidationError):
        AuthorizeBody(**{**base, "olt_id": "1_0"})
    ok = AuthorizeBody(**{**base, "olt_id": "7"})
    assert ok.olt_id == 7


@pytest.mark.parametrize("raw", ["1_0", " 5 ", "+5", "5.", ".5", "5\n"])
def test_a310_1_strict_float_menolak_string_asing(raw):
    from typing import Annotated

    from pydantic import Field, TypeAdapter

    from app.schemas.base import StrictFloat

    adapter = TypeAdapter(Annotated[StrictFloat, Field(ge=-90, le=90)])
    with pytest.raises(ValidationError):
        adapter.validate_python(raw)


@pytest.mark.parametrize("raw,expected", [("-7.25", -7.25), ("5", 5.0),
                                          (-7.25, -7.25), (5, 5.0)])
def test_a310_1_strict_float_menerima_bentuk_kanonis(raw, expected):
    from typing import Annotated

    from pydantic import Field, TypeAdapter

    from app.schemas.base import StrictFloat

    adapter = TypeAdapter(Annotated[StrictFloat, Field(ge=-90, le=90)])
    assert adapter.validate_python(raw) == expected


def test_a310_1_retention_string_asing_ditolak():
    from app.schemas.graph_data import GraphRetention

    with pytest.raises(ValidationError):
        GraphRetention(traffic="3_0", signal=30)
    assert GraphRetention(traffic=30, signal=30).traffic == 30


# ---------------------------------------------------------------- B310-1
def _signal_point(a, b):
    from app.services.graph_data_service import _points

    ts = datetime(2026, 12, 11, tzinfo=UTC)
    return _points("signal", [(ts, a, b, 3, 5)])[0]


@pytest.mark.parametrize("artefak", [5.0, 0.0, -45.0, Decimal("2.50"),
                                     Decimal("-99.99")])
def test_b310_1_titik_signal_artefak_menjadi_celah(artefak):
    # Putaran 623: bucket kedua arah artefak adalah celah jujur, tanpa titik.
    from app.services.graph_data_service import _points

    ts = datetime(2026, 12, 11, tzinfo=UTC)
    assert _points("signal", [(ts, artefak, artefak, 3, 5)]) == []


def test_b310_1_titik_signal_sah_tidak_berubah():
    point = _signal_point(-20.456, Decimal("-24.10"))
    assert point.rx_dbm == -20.46
    assert point.olt_rx_dbm == -24.1
    assert point.onu_measured == 3 and point.onu_total == 5


def test_b310_1_titik_signal_nonfinite_menjadi_celah():
    from app.services.graph_data_service import _points

    ts = datetime(2026, 12, 11, tzinfo=UTC)
    assert _points("signal", [(ts, Decimal("NaN"), Decimal("Infinity"), 3, 5)]) == []
