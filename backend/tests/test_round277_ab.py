"""Putaran 277 (rotasi A API + B lapisan data).

A277-1: sisa permukaan tanpa Cache-Control: no-store (tertunda
sejak putaran 271/274). Yang paling tajam: POST
/api/olts/probe-snmp-community mengembalikan community SNMP
(termasuk community tulis) sebagai teks polos di badan respons
tanpa no-store, padahal daftar OLT yang hanya membawa penanda
kredensial sudah no-store sejak A271-3. Permukaan lain yang
tertutup putaran ini: uji koneksi pra-simpan, pengaturan lanjutan
sistem, sync-all (bentuk OltSyncStatus yang sama dengan
sync-status no-store), oracle customer-id-taken, hasil bulk per
serial, Graph Data stats/retensi/pratinjau/hapus, buat/ubah
profil TR-069 (bentuk yang sama dengan daftar no-store), preset
per pemilik, master jaringan (pool CIDR, ACL sumber, profil
VoIP), dan katalog master (zona, tipe ONU, splitter, profil
kecepatan, VLAN beserta peta port uplink-nya). Respons yang
hanya membawa job_id (JobAccepted) dan 204 tanpa badan sengaja
tidak diberi header: tidak ada data sensitif yang bisa tersimpan
cache, dan detail job-nya sendiri sudah no-store.

A277-2: Tr069FaultRow.retries tanpa batas AcsCounter (tertunda
sejak putaran 271). _retries di list_faults menerima int negatif
dan int raksasa apa adanya, dan float integral 1e300 menjadi int
300 digit; skema respons int polos meneruskannya ke JSON
sehingga panel menampilkan angka bergeser/mustahil seolah nilai
perangkat. Kelas yang sama pada _text baris fault: float inf
menjadi teks "inf", int raksasa menjadi string tanpa batas, dan
id/device/code/timestamp string tidak dipotong. Kini retries
memakai batas AcsCounter yang sama dengan penghitung ACS lain
(>= 0, <= 2^53-1) di service dan di skema, dan _text mengikuti
batas _acs_text (int < 1e18, float finite) dengan potongan
panjang untuk field string baris.

B277-1: FK gabungan (onu_id, olt_id) pada jobs dan
activity_logs (tertunda sejak putaran 241, menunggu pra-cek
produksi). Pra-cek baca-saja 2026-12-10: pasangan silang 0,
onu tanpa olt 0, yatim 0 di kedua tabel. FK satuan onu_id lama
hanya membuktikan ONU-nya ada; baris berpasangan lintas OLT
lolos diam-diam lalu daftar job/log ter-scope mengatribusikan
baris itu ke OLT yang salah, dan worker membangun driver dari
job.olt_id tetapi membaca posisi dari baris ONU (alasan cek
pusat enqueue putaran 124). Kini DB menegakkan pasangan itu:
unik (id, olt_id) di onus, FK gabungan di kedua tabel, dan
CHECK onu_id IS NULL OR olt_id IS NOT NULL menutup celah
MATCH SIMPLE (pasangan ber-olt NULL). ONU tidak pernah
berpindah OLT di produk ini (move hanya antar PON se-OLT),
jadi FK NO ACTION tidak mengunci alur sah mana pun.

B277-2: CHECK bentuk JSONB sisa putaran 241 (pra-cek produksi
2026-12-10 bersih untuk semua kolom): vlans.uplink_ports objek
bernilai tagged/untagged, olts.uplink_ports array string,
olts.cards array objek, olts.capabilities/settings objek,
olts.uplink_snapshot array, vpn_tunnels.routes array string,
voip_profiles.codecs array berkode sah, jobs.payload objek,
jobs.result objek, settings.value objek, activity_logs
before/after objek. Pembaca yang ada (sanitasi _uplink_ports_out,
_codecs_out, JobOut.result dict) mengandaikan bentuk itu;
penulis menyimpang sebelumnya menyimpan bentuk korup yang baru
meledak sebagai 500 di jalur baca. Dua penyesuaian penulis
menyertai CHECK-nya: _json_safe_result menormalkan result
tingkat atas bukan-dict menjadi None (tidak terbaca) supaya
CHECK tidak pernah menggagalkan penandaan sukses job yang
pekerjaannya sudah teraplikasi di perangkat (kelas putaran
140), dan before/after activity_logs memakai none_as_null
dengan backfill JSON 'null' warisan (4.841 baris produksi)
menjadi SQL NULL supaya satu representasi kosong berlaku.
"""

