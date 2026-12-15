"""Baca live port uplink (tab Uplink Detail OLT): paralel tanpa kunci tulis.

Regresi 2026-12-03: `list_interfaces` mengambil kunci advisory tulis
(`olt_cli_lock`) for bacaan, sehingga tab Uplink menjawab 409 setiap ada
sesi tulis berjalan padahal keputusan pemilik 2026-12-02 menyatakan job CLI
baca berjalan paralel dan device yang menentukan batas sesinya. Sekarang:
penolakan sesi oleh device dijawab 409 yang jelas (UI mencoba more),
galat driver lain tetap 502, dan bacaan is not lagi menunggu kunci tulis.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    ConflictError,
    DriverError,
    SessionRefusedError,
    is_session_refusal,
    wrap_connect_error,
)
from app.drivers.types import InterfaceStatus
from app.models.user import User
from app.services import olt_service


class FakeDb:
    async def commit(self):
        # Putaran 38 (E-02): service mengakhiri transaksi sebelum CLI.
        pass

    async def scalar(self, _stmt):
        # Probe scope ulang sesudah CLI (putaran 320 A2):
        # OLT fake ini tetap dalam scope pemanggil.
        return 8

    async def execute(self, _stmt):
        class _R:
            def scalar_one_or_none(self):
                return None

            def first(self):
                return None

        return _R()


def _patch(monkeypatch, driver):
    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id, name="OLT-TEST")

    # Cache koalesensi putaran 44 adalah state modul: bersihkan
    # supaya tiap tes melihat bacaan live-nya sendiri.
    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver", lambda _olt: driver)


async def test_list_interfaces_session_refusal_is_409(monkeypatch):
    class RefusingDriver:
        async def fetch_interfaces(self, force=False):
            # Driver nyata membungkus kegagalan connect menjadi
            # SessionRefusedError di transport; fake meniru itu.
            raise SessionRefusedError("sesi is rejected device")

    _patch(monkeypatch, RefusingDriver())
    with pytest.raises(ConflictError):
        await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))


async def test_list_interfaces_driver_error_stays_502(monkeypatch):
    class FailingDriver:
        async def fetch_interfaces(self, force=False):
            raise DriverError("perintah is rejected device")

    _patch(monkeypatch, FailingDriver())
    with pytest.raises(DriverError):
        await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))


async def test_list_interfaces_returns_rows(monkeypatch):
    class OkDriver:
        async def fetch_interfaces(self, force=False):
            return [InterfaceStatus(name="xgei_1/19/1", link="up")]

    _patch(monkeypatch, OkDriver())
    out = await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))
    assert [o.name for o in out.items] == ["xgei_1/19/1"]
    assert out.fetched_at is not None and out.refreshing is False


def test_is_session_refusal_matches_worker_semantics():
    assert is_session_refusal(SessionRefusedError("x"))

    class NetmikoTimeoutException(Exception):
        pass

    assert is_session_refusal(NetmikoTimeoutException("x"))
    # OSError/EOF polos juga muncul di tengah perintah (reset saat
    # send_command): bukan penolakan sesi baru. Fase connect
    # membungkusnya menjadi SessionRefusedError lebih dulu.
    assert not is_session_refusal(ConnectionRefusedError("x"))
    assert not is_session_refusal(EOFError("x"))
    assert is_session_refusal(wrap_connect_error(ConnectionRefusedError("x")))
    assert not is_session_refusal(DriverError("x"))
    assert not is_session_refusal(ValueError("x"))


async def test_list_interfaces_potret_tampil_seketika_dan_menyegarkan(monkeypatch):
    """Potret lama dikembalikan seketika (tanpa menunggu CLI)
    dan penyegaran latar belakang dijadwalkan; tab is not lagi
    menatap skeleton selama bacaan CLI berjalan."""
    from datetime import datetime, timedelta, timezone

    from app.schemas.olt import InterfaceOut

    scheduled = []
    monkeypatch.setattr(olt_service, "_schedule_interfaces_refresh",
                        lambda olt_id: scheduled.append(olt_id) or True)

    class SlowDriver:
        async def fetch_interfaces(self, force=False):
            raise AssertionError("bacaan sinkron is not boleh berjalan")

    _patch(monkeypatch, SlowDriver())
    lama = datetime.now(timezone.utc) - timedelta(minutes=5)
    olt_service._store_interfaces(8, [InterfaceOut(name="xgei_1/19/1")], lama)
    out = await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))
    assert [o.name for o in out.items] == ["xgei_1/19/1"]
    assert out.fetched_at == lama
    assert scheduled == [8]
