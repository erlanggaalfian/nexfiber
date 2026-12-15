"""Putaran 434 (2026-12-13): audit E kinerja jalur panas dan F cakupan tes.

Cacat: `service_vlan_ids` JSONB warisan atau suntingan manual dapat
memuat nomor VLAN sah yang sama berulang tanpa batas. Detail ONU
meneruskan seluruh duplikat itu ke klausa IN master VLAN dan ke
respons, padahal satu nomor VLAN hanya satu baris layanan pada ONU.
Penulis normal memang menyimpan daftar unik, tetapi constraint DB
hanya membatasi domain 1..4094, bukan keunikan atau panjang daftar.
"""

from types import SimpleNamespace

from app.services import onu_service


async def test_service_vlans_duplikat_jsonb_didedupe_sebelum_query_dan_respons():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured.update(stmt.compile().params)
            return [
                (100, "Internet", "internet"),
                (200, "Management", "management"),
            ]

    onu = SimpleNamespace(
        service_vlan_ids=[200] + [100] * 10_000 + [200] * 10_000 + [300],
        olt_id=1,
        service_port_indices=[],
    )

    out = await onu_service._service_vlans(_Db(), onu)

    assert captured["vlan_id_1"] == [200, 100, 300]
    assert [v.vlan_id for v in out] == [200, 100, 300]
    assert [(v.name, v.is_management, v.in_master) for v in out] == [
        ("Management", True, True),
        ("Internet", False, True),
        (None, False, False),
    ]
