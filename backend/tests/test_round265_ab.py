"""Putaran 265 rotasi A+B: koersi baca settings TR-069/VPN,
commit-sebelum-HTTP daftar TR-069, anggaran bacaan susulan derive,
kesegaran persist derive di bawah kunci baris, kanonisasi status
jalur mentah signal, dan tiebreaker histori trafik mentah."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.schemas.tr069 import Tr069SettingsOut
from app.schemas.vpn import VpnListOut
from app.services import onu_service, tr069_service, vpn_service
from app.services import onu_traffic_history_service as traffic_history


# --- A265-2: koersi baca settings TR-069 ---------------------------------


def test_tr069_settings_korup_jatuh_ke_default():
    out = tr069_service._coerce_settings(
        {"enabled": "false", "nbi_url": 123, "cwmp_url": "bukan-url"})
    assert out["enabled"] is True  # bukan string truthy
    assert out["nbi_url"] == tr069_service.DEFAULTS["nbi_url"]
    assert out["cwmp_url"] == tr069_service.DEFAULTS["cwmp_url"]
    # Respons pengaturan tidak lagi meledak validasi 500.
    Tr069SettingsOut(**out)


def test_tr069_settings_sah_tidak_berubah():
    out = tr069_service._coerce_settings(
        {"enabled": False, "nbi_url": "http://10.0.0.5:7559",
         "cwmp_url": "https://acs.example.id:7547"})
    assert out == {"enabled": False, "nbi_url": "http://10.0.0.5:7559",
                   "cwmp_url": "https://acs.example.id:7547"}


def test_tr069_settings_url_kredensial_tertanam_ditolak():
    out = tr069_service._coerce_settings(
        {"nbi_url": "http://user:pass@10.0.0.5:7559"})
    assert out["nbi_url"] == tr069_service.DEFAULTS["nbi_url"]


@pytest.mark.asyncio
async def test_tr069_get_settings_mengkoersi_baris_korup():
    class _Db:
        async def scalar(self, _stmt):
            return {"enabled": "false", "nbi_url": 123}

    out = await tr069_service.get_settings(_Db())
    assert out["enabled"] is True
    assert isinstance(out["nbi_url"], str)


# --- A265-3: koersi baca settings VPN ------------------------------------


def test_vpn_settings_korup_jatuh_ke_default():
    out = vpn_service._coerce_settings(
        {"enabled": "false", "port": "banana", "server_host": 123,
         "subnet": 456, "api_token_enc": 789})
    assert out["enabled"] is True
    assert out["port"] == 1194
    assert out["server_host"] == ""
    assert out["subnet"] == vpn_service.DEFAULTS["subnet"]
    assert "api_token_enc" not in out
    VpnListOut(subnet=out["subnet"], server_host=out["server_host"],
               port=out["port"], enabled=out["enabled"], total=0,
               connected=0, disconnected=0, tunnels=[])


def test_vpn_settings_sah_tidak_berubah():
    out = vpn_service._coerce_settings(
        {"enabled": False, "port": "1195",
         "server_host": "vpn.example.id", "subnet": "10.9.0.0/24",
         "api_token_enc": "abc"})
    assert out["enabled"] is False
    assert out["port"] == 1195
    assert out["server_host"] == "vpn.example.id"
    assert out["subnet"] == "10.9.0.0/24"
    assert out["api_token_enc"] == "abc"


def test_vpn_port_di_luar_rentang_jatuh_ke_default():
    assert vpn_service._coerce_settings({"port": 70000})["port"] == 1194
    assert vpn_service._coerce_settings({"port": True})["port"] == 1194


# --- B265-1: commit sebelum HTTP NBI di daftar TR-069 --------------------


class _EventDb:
    def __init__(self, events):
        self.events = events

    async def commit(self):
        self.events.append("commit")


class _FakeAcsClient:
    def __init__(self, events):
        self.events = events

    async def faults(self, _device_id, device_ids=None):
        self.events.append("faults")
        return []

    async def list_devices(self):
        self.events.append("list_devices")
        return []


@pytest.mark.asyncio
async def test_list_faults_commit_sebelum_http(monkeypatch):
    events = []

    async def _client(_db):
        events.append("client")
        return _FakeAcsClient(events)

    monkeypatch.setattr(tr069_service, "_client", _client)
    user = SimpleNamespace(role="superadmin", id=1)
    (await tr069_service.list_faults_page(_EventDb(events), user))[0]
    assert events.index("commit") < events.index("faults")


@pytest.mark.asyncio
async def test_list_faults_ter_scope_commit_lagi_sebelum_faults(monkeypatch):
    events = []

    async def _client(_db):
        return _FakeAcsClient(events)

    async def _scoped(_db, _user, _devices):
        events.append("scoped_ids")
        return {"dev-1"}

    monkeypatch.setattr(tr069_service, "_client", _client)
    monkeypatch.setattr(tr069_service, "scope_olt_ids", lambda _u: {1})
    monkeypatch.setattr(tr069_service, "_scoped_device_ids", _scoped)
    user = SimpleNamespace(role="admin", id=2)
    (await tr069_service.list_faults_page(_EventDb(events), user))[0]
    # Commit sesudah bacaan scope DB, sebelum HTTP faults kedua.
    scoped_at = events.index("scoped_ids")
    assert "commit" in events[scoped_at:events.index("faults")]


@pytest.mark.asyncio
async def test_device_candidates_commit_sebelum_http(monkeypatch):
    events = []

    async def _client(_db):
        events.append("client")
        return _FakeAcsClient(events)

    async def _match(_db, _user, _devices):
        events.append("match")
        return {}

    monkeypatch.setattr(tr069_service, "_client", _client)
    monkeypatch.setattr(tr069_service, "_match_devices", _match)
    user = SimpleNamespace(role="superadmin", id=1)
    await tr069_service._device_candidates(_EventDb(events), user)
    assert events.index("commit") < events.index("list_devices")


# --- B265-2: bacaan susulan derive ikut anggaran -------------------------


@pytest.mark.asyncio
async def test_derive_bacaan_susulan_bertimeout_anggaran(monkeypatch):
    calls = {}

    class _Client:
        async def get_device(self, device_id, **kw):
            calls.update(kw)
            return {"_id": device_id}

    async def _resolve(_db, _onu, **_kw):
        return _Client(), "dev-1", None

    monkeypatch.setattr(tr069_service, "_resolve_device_raw", _resolve)
    monkeypatch.setattr(tr069_service, "_derive_from_device",
                        lambda _d, **_kw: {"wan_mode": "dhcp"})
    out = await tr069_service.derive_wan_modes(
        SimpleNamespace(), SimpleNamespace())
    assert out["wan_mode"] == "dhcp"
    assert "timeout" in calls
    assert 0 < calls["timeout"] <= 10.0


# --- B265-3: kesegaran persist derive dinilai di bawah kunci baris -------


def _persist_onu():
    return SimpleNamespace(
        id=764, serial_number="HWTC23097EB1", genieacs_device_id="dev-1",
        config_method="tr069", deleted_at=None,
        onu_mode=None, wan_mode="dhcp", pppoe_username="baru@x",
        pppoe_password_enc="cipher-baru", wan_ip_address=None,
        wan_vlan=None, ip_address=None, mgmt_ip_mode=None)


class _PersistDb:
    """Sesi palsu: scalar membedakan kunci baris ONU, probe job,
    dan probe log dari teks statement terkompilasi."""

    def __init__(self, onu, write_hit: bool):
        self.onu = onu
        self.write_hit = write_hit
        self.events = []
        self.commits = 0
        self.rollbacks = 0
        self._snapshot = dict(vars(onu))

    async def scalar(self, stmt):
        text = str(stmt)
        if "FROM onus" in text:
            self.events.append("lock")
            return self.onu
        if "FROM jobs" in text:
            self.events.append("job_probe")
            return 99 if self.write_hit else None
        self.events.append("log_probe")
        return None

    async def commit(self):
        self.commits += 1
        self.events.append("commit")
        self._snapshot = dict(vars(self.onu))

    async def rollback(self):
        self.rollbacks += 1
        self.events.append("rollback")
        vars(self.onu).update(self._snapshot)

    async def refresh(self, _obj, *_a, **_kw):
        vars(self.onu).update(self._snapshot)


_DERIVED_STALE = {"onu_mode": "routing", "wan_mode": "pppoe",
                  "pppoe_username": "lama@x", "pppoe_password": "lama",
                  "wan_ip_address": "172.29.1.2", "wan_vlan": 15,
                  "ip_address": None, "mgmt_ip_mode": None}


@pytest.mark.asyncio
async def test_persist_derive_kunci_mendahului_cek_kesegaran():
    onu = _persist_onu()
    db = _PersistDb(onu, write_hit=False)
    derived = {**_DERIVED_STALE,
               "_fetched_at": datetime.now(UTC) - timedelta(minutes=5)}
    await onu_service._persist_derived_wan(db, onu, derived)
    assert db.events[0] == "lock"
    assert db.events.index("lock") < db.events.index("job_probe")
    assert db.commits == 1
    assert onu.wan_mode == "pppoe"


@pytest.mark.asyncio
async def test_persist_derive_basi_di_bawah_kunci_tidak_commit():
    onu = _persist_onu()
    db = _PersistDb(onu, write_hit=True)
    derived = {**_DERIVED_STALE,
               "_fetched_at": datetime.now(UTC) - timedelta(minutes=5)}
    await onu_service._persist_derived_wan(db, onu, derived)
    assert db.commits == 0
    assert db.rollbacks >= 1
    # Write-back job tulis yang lebih baru tidak tertimpa.
    assert onu.wan_mode == "dhcp"
    assert onu.pppoe_username == "baru@x"


# --- B265-4: status jalur mentah signal dikanonisasi ---------------------


@pytest.mark.asyncio
async def test_signal_mentah_status_tak_terpetakan_jadi_unknown(monkeypatch):
    async def _onu_id(_db, _serial, _scope):
        return 7

    async def _rows(_db, _onu_id, _since, until=None):
        at = datetime.now(UTC)
        return [
            SimpleNamespace(sampled_at=at, rx_power_dbm=-20.0,
                            tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
                            status="online", source="optical"),
            SimpleNamespace(sampled_at=at, rx_power_dbm=-20.0,
                            tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
                            status="status_baru_belum_terpetakan",
                            source="optical"),
        ]

    monkeypatch.setattr(onu_service.onu_repo, "get_onu_id_by_serial", _onu_id)
    monkeypatch.setattr(onu_service.onu_repo, "signal_history", _rows)
    user = SimpleNamespace(role="superadmin", id=1)
    points = await onu_service.signal_history(
        SimpleNamespace(), "HWTC23097EB1", "24h", user)
    assert [p.status for p in points] == ["online", "unknown"]


# --- B265-5: tiebreaker id histori trafik mentah -------------------------


@pytest.mark.asyncio
async def test_histori_trafik_mentah_ber_tiebreaker_id():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["sql"] = str(stmt)
            return []

    await traffic_history._points_by_onu(_Db(), [7], "24h")
    sql = captured["sql"]
    order_part = sql[sql.upper().rindex("ORDER BY"):]
    assert "onu_traffic_history.id" in order_part


# --- B265-6: penjaga IP WAN statis ganda (VLAN tak dikenal + section ip) --


class _HolderDb:
    """scalar membedakan probe pemegang ber-VLAN vs se-OLT dari SQL."""

    def __init__(self, holder_vlan=None, holder_any=None):
        self.holder_vlan = holder_vlan
        self.holder_any = holder_any
        self.events = []

    async def scalar(self, stmt):
        text = str(stmt)
        if "wan_vlan" in text:
            self.events.append("holder_vlan")
            return self.holder_vlan
        self.events.append("holder_any")
        return self.holder_any


def _static_onu(wan_vlan=None, wan_mode="dhcp", wan_ip_address=None):
    return SimpleNamespace(
        id=10, olt_id=5, serial_number="HWTC00000001",
        wan_vlan=wan_vlan, wan_mode=wan_mode,
        wan_ip_address=wan_ip_address)


@pytest.mark.asyncio
async def test_static_vlan_tak_dikenal_dinilai_se_olt():
    from app.core.exceptions import ValidationAppError

    db = _HolderDb(holder_any="HWTC99999999")
    with pytest.raises(ValidationAppError, match="already used"):
        await tr069_service._reject_duplicate_static_wan_ip(
            db, _static_onu(wan_vlan=None),
            {"wan_mode": "static", "wan_ip": "10.0.0.9"})
    assert db.events == ["holder_any"]


@pytest.mark.asyncio
async def test_static_vlan_eksplisit_beda_tetap_lolos():
    db = _HolderDb(holder_vlan=None, holder_any="HWTC99999999")
    await tr069_service._reject_duplicate_static_wan_ip(
        db, _static_onu(wan_vlan=100),
        {"wan_mode": "static", "wan_ip": "10.0.0.9", "wan_vlan": 200})
    assert db.events == ["holder_vlan"]


@pytest.mark.asyncio
async def test_section_ip_static_bentrok_ditolak():
    from app.core.exceptions import ValidationAppError

    db = _HolderDb(holder_vlan="HWTC99999999")
    with pytest.raises(ValidationAppError, match="already used"):
        await tr069_service._reject_duplicate_static_ip_section(
            db, _static_onu(wan_vlan=100),
            {"external_ip": "10.0.0.9", "addressing_type": "Static"})


@pytest.mark.asyncio
async def test_section_ip_dhcp_tidak_dicek():
    db = _HolderDb(holder_vlan="HWTC99999999", holder_any="HWTC99999999")
    await tr069_service._reject_duplicate_static_ip_section(
        db, _static_onu(wan_vlan=100),
        {"external_ip": "10.0.0.9", "addressing_type": "DHCP"})
    assert db.events == []


@pytest.mark.asyncio
async def test_section_ip_addressing_absen_mode_static_dicek():
    from app.core.exceptions import ValidationAppError

    db = _HolderDb(holder_any="HWTC99999999")
    with pytest.raises(ValidationAppError, match="already used"):
        await tr069_service._reject_duplicate_static_ip_section(
            db, _static_onu(wan_vlan=None, wan_mode="static"),
            {"external_ip": "10.0.0.9"})


@pytest.mark.asyncio
async def test_generic_external_ip_static_bentrok_ditolak():
    from app.core.exceptions import ValidationAppError

    base = ("InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1"
            ".WANIPConnection.1")
    items = [
        {"path": f"{base}.ExternalIPAddress", "value": "10.0.0.9"},
        {"path": f"{base}.AddressingType", "value": "Static"},
    ]
    db = _HolderDb(holder_any="HWTC99999999")
    with pytest.raises(ValidationAppError, match="already used"):
        await tr069_service._reject_duplicate_static_generic(
            db, _static_onu(wan_vlan=None), items)


@pytest.mark.asyncio
async def test_kunci_static_wan_ip_per_olt_ip_tanpa_vlan():
    from app.repositories import onu_repo

    captured = {}

    class _Db:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, _stmt, params):
            captured.update(params)

    await onu_repo.lock_static_wan_ip(_Db(), 5, 100, "10.0.0.9")
    assert captured["key"] == "nexfiber:static-wan-ip:5:10.0.0.9"


# --- B265-7: states PON pra-baca sebelum kunci ---------------------------


@pytest.mark.asyncio
async def test_refresh_pon_fetch_sebelum_kunci(monkeypatch):
    from app.services import sync_service

    events = []

    class _Driver:
        async def fetch_pon_oper_states(self):
            events.append("fetch_oper")
            return {(1, 1): "up"}

        async def fetch_pon_admin_states(self):
            events.append("fetch_admin")
            return {(1, 1): "enabled"}

    async def _lock(_db, _olt_id):
        events.append("lock")

    async def _busy(_db, _olt_id):
        events.append("busy")
        return set()

    class _Db:
        async def execute(self, _stmt):
            events.append("update")
            return SimpleNamespace(rowcount=1)

    monkeypatch.setattr(sync_service, "_lock_olt_row_before_pon_writes", _lock)
    monkeypatch.setattr(sync_service, "_pon_admin_busy_pairs", _busy)
    written = await sync_service._refresh_pon_oper_states(
        _Db(), SimpleNamespace(id=5), _Driver())
    assert written == 2
    assert events.index("fetch_oper") < events.index("lock")
    assert events.index("fetch_admin") < events.index("lock")


@pytest.mark.asyncio
async def test_refresh_pon_prefetched_tidak_fetch_lagi(monkeypatch):
    from app.services import sync_service

    class _Driver:
        async def fetch_pon_oper_states(self):
            raise AssertionError("fetch tidak boleh dipanggil")

        async def fetch_pon_admin_states(self):
            raise AssertionError("fetch tidak boleh dipanggil")

    async def _lock(_db, _olt_id):
        return None

    async def _busy(_db, _olt_id):
        return set()

    class _Db:
        async def execute(self, _stmt):
            return SimpleNamespace(rowcount=0)

    monkeypatch.setattr(sync_service, "_lock_olt_row_before_pon_writes", _lock)
    monkeypatch.setattr(sync_service, "_pon_admin_busy_pairs", _busy)
    written = await sync_service._refresh_pon_oper_states(
        _Db(), SimpleNamespace(id=5), _Driver(),
        prefetched=({(1, 1): "up"}, {(1, 1): "enabled"}))
    assert written == 0


# --- B265-8: batas penanda kotor rollup ----------------------------------


def _marker(**over):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    base = {"kinds": ["traffic"], "start": start.isoformat(),
            "end": (start + timedelta(days=30)).isoformat(),
            "onu_ids": [1, 2, 3]}
    base.update(over)
    return base


def test_penanda_kotor_sah_diterima():
    from app.services import graph_data_service as g

    parsed = g._parse_dirty_marker(_marker())
    assert parsed is not None
    assert parsed["onu_ids"] == [1, 2, 3]
    purge = g._parse_dirty_marker(_marker(
        end=(datetime(2026, 12, 1, tzinfo=UTC)
             + timedelta(minutes=30)).isoformat(),
        purge_before=datetime(2026, 12, 1, tzinfo=UTC).isoformat()))
    assert purge is not None


def test_penanda_kotor_jendela_seabad_ditolak():
    from app.services import graph_data_service as g

    start = datetime(2000, 1, 1, tzinfo=UTC)
    assert g._parse_dirty_marker(_marker(
        start=start.isoformat(),
        end=(start + timedelta(days=36500)).isoformat())) is None


def test_penanda_kotor_id_raksasa_ditolak():
    from app.services import graph_data_service as g

    assert g._parse_dirty_marker(
        _marker(onu_ids=[9_223_372_036_854_775_808])) is None
    assert g._parse_dirty_marker(_marker(onu_ids=[0])) is None
    assert g._parse_dirty_marker(
        _marker(onu_ids=list(range(1, 100_002)))) is None


def test_penanda_kotor_purge_before_masa_depan_ditolak():
    from app.services import graph_data_service as g

    assert g._parse_dirty_marker(_marker(
        purge_before=datetime(2030, 1, 1, tzinfo=UTC).isoformat())) is None


# --- B265-9: penjaga panjang cast ambang Rx SQL --------------------------


def test_olt_warn_expr_berpenjaga_panjang():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import aliased

    from app.models.olt import Olt
    from app.repositories import onu_repo

    sql = str(onu_repo._olt_warn_expr(aliased(Olt)).compile(
        dialect=postgresql.dialect()))
    assert "length(" in sql
    assert "CAST" in sql.upper()


# --- B265-10: indeks genieacs_device_id model + migrasi ------------------


def test_indeks_genieacs_device_model_dan_migrasi():
    import pathlib
    import re

    from app.models.onu import Onu

    names = {ix.name for ix in Onu.__table__.indexes}
    assert "ix_onus_genieacs_device_active" in names
    versions = pathlib.Path(__file__).parent.parent / "alembic" / "versions"
    body = (versions / "e2130a000051_genieacs_device_index.py").read_text()
    assert 'revision: str = "e2130a000051"' in body
    assert 'down_revision: Union[str, None] = "e2130a000050"' in body
    assert "ix_onus_genieacs_device_active" in body
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_body = path.read_text()
        rev = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_body, re.M)
        down = re.search(
            r'^down_revision[^\n=]*=\s*"([^"]+)"', text_body, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    # Head bergerak ke e2130a000056 pada putaran 277 (indeks
    # genieacs menjadi unik di migrasi itu), lalu ke
    # e2130a000057 pada putaran 279 (indeks klaim), lalu ke
    # e2130a000058 pada putaran 282 (trio statis).
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert "e2130a000050" in downs


@pytest.mark.asyncio
async def test_vpn_port_korup_tampil_default_tetapi_skrip_menolak(monkeypatch):
    """Koersi baca tidak boleh menyembunyikan port korup dari
    validasi titik pakai skrip MikroTik (putaran 265)."""
    from app.core.exceptions import ValidationAppError
    from app.core.security import encrypt_secret
    from app.services import vpn_service

    stored = {"enabled": True, "server_host": "vpn.example.test",
              "port": "bukan-angka", "subnet": "10.8.0.0/24"}

    class _Db:
        async def get(self, model, _pk):
            from app.models.setting import Setting

            if model is Setting:
                return SimpleNamespace(value=dict(stored))
            return SimpleNamespace(
                id=7, username="mikrotik-1",
                password_enc=encrypt_secret("kata-sandi-uji-265"))

    cfg = await vpn_service.get_settings(_Db())
    assert cfg["port"] == 1194

    async def _cert(_username):
        return True

    monkeypatch.setattr(vpn_service, "_ensure_cert", _cert)
    with pytest.raises(ValidationAppError):
        await vpn_service.mikrotik_script(_Db(), 7)


# --- A265-1: lockout tidak gagal terbuka saat kamus penuh -----------------


def test_lockout_dict_penuh_kunci_korban_tetap_tercatat(monkeypatch):
    import time as _time

    from app.services import auth_service

    monkeypatch.setattr(auth_service, "_MAX_FAIL_KEYS", 3)
    now = _time.monotonic()
    monkeypatch.setattr(auth_service, "_fails", {
        ("1.1.1.1", "sampah1"): [now - 100],
        ("1.1.1.2", "sampah2"): [now - 90],
        ("1.1.1.3", "terkunci"): [now - 10] * auth_service.MAX_FAILS,
    })
    victim = ("9.9.9.9", "korban")
    for _ in range(auth_service.MAX_FAILS):
        auth_service._record_fail(victim)
    assert len(auth_service._recent_fails(victim)) >= auth_service.MAX_FAILS


def test_lockout_dict_penuh_kunci_terkunci_tidak_terusir(monkeypatch):
    import time as _time

    from app.services import auth_service

    monkeypatch.setattr(auth_service, "_MAX_FAIL_KEYS", 3)
    now = _time.monotonic()
    locked = ("1.1.1.3", "terkunci")
    monkeypatch.setattr(auth_service, "_fails", {
        ("1.1.1.1", "sampah1"): [now - 100],
        ("1.1.1.2", "sampah2"): [now - 90],
        locked: [now - 10] * auth_service.MAX_FAILS,
    })
    for i in range(10):
        auth_service._record_fail((f"2.2.2.{i}", f"sampah-baru-{i}"))
    assert locked in auth_service._fails
    assert len(auth_service._fails[locked]) >= auth_service.MAX_FAILS


# --- A265-4: dokumentasi OpenAPI tidak disajikan --------------------------


def test_openapi_docs_tidak_disajikan():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    # Skema programatik untuk tes kontrak tetap tersedia.
    assert app.openapi()["info"]["title"] == "Nexfiber API"


# --- A265-5: _timestamp_ms non-finite -------------------------------------


def test_timestamp_ms_non_finite_none():
    from app.services import genieacs_service as acs

    assert acs._timestamp_ms(float("nan")) is None
    assert acs._timestamp_ms(float("inf")) is None
    assert acs._timestamp_ms(float("-inf")) is None
    assert acs._timestamp_ms(10 ** 30) is None
    assert acs._timestamp_ms(1_700_000_000_000) == 1_700_000_000_000
    assert acs._timestamp_ms(1_700_000_000) == 1_700_000_000_000


class _CommitDb:
    async def commit(self):
        return None


# --- A265-6: sanitasi skalar detail fault ---------------------------------


@pytest.mark.asyncio
async def test_detail_fault_skalar_rusak_disaring(monkeypatch):
    import json as _json

    fault = {
        "_id": "f1", "device": "dev-1", "code": "9007",
        "message": "gagal",
        "detail": {"a": float("inf"), "b": 2 ** 60, "c": float("nan"),
                   "d": 42, "e": "teks", "k" * 600: 1},
        "timestamp": "2026-12-10T00:00:00Z", "retries": 1,
    }

    class _Client:
        async def faults(self, limit, device_ids=None):
            return [fault]

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    rows = (await tr069_service.list_faults_page(_CommitDb(), user, limit=10))[0]
    detail = rows[0]["detail"]
    assert detail["a"] is None
    assert detail["b"] is None
    assert detail["c"] is None
    assert detail["d"] == 42
    assert detail["e"] == "teks"
    assert all(len(k) <= 200 for k in detail)
    _json.dumps(rows, allow_nan=False)


# --- A265-7: konfirmasi server aksi destruktif ----------------------------


@pytest.mark.asyncio
async def test_factory_reset_tanpa_confirm_ditolak(monkeypatch):
    from app.core.exceptions import ValidationAppError

    async def fake_scoped(_db, _onu_id, _user):
        return SimpleNamespace(id=1, olt_id=5, config_method="tr069")

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await tr069_service.enqueue_action(
            _CommitDb(), 1, "factory-reset", {}, user)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await tr069_service.enqueue_action(
            _CommitDb(), 1, "delete-device", {"confirm": "true"}, user)


@pytest.mark.asyncio
async def test_factory_reset_dengan_confirm_terantre(monkeypatch):
    async def fake_scoped(_db, _onu_id, _user):
        return SimpleNamespace(id=1, olt_id=5, config_method="tr069")

    async def fake_enqueue(_db, _kind, **_kw):
        return SimpleNamespace(id=77)

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    job_id = await tr069_service.enqueue_action(
        _CommitDb(), 1, "factory-reset", {"confirm": True}, user)
    assert job_id == 77


@pytest.mark.asyncio
async def test_reboot_massal_tanpa_confirm_ditolak(monkeypatch):
    from app.core.exceptions import ValidationAppError
    from app.services import olt_service

    async def fake_get_pon(_db, _olt_id, _slot, _port, _user):
        return SimpleNamespace(olt_id=5, slot=1, port=2)

    monkeypatch.setattr(olt_service, "_get_pon", fake_get_pon)
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await olt_service.pon_reboot_onus(_CommitDb(), 5, 1, 2, user)
