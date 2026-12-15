"""Putaran 130 (Area A API + B lapisan data): gerbang bulk dan peran.

B130-1: pra-cek global bulk apply_speed_profile/set_onu_vlan
meValue baris db.get tanpa scope. Profil/VLAN per-OLT milik
tenant lain menjawab 422 berisi arah, status push, or tipe
management-nya — oracle keberadaan + metadata master di luar
scope, padahal jalur satuan (_validate_job_payload) menjawab
404 for master OLT lain dan AGENTS.md menetapkan di luar
cakupan = 404. Pra-cek kini meValue visibilitas scope
(_master_olt_visible, cermin daftar master _global_or_scoped)
sebelum arah/tipe/device_profile_id.

B130-2: gerbang peran manager for delete ONU only hidup di
router (DELETE satuan dan bulk delete) dan di jalur aksi
langsung (MANAGER_KINDS delete/restore-factory/move), tetapi
tidak di service enqueue_onu_job/enqueue_bulk. Pemanggil
non-router berperan user bisa mengantre delete_onu/move_onu
sungguhan lewat service yang sama. Service kini cermin router:
delete_onu/restore_factory/move_onu butuh manager (sesudah
resolusi scope, supaya serial luar scope tetap 404).

Tiga bug 2026-12-02 is not disentuh: status perhatian tetap
Value enum onu_status, rx_power_dbm tetap angka, interval
date_bin tetap timedelta.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.serial import normalize_serial
from app.models.speed_profile import SpeedProfile
from app.models.vlan import Vlan
from app.services import onu_service

SERIAL = "HWTC13000001"


def _user(role="user", uid=7):
    return SimpleNamespace(id=uid, role=role, admin_id=3,
                           username="operator", full_name="Operator")


def _target():
    return SimpleNamespace(
        id=5, olt_id=1, pon_port_id=1, onu_index=3,
        config_state="success", vlan_id=None,
        serial_number=SERIAL, splitter_id=None)


class _FakeDb:
    """db.get per model dari peta; scalar menjawab visibilitas OLT."""

    def __init__(self, profile=None, vlan=None, olt_visible=None):
        self._profile = profile
        self._vlan = vlan
        self._olt_visible = olt_visible

    async def get(self, model, _id):
        if model is SpeedProfile:
            return self._profile
        if model is Vlan:
            return self._vlan
        return None

    async def execute(self, stmt):
        # Bacaan kolom snapshot bulk (putaran 595).
        row = self._profile if "speed_profiles" in str(stmt) \
            else self._vlan
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, _stmt):
        return self._olt_visible

    async def commit(self):
        return None


def _profile(olt_id=99, direction="upload", device_profile_id=None):
    return SimpleNamespace(
        id=11, is_active=True, olt_id=olt_id, direction=direction,
        device_profile_id=device_profile_id)


def _vlan(olt_id=99, type_="management"):
    return SimpleNamespace(
        id=21, is_active=True, olt_id=olt_id, type=type_, vlan_id=100,
        uplink_ports=None)


# --- B130-1: pra-cek bulk tidak membocorkan master luar scope --------------


async def test_bulk_profile_luar_scope_404_bukan_422_arah():
    # Profil tenant lain berarah upload dipakai sebagai download:
    # kode lama menjawab 422 "direction is upload" (membocorkan arah
    # profil luar scope); jawaban jujur scope adalah 404.
    db = _FakeDb(profile=_profile(), olt_visible=None)
    with pytest.raises(NotFoundError, match="Speed profile 11"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "apply_speed_profile", _user(),
            payload={"download_speed_profile_id": 11})


async def test_bulk_profile_luar_scope_belum_push_tetap_404():
    # Arah cocok tetapi belum di-push: kode lama menjawab 422
    # status push profil tenant lain; tetap harus 404.
    db = _FakeDb(profile=_profile(direction="download"), olt_visible=None)
    with pytest.raises(NotFoundError, match="Speed profile 11"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "apply_speed_profile", _user(),
            payload={"download_speed_profile_id": 11})


async def test_bulk_profile_terlihat_arah_salah_tetap_422():
    # Perilaku dipertahankan: profil dalam scope berarah salah
    # tetap gagal cepat 422 satu permintaan.
    db = _FakeDb(profile=_profile(olt_id=1), olt_visible=1)
    with pytest.raises(ValidationAppError, match="direction is upload"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "apply_speed_profile", _user(),
            payload={"download_speed_profile_id": 11})


async def test_bulk_profile_global_tidak_butuh_probe_scope():
    # Profil global (olt_id kosong) terlihat semua: gerbang arah
    # tetap menyala tanpa probe OLT (scalar None tidak dipakai).
    db = _FakeDb(profile=_profile(olt_id=None), olt_visible=None)
    with pytest.raises(ValidationAppError, match="direction is upload"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "apply_speed_profile", _user(),
            payload={"download_speed_profile_id": 11})


async def test_bulk_vlan_management_luar_scope_404_bukan_422_tipe():
    # VLAN management tenant lain: kode lama menolak 422 berisi
    # tipe management-nya; jawaban scope adalah 404.
    db = _FakeDb(vlan=_vlan(), olt_visible=None)
    with pytest.raises(NotFoundError, match="VLAN 21"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "set_onu_vlan", _user(),
            payload={"vlan_id": 21})


async def test_bulk_vlan_management_terlihat_tetap_422():
    db = _FakeDb(vlan=_vlan(olt_id=1), olt_visible=1)
    with pytest.raises(ValidationAppError, match="management VLAN"):
        await onu_service.enqueue_bulk(
            db, [SERIAL], "set_onu_vlan", _user(),
            payload={"vlan_id": 21})


async def test_master_olt_visible_global_dan_scope():
    db = _FakeDb(olt_visible=None)
    assert await onu_service._master_olt_visible(db, _user(), None) is True
    assert await onu_service._master_olt_visible(db, _user(), 99) is False
    db_visible = _FakeDb(olt_visible=99)
    assert await onu_service._master_olt_visible(
        db_visible, _user(), 99) is True


# --- B130-2: gerbang peran manager di service enqueue ----------------------


def _patch_resolve(monkeypatch):
    async def _resolve(db, serials, user):
        return ({normalize_serial(SERIAL): _target()}, set())

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", _resolve)


def _patch_enqueue_chain(monkeypatch):
    async def _states(db, olt_ids):
        return {1: (True, None)}

    async def _noop(*_args, **_kwargs):
        return None

    async def _enqueue(db, job_type, **_kwargs):
        return SimpleNamespace(id=42)

    monkeypatch.setattr(onu_service, "_olt_states", _states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", _noop)
    monkeypatch.setattr(onu_service, "_validate_job_payload", _noop)
    monkeypatch.setattr(onu_service.job_service, "enqueue", _enqueue)


async def test_enqueue_satuan_delete_peran_user_403(monkeypatch):
    _patch_resolve(monkeypatch)

    async def _states_boom(db, olt_ids):
        raise AssertionError("gerbang peran lolos ke gerbang OLT")

    monkeypatch.setattr(onu_service, "_olt_states", _states_boom)
    with pytest.raises(ForbiddenError, match="Only Admin and Superadmin"):
        await onu_service.enqueue_onu_job(
            _FakeDb(), SERIAL, "delete_onu", _user("user"),
            {"reason": "pelanggan_berhenti", "confirm": True})


async def test_enqueue_satuan_move_peran_user_403(monkeypatch):
    _patch_resolve(monkeypatch)

    async def _states_boom(db, olt_ids):
        raise AssertionError("gerbang peran lolos ke gerbang OLT")

    monkeypatch.setattr(onu_service, "_olt_states", _states_boom)
    with pytest.raises(ForbiddenError, match="Only Admin and Superadmin"):
        await onu_service.enqueue_onu_job(
            _FakeDb(), SERIAL, "move_onu", _user("user"),
            {"pon_port_id": 2})


async def test_enqueue_satuan_restore_peran_user_403_bukan_501(monkeypatch):
    # Router restore-factory menahan peran user dengan 403 sebelum
    # handler; service menjawab hal yang sama, bukan 501.
    _patch_resolve(monkeypatch)
    with pytest.raises(ForbiddenError, match="Only Admin and Superadmin"):
        await onu_service.enqueue_onu_job(
            _FakeDb(), SERIAL, "restore_factory", _user("user"))


async def test_enqueue_satuan_delete_manager_lolos(monkeypatch):
    _patch_resolve(monkeypatch)
    _patch_enqueue_chain(monkeypatch)
    job_id = await onu_service.enqueue_onu_job(
        _FakeDb(), SERIAL, "delete_onu", _user("admin"),
        {"reason": "pelanggan_berhenti", "confirm": True})
    assert job_id == 42


async def test_enqueue_satuan_reboot_peran_user_tetap_lolos(monkeypatch):
    # Perilaku dipertahankan: job operasi biasa tetap boleh
    # diantre peran user dalam scope-nya.
    _patch_resolve(monkeypatch)
    _patch_enqueue_chain(monkeypatch)
    job_id = await onu_service.enqueue_onu_job(
        _FakeDb(), SERIAL, "reboot_onu", _user("user"))
    assert job_id == 42


async def test_enqueue_bulk_delete_peran_user_403():
    with pytest.raises(ForbiddenError, match="Only Admin and Superadmin"):
        await onu_service.enqueue_bulk(
            _FakeDb(), [SERIAL], "delete_onu", _user("user"),
            payload={"reason": "pelanggan_berhenti"})
