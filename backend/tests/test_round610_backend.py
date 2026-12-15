"""Putaran 610: token unduh VPN non-ASCII dijawab False, bukan 500.

Token sah adalah hexdigest ASCII 48 karakter, tetapi token yang
dikirim klien datang dari URL dan boleh memuat karakter non-ASCII
(mis. %C3%A9). hmac.compare_digest atas dua str menolak string
non-ASCII dengan TypeError, jadi predikat otorisasi token_ok_*
meledak 500 alih-alih menjawab tidak cocok (403 di router).
Ketiga situs perbandingan (tunnel, CA, cert tunnel) kelas yang sama.
"""

from types import SimpleNamespace

import pytest

from app.services import vpn_service

_NON_ASCII = "tökén-üñïçødé"


class _Db:
    bind = None

    async def get(self, _model, _pk):
        return SimpleNamespace(username="mikrotik-1")

    async def scalar(self, _stmt):
        return SimpleNamespace(username="mikrotik-1")


@pytest.fixture
def _tokens(monkeypatch):
    async def fake_tunnel_token(db, tunnel, cfg=None):
        return "a" * 48

    async def fake_ca_token(db, cfg=None):
        return "b" * 48

    monkeypatch.setattr(vpn_service, "tunnel_token", fake_tunnel_token)
    monkeypatch.setattr(vpn_service, "ca_token", fake_ca_token)


async def test_token_ok_tunnel_non_ascii_false_bukan_500(_tokens):
    assert await vpn_service.token_ok_tunnel(_Db(), 1, _NON_ASCII) is False
    assert await vpn_service.token_ok_tunnel(_Db(), 1, "\ud800x") is False
    assert await vpn_service.token_ok_tunnel(_Db(), 1, "a" * 48) is True


async def test_token_ok_cert_ca_non_ascii_false_bukan_500(_tokens):
    assert await vpn_service.token_ok_cert(
        _Db(), vpn_service.CA_FILE, _NON_ASCII) is False
    assert await vpn_service.token_ok_cert(
        _Db(), vpn_service.CA_FILE, "b" * 48) is True


async def test_token_ok_cert_tunnel_non_ascii_false_bukan_500(_tokens):
    assert await vpn_service.token_ok_cert(
        _Db(), "mikrotik-1.key", _NON_ASCII) is False
    assert await vpn_service.token_ok_cert(
        _Db(), "mikrotik-1.key", "a" * 48) is True
