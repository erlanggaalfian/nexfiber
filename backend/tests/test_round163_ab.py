"""Putaran 163 (rotasi A API + B lapisan data).

Yang dikunci di sini:
- A1: filter user_id Logs meValue keberadaan pengguna seperti
  filter id eksplisit lain (olt_id Logs, job, pencarian ONU):
  id hantu = 404, not daftar kosong seolah pengguna itu tidak
  punya log. Pengguna ter-soft-delete tetap sah difilter karena
  log historisnya nyata (pola filter job atas OLT terhapus).
- A2: Value eksplisit is not sah on Mode ONU is not ditelan
  fallback: wan_vlan=0/False/"" sebelumnya diam-diam diganti
  VLAN WAN ONU sekarang dan job berjalan dengan VLAN berbeda
  dari permintaan; only wan_vlan hilang/null yang jatuh ke
  Value sekarang. config_method sampah eksplisit ("xyz", list)
  sebelumnya jatuh diam-diam ke jalur OMCI; only omci/tr069
  (atau hilang = metode ONU sekarang) yang sah.
- A3: Management IP static tanpa netmask sebelumnya ditebak
  /24 diam-diam, sedangkan WAN static menolak mask kosong;
  mask sekarang wajib eksplisit (prefix int tetap diterima).
- A4: list_interfaces force bukan-bool is rejected 422 di service
  (cermin gerbang active_only/include_inactive/success):
  force="false" string truthy sebelumnya melewati TTL cache.
- B1: rata-rata traffic seri grafik dibulatkan, not dipotong
  int() yang bias turun sistematis <1 bps dan is not konsisten
  dengan histori per-ONU berbucket (int(round(...))).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.user import User
from app.services import (
    activity_log_service,
    graph_data_service,
    olt_service,
    onu_action_service,
)
from app.services.onu_action_service import ValidationError

_ADMIN = User(id=1, username="uji163", full_name="Uji", role="admin")
_SUPER = User(id=3, username="uji163s", full_name="UjiS",
              role="superadmin")


# --- A1: filter user_id Logs -------------------------------------------


class _UserScalarDb:
    """DB palsu gerbang keberadaan user: execute UNION
    berlabel (putaran 318 E) menjawab baris USER bila id
    tersimpan ada (kosong for hantu) dan mencatat statement."""

    def __init__(self, found_id):
        self.found_id = found_id
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        if self.found_id is None:
            return []
        return [("USER", self.found_id)]


async def _logs_search(db, monkeypatch, user_id):
    async def fake_search(db_, scope, **kw):
        return [], 0

    monkeypatch.setattr(
        activity_log_service.activity_log_repo, "search", fake_search)
    return await activity_log_service.search_logs(
        db, _SUPER, q=None, olt_id=None, user_id=user_id,
        category=None, since=None, until=None, page=1, size=10)


async def test_logs_user_id_hantu_404(monkeypatch):
    db = _UserScalarDb(None)
    with pytest.raises(NotFoundError):
        await _logs_search(db, monkeypatch, 999_999)


async def test_logs_user_id_ada_lolos(monkeypatch):
    db = _UserScalarDb(5)
    page = await _logs_search(db, monkeypatch, 5)
    assert page.total == 0
    # Keberadaan dinilai atas baris pengguna apa adanya: pengguna
    # ter-soft-delete tetap bisa difilter log historisnya, jadi
    # query keberadaan tidak boleh menyaring deleted_at.
    assert db.statements, "gerbang keberadaan user is not berjalan"
    assert "deleted_at" not in str(db.statements[0])


async def test_logs_tanpa_user_id_tidak_menyentuh_gerbang(monkeypatch):
    db = _UserScalarDb(None)
    page = await _logs_search(db, monkeypatch, None)
    assert page.total == 0
    assert db.statements == []


# --- A2: Mode ONU nilai eksplisit tidak sah ------------------------------


def _onu(wan_vlan=100, config_method="omci"):
    return SimpleNamespace(wan_vlan=wan_vlan,
                           config_method=config_method,
                           wan_remote_access=False)


def _bridging_body(**over):
    body = {"onu_mode": "bridging", "wan_vlan": 200, "wan_remote": False}
    body.update(over)
    return body


@pytest.mark.parametrize("bad", [0, False, "", "0", -1, 4095, 1.5, [200]])
def test_onu_mode_wan_vlan_eksplisit_tidak_sah_422(bad):
    with pytest.raises(ValidationError):
        onu_action_service._prepare_onu_mode(
            _onu(), _bridging_body(wan_vlan=bad))


@pytest.mark.parametrize("missing", ["absent", None])
def test_onu_mode_wan_vlan_hilang_jatuh_ke_nilai_sekarang(missing):
    body = _bridging_body()
    if missing == "absent":
        del body["wan_vlan"]
    else:
        body["wan_vlan"] = None
    payload = onu_action_service._prepare_onu_mode(_onu(), body)
    assert payload["wan_vlan"] == 100


def test_onu_mode_wan_vlan_sah_dipakai_apa_adanya():
    payload = onu_action_service._prepare_onu_mode(
        _onu(), _bridging_body(wan_vlan=300))
    assert payload["wan_vlan"] == 300


@pytest.mark.parametrize("bad", ["xyz", "", "TR-069", 1, True, ["tr069"]])
def test_onu_mode_config_method_sampah_422(bad):
    with pytest.raises(ValidationError):
        onu_action_service._resolve_config_method(
            {"config_method": bad}, _onu())


@pytest.mark.parametrize("raw,expected", [
    ("omci", "omci"), ("OMCI", "omci"),
    (None, "omci"),
])
def test_onu_mode_config_method_sah(raw, expected):
    body = {} if raw is None else {"config_method": raw}
    assert onu_action_service._resolve_config_method(
        body, _onu()) == expected


@pytest.mark.parametrize("raw", ["tr069", "TR069"])
def test_onu_mode_config_method_tr069_pada_onu_tr069_sah(raw):
    # Putaran 292: tr069 eksplisit hanya sah pada ONU tr069;
    # pada ONU omci ia ditolak 422 (test_round292_ab), bukan
    # lagi diterima lalu diganti jalur OMCI diam-diam.
    assert onu_action_service._resolve_config_method(
        {"config_method": raw}, _onu(config_method="tr069")) == "tr069"


def test_onu_mode_config_method_hilang_memakai_metode_onu():
    assert onu_action_service._resolve_config_method(
        {}, _onu(config_method="tr069")) == "tr069"


# --- A3: Management IP static wajib netmask eksplisit ----------------------


class _MgmtDb:
    async def get(self, model, pk):
        return SimpleNamespace(is_active=True, olt_id=1,
                               type="management", vlan_id=100)

    async def execute(self, _stmt):
        # Gerbang VLAN empat kolom (putaran 594).
        row = SimpleNamespace(is_active=True, olt_id=1,
                              type="management", vlan_id=100)
        return SimpleNamespace(first=lambda: row)


def _mgmt_onu():
    return SimpleNamespace(id=9, olt_id=1, download_speed_profile_id=None)


async def _prepare_mgmt(monkeypatch, body):
    async def fake_profile(db, olt_id):
        return "prof-mgmt"

    async def fake_dup(db, onu, body_, **kw):
        return None

    monkeypatch.setattr(onu_action_service,
                        "_mgmt_tcont_profile_name", fake_profile)
    monkeypatch.setattr(onu_action_service,
                        "_reject_duplicate_static_mgmt_ip", fake_dup)
    return await onu_action_service._prepare_mgmt_ip(
        _MgmtDb(), _mgmt_onu(), body)


@pytest.mark.parametrize("mask", ["absent", None, "", "  "])
async def test_mgmt_static_tanpa_netmask_422(monkeypatch, mask):
    body = {"mode": "static", "vlan_id": 7, "ip": "10.0.0.5",
            "gateway": "10.0.0.1"}
    if mask != "absent":
        body["netmask"] = mask
    with pytest.raises(ValidationError):
        await _prepare_mgmt(monkeypatch, body)


async def test_mgmt_static_netmask_eksplisit_kanonis(monkeypatch):
    body = await _prepare_mgmt(monkeypatch, {
        "mode": "static", "vlan_id": 7, "ip": "10.0.0.5",
        "netmask": "255.255.255.128", "gateway": "10.0.0.1",
        "wan_remote": False})
    assert body["netmask"] == "255.255.255.128"
    assert body["ip"] == "10.0.0.5"


async def test_mgmt_static_prefix_int_tetap_sah(monkeypatch):
    body = await _prepare_mgmt(monkeypatch, {
        "mode": "static", "vlan_id": 7, "ip": "10.0.0.5",
        "netmask": 25, "gateway": "10.0.0.1", "wan_remote": False})
    assert body["netmask"] == "255.255.255.128"


# --- A4: list_interfaces force bukan-bool --------------------------------


async def _interfaces(monkeypatch, force):
    from datetime import datetime, timezone

    captured = {}

    async def fake_get(db, olt_id, user):
        return SimpleNamespace(id=7)

    async def fake_live(db, olt, force=False, **_kw):
        captured["live"] = True
        raise AssertionError("potret segar is not boleh membaca live")

    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_get)
    monkeypatch.setattr(olt_service, "_list_interfaces_live", fake_live)
    olt_service._store_interfaces(7, [], datetime.now(timezone.utc))
    result = await olt_service.list_interfaces(
        None, 7, _ADMIN, force=force)
    return result, captured


@pytest.mark.parametrize("bad", ["false", "true", 1, 0, None, []])
async def test_interfaces_force_bukan_bool_422(monkeypatch, bad):
    with pytest.raises(ValidationAppError):
        await _interfaces(monkeypatch, bad)


async def test_interfaces_force_bool_memilih_jalur(monkeypatch):
    # Potret segar: jalur biasa dan force dalam jeda minimum
    # sama-sama mengembalikan potret tanpa bacaan live.
    result, captured = await _interfaces(monkeypatch, False)
    assert result.items == [] and result.refreshing is False
    assert "live" not in captured
    result, captured = await _interfaces(monkeypatch, True)
    assert result.items == [] and result.fetched_at is not None
    assert "live" not in captured


# --- B1: pembulatan rata-rata traffic seri grafik -------------------------


def test_points_trafik_dibulatkan_bukan_dipotong():
    ts = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    rows = [(ts, 1500.6, 2500.5, 1, 1)]
    points = graph_data_service._points("traffic", rows, fleet_total=1)
    assert points[0].download_bps == 1501
    # Setengah ke genap, sama dengan int(round(...)) histori
    # per-ONU berbucket: satu definisi pembulatan.
    assert points[0].upload_bps == 2500


def test_points_sinyal_tetap_angka_float():
    # Penjaga bug 2026-12-02: rx respons angka, bukan string Decimal.
    ts = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    rows = [(ts, -24.567, -30.004, 1, 1)]
    points = graph_data_service._points("signal", rows, fleet_total=1)
    assert isinstance(points[0].rx_dbm, float)
    assert points[0].rx_dbm == -24.57
    assert points[0].olt_rx_dbm == -30.0
