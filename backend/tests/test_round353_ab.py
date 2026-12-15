"""Putaran 353 backend A/B: newline penutup menembus regex validasi `$`.

Regex Python `$` cocok juga sebelum newline penutup, jadi pola
`^...$` yang dinilai dengan `.match()` menerima nilai sah + "\\n"
sebagai nilai sah: token tipe ONU, kredensial PPPoE, username VPN
di baris chap-secrets, segmen/base path TR-069, dan xsd:dateTime
semuanya lolos gerbang service/worker lalu nilai mentah ber-newline
itu yang disimpan/dikirim (ACS, chap-secrets, payload job), bukan
bentuk yang divalidasi. Skema router Pydantic menolaknya, tetapi
gerbang service adalah pertahanan terakhir jalur non-router,
fields bebas TR-069, dan payload job lama. Perbaikan: semua
validator bentuk utuh memakai `fullmatch` (kelas yang sama dengan
jangkar \\A..\\Z core.signal putaran 262).
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.core.pppoe import (
    validate_pppoe_password,
    validate_pppoe_username,
)
from app.core.serial import is_valid_cli_token
from app.services import genieacs_service as acs
from app.services import tr069_service
from app.services.vpn_service import _chap_line

WAN_PPP = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
           ".WANPPPConnection.1")
VOICE = ("InternetGatewayDevice.Services.VoiceService.1"
         ".VoiceProfile.1.Line.1")
PORT_MAPPING = WAN_PPP + ".PortMapping.1"


def test_cli_token_newline_penutup_ditolak():
    assert is_valid_cli_token("FIBERHOME-1") is True
    assert is_valid_cli_token("FIBERHOME-1\n") is False


def test_pppoe_username_newline_penutup_ditolak():
    validate_pppoe_username("pelanggan@isp")
    with pytest.raises(ValueError):
        validate_pppoe_username("pelanggan@isp\n")


def test_pppoe_password_newline_penutup_ditolak():
    validate_pppoe_password("rahasia-1")
    with pytest.raises(ValueError):
        validate_pppoe_password("rahasia-1\n")


def test_chap_line_username_newline_penutup_ditolak():
    assert _chap_line("tunnel-1", "rahasia") is not None
    assert _chap_line("tunnel-1\n", "rahasia") is None


def test_xsd_datetime_newline_penutup_ditolak():
    assert acs.valid_xsd_datetime("2026-12-12T10:00:00Z") is True
    assert acs.valid_xsd_datetime("2026-12-12T10:00:00Z\n") is False


def test_igd_path_segmen_newline_penutup_ditolak():
    acs._require_igd_path("InternetGatewayDevice.DeviceInfo.ModelName")
    with pytest.raises(acs.AcsError):
        acs._require_igd_path(
            "InternetGatewayDevice.DeviceInfo.ModelName\n")


def test_base_path_wan_newline_penutup_ditolak_enqueue():
    payload = {"section": "ppp", "base_path": WAN_PPP + "\n",
               "fields": {"enable": True}}
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(payload)


def test_base_path_voice_newline_penutup_ditolak_enqueue():
    payload = {"section": "voice", "base_path": VOICE + "\n",
               "fields": {"enable": True}}
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(payload)


def test_port_mapping_path_newline_penutup_ditolak_enqueue():
    payload = {"section": "port_forward",
               "fields": {"action": "delete",
                          "path": PORT_MAPPING + "\n"}}
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(payload)


def test_port_mapping_path_newline_penutup_ditolak_worker():
    # Pertahanan worker delete_port_mapping: path ber-newline
    # tidak boleh mencapai deleteObject ACS.
    import asyncio

    class _Client:
        async def delete_object(self, device_id, path):
            raise AssertionError("deleteObject tidak boleh terpanggil")

    with pytest.raises(acs.AcsError):
        asyncio.run(acs.delete_port_mapping(
            _Client(), "dev-1", PORT_MAPPING + "\n"))


# --- B353-1: status asing Detail OLT/filter dikanonisasi unknown ---

def test_fold_pon_status_asing_menjadi_unknown():
    from types import SimpleNamespace

    from app.repositories.olt_repo import _fold_pon_status_rows

    pon = SimpleNamespace(id=1)
    rows = [(pon, "status_baru", 2, None, 0, 2),
            (pon, "online", 3, None, 0, 3),
            (pon, "unknown", 1, None, 0, 1)]
    _pon_rows, by_status = _fold_pon_status_rows(rows)
    assert by_status == {"unknown": 3, "online": 3}


def test_filter_status_unknown_mencakup_status_asing():
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from app.models.onu import Onu
    from app.repositories.onu_repo import _apply_filters

    stmt = _apply_filters(
        select(Onu.id), q=None, olt_id=None, pon_port_id=None,
        state=None, download_speed_profile_id=None,
        upload_speed_profile_id=None, status=["unknown"])
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    # unknown terpilih wajib ikut menangkap status di luar enum
    # kode ini (yang di dashboard/Detail OLT tampil unknown),
    # bukan hanya baris berstatus persis "unknown".
    assert "NOT IN" in sql


def test_hitungan_status_legacy_asing_menjadi_unknown():
    import asyncio

    from app.repositories import olt_repo

    class _Db:
        def __init__(self, rows):
            self.rows = rows

        async def execute(self, stmt):
            return self.rows

    by_onu = asyncio.run(olt_repo.onu_count_by_status(
        _Db([("status_baru", 2), ("online", 3)]), 1))
    assert by_onu == {"unknown": 2, "online": 3}
    by_olt = asyncio.run(olt_repo.count_by_status(
        _Db([("status_baru", 2), ("online", 3)]), None))
    assert by_olt == {"unknown": 2, "online": 3}
    counts, _last = asyncio.run(olt_repo.status_counts_and_last_sync(
        _Db([("status_baru", 2, None), ("online", 3, None)]), None))
    assert counts == {"unknown": 2, "online": 3}
