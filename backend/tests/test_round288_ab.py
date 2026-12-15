"""Putaran 288 backend A/B.

A288-1: aksi attached-vlans tanpa field vlans melepas semua
VLAN layanan (body.get -> None -> wanted=[]). A288-2: aksi
eth-port/wifi-port tanpa enabled menyalakan port (bawaan
True). A288-3: aksi external-id tanpa field mengosongkan
external_id diam-diam. Ketiganya pola yang sama: field yang
absen pada body aksi bebas diperlakukan sebagai perintah
destruktif/penuh, bukan 422.

A288-4: teks ber-NUL/surogat tunggal pada body aksi langsung
lolos menjadi 500 (UnicodeEncodeError validator SSID/WPA,
galat transport generik), padahal jalur job sudah menolaknya
422 sejak putaran 287.

A288-5: kata sandi CLI OLT berkarakter kontrol (termasuk
newline) tersimpan tanpa penolakan, padahal community SNMP
di gerbang yang sama sudah menolaknya.

A288-6: body JSON kosong ber-spasi ("{ }") pada rute tanpa
body dijawab 422 oleh pencocokan byte persis.

B288-1: ekor bucket berjalan seri armada/PON dilayani rollup
parsial tanpa potong mentah ekor, selagi histori per ONU
sudah segar lewat ekor mentah _points_via_rollup.

B288-2: sanitasi plausibilitas laju traffic hanya sesudah
agregasi; campuran baris warisan raksasa dan sampel sah
menghasilkan rata-rata palsu yang lolos batas.

B288-3: pemilihan sampel sebelumnya traffic tanpa tiebreaker
id pada sampled_at yang sama.

B288-4: daftar tunnel VPN tanpa plafon pada jalur HTTP.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ValidationAppError
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import onu_repo
from app.services import graph_data_service as gd
from app.services import onu_action_service as oas
from app.services import onu_traffic_history_service as th
from app.services import vpn_service

_USER = SimpleNamespace(id=1, username="op288", role="superadmin",
                        admin_id=None)
_SURROGATE = "a\ud800b"
_NUL = "a\x00b"


def _onu_pon():
    onu = SimpleNamespace(
        id=7, olt_id=1, pon_port_id=3, onu_index=5,
        serial_number="ZTEG12345678", config_state="success",
        config_method="omci", external_id="EXT-1")
    pon = SimpleNamespace(id=3, slot=1, port=2)
    return onu, pon


def _patch_onu_pon(monkeypatch):
    onu, pon = _onu_pon()

    async def fake_scoped(db, onu_id, user):
        return onu, pon

    monkeypatch.setattr(oas, "_onu_and_pon", fake_scoped)
    return onu, pon


class _ActionDb:
    async def get(self, _model, _pk):
        return SimpleNamespace(id=1, deleted_at=None, is_active=True,
                               vendor="zte")

    async def commit(self):
        pass


# --- A288-1: attached-vlans wajib menyebut vlans ----------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"confirm": True},
    {"confirm": True, "vlans": None},
])
async def test_attached_vlans_tanpa_field_ditolak(monkeypatch, body):
    _patch_onu_pon(monkeypatch)
    with pytest.raises(ValidationAppError, match="vlans is required"):
        await oas.run_action(_ActionDb(), 7, "attached-vlans", body, _USER)


# --- A288-2: enabled port wajib eksplisit -----------------------------------

def test_eth_wifi_port_tanpa_enabled_ditolak():
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError, match="enabled is required"):
        oas._build_commands("eth-port", onu, pon,
                            {"port": 1, "mode": "access", "vlan_id": 100})
    with pytest.raises(ValidationAppError, match="enabled is required"):
        oas._build_commands("wifi-port", onu, pon,
                            {"port": 1, "mode": "access", "vlan_id": 100})


def test_eth_port_enabled_false_tetap_membangun():
    onu, pon = _onu_pon()
    commands = oas._build_commands(
        "eth-port", onu, pon,
        {"port": 1, "enabled": False, "mode": "access", "vlan_id": 100,
         "dhcp": "none"})
    assert commands
    assert any("lock" in c for c in commands)


# --- A288-3: external-id wajib menyebut field --------------------------------

@pytest.mark.asyncio
async def test_external_id_tanpa_field_ditolak(monkeypatch):
    _patch_onu_pon(monkeypatch)
    with pytest.raises(ValidationAppError, match="external_id is required"):
        await oas.run_action(_ActionDb(), 7, "external-id", {}, _USER)


@pytest.mark.asyncio
async def test_external_id_null_eksplisit_tetap_mengosongkan(monkeypatch):
    _patch_onu_pon(monkeypatch)
    seen = {}

    async def fake_update(db, onu_id, info, user):
        seen["external_id"] = info.external_id
        seen["fields_set"] = info.model_fields_set

    monkeypatch.setattr(oas.onu_service, "update_info_by_id", fake_update)
    out = await oas.run_action(_ActionDb(), 7, "external-id",
                               {"external_id": None}, _USER)
    assert out["ok"] is True
    assert seen["external_id"] is None
    assert "external_id" in seen["fields_set"]


# --- A288-4: teks tak aman pada body aksi langsung ---------------------------

def test_reject_unsafe_action_text():
    with pytest.raises(ValidationAppError):
        oas._reject_unsafe_action_text({"ssid": _SURROGATE})
    with pytest.raises(ValidationAppError):
        oas._reject_unsafe_action_text({"vlans": [100], "note": _NUL})
    oas._reject_unsafe_action_text({"ssid": "Rumah \U0001F600", "vlans": [100]})


@pytest.mark.asyncio
async def test_run_action_ssid_surogat_422_bukan_500(monkeypatch):
    _patch_onu_pon(monkeypatch)
    with pytest.raises(ValidationAppError):
        await oas.run_action(
            _ActionDb(), 7, "wifi-port",
            {"port": 1, "enabled": True, "mode": "access",
             "vlan_id": 100, "ssid": _SURROGATE, "confirm": True}, _USER)


def test_validator_ssid_wpa_cli_text_surogat():
    with pytest.raises(CommandValidationError):
        za.validate_ssid(_SURROGATE)
    with pytest.raises(CommandValidationError):
        za.validate_wpa_key("kunci\ud800123")
    with pytest.raises(CommandValidationError):
        za.validate_cli_text(_SURROGATE, "Name")
    assert za.validate_ssid("Rumah \U0001F600")


def test_tr069_wlan_surogat_422():
    from app.services import tr069_service

    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "wlan", "ssid": _SURROGATE})
    with pytest.raises(ValidationAppError):
        tr069_service._validate_set_params(
            {"section": "wlan", "password": "kunci\ud800123"})


# --- A288-5: kata sandi CLI berkarakter kontrol ------------------------------

def test_cli_password_kontrol_ditolak_skema():
    from pydantic import ValidationError as PydanticValidationError

    from app.schemas.olt import OltCreate, SnmpCommunityProbeRequest

    base = {"name": "OLT Uji", "host": "10.0.0.1",
            "cli_username": "admin", "snmp_community": "public"}
    with pytest.raises(PydanticValidationError):
        OltCreate(**base, cli_password="sandi\nperintah")
    with pytest.raises(PydanticValidationError):
        OltCreate(**base, cli_password="sandi", cli_enable_password="en\x00able")
    # Spasi tetap sah.
    ok = OltCreate(**base, cli_password="sandi ber spasi")
    assert ok.cli_password == "sandi ber spasi"
    with pytest.raises(PydanticValidationError):
        SnmpCommunityProbeRequest(
            host="10.0.0.1", cli_username="admin",
            cli_password="sandi\rperintah")


def test_cli_password_kontrol_ditolak_service():
    from app.services import olt_service

    with pytest.raises(ValidationAppError, match="control characters"):
        olt_service._validate_olt_conn_values(
            {"cli_password": "sandi\nperintah",
             "snmp_community": "public"}, create=True)
    with pytest.raises(ValidationAppError, match="control characters"):
        olt_service._validate_olt_conn_values(
            {"cli_enable_password": "en\x7fable"}, create=False)
    olt_service._validate_olt_conn_values(
        {"cli_password": "sandi ber spasi",
         "snmp_community": "public"}, create=True)


# --- A288-6: body JSON kosong ber-spasi pada rute tanpa body -----------------

@pytest.fixture
async def client288():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed288():
    from app.core.db import get_db
    from app.core.deps import get_current_user, get_optional_user
    from app.main import app

    async def _fake_db():
        yield SimpleNamespace()

    user = SimpleNamespace(
        id=1, username="op288", full_name="Op 288", role="superadmin",
        admin_id=None, password_hash="hash288",
        must_change_password=False)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    yield user
    app.dependency_overrides.clear()


async def test_body_json_kosong_ber_spasi_diteruskan(
        client288, authed288, monkeypatch):
    from app.services import onu_service

    calls = []

    async def fake_enqueue(_db, serial, job_type, _user, payload=None):
        calls.append((serial, job_type))
        return 31

    monkeypatch.setattr(onu_service, "enqueue_onu_job", fake_enqueue)
    auth = {"Authorization": "Bearer token288",
            "Content-Type": "application/json"}
    # Putaran 294: reboot kini ber-body ConfirmBody; gerbang
    # body kosong dinilai pada resync yang tetap tanpa body.
    for raw in (b"{ }", b"{\n}", b"[ ]", b" null "):
        r = await client288.post(
            "/api/onus/ZTEG12345678/resync", content=raw, headers=auth)
        assert r.status_code == 202, raw
    # Body JSON tak kosong tetap ditolak.
    r = await client288.post(
        "/api/onus/ZTEG12345678/resync",
        content=b'{"serial_number": "SERIALLAIN1"}', headers=auth)
    assert r.status_code == 422
    # JSON rusak bukan body kosong.
    r = await client288.post(
        "/api/onus/ZTEG12345678/resync", content=b"{rusak", headers=auth)
    assert r.status_code == 422
    assert len(calls) == 4


# --- B288-1: ekor mentah seri armada -----------------------------------------

_END = datetime(2026, 12, 11, 0, 30, tzinfo=UTC)
_START = _END - timedelta(days=1)
_HI = _END - timedelta(minutes=30)


@pytest.mark.asyncio
async def test_rollup_tail_bounds(monkeypatch):
    async def fake_probe(db, kind):
        return _START, _HI, _START

    monkeypatch.setattr(gd, "_rollup_probe", fake_probe)
    rollup_end, tail_start = await gd._rollup_tail_bounds(
        object(), "traffic", _START, _END)
    assert rollup_end == _HI
    assert tail_start == _HI

    async def fake_probe_fresh(db, kind):
        return _START, _END, _START

    monkeypatch.setattr(gd, "_rollup_probe", fake_probe_fresh)
    assert await gd._rollup_tail_bounds(
        object(), "traffic", _START, _END) == (_END, None)


class _CaptureDb:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return iter([])


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
async def test_series_rollup_memakai_ekor_mentah(monkeypatch):
    async def fake_probe(db, kind):
        return _START, _HI, _START

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(gd, "_rollup_probe", fake_probe)
    monkeypatch.setattr(gd, "_set_series_work_mem", _noop)
    monkeypatch.setattr(gd, "_set_series_parallel", _noop)
    db = _CaptureDb()
    await gd._series_rows_rollup(db, "traffic", _START, _END, [1, 2], 30)
    sql = _compiled(db.statements[-1])
    # Bagian mentah ekor membaca tabel histori mentah; bentuk
    # lama hanya membaca rollup.
    assert "onu_traffic_history" in sql
    assert "onu_graph_rollup" in sql


@pytest.mark.asyncio
async def test_series_rollup_tanpa_ekor_tidak_membaca_mentah(monkeypatch):
    async def fake_probe(db, kind):
        return _START, _END, _START

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(gd, "_rollup_probe", fake_probe)
    monkeypatch.setattr(gd, "_set_series_work_mem", _noop)
    monkeypatch.setattr(gd, "_set_series_parallel", _noop)
    db = _CaptureDb()
    await gd._series_rows_rollup(db, "traffic", _START, _END, [1, 2], 30)
    sql = _compiled(db.statements[-1])
    assert "onu_traffic_history" not in sql


@pytest.mark.asyncio
async def test_series_hybrid_ekor_untuk_tercakup(monkeypatch):
    async def fake_probe(db, kind):
        return _START, _HI, _START

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(gd, "_rollup_probe", fake_probe)
    monkeypatch.setattr(gd, "_set_series_work_mem", _noop)
    monkeypatch.setattr(gd, "_set_series_parallel", _noop)
    db = _CaptureDb()
    await gd._series_rows_hybrid(db, "traffic", _START, _END, [1, 2], 30, [2])
    sql = _compiled(db.statements[-1])
    # Dua potong mentah: tak tercakup [ceil, hi) dan ekor
    # [hi, end) untuk seluruh cakupan.
    assert sql.count("onu_traffic_history") >= 2


# --- B288-2: plausibilitas per baris ------------------------------------------

def test_value_exprs_traffic_tersaring_per_baris():
    from app.models.onu import OnuTrafficHistory

    expr_a, expr_b = gd._value_exprs("traffic", OnuTrafficHistory)
    for expr in (expr_a, expr_b):
        compiled = expr.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        assert "CASE WHEN" in sql
        assert 10_000_000_000 in compiled.params.values()


@pytest.mark.asyncio
async def test_points_raw_bucketed_tersaring_per_baris():
    db = _CaptureDb()
    await th._points_raw_bucketed(db, [1], _START, timedelta(minutes=15),
                                  end=_END)
    sql = _compiled(db.statements[-1])
    assert "CASE WHEN" in sql
    assert "avg(CASE" in sql.replace(" ", "").replace("\n", "") or \
        "avg(CASE" in sql


@pytest.mark.asyncio
async def test_titik_mentah_24h_tak_plausibel_jadi_celah():
    class _Db:
        async def execute(self, _stmt):
            return iter([(1, _START, 50_000_000_000, 10_000_000),
                         (1, _START + timedelta(minutes=5), -5, None)])

    points = await th._points_by_onu(_Db(), [1], "24h")
    first, second = points[1]
    assert first.in_bps is None
    assert first.out_bps == 10_000_000
    assert second.in_bps is None
    assert second.out_bps is None


# --- B288-3: tiebreaker sampel sebelumnya --------------------------------------

@pytest.mark.asyncio
async def test_previous_tiebreaker_id():
    db = _CaptureDb()
    await th._previous(db, [1, 2], since=_START, until=_END)
    sql = _compiled(db.statements[-1])
    assert "onu_traffic_history.id DESC" in sql


# --- B288-4: plafon daftar VPN ---------------------------------------------------

@pytest.mark.asyncio
async def test_list_tunnels_berplafon_hitungan_global(monkeypatch, tmp_path):
    async def fake_get_settings(_db):
        return dict(vpn_service.DEFAULTS)

    monkeypatch.setattr(vpn_service, "get_settings", fake_get_settings)
    monkeypatch.setattr(vpn_service, "STATUS_LOG", tmp_path / "tidak-ada.log")
    tunnel = SimpleNamespace(
        id=1, username="mikrotik-1", routes=[], status="connected",
        client_ip=None, tunnel_ip=None, last_seen_at=None,
        cert_issued_at=None, created_at=None, updated_at=None)

    class _Db:
        def __init__(self):
            self.statements = []
            self.execute_calls = 0

        async def execute(self, stmt):
            self.statements.append(stmt)
            self.execute_calls += 1
            # Putaran 324 E: agregat + halaman satu statement;
            # baris membawa total global 6001, connected 4000,
            # disconnected eksplisit 2001: halaman 5000 tidak
            # boleh mengubah hitungan global.
            return [(tunnel, 6001, 4000, 2001)]

    db = _Db()
    out = await vpn_service.list_tunnels(
        db, SimpleNamespace(role="admin"))
    assert out["total"] == 6001
    assert out["connected"] == 4000
    assert out["disconnected"] == 2001
    sql = _compiled(db.statements[-1])
    assert "LIMIT" in sql
    compiled = db.statements[-1].compile(dialect=postgresql.dialect())
    assert 5000 in compiled.params.values()


# --- Pin tiga bug 2026-12-02 ---------------------------------------------------

def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    compiled = captured["stmt"].compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled)
    assert timedelta(minutes=30) in compiled.params.values()
