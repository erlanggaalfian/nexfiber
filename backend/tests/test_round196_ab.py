"""Putaran 196 (2026-12-09): audit A API + B lapisan data.

A196-1/B196-1: penjaga hapus VLAN (_ensure_unused) memeriksa
tujuh rujukan (primer, profil, preset, layanan, WAN, TR-069,
user_vlan) plus port_configs, tetapi is not memeriksa
keanggotaan port uplink VLAN itu sendiri (vlans.uplink_ports).
VLAN yang is still carried by uplink ports (tagged/untagged) bisa
dihapus: job delete_vlan mengirim `no vlan <id>` ke device
yang switchport-nya masih contains VLAN itu, jadi penghapusan
bergantung on penolakan device (job gagal generik) atau
device melepas keanggotaan diam-diam, padahal semua rujukan
lain is rejected 409 eksplisit di muka dengan sebab yang jelas.
Sejak sinkron stanza uplink (2026-12-08) uplink_ports terisi
juga for VLAN bawaan device, jadi jalur ini nyata, bukan
only VLAN yang portnya diatur lewat Nexfiber. Kini hapus
ditolak 409 selama uplink_ports is not kosong (cabut portnya
dulu lewat set_ports map kosong); ubah tipe is not ikut
ditolak karena keanggotaan uplink is not menghalangi ganti
tipe master.

B196-2: filter id repository memakai truthiness (`if olt_id:`)
di beberapa tempat, sehingga id 0 dari pemanggil repository
langsung dilewati diam-diam dan filter yang diminta tidak
diterapkan (daftar tanpa saringan menyamar sebagai hasil
filter). Service memang menolak 0 lewat payload_id, tetapi
repository adalah lapisan terakhir dan pola yang sama sudah
ditegakkan activity_log_repo ("repository tetap jujur berdiri
sendiri"). Kini saringan id memakai `is not None` di
_pending_filtered, _global_or_scoped, _apply_filters
(olt_id/pon_port_id), _multi_id_condition (single),
list_splitters (zone_id), dan _jobs_stmt (olt_id/onu_id):
id 0 menghasilkan predikat `= 0` (hasil kosong jujur), None
tetap berarti tanpa filter.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ConflictError
from app.models.onu import Onu
from app.models.vlan import Vlan
from app.repositories import master_data_repo, onu_repo
from app.services import job_service, vlan_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _FakeDb:
    """DB palsu for _ensure_unused: UNION rujukan kosong,
    probe port_configs kosong."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return None


def _vlan(uplink_ports):
    return SimpleNamespace(id=7, vlan_id=100, olt_id=3,
                           uplink_ports=uplink_ports)


# --- A196-1: hapus VLAN yang masih dibawa port uplink ditolak ---------

async def test_a196_hapus_vlan_berport_uplink_ditolak():
    db = _FakeDb()
    with pytest.raises(ConflictError, match="uplink ports"):
        await vlan_service._ensure_unused(
            db, _vlan({"xgei_1/3/2": "tagged"}))


async def test_a196_hapus_vlan_tanpa_port_uplink_lolos():
    db = _FakeDb()
    await vlan_service._ensure_unused(db, _vlan({}))
    await vlan_service._ensure_unused(db, _vlan(None))


async def test_a196_ubah_tipe_vlan_berport_uplink_tidak_ditolak():
    # Keanggotaan uplink tidak menghalangi ganti tipe master:
    # penjaga port uplink hanya untuk hapus.
    db = _FakeDb()
    await vlan_service._ensure_unused(
        db, _vlan({"xgei_1/3/2": "tagged"}), reason="mengubah tipe")


async def test_a196_uplink_ports_korup_bukan_penghalang():
    # JSONB korup bukan dict dibaca sanitasi tampil sebagai
    # kosong: bukan bukti keanggotaan port.
    db = _FakeDb()
    await vlan_service._ensure_unused(db, _vlan("xgei_1/3/2"))


# --- B196-2: filter id 0 tidak dilewati diam-diam ----------------------

def test_b196_pending_filter_olt_id_nol():
    sql = _sql(onu_repo._pending_count_stmt(0, None))
    assert "olt_id = 0" in sql


def test_b196_global_or_scoped_olt_id_nol():
    stmt = onu_repo._global_or_scoped(select(Vlan), Vlan.olt_id, 0, None)
    assert "vlans.olt_id = 0" in _sql(stmt)


def test_b196_apply_filters_id_nol():
    stmt = onu_repo._apply_filters(
        select(Onu), q=None, olt_id=0, pon_port_id=0, state=None,
        download_speed_profile_id=None, upload_speed_profile_id=None)
    sql = _sql(stmt)
    assert "onus.olt_id = 0" in sql
    assert "pon_port_id = 0" in sql


def test_b196_multi_id_condition_single_nol():
    cond = onu_repo._multi_id_condition(Onu.zone_id, None, 0)
    assert cond is not None
    assert "zone_id = 0" in _sql(select(Onu).where(cond))


def test_b196_jobs_stmt_id_nol():
    stmt = job_service._jobs_stmt(None, status=None, olt_id=0, onu_id=0)
    sql = _sql(stmt)
    assert "jobs.olt_id = 0" in sql
    assert "jobs.onu_id = 0" in sql


async def test_b196_list_splitters_zone_id_nol():
    db = _FakeDb()
    await master_data_repo.list_splitters_with_total(db, None, None, 0, None, limit=5000, offset=0)
    assert "zone_id = 0" in _sql(db.statements[0])


def test_b196_filter_none_tetap_tanpa_saringan():
    # None tetap berarti tanpa filter di semua jalur di atas.
    assert "olt_id = 0" not in _sql(onu_repo._pending_count_stmt(None, None))
    assert onu_repo._multi_id_condition(Onu.zone_id, None, None) is None
    stmt = job_service._jobs_stmt(None, status=None, olt_id=None, onu_id=None)
    assert "jobs.olt_id =" not in _sql(stmt)
