"""Putaran 484 A/B: profil kecepatan dan tipe ONU terpasang yang
aktif hilang dari config-options saat daftar terpotong plafon.

Putaran 469 melindungi zone/splitter terpasang dari plafon
MASTER_LIST_MAX, tetapi daftar speed_profiles dan onu_types di
respons yang sama dipotong begitu saja: profil download/upload
dan tipe yang sedang terpasang pada ONU ini bisa berada di luar
halaman pertama urutan nama, sehingga modal Profil Kecepatan /
tipe mengaku nilai terpilih hilang padahal barisnya aktif dan
sah dipilih ulang. Baris nonaktif tetap tidak ditawarkan
(komentar config_options: tipe/profil nonaktif tidak boleh
diterapkan lewat modal), jadi yang ditempel hanya baris aktif
yang memang akan masuk daftar tanpa plafon.

Membaca upload_speed_profile_id juga wajib dimuat
get_scoped_onu_with_pon: kolom itu belum ada di
_ACTION_ONU_COLUMNS, jadi aksesnya pada sesi async adalah
MissingGreenlet (pola putaran 477).
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core import pagination
from app.models.onu import Onu
from app.repositories import onu_repo
from app.services import onu_action_service


def test_kolom_upload_dimuat_jalur_aksi():
    assert Onu.upload_speed_profile_id in onu_repo._ACTION_ONU_COLUMNS
    assert Onu.download_speed_profile_id in onu_repo._ACTION_ONU_COLUMNS
    assert Onu.onu_type_id in onu_repo._ACTION_ONU_COLUMNS


@pytest.mark.asyncio
async def test_config_options_profil_dan_tipe_terpasang_lolos_plafon(
        monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)
    onu = SimpleNamespace(
        id=9, olt_id=3, pon_port_id=5, zone_id=None, splitter_id=None,
        download_speed_profile_id=99, upload_speed_profile_id=98,
        onu_type_id=77)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5)

    monkeypatch.setattr(
        onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_vlan_options", AsyncMock(return_value=[]))
    # Tiga profil aktif: halaman plafon 2, terpasang 99/98 di luar.
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_speed_profile_options",
        AsyncMock(return_value=[
            (1, "A-Down", "download", 1024, "A-Down"),
            (2, "B-Up", "upload", 1024, "B-Up"),
            (3, "C-Down", "download", 2048, "C-Down"),
        ]))
    monkeypatch.setattr(onu_action_service, "scope_olt_ids",
                        lambda user: [3])
    monkeypatch.setattr(onu_action_service, "owner_scope_id",
                        lambda user: 2)

    statements = []

    class _Db:
        async def execute(self, stmt):
            sql = str(stmt.compile())
            statements.append((sql, stmt.compile().params))
            if "FROM speed_profiles" in sql:
                return iter([
                    (98, "Z-Up", "upload", 5120, "Z-Up"),
                    (99, "Z-Down", "download", 10240, "Z-Down"),
                ])
            if "UNION ALL" in sql:
                # Putaran 568: daftar master satu statement
                # berlabel; cabang tipe tiga baris plafon 2.
                return iter([("type", 1, "TypeA", None, None),
                             ("type", 2, "TypeB", None, None),
                             ("type", 3, "TypeC", None, None)])
            if "FROM onu_types" in sql:
                return iter([(77, "TypeTerpasang")])
            return iter([])

    out = await onu_action_service.config_options(
        _Db(), 9, SimpleNamespace(role="admin", id=2, admin_id=None))

    assert out["speed_profiles_truncated"] is True
    profile_ids = {p["id"] for p in out["speed_profiles"]}
    assert {99, 98} <= profile_ids
    assert out["onu_types_truncated"] is True
    assert 77 in {t["id"] for t in out["onu_types"]}
    # Tempelan hanya baris aktif: query ekor menyaring is_active,
    # bukan menghidupkan profil/tipe nonaktif sebagai pilihan.
    tail = [sql for sql, _ in statements
            if "FROM speed_profiles" in sql or "FROM onu_types" in sql]
    assert tail and all("is_active" in sql for sql in tail)
