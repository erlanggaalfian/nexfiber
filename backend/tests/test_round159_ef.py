"""Putaran 159 E/F: CTE termaterialisasi daftar Unconfigured dan
proyeksi kolom config-options.

E159-1: list_pending_with_total is not lagi memakai window count
(count() OVER()) yang menahan seluruh himpunan terfilter sebelum
LIMIT berhenti dan jatuh ke query count kedua on halaman ekor
kosong. Himpunan terfilter dimaterialisasi sekali (anti-join
_pending_visible diValue satu kali), CTE halaman berhenti di LIMIT,
CTE total menghitung baris materialisasi yang sama, dan ekor
paginasi membawa total lewat baris ber-pending NULL dalam
statement yang sama. Terukur produksi 2026-12-08 atas himpunan
sintetis 2.563 pending: window 48,5 ms, CTE polos 67,9 ms,
materialisasi 27,1 ms.

E159-2: config-options membaca proyeksi kolom master (VLAN, speed
profile, zone, splitter, tipe ONU), not entitas penuh: dropdown
only membaca segelintir kolom, entitas penuh menghidrasi identity
map dan menarik kolom tak terbaca per buka Detail ONU.
"""

from collections import namedtuple
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from app.models.user import User
from app.repositories import onu_repo
from app.services import onu_action_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True})).lower()


def _select_list(sql: str) -> str:
    return sql.split("\nfrom ")[0].split(" from ")[0]


# ------------------------------------------------------------- E159-1

def test_pending_with_total_statement_shape():
    filtered_cte = onu_repo._pending_filtered_cte(None, None)
    page_cte = onu_repo._pending_page_cte(filtered_cte, 50, 0)
    total_cte = onu_repo._pending_total_cte(filtered_cte)
    sql = _sql(onu_repo._pending_rows_stmt(page_cte, total_cte))
    # Saringan anti-join dinilai sekali di CTE termaterialisasi:
    # EXISTS muncul tepat satu kali dalam statement utuh.
    assert "as materialized" in sql
    assert sql.count("exists") == 1
    # Bukan window count lagi, dan halaman berhenti di LIMIT.
    assert "over" not in sql
    assert "limit 50" in sql
    # Total menghitung CTE terfilter yang sama, bukan saringan ulang.
    assert "count(*) as n" in sql
    assert "from filtered" in sql
    # Join tampilan hanya di statement baris, bukan di saringan.
    filtered_part = sql.split("filtered as materialized")[1].split("),")[0]
    assert "pon_ports" not in filtered_part
    assert "pon_ports" in sql


class _PendingDb:
    """Sesi palsu: mencatat statement, menjawab baris CTE total."""

    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return list(self.rows)

    async def scalar(self, stmt):  # jalur count cadangan lama
        self.statements.append(stmt)
        return 999


async def test_pending_tail_page_is_one_statement():
    # Halaman ekor kosong: CTE total menghasilkan satu baris
    # ber-pending NULL. Bentuk lama membaca baris itu sebagai
    # halaman berisi (atau jatuh ke count kedua); bentuk baru
    # menjawab ([], total) dalam satu statement.
    db = _PendingDb([(None, None, None, None, 5)])
    rows, total = await onu_repo.list_pending_with_total(
        db, None, None, limit=50, offset=100)
    assert rows == [] and total == 5
    assert len(db.statements) == 1


async def test_pending_page_rows_and_total_from_one_statement():
    pending = SimpleNamespace(id=7, serial_number="R159P1")
    db = _PendingDb([(pending, "OLT-A", 1, 2, 3),
                     (pending, "OLT-A", 1, 2, 3)])
    rows, total = await onu_repo.list_pending_with_total(
        db, None, None, limit=50, offset=0)
    assert total == 3
    assert [row[0].serial_number for row in rows] == ["R159P1", "R159P1"]
    assert rows[0][1:] == ("OLT-A", 1, 2)
    assert len(db.statements) == 1


async def test_pending_empty_scope_total_zero_one_statement():
    db = _PendingDb([(None, None, None, None, 0)])
    rows, total = await onu_repo.list_pending_with_total(
        db, None, None, limit=50, offset=0)
    assert rows == [] and total == 0
    assert len(db.statements) == 1


