"""Unit test pengayaan port PON (prototipe 2026-12-02): pemetaan PonPortOut,
501 untuk field perangkat yang belum terverifikasi, dan antre reboot massal."""

from types import SimpleNamespace

import pytest

from app.core.exceptions import NotSupportedError
from app.schemas.olt import PonPortUpdate
from app.services import olt_service as svc


def _pon(**kw):
    base = dict(id=5, slot=2, port=3, ifindex=123, oper_state="up", description="OTB-A.3",
                admin_state="enable", tx_power_dbm=6.39, temperature_c=41.5,
                max_onus=None, last_sync_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_pon_ports_mapping_includes_enrichment():
    olt = SimpleNamespace(max_onu_per_port=128)
    out = svc._pon_ports(olt, [(_pon(), 61, 56, -28.73)])
    assert out[0].description == "OTB-A.3"
    assert out[0].online_count == 56
    assert out[0].avg_rx_dbm == -28.73
    assert out[0].tx_power_dbm == 6.39
    assert out[0].capacity == 128  # belum ada max_onus per port


def test_pon_ports_capacity_prefers_port_max_onus():
    olt = SimpleNamespace(max_onu_per_port=128)
    out = svc._pon_ports(olt, [(_pon(max_onus=64), 10, 9, None)])
    assert out[0].capacity == 64
    assert out[0].avg_rx_dbm is None


async def test_update_pon_port_device_fields_are_501(monkeypatch):
    # Cek cakupan berjalan sebelum 501 sejak putaran 5 paket API:
    # PON di luar scope/tidak ada menjawab 404, jadi tes ini
    # memalsukan OLT ter-scope dan PON yang ditemukan lalu menuntut
    # 501 untuk field perangkatnya. Putaran 72: update_pon_port
    # mengambil OLT sekali (get_olt) lalu PON lewat
    # olt_repo.get_pon_port, bukan _get_pon.
    async def found_olt(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    async def found_pon(db, olt_id, slot, port):
        return _pon()

    monkeypatch.setattr(svc, "get_olt", found_olt)
    monkeypatch.setattr(svc.olt_repo, "get_pon_port", found_pon)
    with pytest.raises(NotSupportedError):
        await svc.update_pon_port(None, 1, 2, 3, PonPortUpdate(admin_state="disabled"), None)
    with pytest.raises(NotSupportedError):
        await svc.update_pon_port(None, 1, 2, 3, PonPortUpdate(rogue_detect=True), None)


async def test_card_reboot_and_lag_are_501(monkeypatch):
    async def fake_get_olt(_db, _id, _user):
        return SimpleNamespace(id=1)

    monkeypatch.setattr(svc, "get_olt", fake_get_olt)
    with pytest.raises(NotSupportedError):
        await svc.card_reboot(None, 1, 2, None)
    with pytest.raises(NotSupportedError):
        await svc.create_lag(None, 1, None)
