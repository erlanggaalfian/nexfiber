"""Putaran 628 backend: plafon daftar NTP dan codec VoIP di gerbang service.

Skema router membatasi ntp_servers maks 8 item dan codecs maks 3
item (max_length Field), tetapi gerbang service yang mencerminkan
skema untuk pemanggil non-router tidak menegakkan plafon itu:
_ntp_servers menerima daftar sepanjang apa pun (docstring-nya
sendiri menyebut maks 8) sehingga update_olt_settings non-router
menyimpan JSONB tak terbatas yang tampilannya dipotong diam-diam
ke 8 oleh _ntp_servers_out, dan _validate_voip_values menerima
codecs sepanjang apa pun lalu mendedupnya diam-diam. Daftar lain
(access_user_ids 200, routes 32, serial batch, paths/items
TR-069) sudah menegakkan plafon skemanya di service.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.schemas.olt_settings import OltSettingsUpdate, _ntp_servers
from app.services import olt_service
from app.services.network_master_service import _codecs_out, _validate_voip_values

_NINE_NTP = [f"ntp{i}.example.com" for i in range(9)]


def test_ntp_servers_melebihi_delapan_ditolak():
    with pytest.raises(ValueError):
        _ntp_servers(_NINE_NTP)
    # Plafon menilai daftar mentah seperti max_length skema:
    # sembilan salinan token yang sama juga ditolak, bukan
    # didedup diam-diam menjadi satu.
    with pytest.raises(ValueError):
        _ntp_servers(["pool.ntp.org"] * 9)
    # Delapan item sah dan dedup di dalam plafon tetap jalan.
    assert _ntp_servers(_NINE_NTP[:8]) == _NINE_NTP[:8]
    assert _ntp_servers([" pool.ntp.org ", "pool.ntp.org"]) == ["pool.ntp.org"]
    assert _ntp_servers(None) is None


async def test_update_olt_settings_ntp_melebihi_delapan_422(monkeypatch):
    olt = SimpleNamespace(
        id=3, name="OLT", host="10.0.0.1", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password_enc="x", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc="x",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version=None, firmware_version=None, settings={},
        is_active=True, deleted_at=None)

    async def fake_get_olt(_db, _olt_id, _user):
        return olt

    async def fake_lock(_db, _olt_id):
        return olt

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    body = OltSettingsUpdate.model_construct(
        _fields_set={"ntp_servers"}, ntp_servers=_NINE_NTP)
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await olt_service.update_olt_settings(
            SimpleNamespace(), 3, body, user)
    assert olt.settings == {}


def test_codecs_melebihi_tiga_ditolak_service():
    with pytest.raises(ValidationAppError):
        _validate_voip_values(
            {"codecs": ["G.711", "G.729", "G.722", "G.711"]})
    # Tiga item sah dan dedup di dalam plafon tetap jalan.
    values = {"codecs": ["G.711", "G.711", "G.729"]}
    _validate_voip_values(values)
    assert values["codecs"] == ["G.711", "G.729"]


def test_codecs_out_warisan_duplikat_tetap_didedup():
    # Jalur baca baris warisan tidak ikut plafon tulis:
    # duplikat JSONB lama tetap runtuh ke codec unik.
    assert _codecs_out(["G.711"] * 20) == ["G.711"]