import math
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.db import get_db
from app.core.deps import get_current_user, get_optional_user
from app.main import app
from app.schemas.tr069 import Tr069FaultRow
from app.services import (
    graph_data_service,
    master_data_service,
    network_master_service,
    olt_service,
    onu_service,
    tr069_service,
    vlan_service,
)


# --- A277-1: no-store --------------------------------------------------------


class _DbFake277:
    async def commit(self):
        return None


@pytest.fixture
async def client277():
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport,
                           base_url="http://test") as ac:
        yield ac


@pytest.fixture
def authed277():
    async def _fake_db():
        yield _DbFake277()

    user = SimpleNamespace(id=1, username="op277", full_name="Op 277",
                           role="superadmin", admin_id=None,
                           password_hash="hash277",
                           must_change_password=False)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = _fake_db
    yield user
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_optional_user, None)
    app.dependency_overrides.pop(get_db, None)


async def test_a277_probe_community_no_store(client277, authed277,
                                             monkeypatch):
    async def fake_probe(_db, _body, _user):
        return {"community": "komunitas-uji", "community_rw": None,
                "created": False, "verified": True,
                "verified_rw": None}

    monkeypatch.setattr(olt_service, "probe_snmp_community", fake_probe)
    r = await client277.post("/api/olts/probe-snmp-community", json={
        "host": "192.0.2.10", "cli_username": "op",
        "cli_password": "x", "cli_protocol": "ssh", "cli_port": 22,
        "snmp_port": 161})
    assert r.status_code == 200, r.text
    assert r.json()["community"] == "komunitas-uji"
    assert r.headers["cache-control"] == "no-store"


async def test_a277_test_dan_advanced_no_store(client277, authed277,
                                               monkeypatch):
    async def fake_test(_db, _body, _user):
        return {"success": True, "message": "ok"}

    async def fake_advanced(_db):
        return {"polling_status_seconds": 60,
                "polling_metadata_seconds": 60,
                "polling_optical_seconds": 900,
                "polling_unconfigured_seconds": 60,
                "traffic_sample_minutes": 5,
                "auto_save_config_enabled": True,
                "auto_save_config_minutes": 60,
                "auto_delete_missing_enabled": True,
                "requires_worker_restart": False}

    monkeypatch.setattr(olt_service, "test_connection", fake_test)
    monkeypatch.setattr(olt_service, "advanced_settings_out",
                        fake_advanced)
    r = await client277.post("/api/olts/test", json={
        "host": "192.0.2.10", "snmp_port": 161,
        "snmp_community": "public"})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    r = await client277.get("/api/olts/settings/advanced")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"


async def test_a277_customer_id_taken_no_store(client277, authed277,
                                               monkeypatch):
    async def fake_taken(_db, _cid, _user):
        return True

    monkeypatch.setattr(onu_service, "customer_id_taken", fake_taken)
    r = await client277.get("/api/onus/customer-id-taken",
                            params={"customer_id": "CUST-1"})
    assert r.status_code == 200, r.text
    assert r.json() == {"taken": True}
    assert r.headers["cache-control"] == "no-store"


