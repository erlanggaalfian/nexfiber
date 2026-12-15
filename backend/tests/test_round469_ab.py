"""Putaran 469 A/B: master terpasang milik pemilik OLT hilang/ditolak
bagi penerima akses bersama.

OLT yang dibagikan lewat olt_access dikelola penerima sama seperti
pemilik utama (PRD 3.7), tetapi zone/splitter ONU di OLT itu milik
pemilik utama. config_options menyaring zone hanya milik pemanggil
(splitter terpasang sudah dikecualikan, zone terpasang belum), jadi
modal Lokasi mengaku zone terpilih hilang dan mengunci Simpan.
Kalaupun zone dikirim apa adanya, _update_info_onu menilai ulang
kepemilikan zone/splitter yang tidak berubah lewat require_* dan
menjawab 404, sehingga penerima akses bersama tidak bisa mengubah
alamat pun tanpa melepas master terpasang. Plafon dropdown juga
bisa memotong master terpasang yang namanya di luar halaman pertama.

Perbaikan: zone terpasang ikut saringan config_options, master
terpasang yang terpotong plafon diambil eksplisit, dan require_*
menerima installed_id (baris yang sudah terpasang pada ONU ini
tetap dinilai keberadaan/kuncinya, hanya cek pemilik yang dilewati;
menempelkan master milik orang lain yang baru tetap 404).
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import pagination
from app.core.exceptions import NotFoundError
from app.schemas.onu import OnuInfoBody
from app.services import master_data_service, onu_action_service, onu_service
from app.repositories import master_data_repo as repo


# ------------------------------------------------------------- require_*


@pytest.mark.asyncio
async def test_require_zone_terpasang_milik_pemilik_lain():
    zone = SimpleNamespace(id=3, owner_id=8)

    class _Db:
        async def scalar(self, stmt):
            return zone if 3 in stmt.compile().params.values() else None

    penerima = SimpleNamespace(role="admin", id=2, admin_id=None)
    # Zone yang sudah terpasang pada ONU ini: boleh dipertahankan.
    out = await master_data_service.require_zone(
        _Db(), 3, penerima, installed_id=3)
    assert out is zone
    # Menempelkan zone milik orang lain yang baru tetap 404.
    with pytest.raises(NotFoundError):
        await master_data_service.require_zone(_Db(), 3, penerima)
    with pytest.raises(NotFoundError):
        await master_data_service.require_zone(
            _Db(), 3, penerima, installed_id=99)


@pytest.mark.asyncio
async def test_require_splitter_terpasang_milik_pemilik_lain(monkeypatch):
    splitter = SimpleNamespace(id=4, zone_id=3)
    calls = []

    async def fake_row(db, splitter_id, owner_id, scope=None):
        calls.append((splitter_id, owner_id, scope))
        # Baris hanya kembali bila saringan pemilik dilewati
        # (owner None) atau pemiliknya cocok.
        if owner_id is None or owner_id == 8:
            return (splitter, "Zone", None, 5)
        return None

    monkeypatch.setattr(repo, "get_splitter_row", fake_row)
    penerima = SimpleNamespace(role="admin", id=2, admin_id=None)
    out = await master_data_service.require_splitter(
        SimpleNamespace(), 4, penerima, installed_id=4)
    assert out is splitter
    with pytest.raises(NotFoundError):
        await master_data_service.require_splitter(
            SimpleNamespace(), 4, penerima)
    with pytest.raises(NotFoundError):
        await master_data_service.require_splitter(
            SimpleNamespace(), 4, penerima, installed_id=99)


# ---------------------------------------------------------- update_info


@pytest.mark.asyncio
async def test_update_info_master_terpasang_tidak_berubah(monkeypatch):
    async def require_zone(db, zone_id, user, **kw):
        if kw.get("installed_id") != zone_id:
            raise NotFoundError(f"Zone {zone_id} not found")
        return SimpleNamespace(id=zone_id)

    async def require_splitter(db, splitter_id, user, **kw):
        if kw.get("installed_id") != splitter_id:
            raise NotFoundError(f"Splitter {splitter_id} not found")
        return SimpleNamespace(id=splitter_id)

    monkeypatch.setattr(master_data_service, "require_zone", require_zone)
    monkeypatch.setattr(
        master_data_service, "require_splitter", require_splitter)
    monkeypatch.setattr(onu_service, "log_activity", AsyncMock())
    sentinel = SimpleNamespace(marker="detail")
    monkeypatch.setattr(onu_service, "get_onu_by_id",
                        AsyncMock(return_value=sentinel))

    splitter_row = SimpleNamespace(olt_id=5, pon_port_id=7, zone_id=3,
                                   capacity=16)
    scalars = [splitter_row]

    class _Db:
        async def scalar(self, _stmt):
            return scalars.pop(0)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    onu = SimpleNamespace(
        id=1, olt_id=5, pon_port_id=7, zone_id=3, splitter_id=4,
        splitter_port=None, latitude=None, longitude=None,
        customer_id="C1", serial_number="S1", onu_index=1,
        name=None, description=None, address="Jl. Lama")
    penerima = SimpleNamespace(role="admin", id=2, admin_id=None)
    body = OnuInfoBody(zone_id=3, splitter_id=4, address="Jl. Baru")
    out = await onu_service._update_info_onu(_Db(), onu, body, penerima)
    assert out is sentinel
    assert onu.address == "Jl. Baru"
    assert (onu.zone_id, onu.splitter_id) == (3, 4)


# --------------------------------------------------------- config_options


@pytest.mark.asyncio
async def test_config_options_master_terpasang_ikut_dan_lolos_plafon(
        monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)
    onu = SimpleNamespace(id=9, olt_id=3, pon_port_id=5,
                          zone_id=99, splitter_id=88)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5)

    monkeypatch.setattr(
        onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_vlan_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_speed_profile_options",
                        AsyncMock(return_value=[]))
    monkeypatch.setattr(onu_action_service, "scope_olt_ids",
                        lambda user: [3])
    monkeypatch.setattr(onu_action_service, "owner_scope_id",
                        lambda user: 2)

    statements = []

    class _Db:
        async def execute(self, stmt):
            sql = str(stmt.compile())
            statements.append((sql, stmt.compile().params))
            if "UNION ALL" in sql:
                # Putaran 568: tiga daftar master satu statement
                # berlabel; plafon 2, tiga baris per cabang.
                return iter([
                    ("splitter", 1, "ODP A", 1, 8),
                    ("splitter", 2, "ODP B", 1, 8),
                    ("splitter", 3, "ODP C", 1, 8),
                    ("zone", 1, "Zone A", None, None),
                    ("zone", 2, "Zone B", None, None),
                    ("zone", 3, "Zone C", None, None),
                ])
            if "FROM splitters" in sql:
                return iter([(88, "ODP Terpasang", 99, 16)])
            if "FROM zones" in sql:
                return iter([(99, "Zone Terpasang")])
            return iter([])

    out = await onu_action_service.config_options(
        _Db(), 9, SimpleNamespace(role="admin", id=2, admin_id=None))
    # Saringan zone utama menyebut zone terpasang, bukan hanya
    # zone milik pemanggil.
    zone_main = [params for sql, params in statements
                 if "FROM zones" in sql and "UNION ALL" in sql]
    assert zone_main and 99 in zone_main[0].values()
    # Master terpasang di luar halaman pertama plafon tetap hadir.
    assert out["zones_truncated"] is True
    assert 99 in {z["id"] for z in out["zones"]}
    assert out["splitters_truncated"] is True
    assert 88 in {s["id"] for s in out["splitters"]}
