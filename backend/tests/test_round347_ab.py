"""Putaran 347 backend A/B: koersi epoch pada tanggal/waktu.

A347-1: date_from/date_to GraphDeleteRequest (endpoint hapus
histori) menerima int/float epoch Unix diam-diam lewat koersi
date Pydantic (1767225600 menjadi 2026-01-01 UTC), padahal
kontraknya tanggal WIB YYYY-MM-DD dari input type=date. Nilai
epoch yang salah kirim menghapus rentang hari lain dari yang
dibaca operator. Kini hanya string YYYY-MM-DD (atau date sejati
dari pemanggil Python) yang sah.

A347-2: since/until query GET /api/logs menerima epoch polos
("1767225600") sebagai datetime UTC, padahal datetime naive
ISO dibaca WIB oleh normalize_log_datetime: dua tafsir zona
untuk bentuk yang sama-sama tanpa offset. Kini query hanya
menerima ISO (tanggal polos atau datetime ISO), epoch 422.
"""

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from types import SimpleNamespace

from app.core.deps import get_current_user
from app.main import app
from app.schemas.graph_data import GraphDeleteRequest

client = TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("value", [1767225600, 1767225600.0, True,
                                   datetime(2026, 1, 1),
                                   "2026-1-1", "20260101"])
def test_a347_1_date_epoch_dan_bentuk_asing_ditolak(value):
    with pytest.raises(ValidationError):
        GraphDeleteRequest(kinds=["traffic"], date_from=value,
                           date_to="2026-01-03")


def test_a347_1_date_iso_dan_date_sejati_tetap_sah():
    body = GraphDeleteRequest(kinds=["traffic"],
                              date_from="2026-01-02",
                              date_to=date(2026, 1, 3))
    assert body.date_from == date(2026, 1, 2)
    assert body.date_to == date(2026, 1, 3)


@pytest.mark.parametrize("param", ["since", "until"])
@pytest.mark.parametrize("value", ["1767225600", "1767225600.5",
                                   "-1767225600"])
def test_a347_2_logs_epoch_query_422(param, value):
    # Auth dependency berjalan sebelum validasi query, jadi user
    # di-override: yang dinilai murni gerbang bentuk since/until.
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, role="superadmin")
    try:
        r = client.get("/api/logs", params={param: value})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 422


def test_a347_2_logs_iso_tetap_diteruskan_ke_auth():
    # Tanpa header Authorization rute ber-auth menjawab 401 sesudah
    # validasi query lolos (urutan yang sama dengan gerbang query
    # putaran 344): bentuk ISO frontend tidak boleh ikut tertolak.
    for value in ("2026-01-01", "2026-01-01T00:00:00+07:00",
                  "2026-01-01T00:00:00"):
        r = client.get("/api/logs", params={"since": value})
        assert r.status_code == 401, value
