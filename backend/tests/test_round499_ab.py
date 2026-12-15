"""Putaran 499 (backend A/B): connection_note OLT wajib kanonis
seperti teks opsional lain (location OLT putaran 496, note master
clean_optional_text).

Jalur tulis OLT settings sebelumnya hanya menolak NUL dan panjang
>255: catatan ber-spasi tepi tersimpan apa adanya, spasi-saja
menjadi nilai ketiga yang tampil kosong tetapi non-null (dan
memicu log perubahan palsu), dan karakter kontrol lain (newline,
\\x01) tersimpan dari isian satu baris. Mengosongkan catatan lewat
"" juga menyimpan "" alih-alih None. Jalur baca _settings_out
menampilkan bentuk warisan itu apa adanya, jadi form yang
menyimpannya kembali tidak pernah mencapai bentuk kanonis.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import olt_service
from app.services.olt_service import _settings_out


def _olt(note):
    return SimpleNamespace(
        id=3, name="WNG", host="10.0.0.3", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password_enc=b"enc", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc=b"enc",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version=None, firmware_version=None,
        settings={"connection_note": note}, is_active=True)


class _Db:
    bind = None

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


def _setup(monkeypatch, note):
    olt = _olt(note)

    async def fake_get_olt(_db, _olt_id, _user):
        return olt

    async def fake_lock(_db, _olt_id):
        return olt

    async def noop_log(*_args, **_kwargs):
        pass

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    monkeypatch.setattr(olt_service, "log_activity", noop_log)
    return olt


async def _patch(monkeypatch, stored, sent):
    olt = _setup(monkeypatch, stored)
    body = OltSettingsUpdate.model_construct(
        _fields_set={"connection_note"}, connection_note=sent)
    user = SimpleNamespace(id=1, role="superadmin")
    out = await olt_service.update_olt_settings(_Db(), 3, body, user)
    return olt, out


async def test_connection_note_spasi_tepi_dibuang_saat_tulis(monkeypatch):
    olt, out = await _patch(monkeypatch, None, "  VPN tunnel lantai 2  ")
    assert out.connection_note == "VPN tunnel lantai 2"
    assert olt.settings["connection_note"] == "VPN tunnel lantai 2"


async def test_connection_note_spasi_saja_mengosongkan(monkeypatch):
    for sent in ("", "   "):
        olt, out = await _patch(monkeypatch, "catatan lama", sent)
        assert out.connection_note is None
        assert olt.settings["connection_note"] is None


async def test_connection_note_kontrol_ditolak_saat_tulis(monkeypatch):
    for sent in ("baris satu\nbaris dua", "catatan\x01rusak",
                 "catatan\x7frusak"):
        olt = _setup(monkeypatch, "catatan lama")
        body = OltSettingsUpdate.model_construct(
            _fields_set={"connection_note"}, connection_note=sent)
        user = SimpleNamespace(id=1, role="superadmin")
        with pytest.raises(ValidationAppError):
            await olt_service.update_olt_settings(_Db(), 3, body, user)
        assert olt.settings == {"connection_note": "catatan lama"}


def test_connection_note_warisan_dikanonisasi_saat_baca():
    assert _settings_out(_olt("  VPN tunnel  ")).connection_note == \
        "VPN tunnel"
    assert _settings_out(_olt("   ")).connection_note is None
    assert _settings_out(_olt("")).connection_note is None
    assert _settings_out(_olt("a\x01b")).connection_note is None
    assert _settings_out(_olt("Ruang server")).connection_note == \
        "Ruang server"


def test_skema_connection_note_kanonis():
    body = OltSettingsUpdate(connection_note="  VPN tunnel  ")
    assert body.connection_note == "VPN tunnel"
    assert OltSettingsUpdate(connection_note="   ").connection_note is None
    with pytest.raises(ValidationError):
        OltSettingsUpdate(connection_note="baris\nbaru")
