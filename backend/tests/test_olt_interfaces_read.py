"""Baca live port uplink (tab Uplink Detail OLT): paralel tanpa kunci tulis.

Regresi 2026-12-03: `list_interfaces` mengambil kunci advisory tulis
(`olt_cli_lock`) untuk bacaan, sehingga tab Uplink menjawab 409 setiap ada
sesi tulis berjalan padahal keputusan pemilik 2026-12-02 menyatakan job CLI
baca berjalan paralel dan perangkat yang menentukan batas sesinya. Sekarang:
penolakan sesi oleh perangkat dijawab 409 yang jelas (UI mencoba lagi),
galat driver lain tetap 502, dan bacaan tidak lagi menunggu kunci tulis.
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

    async def execute(self, _stmt):
        class _R:
            def scalar_one_or_none(self):
                return None

        return _R()


def _patch(monkeypatch, driver):
    async def fake_get_olt(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id, name="OLT-TEST")

    # Cache koalesensi putaran 44 adalah state modul: bersihkan
    # supaya tiap tes melihat bacaan live-nya sendiri.
    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service, "build_driver", lambda _olt: driver)


async def test_list_interfaces_session_refusal_is_409(monkeypatch):
    class RefusingDriver:
        async def fetch_interfaces(self):
            # Driver nyata membungkus kegagalan connect menjadi
            # SessionRefusedError di transport; fake meniru itu.
            raise SessionRefusedError("sesi ditolak perangkat")

    _patch(monkeypatch, RefusingDriver())
    with pytest.raises(ConflictError):
        await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))


async def test_list_interfaces_driver_error_stays_502(monkeypatch):
    class FailingDriver:
        async def fetch_interfaces(self):
            raise DriverError("perintah ditolak perangkat")

    _patch(monkeypatch, FailingDriver())
    with pytest.raises(DriverError):
        await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))


async def test_list_interfaces_returns_rows(monkeypatch):
    class OkDriver:
        async def fetch_interfaces(self):
            return [InterfaceStatus(name="xgei_1/19/1", link="up")]

    _patch(monkeypatch, OkDriver())
    out = await olt_service.list_interfaces(FakeDb(), 8, User(id=1, role="admin"))
    assert [o.name for o in out] == ["xgei_1/19/1"]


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
