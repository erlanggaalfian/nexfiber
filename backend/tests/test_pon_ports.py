"""Unit test pengayaan port PON (prototipe 2026-12-02): pemetaan PonPortOut,
501 for field device yang belum terverifikasi, dan antre reboot massal."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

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
    # _pon_ports menerima kapasitas bawaan OLT langsung sejak
    # putaran 537 (statement gabungan tidak memuat entitas OLT).
    out = svc._pon_ports(128, [(_pon(), 61, 56, -28.73, 61)])
    assert out[0].description == "OTB-A.3"
    assert out[0].online_count == 56
    assert out[0].avg_rx_dbm == -28.73
    assert out[0].tx_power_dbm == 6.39
    assert out[0].capacity == 128  # belum ada max_onus per port


def test_pon_ports_capacity_prefers_port_max_onus():
    out = svc._pon_ports(128, [(_pon(max_onus=64), 10, 9, None, 10)])
    assert out[0].capacity == 64
    assert out[0].avg_rx_dbm is None


async def test_update_pon_port_device_fields_are_501(monkeypatch):
    # Cek cakupan berjalan sebelum 501 sejak putaran 5 paket API:
    # PON di luar scope/tidak ada menjawab 404, jadi tes ini
    # memalsukan OLT ter-scope dan PON yang ditemukan lalu menuntut
    # 501 untuk field device-nya. Putaran 72: update_pon_port
    # mengambil OLT sekali (get_olt) lalu PON lewat
    # olt_repo.get_pon_port, bukan _get_pon.
    async def found_olt(db, olt_id, user):
        return SimpleNamespace(id=olt_id)

    async def found_pon(db, olt_id, slot, port):
        return _pon()

    monkeypatch.setattr(svc, "get_olt_gate", found_olt)
    monkeypatch.setattr(svc.olt_repo, "get_pon_port", found_pon)
    manager = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(NotSupportedError):
        await svc.update_pon_port(None, 1, 2, 3, PonPortUpdate(admin_state="disabled"), manager)
    with pytest.raises(NotSupportedError):
        await svc.update_pon_port(None, 1, 2, 3, PonPortUpdate(rogue_detect=True), manager)


async def test_card_reboot_and_lag_are_501(monkeypatch):
    async def fake_get_olt(_db, _id, _user):
        # Slot 2 ada di daftar kartu: 501 untuk sintaksnya,
        # bukan 404 slot (putaran 211).
        return SimpleNamespace(id=1, cards=[{"slot": 2, "status": "normal"}])

    monkeypatch.setattr(svc, "get_olt_cards", fake_get_olt)
    monkeypatch.setattr(svc, "get_olt_gate", fake_get_olt)
    db = SimpleNamespace(scalar=AsyncMock(return_value=0))
    with pytest.raises(NotSupportedError):
        await svc.card_reboot(db, 1, 2, None)
    with pytest.raises(NotSupportedError):
        await svc.create_lag(None, 1, None)
