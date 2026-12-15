"""Cooldown + kejujuran galat refresh-ip (audit backend 2026-12-03).

Sebelumnya POST /api/onus/{id}/refresh-ip membuka sesi CLI tanpa jeda
apa pun: klik berulang membebani CLI OLT, penolakan sesi device
menjadi 500 generik, dan timeout transport juga 500. Kini: bacaan
sukses terakhir dilayani dari DB selama cooldown, kegagalan terakhir
dijawab 429 + Retry-After, penolakan sesi 409, timeout 502, dan vendor
tanpa dukungan 501 galat domain (not NotImplementedError bawaan).
"""

import asyncio
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    ConflictError,
    DriverError,
    NotSupportedError,
    SessionRefusedError,
    TooManyRequestsError,
)
from app.services import onu_action_service

IP_HOST = "Host ID: 1\nCurrent IP address: 10.31.0.9\n"
RUNNING = (
    "pon-onu-mng gpon-onu_1/6/1:7\n"
    "  ip-host 1 dhcp-enable enable\n"
    "!\n"
    "interface gpon-onu_1/6/1:7\n"
    "  gemport 1 flow 1\n"
    "  flow 1 pri 0 vlan 100\n"
    "!\n"
)


class _Db:
    def __init__(self, vendor="zte"):
        self.vendor = vendor
        self.committed = False

    async def get(self, model, key):
        return SimpleNamespace(vendor=self.vendor)

    async def execute(self, stmt):
        vlans = [SimpleNamespace(vlan_id=100, olt_id=None,
                                 type="management")]

        class _R:
            def __iter__(self_inner):
                return iter(vlans)

            def scalars(self_inner):
                return iter(vlans)
        return _R()

    _onu_ref = None

    async def scalar(self, stmt):
        # Baca ulang identitas posisi sesudah CLI (putaran 26).
        return self._onu_ref

    def add(self, obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def refresh(self, obj):
        pass


def _stub(monkeypatch, onu, driver):
    async def _fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(slot=6, port=1)

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu_and_pon)
    monkeypatch.setattr("app.drivers.factory.build_driver", lambda olt: driver)
    _Db._onu_ref = onu
    onu_action_service._refresh_ip_state.clear()
    onu_action_service._refresh_ip_locks.clear()


def _onu():
    return SimpleNamespace(id=5, olt_id=31, onu_index=7, ip_address=None,
                           wan_ip_address=None)


class _OkDriver:
    def __init__(self):
        self.calls = 0

    async def fetch_onu_ip_host(self, slot, port, onu_id):
        self.calls += 1
        return IP_HOST, RUNNING


async def test_second_call_within_cooldown_skips_cli(monkeypatch):
    onu, driver = _onu(), _OkDriver()
    _stub(monkeypatch, onu, driver)
    first = await onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1))
    second = await onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1))
    assert first == {"ip_address": "10.31.0.9", "wan_ip_address": None}
    assert second == first  # dari DB, bukan sesi CLI kedua
    assert driver.calls == 1


async def test_cooldown_returns_inet_column_as_text(monkeypatch):
    # Item 7 antrean test ONU: kolom ip_address INET kembali dari
    # DB sebagai IPv4Address sesudah refresh; respons harus teks,
    # bukan galat validasi "ip_address: must be text".
    import time
    from ipaddress import IPv4Address

    onu, driver = _onu(), _OkDriver()
    onu.ip_address = IPv4Address("10.31.0.9")
    _stub(monkeypatch, onu, driver)
    onu_action_service._refresh_ip_state[5] = {
        "success_at": time.monotonic()}
    out = await onu_action_service.refresh_ip(
        _Db(), 5, SimpleNamespace(id=1))
    assert out == {"ip_address": "10.31.0.9", "wan_ip_address": None}
    assert driver.calls == 0


async def test_concurrent_calls_share_one_cli_session(monkeypatch):
    onu = _onu()

    class _SlowDriver:
        def __init__(self):
            self.calls = 0

        async def fetch_onu_ip_host(self, slot, port, onu_id):
            self.calls += 1
            await asyncio.sleep(0.05)
            return IP_HOST, RUNNING

    driver = _SlowDriver()
    _stub(monkeypatch, onu, driver)
    results = await asyncio.gather(
        onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1)),
        onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1)),
    )
    assert driver.calls == 1
    assert results[0] == results[1] == {"ip_address": "10.31.0.9",
                                         "wan_ip_address": None}


async def test_failure_cooldown_answers_429_with_retry_after(monkeypatch):
    onu = _onu()

    class _DownDriver:
        def __init__(self):
            self.calls = 0

        async def fetch_onu_ip_host(self, slot, port, onu_id):
            self.calls += 1
            raise SessionRefusedError("connection refused")

    driver = _DownDriver()
    _stub(monkeypatch, onu, driver)
    with pytest.raises(ConflictError):
        await onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1))
    with pytest.raises(TooManyRequestsError) as caught:
        await onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1))
    assert caught.value.status_code == 429
    assert int(caught.value.headers["Retry-After"]) >= 1
    assert driver.calls == 1  # OLT yang gagal tidak dihantam ulang


async def test_transport_timeout_is_502_not_500(monkeypatch):
    onu = _onu()

    class _HangDriver:
        async def fetch_onu_ip_host(self, slot, port, onu_id):
            raise TimeoutError("read timed out")

    _stub(monkeypatch, onu, _HangDriver())
    with pytest.raises(DriverError) as caught:
        await onu_action_service.refresh_ip(_Db(), 5, SimpleNamespace(id=1))
    assert caught.value.status_code == 502
    assert "did not respond" in caught.value.message


async def test_non_zte_vendor_is_501_domain_error(monkeypatch):
    onu = _onu()
    _stub(monkeypatch, onu, _OkDriver())
    with pytest.raises(NotSupportedError) as caught:
        await onu_action_service.refresh_ip(_Db(vendor="cdata"), 5,
                                            SimpleNamespace(id=1))
    assert caught.value.status_code == 501


async def test_unsupported_action_kind_is_501_domain_error(monkeypatch):
    """Kind tanpa sintaks terbukti: galat domain 501, bukan
    NotImplementedError bawaan yang juga bisa berarti bug. Cakupan
    dicek lebih dulu (R10-3), jadi stub ONU dalam cakupan."""
    async def _fake_onu_and_pon(db, onu_id, user):
        return (SimpleNamespace(id=5, olt_id=31, onu_index=7),
                SimpleNamespace(slot=6, port=1))

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", _fake_onu_and_pon)
    with pytest.raises(NotSupportedError) as caught:
        await onu_action_service.run_action(
            None, 5, "iptv", {}, SimpleNamespace(id=1, role="admin"))
    assert caught.value.status_code == 501