async def test_a277_graph_data_no_store(client277, authed277,
                                        monkeypatch):
    async def fake_stats(_db, _user):
        return []

    async def fake_retention(_db, _user):
        return {"traffic": 30, "signal": 30}

    async def fake_preview(_db, _body, _user):
        return {"deleted": {"traffic": 0}, "total": 0, "by_olt": []}

    monkeypatch.setattr(graph_data_service, "stats", fake_stats)
    monkeypatch.setattr(graph_data_service, "get_retention",
                        fake_retention)
    monkeypatch.setattr(graph_data_service, "preview_delete",
                        fake_preview)
    for method, path, payload in (
            ("GET", "/api/settings/graph-data/stats", None),
            ("GET", "/api/settings/graph-data/retention", None),
            ("POST", "/api/settings/graph-data/preview-delete",
             {"kinds": ["traffic"], "date_from": "2026-01-01",
              "date_to": "2026-01-02"})):
        r = await client277.request(method, path, json=payload)
        assert r.status_code == 200, (path, r.text)
        assert r.headers["cache-control"] == "no-store", path


async def test_a277_tr069_profile_create_no_store(client277, authed277,
                                                  monkeypatch):
    async def fake_create(_db, _body, _user):
        return {"id": 5, "name": "Profil Uji",
                "acs_url": "http://acs:7547", "username": "acs",
                "has_password": True, "periodic_inform_interval": 300,
                "mgmt_vlan": 100, "mgmt_priority": 2,
                "vlan_mode": "management", "is_default": False,
                "is_active": True, "description": None,
                "created_at": "2026-12-10T00:00:00Z",
                "updated_at": "2026-12-10T00:00:00Z"}

    monkeypatch.setattr(tr069_service, "create_profile", fake_create)
    r = await client277.post("/api/settings/tr069/profiles", json={
        "name": "Profil Uji", "acs_url": "http://acs:7547"})
    assert r.status_code in (200, 201), r.text
    assert r.headers["cache-control"] == "no-store"


async def test_a277_preset_dan_master_no_store(client277, authed277,
                                               monkeypatch):
    async def fake_presets(_db, _user, _q=None, limit=None, offset=0):
        return [], 0

    async def fake_pools(_db, _user, olt_id=None, limit=None, offset=0):
        return [], 0

    async def fake_vlans(_db, _olt_id, _user, **_kw):
        return [], 0

    async def fake_zones(_db, _user, _q, limit=None, offset=0):
        return [], 0

    monkeypatch.setattr(master_data_service, "list_presets_page",
                        fake_presets)
    monkeypatch.setattr(network_master_service, "list_ip_pools_page",
                        fake_pools)
    monkeypatch.setattr(vlan_service, "list_vlans_page", fake_vlans)
    monkeypatch.setattr(master_data_service, "list_zones_page", fake_zones)
    for path in ("/api/onu-presets", "/api/ip-pools", "/api/vlans",
                 "/api/zones"):
        r = await client277.get(path)
        assert r.status_code == 200, (path, r.text)
        assert r.headers["cache-control"] == "no-store", path


# --- A277-2: batas skalar baris fault ----------------------------------------


def _fault_row(**over):
    base = {"id": "f1", "device_id": "dev-1", "code": "9007",
            "message": "gagal", "detail": None,
            "timestamp": "2026-12-10T00:00:00Z", "retries": 1}
    base.update(over)
    return Tr069FaultRow(**base)


def test_a277_fault_retries_negatif_dan_raksasa_tidak_terbaca():
    assert _fault_row(retries=-1).retries is None
    assert _fault_row(retries=2 ** 53).retries is None
    assert _fault_row(retries=10 ** 30).retries is None
    assert _fault_row(retries=True).retries is None
    assert _fault_row(retries=0).retries == 0
    assert _fault_row(retries=7).retries == 7
    assert _fault_row(retries=None).retries is None


