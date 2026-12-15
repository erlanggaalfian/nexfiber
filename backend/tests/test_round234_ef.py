"""Putaran 234 (rotasi E kinerja + F tes).

E234-1: cap terlihat VPN ditulis tiap siklus semenit walau
status/IP sama (produksi: 13.141 UPDATE for 2 baris tunnel).
E234-2: rekonsiliasi semenit menulis ulang CCD dan
chap-secrets yang isinya identik lewat sudo tiap siklus.
F234-2: state penulisan berkas helper VPN wajib ter-reset
antar-tes (pola F231-1).
"""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.services import vpn_service as vpn


class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels

    async def execute(self, stmt):
        tunnels = self.tunnels

        class _Scalars:
            def all(self_inner):
                return list(tunnels)

            def __iter__(self_inner):
                return iter(tunnels)

        class _R:
            def scalars(self_inner):
                return _Scalars()
        return _R()

    async def commit(self):
        pass


def _tunnel(**over):
    from app.core.security import encrypt_secret

    base = dict(username="mikrotik-1", status="connected",
                client_ip="203.0.113.9", tunnel_ip="10.198.198.2",
                last_seen_at=None, routes=["10.9.0.0/24"],
                password_enc=encrypt_secret("rahasia-kuat-123"))
    base.update(over)
    return SimpleNamespace(**base)


def _live(monkeypatch, info=None):
    async def fake_read():
        return {"mikrotik-1": info or {"client_ip": "203.0.113.9",
                                       "tunnel_ip": "10.198.198.2"}}
    monkeypatch.setattr(vpn, "_read_live_status", fake_read)


def _recording_run(monkeypatch, fail_first_ccd=False):
    calls = []
    state = {"ccd_failed": False}

    async def fake_run(args, *, stdin=None):
        calls.append((list(args), stdin))
        if fail_first_ccd and "ccd-write" in args \
                and not state["ccd_failed"]:
            state["ccd_failed"] = True
            raise DriverError("helper gagal (tes)")

    monkeypatch.setattr(vpn, "_run", fake_run)
    return calls


def _count(calls, verb):
    return sum(1 for args, _ in calls if verb in args)


@pytest.mark.asyncio
async def test_cap_terlihat_tidak_ditulis_bila_keadaan_sama(monkeypatch):
    cap_lama = datetime.now(UTC) - timedelta(seconds=60)
    tunnel = _tunnel(last_seen_at=cap_lama)
    _live(monkeypatch)
    _recording_run(monkeypatch)
    out = await vpn.sync_status(_VpnDb([tunnel]))
    assert out["connected"] == 1
    # Keadaan sama persis dan cap masih segar: baris tidak
    # boleh ter-UPDATE hanya untuk menggeser cap semenit.
    assert tunnel.last_seen_at == cap_lama


@pytest.mark.asyncio
async def test_cap_terlihat_ditulis_saat_ip_berubah(monkeypatch):
    cap_lama = datetime.now(UTC) - timedelta(seconds=60)
    tunnel = _tunnel(last_seen_at=cap_lama)
    _live(monkeypatch, {"client_ip": "198.51.100.7",
                        "tunnel_ip": "10.198.198.2"})
    _recording_run(monkeypatch)
    await vpn.sync_status(_VpnDb([tunnel]))
    assert tunnel.client_ip == "198.51.100.7"
    assert tunnel.last_seen_at > cap_lama


@pytest.mark.asyncio
async def test_cap_terlihat_ditulis_saat_cap_menua(monkeypatch):
    cap_lama = datetime.now(UTC) - timedelta(seconds=400)
    tunnel = _tunnel(last_seen_at=cap_lama)
    _live(monkeypatch)
    _recording_run(monkeypatch)
    await vpn.sync_status(_VpnDb([tunnel]))
    assert tunnel.last_seen_at > cap_lama


@pytest.mark.asyncio
async def test_rekonsiliasi_berkas_identik_dilewati(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    db = _VpnDb([tunnel])
    await vpn.sync_status(db)
    await vpn.sync_status(db)
    # Berkas CCD dan chap-secrets identik: ditulis sekali,
    # siklus kedua melewatinya. Route kernel tetap
    # direkonsiliasi tiap siklus (keadaan kernel bisa hilang
    # tanpa jejak, route replace murah dan idempoten).
    assert _count(calls, "ccd-write") == 1
    assert _count(calls, "chap-sync") == 1
    assert _count(calls, "route") == 2


@pytest.mark.asyncio
async def test_kegagalan_helper_tidak_mencatat_state(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch, fail_first_ccd=True)
    db = _VpnDb([tunnel])
    out1 = await vpn.sync_status(db)
    assert out1["route_failures"] == ["mikrotik-1"]
    out2 = await vpn.sync_status(db)
    # Penulisan gagal tidak boleh diingat sebagai sukses:
    # siklus berikutnya tetap menulis CCD-nya.
    assert _count(calls, "ccd-write") == 2
    assert out2["route_failures"] == []


@pytest.mark.asyncio
async def test_berkas_ditulis_ulang_sesudah_jendela_rekonsiliasi(monkeypatch):
    tunnel = _tunnel(last_seen_at=datetime.now(UTC))
    _live(monkeypatch)
    calls = _recording_run(monkeypatch)
    digest = hashlib.sha256(
        vpn._ccd_content(tunnel.routes).encode()).hexdigest()
    vpn._file_write_state["ccd:mikrotik-1"] = (
        digest, time.monotonic() - vpn._FILE_RECONCILE_WINDOW_S - 1)
    await vpn.sync_status(_VpnDb([tunnel]))
    # Jendela lewat: berkas ditulis ulang supaya divergensi
    # berkas (diubah tangan/terhapus) tetap sembuh sendiri.
    assert _count(calls, "ccd-write") == 1


def test_reset_module_caches_menolkan_state_penulisan_vpn():
    from conftest import reset_module_caches

    vpn._file_write_state["ccd:mikrotik-1"] = ("abc", 1.0)
    reset_module_caches()
    assert vpn._file_write_state == {}
