"""Putaran 193 (2026-12-08): audit A API + B lapisan data.

A193-1: gerbang serial jalur enqueue ONU bocor. Semua jalur
another serial menggerbang require_serial SEBELUM query resolusi
(_get_row putaran 142, histori signal/traffic, batch histori),
tetapi enqueue satuan dan massal menyelesaikan serial lewat
_resolve_enqueue_targets yang langsung menembak query repository:
require_serial di _enqueue_target_or_raise baru berjalan sesudah
resolusi. Akibatnya serial bukan-teks meledak AttributeError di
normalize_serial repository (500), serial berkarakter kontrol
(NUL dari %00 on path satuan, or item bulk ber-NUL yang
lolos skema BulkActionBody karena itemnya only ber-max_length)
mengalir ke query IN sebagai galat Postgres 22021 (500), dan
item bulk kosong/spasi saja menjawab 202 berisi galat per item
"ONU  not found" yang menyamarkan kesalahan bentuk
permintaan. Wadah serials not daftar (string tunggal) juga
diiterasi per characters menjadi serial satu huruf.

Perbaikan: _resolve_enqueue_targets menggerbang require_serial
per serial sebelum query (satu definisi for satuan dan
massal), enqueue_bulk menolak wadah not daftar dan item
kosong sebagai 422 satu permintaan (serial sah tak ditemukan
tetap galat per item), dan item BulkActionBody memakai
BatchSerial yang sama dengan batch histori traffic.

B: agregasi dashboard/perhatian, paritas bucket SQL-Python,
agregasi histori signal date_bin, delta traffic, urutan
paginasi, dan daftar master diaudit tanpa temuan baru; lihat
laporan putaran 193.
"""

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.models.user import User
from app.schemas.onu import BulkActionBody
from app.services import onu_service


def _user() -> User:
    return User(id=1, username="admin", role="superadmin",
                full_name="Admin", is_active=True)


class _NoQueryDb:
    """DB yang meledak bila disentuh: gerbang bentuk wajib
    menolak sebelum query apa pun dieksekusi."""

    async def execute(self, *_a, **_kw):  # pragma: no cover - penjaga
        raise AssertionError("query is not boleh berjalan sebelum gerbang serial")

    async def scalar(self, *_a, **_kw):  # pragma: no cover - penjaga
        raise AssertionError("query is not boleh berjalan sebelum gerbang serial")


# --- A193-1: enqueue satuan menggerbang sebelum resolusi --------------------


@pytest.mark.parametrize("serial", [123, None, ["ZTEG12345678"], {"sn": 1}])
async def test_enqueue_satuan_serial_bukan_teks_422_bukan_500(serial):
    # Kode lama: normalize_serial repository meledak AttributeError
    # ('int' object has no attribute 'strip') sebelum gerbang.
    with pytest.raises(ValidationAppError, match="must be text"):
        await onu_service.enqueue_onu_job(
            _NoQueryDb(), serial, "reboot_onu", _user())


@pytest.mark.parametrize("serial", ["ZTEG\x0012345678", "ZTEG1234\n5678",
                                    "A" * 51])
async def test_enqueue_satuan_serial_kontrol_raksasa_422(serial):
    # Kode lama: NUL/kontrol mengalir ke query resolusi (galat
    # Postgres 22021), serial raksasa membebani query dan gema 404.
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_onu_job(
            _NoQueryDb(), serial, "reboot_onu", _user())


async def test_resolve_enqueue_targets_menggerbang_semua_serial():
    # Satu serial rusak di tengah daftar menolak seluruh resolusi
    # sebelum query, bukan lolos sebagian ke repository.
    with pytest.raises(ValidationAppError):
        await onu_service._resolve_enqueue_targets(
            _NoQueryDb(), ["ZTEG12345678", 42], _user())


# --- A193-1: enqueue massal menolak bentuk rusak satu permintaan ------------


@pytest.mark.parametrize("serials", ["ZTEG12345678", 42, {"ZTEG12345678"}])
async def test_bulk_wadah_bukan_daftar_422(serials):
    # Kode lama: string lolos len() lalu diiterasi per karakter;
    # int/dict meledak TypeError.
    with pytest.raises(ValidationAppError, match="must be a list"):
        await onu_service.enqueue_bulk(
            _NoQueryDb(), serials, "reboot_onu", _user())


@pytest.mark.parametrize("serials", [
    [123], [None], [["ZTEG12345678"]],
    [""], ["   "], ["ZTEG12345678", ""],
    ["ZTEG\x0012345678"], ["A" * 51],
])
async def test_bulk_item_bentuk_rusak_422_satu_permintaan(serials):
    # Kode lama: item bukan-teks meledak AttributeError di
    # normalize_serial sebelum loop per item; item kosong/spasi
    # menjadi galat per item 202; NUL menjadi galat query 500.
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_bulk(
            _NoQueryDb(), serials, "reboot_onu", _user())


async def test_bulk_serial_sah_tetap_per_item(monkeypatch):
    # Perilaku dipertahankan: serial berbentuk sah yang tidak
    # ditemukan tetap galat per item dalam hasil 202, bukan 422
    # satu permintaan.
    from app.repositories.onu_repo import EnqueueTarget

    targets = {
        "ZTEG12345678": EnqueueTarget(
            id=1, olt_id=8, pon_port_id=3, onu_index=11,
            config_state="success", vlan_id=None,
            serial_number="ZTEG12345678"),
    }

    async def fake_resolve(_db, serials, _user):
        return {s: targets[s] for s in serials if s in targets}, set()

    async def fake_olt_states(_db, _olt_ids):
        return {8: (True, None)}

    class _Db:
        async def rollback(self):
            pass

        async def commit(self):
            pass

        def expunge_all(self):
            pass

    class _Job:
        id = 7

    async def fake_enqueue(_db, _job_type, **_kw):
        return _Job()

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake_resolve)
    monkeypatch.setattr(onu_service, "_olt_states", fake_olt_states)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)

    out = await onu_service.enqueue_bulk(
        _Db(), [" zteg12345678 ", "ZTEG87654321"], "resync_onu", _user())
    assert out[0] == {"serial_number": "ZTEG12345678", "job_id": 7,
                      "error": None}
    assert out[1]["job_id"] is None
    assert "not found" in out[1]["error"]


# --- A193-1: skema bulk menolak item kosong di pintu masuk -------------------


@pytest.mark.parametrize("serials", [[""], ["   "], ["ZTEG12345678", ""]])
def test_skema_bulk_item_kosong_ditolak(serials):
    with pytest.raises(ValidationError):
        BulkActionBody(serials=serials, action="reboot_onu")


def test_skema_bulk_serial_sah_dan_legacy_panjang_lolos():
    # Serial legacy 33-50 karakter tetap sah (putaran 169) dan
    # serial pendek baris lama tidak ditolak pola tulis.
    body = BulkActionBody(serials=["A" * 40, "OK1"], action="reboot_onu")
    assert body.serials == ["A" * 40, "OK1"]