async def test_a277_list_faults_membatasi_retries_dan_teks(monkeypatch):
    faults = [
        {"_id": "f-neg", "device": "dev-1", "code": "9007",
         "message": "m", "detail": None,
         "timestamp": "2026-12-10T00:00:03Z", "retries": -3},
        {"_id": "f-big", "device": "dev-1", "code": 9007,
         "message": "m", "detail": None,
         "timestamp": "2026-12-10T00:00:02Z", "retries": 1e300},
        {"_id": "f-inf", "device": "dev-1", "code": float("inf"),
         "message": "m", "detail": None,
         "timestamp": "2026-12-10T00:00:01Z", "retries": 2.0},
        {"_id": "x" * 5000, "device": "dev-1", "code": "9007",
         "message": "m", "detail": None,
         "timestamp": "2026-12-10T00:00:00Z", "retries": 4},
    ]

    class _Client:
        async def faults(self, _limit, device_ids=None):
            return faults

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    user = SimpleNamespace(role="superadmin")

    class _Db:
        async def commit(self):
            return None

    rows = (await tr069_service.list_faults_page(_Db(), user, limit=10))[0]
    by_id = {r["id"]: r for r in rows if r["id"]}
    assert by_id["f-neg"]["retries"] is None
    assert by_id["f-big"]["retries"] is None
    assert by_id["f-big"]["code"] == "9007"
    assert by_id["f-inf"]["retries"] == 2
    assert by_id["f-inf"]["code"] is None
    long_row = [r for r in rows if r["retries"] == 4][0]
    assert len(long_row["id"]) <= 200
    # Baris yang lolos service juga lolos skema respons tanpa
    # mengubah nilai: gerbang kedua AcsCounter tidak menggeser
    # nilai sah.
    for r in rows:
        assert Tr069FaultRow(**r).retries == r["retries"]


# --- B277-1: FK gabungan (onu_id, olt_id) ------------------------------------


def test_b277_fk_gabungan_jobs_dan_logs():
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.onu import Onu

    uniques = {c.name for c in Onu.__table__.constraints
               if c.__class__.__name__ == "UniqueConstraint"}
    assert "uq_onus_id_olt" in uniques
    for model, fk_name in ((Job, "fk_jobs_onu_olt"),
                           (ActivityLog, "fk_activity_logs_onu_olt")):
        fks = {fk.name: fk
               for fk in model.__table__.foreign_key_constraints}
        fk = fks[fk_name]
        assert [c.name for c in fk.columns] == ["onu_id", "olt_id"]
        assert [e.target_fullname for e in fk.elements] == [
            "onus.id", "onus.olt_id"]
        # FK satuan onu_id lama digantikan FK gabungan.
        assert all([c.name for c in f.columns] != ["onu_id"]
                   or f.referred_table.name != "onus"
                   for f in fks.values())
        checks = {c.name: str(c.sqltext)
                  for c in model.__table__.constraints
                  if c.__class__.__name__ == "CheckConstraint"}
        pair_check = [v for k, v in checks.items()
                      if "onu_olt" in k or "onu_pair" in k]
        assert pair_check and "onu_id IS NULL" in pair_check[0] \
            and "olt_id IS NOT NULL" in pair_check[0]


# --- B277-2: CHECK bentuk JSONB ----------------------------------------------


def _checks(model):
    return {c.name: str(c.sqltext) for c in model.__table__.constraints
            if c.__class__.__name__ == "CheckConstraint"}


def test_b277_check_jsonb_vlan_dan_olt():
    from app.models.olt import Olt
    from app.models.vlan import Vlan

    vlan_checks = _checks(Vlan)
    assert "jsonb_typeof(uplink_ports) = 'object'" \
        in vlan_checks["ck_vlans_uplink_ports"]
    assert "tagged" in vlan_checks["ck_vlans_uplink_ports"]
    assert "untagged" in vlan_checks["ck_vlans_uplink_ports"]

    olt_checks = _checks(Olt)
    assert "jsonb_typeof(uplink_ports) = 'array'" \
        in olt_checks["ck_olts_uplink_ports"]
    assert "jsonb_typeof(cards) = 'array'" in olt_checks["ck_olts_cards"]
    assert "jsonb_typeof(capabilities) = 'object'" \
        in olt_checks["ck_olts_capabilities"]
    assert "jsonb_typeof(settings) = 'object'" \
        in olt_checks["ck_olts_settings"]
    assert "jsonb_typeof(uplink_snapshot) = 'array'" \
        in olt_checks["ck_olts_uplink_snapshot"]


