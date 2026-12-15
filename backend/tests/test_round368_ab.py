"""Putaran 368 A/B: persen beban di luar 0..100 pada respons OLT.

Kolom olts.cpu_pct/ram_pct dibatasi 0..100 di titik tulis health
dan check constraint DB, dan parser processor ZTE menjawab None
untuk persen mustahil. Tetapi beban per kartu hidup di JSONB
olts.cards tanpa constraint isi: kartu warisan, suntingan manual,
atau driver masa depan yang menulis cpu_pct 999 dan ram_pct -5
lolos sanitasi _cards_parsed apa adanya, sehingga Detail OLT
menampilkan beban karangan 999 persen sebagai pengukuran nyata.
Persen di luar domain bukan pengukuran: respons menyajikannya
sebagai tanpa bacaan (None), pola FiniteFloat untuk NaN, dan
kartunya sendiri tetap tampil karena identitasnya sah. Definisi
yang sama dipakai baris dan detail OLT supaya semua permukaan
persen sepakat.
"""

import math
from decimal import Decimal

from app.schemas.olt import OltCardOut, OltDetail, OltRow


def test_persen_kartu_mustahil_menjadi_tanpa_bacaan():
    card = OltCardOut(slot=1, cpu_pct=999, ram_pct=-5)
    assert card.cpu_pct is None
    assert card.ram_pct is None
    assert card.slot == 1


def test_persen_kartu_batas_dan_sah_tetap():
    card = OltCardOut(slot=1, cpu_pct=0, ram_pct=100)
    assert card.cpu_pct == 0.0
    assert card.ram_pct == 100.0
    card = OltCardOut(slot=1, cpu_pct=Decimal("42.50"), ram_pct="7.5")
    assert card.cpu_pct == 42.5
    assert card.ram_pct == 7.5


def test_persen_kartu_nonfinite_dan_bool_tetap_tanpa_bacaan():
    card = OltCardOut(slot=1, cpu_pct=math.nan, ram_pct=math.inf)
    assert card.cpu_pct is None
    assert card.ram_pct is None
    card = OltCardOut(slot=1, cpu_pct=True, ram_pct=10**400)
    assert card.cpu_pct is None
    assert card.ram_pct is None


def _olt_row(**over):
    data = dict(
        id=1, name="WNG", host="10.0.0.1", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="admin", snmp_port=161, pon_port_count=16,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, last_error=None, is_active=True, owner_id=1,
        owner_name="Admin", onu_count=0, onu_online=0,
    )
    data.update(over)
    return data


def test_persen_baris_dan_detail_olt_domain_yang_sama():
    row = OltRow(**_olt_row(cpu_pct=150, ram_pct=55))
    assert row.cpu_pct is None
    assert row.ram_pct == 55.0
    detail = OltDetail(
        **_olt_row(), onu_by_status={}, cpu_pct=20, ram_pct=-1,
        temperature_c=None, uptime_seconds=None, software_version=None,
        cards=[{"slot": 2, "cpu_pct": 101, "ram_pct": 30}],
        pon_ports=[], uplink_ports=[])
    assert detail.cpu_pct == 20.0
    assert detail.ram_pct is None
    assert detail.cards[0].cpu_pct is None
    assert detail.cards[0].ram_pct == 30.0
