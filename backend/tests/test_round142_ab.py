"""Putaran 142 (2026-12-07): audit A API + B lapisan data.

Rotasi kembali ke A/B after gerbang menyeluruh putaran 139.
Sisa cacat yang ditemukan adalah kelas yang sama on titik baca
yang belum tersentuh: keanggotaan frozenset/dict atas nilai
tak-terhash meledak TypeError sebelum 422 tercapai (filter role
daftar user, rentang histori signal, rentang histori traffic),
gema Value tanpa batas di pesan 422 (role, status job, rentang
traffic), serial bukan-teks/raksasa/berkarakter kontrol meledak
AttributeError di normalize_serial on semua titik masuk baca
berkunci serial, jendela tanggal Graph Data meledak TypeError
atas teks/datetime dan AttributeError atas badan non-skema,
predikat token VPN meledak atas token/id bukan-teks, dan baris
settings retensi Graph Data bukan-objek meledak AttributeError
sehingga GET retensi 500 dan purge harian gagal seluruhnya.

Semua kasus di bawah gagal di kode lama (500 mentah or gema
raksasa) dan dijawab 422/False/404 jujur sebelum DB disentuh
sesudah perbaikan; Value sah tetap lolos gerbang.
"""

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.serial import require_serial
from app.services import (
    graph_data_service,
    job_service,
    onu_service,
    onu_traffic_history_service,
    onu_traffic_service,
    user_service,
    vpn_service,
)


