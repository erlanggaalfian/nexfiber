"""Putaran 97 (A API + B lapisan data).

A1 Unduhan sertifikat VPN: berkas CA hilang menjawab 404 (bukan
   500 dari FileResponse), dan nama berkas crt/key dibangun dari
   username kanonis DB (token is not peka huruf, filesystem peka).
A2 Sesi opsional download skrip VPN menegakkan must_change_password:
   skrip contains password tunnel, sesi berpassword sementara jatuh
   ke jalur token download.
A3 URL layanan TR-069 dan URL ACS profil: host kosong, port di
   luar rentang, kredensial tertanam, spasi/karakter kontrol, dan
   query/fragment is rejected 422 saat simpan.
A4 Retention grafik: bool/float menyamar (False -> 0, 30.0 -> 30)
   is rejected di skema dan lapisan service.
A5 Path TR-069 diValue per segmen (validator yang sama di enqueue
   dan worker): segmen kosong, spasi, characters kontrol, dan segmen
   ManagementServer on jalur tulis generik ditolak.
B1 Label bucket pertama histori per-ONU (traffic dan signal)
   dijepit ke awal rentang, sama seperti seri agregat Graph Data.
B2 Netralisasi formula CSV melewati newline/VT/FF di awal sel.
B3 Peringkat status signal satu definisi di core.signal.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.core import deps
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.signal import (
    SIGNAL_RANK_STATUS, SIGNAL_STATUS_RANK, signal_status_rank_case)
from app.models.onu import OnuSignalHistory
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.graph_data import GraphRetention
from app.services import genieacs_service as acs
from app.services import graph_data_service, onu_service, tr069_service
from app.services import onu_traffic_history_service as traffic_history
from app.services import vpn_service as vpn


# --- A1: sertifikat VPN -------------------------------------------------------

class _CertDb:
    def __init__(self, username):
        self._username = username

    async def scalar(self, stmt):
        return self._username


async def test_cert_path_ca_hilang_404(tmp_path, monkeypatch):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    with pytest.raises(NotFoundError):
        await vpn.cert_path(_CertDb(None), vpn.CA_FILE)
    (tmp_path / vpn.CA_FILE).write_text("ca")
    assert await vpn.cert_path(_CertDb(None), vpn.CA_FILE) == (
        tmp_path / vpn.CA_FILE)


async def test_cert_path_username_kanonis_db(tmp_path, monkeypatch):
    monkeypatch.setattr(vpn, "CERT_DIR", tmp_path)
    (tmp_path / "Mikrotik1.crt").write_text("crt")
    # Permintaan huruf kecil untuk tunnel berusername huruf campuran:
    # token dan cek hidup tidak peka huruf, path harus kanonis.
    assert await vpn.cert_path(_CertDb("Mikrotik1"), "mikrotik1.crt") == (
        tmp_path / "Mikrotik1.crt")
    with pytest.raises(NotFoundError):
        await vpn.cert_path(_CertDb(None), "mikrotik1.crt")


# --- A2: sesi opsional menegakkan must_change_password ------------------------

async def test_optional_user_menegakkan_must_change(monkeypatch):
    seen = {}

    async def fake_user_from_token(db, token, enforce_must_change=False):
        seen["enforce"] = enforce_must_change
        if enforce_must_change:
            raise HTTPException(403, "Password must be diganti dulu")
        return SimpleNamespace(id=1)

    monkeypatch.setattr(deps, "_user_from_token", fake_user_from_token)
    # Sesi must_change tidak menjadi user sesi: jalur token download
    # yang menentukan, bukan sesi berpassword sementara.
    assert await deps.get_optional_user("token", db=None) is None
    assert seen["enforce"] is True


async def test_optional_user_sesi_sah_dan_tanpa_token(monkeypatch):
    user = SimpleNamespace(id=7)

    async def fake_user_from_token(db, token, enforce_must_change=False):
        return user

    monkeypatch.setattr(deps, "_user_from_token", fake_user_from_token)
    assert await deps.get_optional_user("token", db=None) is user
    assert await deps.get_optional_user(None, db=None) is None


# --- A3: URL layanan TR-069 dan URL ACS profil --------------------------------

@pytest.mark.parametrize("url", [
    "http://:7547",
    "http://host:99999",
    "http://host:0",
    "http://user:pass@host:7547",
    "http://ho st:7547",
    "http://host:7547\x7f",
    "http://host:7547?x=1",
    "http://host:7547#frag",
    "ftp://host:7547",
    "",
])
def test_service_url_rusak_ditolak(url):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_service_url(url, "ACS")


@pytest.mark.parametrize("url", [
    "http://10.198.198.1:7547",
    "http://127.0.0.1:7559",
    "https://acs.example:7547/cwmp",
    "http://acs",
])
def test_service_url_sah_diterima(url):
    tr069_service._validate_service_url(url, "ACS")


def test_profile_acs_url_host_kosong_ditolak():
    p = Tr069Profile()
    with pytest.raises(ValidationAppError):
        tr069_service._apply_profile_fields(
            p, {"name": "P", "acs_url": "http://:99999"}, partial=False)


def test_profile_acs_url_kredensial_tertanam_ditolak():
    p = Tr069Profile()
    with pytest.raises(ValidationAppError):
        tr069_service._apply_profile_fields(
            p, {"name": "P", "acs_url": "http://u:p@10.198.198.1:7547"},
            partial=False)


def test_profile_acs_url_sah_diterima():
    p = Tr069Profile()
    tr069_service._apply_profile_fields(
        p, {"name": "P", "acs_url": "http://10.198.198.1:7547"},
        partial=False)
    assert p.acs_url == "http://10.198.198.1:7547"


# --- A4: retensi grafik bool/float menyamar -----------------------------------

@pytest.mark.parametrize("bad", [False, True, 30.0, 0.0, "30"])
def test_graph_retention_bool_float_ditolak(bad):
    with pytest.raises(ValidationError):
        GraphRetention(traffic=bad, signal=30)


def test_graph_retention_int_sah():
    assert GraphRetention(traffic=0, signal=180).traffic == 0


def test_valid_days_bool_jatuh_ke_default():
    assert graph_data_service._valid_days(False, "traffic") == \
        graph_data_service.DEFAULT_RETENTION["traffic"]
    assert graph_data_service._valid_days(0, "traffic") == 0


async def test_set_retention_bool_ditolak_service():
    body = SimpleNamespace(traffic=False, signal=30)
    with pytest.raises(ValidationAppError):
        await graph_data_service.set_retention(None, body, None)


# --- A5: path TR-069 per segmen ------------------------------------------------

@pytest.mark.parametrize("path", [
    "InternetGatewayDevice.",
    "InternetGatewayDevice..WANDevice.1.X",
    "InternetGatewayDevice.WAN Device.1.X",
    "InternetGatewayDevice.DeviceInfo.SoftwareVersion\r",
    "InternetGatewayDevice.ManagementServer.URL",
    "InternetGatewayDevice.WANDevice.1",
    "Device.WiFi.SSID",
    "InternetGatewayDeviceX.Evil",
    "",
])
def test_require_igd_path_rusak_ditolak(path):
    with pytest.raises(acs.AcsError):
        acs._require_igd_path(path)


def test_require_igd_path_sah():
    acs._require_igd_path("InternetGatewayDevice.DeviceInfo.SoftwareVersion")
    acs._require_igd_path(
        "InternetGatewayDevice.X_FH_ACL.Rule.2", allow_instance=True)
    acs._require_igd_path(
        "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1."
        "WANPPPConnection.", allow_object=True)
    # Refresh baca-saja boleh memuat ManagementServer.
    acs._require_igd_path(
        "InternetGatewayDevice.ManagementServer",
        allow_instance=True, allow_object=True, block_management=False)


def _generic_payload(path):
    return {"section": "generic",
            "items": [{"path": path, "value": "x", "type": "xsd:string"}]}


@pytest.mark.parametrize("path", [
    "InternetGatewayDevice.",
    "InternetGatewayDevice..DeviceInfo.X",
    "InternetGatewayDevice.ManagementServer.URL",
    "InternetGatewayDevice.DeviceInfo.X Y",
])
def test_generic_path_rusak_ditolak_enqueue(path):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(_generic_payload(path))


def test_generic_path_sah_enqueue():
    tr069_service._validate_set_params(
        _generic_payload("InternetGatewayDevice.DeviceInfo.Description"))


def test_refresh_paths_kontrol_ditolak_dan_sah_diterima():
    with pytest.raises(ValidationAppError):
        tr069_service._refresh_paths(
            {"paths": ["InternetGatewayDevice.DeviceInfo\rX"]})
    with pytest.raises(ValidationAppError):
        tr069_service._refresh_paths(
            {"paths": ["InternetGatewayDevice..DeviceInfo"]})
    assert tr069_service._refresh_paths({"paths": [
        "InternetGatewayDevice",
        "InternetGatewayDevice.LANDevice.1",
        "InternetGatewayDevice.ManagementServer",
    ]}) == [
        "InternetGatewayDevice",
        "InternetGatewayDevice.LANDevice.1",
        "InternetGatewayDevice.ManagementServer",
    ]


# --- B1: label bucket pertama dijepit ------------------------------------------

class _TrafficDb:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, stmt):
        return list(self._rows)


async def test_traffic_bucket_pertama_dijepit_ke_since():
    now = datetime.now(UTC)
    first_bucket = now - timedelta(hours=48, minutes=10)
    second_bucket = now - timedelta(hours=48) + timedelta(minutes=5)
    db = _TrafficDb([
        (7, first_bucket, Decimal("100"), Decimal("50")),
        (7, second_bucket, Decimal("200"), Decimal("60")),
    ])
    points = await traffic_history._points_by_onu(db, [7], "48h")
    assert points[7][0].sampled_at > first_bucket
    assert points[7][0].sampled_at < second_bucket
    assert points[7][0].in_bps == 100
    assert points[7][0].out_bps == 50
    assert points[7][1].sampled_at == second_bucket


async def test_signal_bucket_pertama_dijepit_ke_since(monkeypatch):
    now = datetime.now(UTC)
    first_bucket = now - timedelta(days=7, hours=1)
    second_bucket = now - timedelta(days=7) + timedelta(hours=2)

    async def fake_id(db, serial, scope):
        return 7

    async def fake_bucketed(db, onu_id, since, bucket, until=None):
        return [
            (first_bucket, -20.0, 2.0, -21.0, "online", 3),
            (second_bucket, -22.0, 2.0, -23.0, "online", 2),
        ]

    monkeypatch.setattr(onu_repo, "get_onu_id_by_serial", fake_id)
    monkeypatch.setattr(onu_repo, "signal_history_bucketed", fake_bucketed)
    user = User(id=1, username="r97", full_name="R97",
                password_hash="x", role="superadmin")
    points = await onu_service.signal_history(None, "SER97", "7d", user)
    assert points[0].sampled_at > first_bucket
    assert points[0].sampled_at < second_bucket
    assert points[0].rx_power_dbm == -20.0
    assert points[0].sample_count == 3
    assert points[1].sampled_at == second_bucket


# --- B2: CSV formula berawalan newline ------------------------------------------

@pytest.mark.parametrize("cell", [
    "\n=2+2", "\r\n@SUM(A1:A9)", "\x0b=cmd", "\x0c+2+2", "\n -2+2",
])
def test_csv_safe_newline_formula_dinetralkan(cell):
    assert onu_service._csv_safe(cell) == "'" + cell


@pytest.mark.parametrize("cell", ["\n-22.8", "\nPelanggan A", "\n"])
def test_csv_safe_newline_bukan_formula_utuh(cell):
    assert onu_service._csv_safe(cell) == cell


# --- B3: satu definisi peringkat status signal ----------------------------------

def test_signal_status_rank_satu_definisi():
    assert onu_service._SIGNAL_STATUS_RANK is SIGNAL_STATUS_RANK
    assert onu_repo._SIGNAL_RANK_STATUS == SIGNAL_RANK_STATUS
    assert SIGNAL_RANK_STATUS == {
        rank: status for status, rank in SIGNAL_STATUS_RANK.items()}
    sql = str(signal_status_rank_case(OnuSignalHistory.status).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    for status, rank in SIGNAL_STATUS_RANK.items():
        if status != "unknown":
            assert f"'{status}'" in sql
            assert str(rank) in sql
    assert onu_service._worst_signal_status(["online", "los"]) == "los"
    # Putaran 175: status tak terpetakan dikanonisasi "unknown"
    # persis jalur SQL (max peringkat -> SIGNAL_RANK_STATUS);
    # asersi lama mengembalikan teks mentah "aneh" dan menyimpang
    # dari paritas satu definisi yang dijaga tes ini.
    assert onu_service._worst_signal_status(["online", "aneh"]) == "unknown"