# ------------------------------------------------------------- E159-2

_VlanOpt = namedtuple("_VlanOpt", "id vlan_id name type olt_id uplink_ports")
_ProfileOpt = namedtuple(
    "_ProfileOpt", "id name direction speed_kbps device_profile_id")
_ZoneOpt = namedtuple("_ZoneOpt", "id name")
_SplitterOpt = namedtuple("_SplitterOpt", "id name zone_id capacity")
_TypeOpt = namedtuple("_TypeOpt", "id name")


class _Result:
    """Hasil execute palsu: teriterasi (jalur baru) dan punya
    scalars().all() (jalur lama) supaya tes perilaku yang sama
    meValue kedua bentuk."""

    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _OptionsDb:
    def __init__(self, results):
        self.results = list(results)
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self.results.pop(0))


async def _config_options(monkeypatch):
    async def fake_onu_and_pon(db, onu_id, user):
        onu = SimpleNamespace(id=onu_id, olt_id=3, splitter_id=9,
                              pon_port_id=4)
        return onu, SimpleNamespace(id=4)

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    db = _OptionsDb([
        [_VlanOpt(1, 100, "mgmt", "management", None, {}), _VlanOpt(2, 200, "inet", "internet", None, {})],
        [_ProfileOpt(5, "SMARTOLT-50M", "download", 51200, "dev-5"),
         _ProfileOpt(6, "10M", "upload", 10240, None)],
        # Putaran 568: zones/splitters/onu_types satu UNION ALL
        # berlabel (label, id, name, zone_id, capacity).
        [("zone", 1, "Zone A", None, None),
         ("zone", 2, "Zone B", None, None),
         ("splitter", 9, "ODP-1", 1, 8),
         ("type", 7, "HG8145V5", None, None)],
    ])
    user = User(id=1, username="root", full_name="Root",
                password_hash="x", role="superadmin")
    out = await onu_action_service.config_options(db, 42, user)
    return out, db


async def test_config_options_output_unchanged(monkeypatch):
    out, _db = await _config_options(monkeypatch)
    assert out["vlans"] == [
        {"number": 100, "name": "mgmt", "is_management": True,
         "has_egress": True},
        {"number": 200, "name": "inet", "is_management": False,
         "has_egress": True},
    ]
    assert out["zones"] == [{"id": 1, "name": "Zone A"},
                            {"id": 2, "name": "Zone B"}]
    assert out["sectors"] == out["zones"]
    assert out["splitters"] == [
        {"id": 9, "name": "ODP-1", "zone_id": 1, "ports": 8}]
    assert out["speed_profiles"][0]["pushed"] is True
    assert out["speed_profiles"][1]["pushed"] is False
    assert out["speed_profiles"][1]["speed_kbps"] == 10240
    assert out["onu_types"] == [{"id": 7, "name": "HG8145V5"}]
    assert out["wan_modes"] == ["webpage", "dhcp", "static", "pppoe"]


async def test_config_options_statements_project_only_read_columns(monkeypatch):
    _out, db = await _config_options(monkeypatch)
    assert len(db.statements) == 3
    vlan_sql, profile_sql, master_sql = (
        _sql(stmt) for stmt in db.statements)
    # Daftar pilih hanya kolom yang dibaca dropdown: kolom master
    # lain (owner_id zone, olt_id/pon splitter di luar saringan,
    # kolom entitas VLAN/profil/tipe) tidak ikut ditarik.
    assert "zones.owner_id" not in master_sql
    assert "zones.id as id" in master_sql
    assert "splitters.capacity as capacity" in master_sql
    assert "splitters.olt_id as" not in master_sql
    assert "vlans.vlan_id" in _select_list(vlan_sql)
    assert "vlans.is_active" not in _select_list(vlan_sql)
    assert "speed_profiles.speed_kbps" in _select_list(profile_sql)
    assert "speed_profiles.is_active" not in _select_list(profile_sql)
    assert "onu_types.id as id" in master_sql
    assert "onu_types.is_active as" not in master_sql
    # Saringan aktif dan cakupan global/ter-scope tetap ada.
    assert "is_active" in vlan_sql
    assert "is_active" in profile_sql