class _NoDb:
    """Sesi palsu yang meledak bila query apa pun dieksekusi: gerbang
    validasi must be menolak sebelum DB disentuh."""

    bind = None

    def add(self, _obj):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def execute(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def scalar(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def get(self, *_a, **_k):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def flush(self):
        raise AssertionError("DB disentuh sebelum validasi menolak")

    async def commit(self):
        pass

    async def rollback(self):
        pass


_MANAGER = SimpleNamespace(id=1, role="superadmin")


# --- A142-1: filter role daftar user ------------------------------------------

@pytest.mark.parametrize("bad", [["admin"], {"role": "admin"}, 123, True])
async def test_list_users_role_tak_terhash_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        (await user_service.list_users_page(_NoDb(), _MANAGER, role=bad))[0]


async def test_list_users_role_raksasa_gema_terbatas():
    with pytest.raises(ValidationAppError) as excinfo:
        (await user_service.list_users_page(_NoDb(), _MANAGER, role="x" * 5000))[0]
    assert len(str(excinfo.value)) < 300


async def test_list_users_role_sah_lolos_gerbang(monkeypatch):
    async def fake_list_visible(db, viewer, role, q=None, *,
                                limit, offset):
        assert role == "admin"
        return [], 0

    monkeypatch.setattr(user_service.user_repo,
                        "list_visible_with_total", fake_list_visible)
    assert (await user_service.list_users_page(_NoDb(), _MANAGER, role="admin"))[0] == []


# --- A142-2: rentang + serial histori signal ----------------------------------

@pytest.mark.parametrize("bad", [["24h"], {"r": "24h"}, 24, None])
async def test_signal_history_rentang_tak_terhash_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_service.signal_history(_NoDb(), "ZTEG12345678", bad, _MANAGER)


@pytest.mark.parametrize("bad", [123, ["ZTEG12345678"], "ZTEG\x001234", "Z" * 51])
async def test_signal_history_serial_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_service.signal_history(_NoDb(), bad, "24h", _MANAGER)


async def test_signal_history_serial_sah_dikanonikkan(monkeypatch):
    seen = {}

    async def fake_get_onu_id(db, serial, scope):
        seen["serial"] = serial
        return None

    monkeypatch.setattr(onu_service.onu_repo, "get_onu_id_by_serial", fake_get_onu_id)
    with pytest.raises(NotFoundError):
        await onu_service.signal_history(_NoDb(), " zteg12345678 ", "24h", _MANAGER)
    assert seen["serial"] == "ZTEG12345678"


# --- A142-3: gerbang serial require_serial ------------------------------------

@pytest.mark.parametrize("bad", [None, 123, ["ZTEG1"], {"s": 1}, "Z" * 51,
                                 "ZTEG\x001234", "ZTEG\n1234", "ZTEG\x7f1234"])
def test_require_serial_rusak_422(bad):
    with pytest.raises(ValidationAppError):
        require_serial(bad)


def test_require_serial_sah_dan_legacy():
    assert require_serial(" zteg12345678 ") == "ZTEG12345678"
    # Pola SERIAL_PATTERN tidak ditegakkan di jalur baca: serial
    # lama di luar pola tetap bisa dicari.
    assert require_serial("AB12") == "AB12"
    # Kosong tetap "" supaya pemanggil menjawab 404 jujur.
    assert require_serial("   ") == ""


@pytest.mark.parametrize("bad", [123, None, ["ZTEG1"], "Z" * 51])
async def test_get_row_serial_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_service._get_row(_NoDb(), bad, _MANAGER)


async def test_onu_logs_serial_bukan_teks_422_sebelum_db():
    with pytest.raises(ValidationAppError):
        await onu_service.onu_logs(_NoDb(), ["ZTEG1"], 10, _MANAGER)


def test_enqueue_target_serial_bukan_teks_422():
    with pytest.raises(ValidationAppError):
        onu_service._enqueue_target_or_raise({}, set(), 123)


@pytest.mark.parametrize("bad", [123, ["PLG1"], "x" * 51, "PLG\x001"])
async def test_customer_id_taken_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_service.customer_id_taken(_NoDb(), bad, _MANAGER)


async def test_customer_id_taken_kosong_false_jujur():
    assert await onu_service.customer_id_taken(_NoDb(), None, _MANAGER) is False
    assert await onu_service.customer_id_taken(_NoDb(), "   ", _MANAGER) is False


async def test_customer_id_taken_sah_menembus_repo(monkeypatch):
    async def fake_exists(db, customer_id, scope):
        assert customer_id == "PLG-001"
        return True

    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id_scoped", fake_exists)
    assert await onu_service.customer_id_taken(_NoDb(), " PLG-001 ", _MANAGER) is True


@pytest.mark.parametrize("bad", [123, {"s": 1}, "Z" * 51])
async def test_traffic_history_serial_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_traffic_history_service.history(_NoDb(), bad, "24h", _MANAGER)


async def test_traffic_batch_serial_kontrol_422_sebelum_db():
    with pytest.raises(ValidationAppError):
        await onu_traffic_history_service.history_batch(
            _NoDb(), ["ZTEG\x001234"], "24h", _MANAGER)


@pytest.mark.parametrize("bad", [123, ["ZTEG1"], "ZTEG\n1234"])
async def test_traffic_resolve_serial_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await onu_traffic_service._resolve(_NoDb(), bad, _MANAGER)


@pytest.mark.parametrize("bad", [123, "Z" * 51, "ZTEG\x001234", "   "])
async def test_graph_onu_ids_serial_rusak_422_sebelum_db(bad):
    with pytest.raises(ValidationAppError):
        await graph_data_service._onu_ids(_NoDb(), _MANAGER, None, bad)


# --- A142-4: rentang histori traffic -------------------------------------------

@pytest.mark.parametrize("bad", [["24h"], {"r": 1}, 24, None])
def test_traffic_require_range_tak_terhash_422(bad):
    with pytest.raises(ValidationAppError):
        onu_traffic_history_service._require_range(bad)


def test_traffic_require_range_raksasa_gema_terbatas():
    with pytest.raises(ValidationAppError) as excinfo:
        onu_traffic_history_service._require_range("x" * 5000)
    assert len(str(excinfo.value)) < 300


# --- A142-5: status job gema terbatas ------------------------------------------

def test_jobs_stmt_status_raksasa_gema_terbatas():
    with pytest.raises(ValidationAppError) as excinfo:
        job_service._jobs_stmt(None, status="x" * 5000, olt_id=None, onu_id=None)
    assert len(str(excinfo.value)) < 300


def test_jobs_stmt_status_bukan_teks_422():
    with pytest.raises(ValidationAppError):
        job_service._jobs_stmt(None, status=["pending"], olt_id=None, onu_id=None)


# --- A142-6: jendela tanggal + badan Graph Data --------------------------------

@pytest.mark.parametrize("bad", ["2026-01-01", 20260101, None, ["2026-01-01"]])
def test_graph_window_tanggal_rusak_422(bad):
    with pytest.raises(ValidationAppError):
        graph_data_service._window(bad, date(2026, 1, 2))


def test_graph_window_datetime_dijatuhkan_ke_tanggal():
    start, end = graph_data_service._window(
        datetime(2026, 1, 1, 15, 30), datetime(2026, 1, 2, 23, 59))
    assert start.date() == date(2026, 1, 1)
    assert end.date() == date(2026, 1, 3)


def test_graph_window_terbalik_422():
    with pytest.raises(ValidationAppError):
        graph_data_service._window(date(2026, 1, 3), date(2026, 1, 2))


async def test_preview_delete_badan_tanpa_tanggal_422():
    body = SimpleNamespace(kinds=["traffic"])
    with pytest.raises(ValidationAppError):
        await graph_data_service.preview_delete(_NoDb(), body, _MANAGER)


async def test_preview_delete_tanggal_teks_422():
    body = SimpleNamespace(kinds=["traffic"], date_from="2026-01-01",
                           date_to="2026-01-02", olt_id=None, onu_serial=None)
    with pytest.raises(ValidationAppError):
        await graph_data_service.preview_delete(_NoDb(), body, _MANAGER)


async def test_delete_range_badan_tanpa_tanggal_422():
    body = SimpleNamespace(kinds=["traffic"], confirm=True)
    with pytest.raises(ValidationAppError):
        await graph_data_service.delete_range(_NoDb(), body, _MANAGER)


@pytest.mark.parametrize("body", [SimpleNamespace(), {"traffic": 30}, None,
                                  SimpleNamespace(traffic=30)])
async def test_set_retention_badan_non_skema_422(body):
    with pytest.raises(ValidationAppError):
        await graph_data_service.set_retention(_NoDb(), body, _MANAGER)


# --- A142-7: predikat token VPN -------------------------------------------------

@pytest.mark.parametrize("tunnel_id,given", [("abc", "tok"), (True, "tok"),
                                             (1.5, "tok"), (1, 123), (1, ["tok"])])
async def test_token_ok_tunnel_sampah_false_bukan_500(tunnel_id, given):
    assert await vpn_service.token_ok_tunnel(_NoDb(), tunnel_id, given) is False


@pytest.mark.parametrize("filename,given", [(123, "tok"), (["ca.crt"], "tok"),
                                            ("ca.crt", 123), ("ca.crt", ["tok"])])
async def test_token_ok_cert_sampah_false_bukan_500(filename, given):
    assert await vpn_service.token_ok_cert(_NoDb(), filename, given) is False


async def test_token_ok_tunnel_sah_tetap_dinilai(monkeypatch):
    class _Db:
        bind = None

        async def get(self, _model, _pk):
            return SimpleNamespace(username="mikrotik-1")

    async def fake_token(db, tunnel, cfg=None):
        assert tunnel.username == "mikrotik-1"
        return "tok-rahasia"

    monkeypatch.setattr(vpn_service, "tunnel_token", fake_token)
    assert await vpn_service.token_ok_tunnel(_Db(), 1, "tok-rahasia") is True
    assert await vpn_service.token_ok_tunnel(_Db(), 1, "salah") is False


async def test_cert_path_filename_bukan_teks_404():
    with pytest.raises(NotFoundError):
        await vpn_service.cert_path(_NoDb(), 123)


# --- B142-1: retensi Graph Data atas baris settings rusak -----------------------

class _SettingDb:
    def __init__(self, value):
        self._value = value

    async def get(self, _model, _key):
        return SimpleNamespace(value=self._value)


@pytest.mark.parametrize("value", [["rusak"], "teks", 123, None, True])
async def test_get_retention_bukan_objek_jatuh_ke_default(value):
    retention = await graph_data_service.get_retention(_SettingDb(value))
    assert retention.traffic == 30
    assert retention.signal == 90


async def test_get_retention_objek_sebagian_rusak():
    retention = await graph_data_service.get_retention(
        _SettingDb({"traffic": 60, "signal": "rusak"}))
    assert retention.traffic == 60
    assert retention.signal == 90


async def test_get_retention_tanpa_baris_default():
    class _EmptyDb:
        async def get(self, _model, _key):
            return None

    retention = await graph_data_service.get_retention(_EmptyDb())
    assert retention.traffic == 30
    assert retention.signal == 90
