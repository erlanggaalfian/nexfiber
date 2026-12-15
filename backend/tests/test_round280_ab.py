"""Putaran 280 A/B — sisa kontrak 273 dituntaskan di backend dan
load_only jalur aksi ONU.

A280-1: config-options mengembalikan baris VLAN mentah (global +
per-OLT bernomor sama bisa ganda) tanpa penanda egress, sehingga
frontend 273 terpaksa dedup konservatif (menyembunyikan nomor yang
salah satu barisnya management, padahal master efektif backend
adalah baris OLT) dan tidak bisa menggerbangi VLAN tanpa jalan
keluar uplink. Kini daftar itu efektif per nomor (baris OLT menang
atas global, aturan effective_vlan_by_number yang sama dengan
gerbang aksi) dan tiap baris membawa has_egress yang meniru
putusan require_vlan_egress untuk penambahan ke ONU ini: global,
uplink_ports terisi, atau terbukti dipakai ONU aktif lain di OLT
yang sama (VLAN primer atau daftar service).

A280-2: OnuServiceVlan tidak membawa penanda indeks service-port
tercatat, sehingga pengurangan Attached VLANs yang pasti ditolak
backend (service_port_indices belum tercatat sah) tidak bisa
digerbangi frontend. Penanda index_recorded memakai satu definisi
recorded_service_port_indices yang sama dengan gerbang aksi
(list int 1..512), bukan salinan predikat kedua.

A280-3: PonPortOut hanya membawa onu_count (semua ONU aktif di
PON) sehingga gerbang Move frontend memakai proksi
onu_count >= capacity, padahal gerbang backend _pon_index_full
hanya menghitung indeks 1..capacity: ONU ber-indeks di atas
capacity (capacity diturunkan sesudahnya) atau tanpa indeks
membuat frontend menolak Move yang backend terima. Kini
used_index_count membawa hitungan persis gerbang itu dari query
yang sama (daftar, baca-balik satu PON, dan lipatan Detail OLT).

B280-1: get_scoped_onu_with_pon (pintu _onu_and_pon semua aksi
berkunci id + enqueue per-id) memuat seluruh entitas Onu per
permintaan: bytes kredensial terenkripsi, JSONB port_configs,
teks description/address, metrik optik — padahal fase validasi
sebelum kunci baris hanya membaca kolom teraudit, dan fase tulis
balik selalu membaca ulang baris penuh di bawah kunci
(_lock_onu_row select penuh + populate_existing sebelum CLI).
load_only atas kolom teraudit membuang detoast kolom berat pada
tiap buka config-options/list-actions/refresh-ip/enqueue tanpa
mengubah semantik 404/scope.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql

from app.repositories import olt_repo, onu_repo
from app.schemas.olt import PonPortOut
from app.schemas.onu import OnuRow, OnuServiceVlan
from app.services import olt_service, onu_action_service, onu_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ------------------------------------------------------------------- A280-1

class _ConfigDb:
    """FakeDb config_options: hasil execute dibedakan dari SQL-nya.

    Bukti egress dua statement helper batch lintas OLT
    (putaran 324 E): primer pasangan DISTINCT
    (olt_id, vlan_id) dan service nomor DISTINCT hasil
    ledakan JSONB. Fake menjawab bentuk baris masing-masing
    dari daftar bukti (vlan_id, service_ids) untuk OLT 3.
    """

    def __init__(self, evidence=()):
        self.evidence = list(evidence)
        self.stmts = []

    async def execute(self, stmt, *_a, **_k):
        self.stmts.append(stmt)
        sql = _sql(stmt)
        if "service_vlan_ids" in sql:
            numbers = sorted({n for _mid, svc in self.evidence
                              for n in svc
                              if isinstance(n, int)
                              and not isinstance(n, bool)})
            return iter([(3, n) for n in numbers])
        if "DISTINCT" in sql.upper() and "vlan_id" in sql:
            return iter([(3, mid) for mid, _svc in self.evidence
                         if mid is not None])
        return iter([])


@pytest.mark.asyncio
async def test_a280_1_config_options_vlan_efektif_dan_egress(monkeypatch):
    onu = SimpleNamespace(id=9, olt_id=3, pon_port_id=5, splitter_id=None)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5, slot=1, port=1)

    async def fake_vlans(db, olt_id, scope, **_kw):
        # (id, number, name, type, olt_id, uplink_ports)
        return [
            (1, 100, "GLOBAL-100", "management", None, {}),
            (2, 100, "OLT-100", "internet", 3, {}),
            (3, 200, "V200", "internet", 3, {"xgei_1/1/1": "tagged"}),
            (4, 300, "V300", "internet", None, {}),
            (5, 400, "V400", "internet", 3, {}),
        ]

    async def fake_profiles(db, olt_id, scope, **_kw):
        return []

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlan_options",
                        fake_vlans)
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_speed_profile_options", fake_profiles)
    monkeypatch.setattr(onu_action_service, "scope_olt_ids", lambda user: None)
    monkeypatch.setattr(onu_action_service, "owner_scope_id", lambda user: None)

    # Bukti egress: ONU aktif lain memakai VLAN 400 di daftar
    # service-nya; tidak ada yang memakai 100.
    db = _ConfigDb(evidence=[(None, [400]), (3, [])])
    out = await onu_action_service.config_options(db, 9, SimpleNamespace())
    assert out["vlans"] == [
        {"number": 100, "name": "OLT-100", "is_management": False,
         "has_egress": False},
        {"number": 200, "name": "V200", "is_management": False,
         "has_egress": True},
        {"number": 300, "name": "V300", "is_management": False,
         "has_egress": True},
        {"number": 400, "name": "V400", "is_management": False,
         "has_egress": True},
    ]


def test_a280_1_vlan_option_schema_has_egress():
    from app.routers.onu_actions import VlanOption

    opt = VlanOption.model_validate(
        {"number": 100, "name": "V100", "is_management": False,
         "has_egress": False})
    assert opt.has_egress is False


# ------------------------------------------------------------------- A280-2

class _MasterDb:
    async def execute(self, stmt, *_a, **_k):
        return iter([(100, "A", "internet"), (200, "B", "management")])


@pytest.mark.asyncio
@pytest.mark.parametrize("indices,expected", [
    ([3, 1], True),
    ([], True),
    (None, False),
    ([0], False),
    ([513], False),
    ([True], False),
    ("bukan-list", False),
])
async def test_a280_2_index_recorded_meniru_gerbang_aksi(indices, expected):
    onu = SimpleNamespace(olt_id=3, service_vlan_ids=[100, 200],
                          service_port_indices=indices)
    rows = await onu_service._service_vlans(_MasterDb(), onu)
    assert [r.vlan_id for r in rows] == [100, 200]
    assert all(r.index_recorded is expected for r in rows)


def test_a280_2_helper_satu_definisi():
    from app.core.payload_int import recorded_service_port_indices

    assert recorded_service_port_indices([3, 1]) == [3, 1]
    assert recorded_service_port_indices([]) == []
    assert recorded_service_port_indices(None) is None
    assert recorded_service_port_indices([0]) is None
    assert recorded_service_port_indices([513]) is None
    assert recorded_service_port_indices([True]) is None
    assert recorded_service_port_indices("x") is None
    # Gerbang aksi dan pembangun detail memakai definisi yang sama,
    # bukan salinan predikat yang bisa menyimpang.
    import inspect

    assert "recorded_service_port_indices" in inspect.getsource(
        onu_action_service.run_action)
    assert "recorded_service_port_indices" in inspect.getsource(
        onu_service._service_vlans)


# ------------------------------------------------------------------- A280-3

def test_a280_3_stmt_menghitung_indeks_dalam_capacity():
    sql = _sql(olt_repo._pon_ports_stmt(3)).lower()
    assert "onu_index" in sql
    assert "coalesce" in sql
    assert "max_onus" in sql
    assert "max_onu_per_port" in sql


def _pon_ns(**kw):
    base = dict(id=5, slot=2, port=3, ifindex=123, oper_state="up",
                description=None, admin_state=None, tx_power_dbm=None,
                temperature_c=None, max_onus=64, last_sync_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_a280_3_pon_out_used_index_count():
    olt = SimpleNamespace(max_onu_per_port=128)
    # 70 ONU aktif di PON tetapi hanya 63 indeks 1..64 terpakai:
    # gerbang Move backend menerima, proksi onu_count lama menolak.
    out = olt_service._pon_ports(olt, [(_pon_ns(), 70, 60, None, 63)])
    assert out[0].onu_count == 70
    assert out[0].used_index_count == 63
    assert out[0].capacity == 64


def test_a280_3_fold_detail_olt_membawa_used_index_count():
    pon = _pon_ns()
    rows = [(pon, "online", 60, -1200.0, 60, 55),
            (pon, "offline", 10, 0.0, 0, 8)]
    pon_rows, by_status = olt_repo._fold_pon_status_rows(rows)
    assert by_status == {"online": 60, "offline": 10}
    assert pon_rows[0][1] == 70
    assert pon_rows[0][4] == 63


def test_a280_3_schema_used_index_count_default():
    pon = PonPortOut(id=1, slot=1, port=1, ifindex=None, oper_state=None,
                     onu_count=0, capacity=128, last_sync_at=None)
    assert pon.used_index_count == 0


# ------------------------------------------------------------------- B280-1

class _PairDb:
    def __init__(self, found=None):
        self.stmts = []
        self.found = found

    async def execute(self, stmt, *_a, **_k):
        self.stmts.append(stmt)
        found = self.found
        return SimpleNamespace(first=lambda: found)


@pytest.mark.asyncio
async def test_b280_1_scoped_onu_with_pon_load_only_teraudit():
    db = _PairDb(found=None)
    assert await onu_repo.get_scoped_onu_with_pon(db, 7, None) is None
    sql = _sql(db.stmts[-1])
    select_part = sql.split("FROM", 1)[0]
    # Kolom yang dibaca fase validasi/enqueue/config-options/
    # refresh-ip sebelum kunci baris wajib ada.
    for col in ("onus.id", "onus.olt_id", "onus.pon_port_id",
                "onus.onu_index", "onus.serial_number",
                "onus.config_state", "onus.config_method",
                "onus.onu_type", "onus.onu_type_id", "onus.vlan_id",
                "onus.service_vlan_ids", "onus.service_port_indices",
                "onus.wan_vlan", "onus.wan_remote_access",
                "onus.splitter_id", "onus.download_speed_profile_id",
                "onus.ip_address", "onus.wan_ip_address",
                # Putaran 282: pertahankan-kredensial onu-mode
                # membaca pasangan tersimpan di prepare.
                "onus.pppoe_username", "onus.pppoe_password_enc",
                "pon_ports.slot", "pon_ports.port"):
        assert col in select_part, col
    # Kolom berat yang hanya dibaca sesudah kunci baris (select
    # penuh _lock_onu_row mengisinya) tidak boleh ikut muatan awal.
    for col in ("onus.auth_password_enc",
                "onus.port_configs", "onus.description",
                "onus.device_description", "onus.device_name",
                "onus.address", "onus.customer_name",
                "onus.rx_power_dbm",
                "onus.name", "onus.status"):
        assert col not in select_part, col
    # Semantik scope/soft-delete tidak berubah.
    assert "onus.deleted_at IS NULL" in sql
    assert "onus.id =" in sql


@pytest.mark.asyncio
async def test_b280_1_scoped_onu_with_pon_meneruskan_pasangan_dan_scope():
    pair = (SimpleNamespace(id=7, olt_id=3), SimpleNamespace(id=5))
    db = _PairDb(found=pair)
    assert await onu_repo.get_scoped_onu_with_pon(db, 7, [3]) == pair
    sql = _sql(db.stmts[-1])
    assert "onus.olt_id IN" in sql


# --- Pin tiga bug 2026-12-02 --------------------------------------------------

def test_pin_status_perhatian_enum_sah():
    from typing import get_args

    from app.models.onu import OnuStatus as DbOnuStatus
    from app.schemas.onu import OnuStatus

    assert set(get_args(OnuStatus)) == set(DbOnuStatus.enums)
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_angka_bukan_string():
    field = OnuRow.model_fields["rx_power_dbm"]
    assert "float" in str(field.annotation)


def test_pin_date_bin_timedelta():
    from app.models.onu import OnuSignalHistory
    from app.services import graph_data_service as gds

    assert isinstance(gds.ROLLUP_BUCKET, timedelta)
    assert isinstance(gds.COARSE_BUCKET, timedelta)
    stmt = select(func.date_bin(
        gds.ROLLUP_BUCKET, OnuSignalHistory.sampled_at, gds.EPOCH))
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert gds.ROLLUP_BUCKET in compiled.params.values()
