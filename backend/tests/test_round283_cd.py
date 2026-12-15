"""Putaran 283 C/D — egress VLAN di VlanOut, indeks klaim lama
dibuang, token mask rusak bentuk ip-host pertama, dan flag
antre-ulang rantai onboarding.

A283-1 (backend-needed 282): VlanOut belum membawa
has_egress, padahal gerbang require_vlan_egress menolak VLAN
milik OLT tanpa jalan keluar saat Authorize. Dropdown
Authorize (GET /api/vlans) tidak bisa menggerbangi pilihan
itu di muka dan operator menerima 422 sesudah submit. Kini
VlanOut membawa has_egress dari satu definisi bersama
(vlan_egress_intrinsic + egress_proven_numbers +
vlan_egress_map di onu_service) yang juga dipakai
require_vlan_egress, gerbang bulk set_onu_vlan, dan
config-options (salinan bukti lokal putaran 280 dihapus).
Bukti pemakaian dibaca dua statement batch per OLT, bukan
probe per baris. Definisi intrinsik mengetatkan truthiness
mentah lama: uplink_ports JSONB bukan dict bukan bukti
egress.

C283-1: ix_jobs_claim (status, run_after, priority) dibuang
(migrasi e2130a000059). Klaim dua langkah indeks parsial
pending migrasi 057 terbukti menanggung klaim produksi
(ix_jobs_claim_aged 26.493 idx_scan sesudah 057 live);
satu-satunya pemakai tersisa indeks lama adalah UPDATE
clamp run_after per klaim, yang saringannya (pending +
run_after) terlayani indeks parsial pending yang memuat
persis himpunan pending dengan run_after ter-INCLUDE.

C283-2: flag antre-ulang satu kali rantai onboarding
(retried/inventory_retried/full_retried) dinilai
truthiness-nya tanpa validasi bentuk: nilai bukan bool
dari suntingan manual membalik putusan antre ulang diam-
diam. _stage_shape_ok kini menolak flag hadir bukan bool;
flag absen (tahap segar) tetap sah.

D283-1: bentuk ip-host pertama (`ip X mask Y gateway Z`)
tidak menolak token mask tidak sah. IP sentinel 0.0.0.0
ber-mask rusak (999.999.999.999, 0.0.0.0, tidak kontigu)
terbaca static belum-terpasang lewat _trio_readable, lalu
sinkron mengosongkan IP manajemen tersimpan seolah
perangkat memang tidak punya IP. Bentuk kedua sudah
menolak mask token tidak sah; bentuk pertama kini sama.
Sentinel ber-mask sah tetap static.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.drivers.onu_report import parse_ip_host_value, parse_management_ip
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import onu_repo
from app.services import olt_onboarding, onu_service, vlan_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ------------------------------------------------------------------- D283-1

@pytest.mark.parametrize("value", [
    "ip 0.0.0.0 mask 999.999.999.999 gateway 0.0.0.0",
    "ip 0.0.0.0 mask 0.0.0.0 gateway 0.0.0.0",
    "ip 0.0.0.0 mask 255.255.0.255 gateway 0.0.0.0",
    "ip 255.255.255.255 mask 999.999.999.999 gateway 0.0.0.0",
    "ip 192.168.1.10 mask 999.999.999.999 gateway 192.168.1.1",
    "ip 192.168.1.10 mask 0.0.0.0 gateway 192.168.1.1",
])
def test_d283_1_mask_token_rusak_bentuk1_unknown(value):
    assert parse_ip_host_value(value)["mode"] == "unknown"


@pytest.mark.parametrize("value", [
    "ip 0.0.0.0 mask 255.255.255.0 gateway 0.0.0.0",
    "ip 255.255.255.255 mask 255.255.255.0 gateway 0.0.0.0",
    "ip 192.168.1.10 mask 255.255.255.0 gateway 192.168.1.1",
])
def test_d283_1_mask_sah_tetap_static(value):
    out = parse_ip_host_value(value)
    assert out["mode"] == "static"
    assert out["mask"] == "255.255.255.0"


def test_d283_1_baris_mask_rusak_tidak_mengosongkan_manajemen():
    # Host berpasangan ber-mask rusak: daftar kandidat tidak
    # ter-resolve (None), bukan kandidat static ber-IP None
    # yang membuat sinkron mengosongkan IP tersimpan.
    running = (
        "pon-onu-mng gpon-onu_1/6/1:7\n"
        "  ip-host 1 ip 0.0.0.0 mask 999.999.999.999 gateway 0.0.0.0\n"
        "!\n"
        "interface gpon-onu_1/6/1:7\n"
        "  gemport 1 flow 1\n"
        "  flow 1 pri 0 vlan 100\n"
        "!\n"
    )
    assert parse_management_ip(running) is None
    running_ok = running.replace("999.999.999.999", "255.255.255.0")
    assert parse_management_ip(running_ok) == [
        (100, "static", None, "255.255.255.0", None, None)]


# ------------------------------------------------------------------- A283-1

def test_a283_1_intrinsik_satu_definisi():
    f = onu_service.vlan_egress_intrinsic
    assert f(None, {}) is True            # global
    assert f(None, None) is True
    assert f(3, {"xgei_1/1/1": "tagged"}) is True
    assert f(3, {}) is False
    assert f(3, None) is False
    # JSONB bukan dict bukan bukti port uplink (truthiness
    # mentah lama meloloskan keduanya).
    assert f(3, ["xgei-1/1"]) is False
    assert f(3, "xgei-1/1") is False


class _Res(list):
    """Hasil execute fake: iterable baris + .scalars() kosong
    untuk pemakai gaya _pending_push_ids."""

    def scalars(self):
        return SimpleNamespace(all=lambda: [])


class _EgressDb:
    """FakeDb bukti egress: primer pasangan DISTINCT
    (olt_id, vlan_id), service nomor DISTINCT hasil ledakan
    JSONB di SQL (putaran 324 E); mencatat statement untuk
    pin tanpa N+1. `service` tetap ditulis sebagai daftar
    per ONU seperti bentuk lama; fake meledakkannya menjadi
    pasangan (olt_id, nomor) persis statement produksi."""

    def __init__(self, primary=(), service=(), olt_id=3):
        self.primary = list(primary)
        self.service = list(service)
        self.olt_id = olt_id
        self.stmts = []

    async def execute(self, stmt, *_a, **_k):
        self.stmts.append(stmt)
        sql = _sql(stmt)
        if "service_vlan_ids" in sql:
            numbers = sorted({n for svc in self.service
                              if isinstance(svc, list)
                              for n in svc
                              if isinstance(n, int)
                              and not isinstance(n, bool)})
            return _Res([(self.olt_id, n) for n in numbers])
        if "DISTINCT" in sql.upper() and "vlan_id" in sql:
            return _Res([(self.olt_id, mid) for mid in self.primary])
        return _Res([])


@pytest.mark.asyncio
async def test_a283_1_bukti_batch_dua_statement():
    db = _EgressDb(primary=[7], service=[[400, 999], "rusak", []])
    proven = await onu_service.egress_proven_numbers(
        db, 3, {7: 100, 8: 200, 9: 400})
    assert proven == {100, 400}
    # Dua statement untuk tiga kandidat, bukan per baris.
    assert len(db.stmts) == 2
    assert "onus.olt_id" in _sql(db.stmts[0])
    # Eksklusi diri diteruskan ke kedua statement.
    db2 = _EgressDb()
    await onu_service.egress_proven_numbers(
        db2, 3, {7: 100}, exclude_onu_id=42)
    assert all("onus.id !=" in _sql(s) for s in db2.stmts)
    # Tanpa kandidat tidak ada query.
    db3 = _EgressDb()
    assert await onu_service.egress_proven_numbers(db3, 3, {}) == set()
    assert db3.stmts == []


def _vlan_row(id_, number, olt_id, uplink_ports=None, is_active=True):
    return SimpleNamespace(
        id=id_, vlan_id=number, name=f"V{number}", type="internet",
        description=None, olt_id=olt_id, is_active=is_active,
        uplink_ports=uplink_ports or {},
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        updated_at=datetime(2026, 12, 10, tzinfo=UTC))


@pytest.mark.asyncio
async def test_a283_1_egress_map_relativitas_olt_tujuan():
    rows = [
        _vlan_row(1, 100, None),                       # global
        _vlan_row(2, 200, 3, {"xgei_1/1/1": "tagged"}),  # uplink
        _vlan_row(3, 300, 3),                          # bukti primer
        _vlan_row(4, 400, 3),                          # bukti service
        _vlan_row(5, 500, 3),                          # tanpa bukti
        _vlan_row(6, 600, 3, ["bukan-dict"]),          # JSONB korup
    ]
    db = _EgressDb(primary=[3], service=[[400]])
    out = await onu_service.vlan_egress_map(db, rows, target_olt_id=3)
    assert out == {1: True, 2: True, 3: True, 4: True,
                   5: False, 6: False}
    assert len(db.stmts) == 2
    # Tanpa tujuan: dinilai terhadap OLT pemilik baris.
    db2 = _EgressDb(primary=[3], service=[])
    out2 = await onu_service.vlan_egress_map(db2, rows)
    assert out2[3] is True and out2[4] is False


@pytest.mark.asyncio
async def test_a283_1_vlan_out_membawa_has_egress():
    db = _EgressDb(primary=[], service=[])
    fresh = _vlan_row(9, 900, 3)
    out = await vlan_service.vlan_out(db, fresh)
    # VLAN baru milik OLT jujur belum punya egress.
    assert out["has_egress"] is False
    glob = _vlan_row(10, 901, None)
    out_g = await vlan_service.vlan_out(db, glob)
    assert out_g["has_egress"] is True
    up = _vlan_row(11, 902, 3, {"xgei_1/1/1": "tagged"})
    out_u = await vlan_service.vlan_out(db, up)
    assert out_u["has_egress"] is True


@pytest.mark.asyncio
async def test_a283_1_list_vlans_has_egress_tanpa_n_plus_1(monkeypatch):
    rows = [_vlan_row(i, 100 + i, 3) for i in range(1, 6)]
    rows.append(_vlan_row(9, 900, None))

    async def fake_list(db, olt_id, scope, include_inactive=False,
                        *, limit, offset):
        return rows, len(rows)

    async def fake_pending(db, ids):
        return set()

    async def fake_exists(db, olt_id, scope):
        return True

    monkeypatch.setattr(vlan_service.olt_repo, "exists_active", fake_exists)
    monkeypatch.setattr(vlan_service.onu_repo,
                        "list_vlans_with_total", fake_list)
    monkeypatch.setattr(vlan_service, "_pending_push_ids", fake_pending)
    monkeypatch.setattr(vlan_service, "scope_olt_ids", lambda user: None)

    db = _EgressDb(primary=[2], service=[[103]])
    out = (await vlan_service.list_vlans_page(db, 3, SimpleNamespace()))[0]
    by_id = {item["id"]: item["has_egress"] for item in out}
    assert by_id == {1: False, 2: True, 3: True, 4: False,
                     5: False, 9: True}
    # Enam baris, dua statement bukti: tidak ada probe per baris.
    assert len(db.stmts) == 2


def test_a283_1_skema_vlanout_has_egress():
    from app.schemas.onu import VlanOut

    assert VlanOut.model_fields["has_egress"].annotation is bool


@pytest.mark.asyncio
async def test_a283_1_require_egress_menolak_uplink_bukan_dict():
    # Gerbang memakai definisi intrinsik yang sama: peta
    # uplink bukan dict tidak lagi meloloskan VLAN tanpa bukti.
    vlan = SimpleNamespace(id=5, vlan_id=500, olt_id=3,
                           uplink_ports=["xgei-1/1"])
    db = _EgressDb()
    # require memakai db.scalar; fake menjawab None (tanpa bukti).
    async def scalar(stmt):
        return None

    db.scalar = scalar
    with pytest.raises(onu_service.ValidationAppError):
        await onu_service.require_vlan_egress(db, vlan, 3)


# ------------------------------------------------------------------- C283-1

def test_c283_1_indeks_claim_lama_dibuang():
    from app.models.job import Job

    names = {idx.name for idx in Job.__table__.indexes}
    assert "ix_jobs_claim" not in names
    assert "ix_jobs_claim_aged" in names
    assert "ix_jobs_claim_young" in names


def test_c283_1_migrasi_059_drop_dan_downgrade():
    from pathlib import Path

    text = Path(
        "alembic/versions/e2130a000059_round283_drop_jobs_claim.py"
    ).read_text()
    assert 'down_revision: Union[str, None] = "e2130a000058"' in text
    assert 'op.drop_index("ix_jobs_claim", table_name="jobs")' in text
    assert '"ix_jobs_claim", "jobs", ["status", "run_after", "priority"]' in text


def test_c283_1_satu_head_alembic():
    import re
    from pathlib import Path

    revisions, downs = set(), set()
    for path in Path("alembic/versions").glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676


def test_c283_1_statement_klaim_tetap_terkompilasi():
    from app.repositories.job_repo import _claim_stmts

    aged, young = _claim_stmts(datetime(2026, 12, 10, tzinfo=UTC))
    for stmt in (aged, young):
        sql = _sql(stmt)
        assert "status" in sql and "run_after" in sql


# ------------------------------------------------------------------- C283-2

def _stage(**over):
    stage = {"key": "test_connection", "label": "Tes koneksi",
             "job_type": "test_connection", "status": "pending",
             "job_id": None, "started_at": None, "finished_at": None,
             "error": None, "count": None}
    stage.update(over)
    return stage


@pytest.mark.parametrize("field,value", [
    ("retried", "false"), ("retried", 1), ("retried", None),
    ("inventory_retried", "true"), ("full_retried", 0),
])
def test_c283_2_flag_antre_ulang_bukan_bool_ditolak(field, value):
    assert olt_onboarding._stage_shape_ok(_stage(**{field: value})) is False


def test_c283_2_flag_bool_dan_absen_sah():
    assert olt_onboarding._stage_shape_ok(_stage()) is True
    assert olt_onboarding._stage_shape_ok(_stage(retried=True)) is True
    assert olt_onboarding._stage_shape_ok(
        _stage(inventory_retried=False, full_retried=True)) is True


# --- Pin tiga bug 2026-12-02 ------------------------------------------------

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
    # Interval date_bin adalah timedelta (bug 2026-12-02:
    # string interval membuat date_bin gagal di PostgreSQL).
    assert timedelta(minutes=30) in compiled.params.values()