def test_b277_check_jsonb_vpn_voip_job_setting_log():
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.network_masters import VoipProfile
    from app.models.setting import Setting
    from app.models.vpn import VpnTunnel

    assert "jsonb_typeof(routes) = 'array'" \
        in _checks(VpnTunnel)["ck_vpn_tunnels_routes"]
    codecs = _checks(VoipProfile)["ck_voip_profiles_codecs"]
    assert "jsonb_typeof(codecs) = 'array'" in codecs
    assert "G.711" in codecs and "G.729" in codecs \
        and "G.722" in codecs
    job_checks = _checks(Job)
    assert "jsonb_typeof(payload) = 'object'" \
        in job_checks["ck_jobs_payload"]
    assert "jsonb_typeof(result) = 'object'" \
        in job_checks["ck_jobs_result"]
    assert "jsonb_typeof(value) = 'object'" \
        in _checks(Setting)["ck_settings_value"]
    log_checks = _checks(ActivityLog)
    assert "jsonb_typeof(before) = 'object'" \
        in log_checks["ck_activity_logs_before"]
    assert "jsonb_typeof(after) = 'object'" \
        in log_checks["ck_activity_logs_after"]
    # none_as_null: Python None tersimpan SQL NULL, bukan JSON
    # 'null', supaya CHECK objek dan filter IS NULL satu arti.
    for col in ("before", "after"):
        assert ActivityLog.__table__.c[col].type.none_as_null is True


def test_b277_result_bukan_dict_menjadi_tidak_terbaca():
    from app.repositories.job_repo import _json_safe_result

    assert _json_safe_result({"ok": True}) == {"ok": True}
    assert _json_safe_result(None) is None
    # Result tingkat atas bukan-dict tidak pernah sah untuk
    # JobOut.result (dict | None): sebelumnya lolos tersimpan
    # lalu meledakkan pembacaan job menjadi 500.
    assert _json_safe_result([1, 2, 3]) is None
    assert _json_safe_result("selesai") is None
    assert _json_safe_result(42) is None
    # Nilai rusak di dalam dict tetap disanitasi, bukan dibuang.
    cleaned = _json_safe_result({"x": float("nan")})
    assert isinstance(cleaned, dict)
    assert cleaned["x"] is None or not (
        isinstance(cleaned["x"], float) and math.isnan(cleaned["x"]))


def test_b277_migration_056_single_head_and_shape():
    import re
    from pathlib import Path

    versions = (Path(__file__).resolve().parent.parent
                / "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(
            r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    # Head bergerak ke e2130a000058 pada putaran 282
    # (trio statis); rantai 056 tetap terverifikasi di bawah.
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    mig = (versions
           / "e2130a000056_round277_data_integrity.py").read_text()
    assert 'down_revision: Union[str, None] = "e2130a000055"' in mig
    assert "fk_jobs_onu_olt" in mig
    assert "fk_activity_logs_onu_olt" in mig
    assert "ck_vlans_uplink_ports" in mig
    assert "ck_jobs_result" in mig


# --- Pin tiga bug 2026-12-02 --------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    from typing import get_args

    from app.models.onu import OnuStatus as DbOnuStatus
    from app.schemas.onu import OnuStatus

    assert set(get_args(OnuStatus)) == set(DbOnuStatus.enums)


def test_pin_rx_power_angka_bukan_string():
    from app.schemas.onu import OnuRow

    field = OnuRow.model_fields["rx_power_dbm"]
    assert "float" in str(field.annotation)


def test_pin_date_bin_timedelta():
    import inspect

    from app.services import graph_data_service as gds

    src = inspect.getsource(gds)
    assert "date_bin" in src
    assert "timedelta" in src
