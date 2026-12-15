"""Putaran 401 A/B: username tunnel VPN baris lama/manual divalidasi
ulang di titik pakai skrip MikroTik.

Pembuatan tunnel memvalidasi username (_USERNAME_RE), tetapi kolom
vpn_tunnels.username tidak punya check constraint bentuk, jadi baris
warisan/edit manual bisa memuat spasi, tanda kutip, garis miring,
atau newline. mikrotik_script sebelumnya memakai t.username mentah
di _ensure_cert (path sertifikat + argumen sudo), di semua baris .rsc
tanpa kutip (sisipan perintah MikroTik saat skrip diimpor), di URL
unduh sertifikat, dan di nama berkas Content-Disposition (sisipan
header). Pengaturan host/port sudah divalidasi ulang di titik pakai
yang sama (putaran 265); username belum.
"""

import base64
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.core.security import encrypt_secret
from app.models.setting import Setting
from app.services import vpn_service

_STORED = {
    "enabled": True,
    "server_host": "vpn.example.test",
    "port": 1194,
    "subnet": "10.8.0.0/24",
    "api_token_enc": base64.b64encode(
        encrypt_secret("token-induk-uji-401")).decode(),
}


class _Db:
    def __init__(self, username):
        self._username = username

    async def get(self, model, _pk):
        if model is Setting:
            return SimpleNamespace(value=dict(_STORED))
        return SimpleNamespace(
            id=7, username=self._username,
            password_enc=encrypt_secret("kata-sandi-uji-401"))


@pytest.mark.parametrize("username", [
    'jahat"; /system reboot; x="',
    "../ca",
    "ada spasi",
    "baris\nbaru",
    "nama\r\nX-Sisip: 1",
    " mikrotik-1 ",
    "titik.saja",
    "",
])
@pytest.mark.asyncio
async def test_username_korup_ditolak_sebelum_skrip_dan_sertifikat(
        username, monkeypatch):
    called = []

    async def _cert(name):
        called.append(name)
        return True

    monkeypatch.setattr(vpn_service, "_ensure_cert", _cert)
    with pytest.raises(ValidationAppError):
        await vpn_service.mikrotik_script(_Db(username), 7)
    assert called == []


@pytest.mark.asyncio
async def test_username_sah_skrip_tetap_dibuat(monkeypatch):
    called = []

    async def _cert(name):
        called.append(name)
        return True

    monkeypatch.setattr(vpn_service, "_ensure_cert", _cert)
    name, content = await vpn_service.mikrotik_script(_Db("mikrotik-1"), 7)
    assert called == ["mikrotik-1"]
    assert name == "setup-VPN-Nexfiber-mikrotik-1.rsc"
    assert "user=mikrotik-1" in content
