"""Putaran 492 backend rotasi E/F: VLAN terpasang hilang dari
config-options saat daftar VLAN terpotong plafon.

Putaran 469 melindungi zone/splitter terpasang dari plafon
MASTER_LIST_MAX dan putaran 484 melindungi profil kecepatan
serta tipe ONU terpasang, tetapi daftar vlans di respons yang
sama dipotong begitu saja pada nomor efektif terurut: VLAN
primer yang sedang terpasang pada ONU ini (FK onu.vlan_id)
bisa bernomor di luar halaman pertama, sehingga modal VLAN
mengaku nilai terpilih hilang padahal barisnya aktif dan sah
dipilih ulang. Baris efektif nomor itu (baris OLT menang atas
global senomor, pola dedup config-options) yang ditempel;
baris nonaktif tetap tidak ditawarkan, dan penanda
vlans_truncated tetap jujur untuk sisa daftar.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import pagination
from app.models.onu import Onu
from app.repositories import onu_repo
from app.services import onu_action_service


def test_kolom_vlan_dimuat_jalur_aksi():
    assert Onu.vlan_id in onu_repo._ACTION_ONU_COLUMNS


@pytest.mark.asyncio
async def test_config_options_vlan_terpasang_lolos_plafon(monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)
    onu = SimpleNamespace(
        id=9, olt_id=3, pon_port_id=5, zone_id=None, splitter_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        onu_type_id=None, vlan_id=99)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5)

    monkeypatch.setattr(
        onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    # Tiga nomor efektif aktif: halaman plafon 2 (100, 200),
    # VLAN terpasang 300 di luar halaman pertama.
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_vlan_options",
        AsyncMock(return_value=[
            (1, 100, "V100", "internet", 3, {}),
            (2, 200, "V200", "internet", 3, {}),
            (3, 300, "V300", "internet", 3, {}),
        ]))
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_speed_profile_options",
        AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_action_service, "scope_olt_ids",
                        lambda user: [3])
    monkeypatch.setattr(onu_action_service, "owner_scope_id",
                        lambda user: 2)

    statements = []

    class _Db:
        async def execute(self, stmt):
            sql = str(stmt.compile())
            statements.append(sql)
            if "FROM vlans" in sql:
                # Baris efektif nomor terpasang: baris OLT ini
                # (id 99) mendahului global senomor (id 98).
                return iter([
                    (99, 300, "V300-OLT", "internet", 3, {}),
                    (98, 300, "V300-GLOBAL", "internet", None, {}),
                ])
            return iter([])

    out = await onu_action_service.config_options(
        _Db(), 9, SimpleNamespace(role="admin", id=2, admin_id=None))

    assert out["vlans_truncated"] is True
    numbers = [v["number"] for v in out["vlans"]]
    assert numbers == [100, 200, 300]
    # Yang ditempel baris efektif OLT, bukan global senomor.
    assert out["vlans"][2]["name"] == "V300-OLT"
    # Tempelan hanya baris aktif milik global/OLT ini: query
    # ekor menyaring is_active, bukan menghidupkan VLAN
    # nonaktif sebagai pilihan.
    tail = [sql for sql in statements if "FROM vlans" in sql]
    assert tail and all("is_active" in sql for sql in tail)


@pytest.mark.asyncio
async def test_config_options_vlan_terpasang_di_dalam_plafon_tanpa_query_ekor(
        monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)
    onu = SimpleNamespace(
        id=9, olt_id=3, pon_port_id=5, zone_id=None, splitter_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        onu_type_id=None, vlan_id=1)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5)

    monkeypatch.setattr(
        onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_vlan_options",
        AsyncMock(return_value=[
            (1, 100, "V100", "internet", 3, {}),
            (2, 200, "V200", "internet", 3, {}),
            (3, 300, "V300", "internet", 3, {}),
        ]))
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_speed_profile_options",
        AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_action_service, "scope_olt_ids",
                        lambda user: [3])
    monkeypatch.setattr(onu_action_service, "owner_scope_id",
                        lambda user: 2)

    statements = []

    class _Db:
        async def execute(self, stmt):
            statements.append(str(stmt.compile()))
            return iter([])

    out = await onu_action_service.config_options(
        _Db(), 9, SimpleNamespace(role="admin", id=2, admin_id=None))

    assert out["vlans_truncated"] is True
    assert [v["number"] for v in out["vlans"]] == [100, 200]
    # Terpasang sudah di dalam plafon: tidak ada query ekor
    # VLAN pada jalur panas Detail ONU.
    assert not [sql for sql in statements if "FROM vlans" in sql]
