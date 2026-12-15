"""Putaran 429 A/B: ntp_servers warisan JSONB di _settings_out.

Jalur tulis (OltSettingsUpdate._ntp_servers, putaran 115/184)
menolak token bukan host/IP unicast sah, loopback, token
>255 karakter, dan daftar >8 item. Jalur baca _settings_out
sebelumnya hanya menyaring isinstance str, jadi baris warisan
atau suntingan manual tampil apa adanya sebagai server NTP:
999.999.999.999, a;b, 127.0.0.1, string raksasa, duplikat
ejaan, dan daftar melebihi plafon 8. Form Settings yang
memuat nilai itu lalu menyimpannya kembali menjawab 422
sehingga perubahan pengaturan lain ikut tertahan, dan
respons GET melanggar kontrak tulisnya sendiri.
"""

from types import SimpleNamespace

from app.schemas.olt_settings import OltSettingsUpdate
from app.services.olt_service import _settings_out


def _olt(settings):
    return SimpleNamespace(
        id=1, name="OLT", host="192.0.2.1", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="u",
        cli_password_enc="x", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc="x",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version=None, firmware_version=None,
        settings=settings)


def test_ntp_warisan_tidak_sah_dilewati_yang_sah_utuh():
    out = _settings_out(_olt({"ntp_servers": [
        "999.999.999.999", "a;b", "127.0.0.1", "", "  ",
        "x" * 300, 7, None, {"host": "pool.ntp.org"},
        " pool.ntp.org ", "10.0.0.1",
    ]}))
    assert out.ntp_servers == ["pool.ntp.org", "10.0.0.1"]


def test_ntp_duplikat_ejaan_runtuh_dan_plafon_delapan():
    servers = [" pool.ntp.org ", "pool.ntp.org"] + [
        f"10.0.0.{i}" for i in range(1, 12)]
    out = _settings_out(_olt({"ntp_servers": servers}))
    assert out.ntp_servers == ["pool.ntp.org"] + [
        f"10.0.0.{i}" for i in range(1, 8)]
    assert len(out.ntp_servers) == 8


def test_ntp_hasil_baca_selalu_lolos_validator_tulis():
    out = _settings_out(_olt({"ntp_servers": [
        "999.999.999.999", "pool.ntp.org", "pool.ntp.org",
        "10.0.0.1", "x" * 300]}))
    # Nilai yang ditampilkan form harus bisa disimpan kembali
    # apa adanya tanpa 422.
    assert OltSettingsUpdate(
        ntp_servers=out.ntp_servers).ntp_servers == out.ntp_servers


def test_ntp_bukan_list_dan_semua_korup_daftar_kosong_jujur():
    assert _settings_out(_olt({"ntp_servers": "10.0.0.1"})).ntp_servers == []
    assert _settings_out(_olt(
        {"ntp_servers": ["999.999.999.999", "a;b"]})).ntp_servers == []
    assert _settings_out(_olt({})).ntp_servers == []
